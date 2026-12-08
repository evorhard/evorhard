# /// script
# requires-python = ">=3.11"
# ///
"""Render the profile stats card (light + dark SVG), private repos included.

Needs a token that can see your private repos:
  GH_TOKEN  classic PAT with `repo` + `read:user`
            (or fine-grained: all repositories, Metadata read-only)
  GH_LOGIN  your username

Usage: python scripts/stats.py --out dist
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

API = "https://api.github.com/graphql"

# Commits are counted from each repo's default-branch history rather than the
# contributions calendar, which can lag or miss private work.
QUERY = """
query($login: String!, $cursor: String, $since: GitTimestamp!, $author: CommitAuthor!) {
  user(login: $login) {
    repositories(ownerAffiliations: OWNER, isFork: false, first: 50, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        name
        isPrivate
        defaultBranchRef {
          target { ... on Commit { history(since: $since, author: $author) { totalCount } } }
        }
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          edges { size node { name color } }
        }
      }
    }
  }
}
"""

# Languages that inflate byte counts without saying much about what you write.
EXCLUDE = {
    s.strip()
    for s in os.environ.get("LANG_EXCLUDE", "HTML,CSS,Jupyter Notebook,Batchfile").split(",")
    if s.strip()
}
# Repos left out of every number, e.g. an auto-synced notes vault.
SKIP_REPOS = {s.strip() for s in os.environ.get("SKIP_REPOS", "").split(",") if s.strip()}
TOP_N = 4

THEMES = {
    # GitHub Primer foreground colours, so the card sits in the page.
    "light": {"fg": "#1f2328", "muted": "#59636e", "track": "#d1d9e0"},
    "dark": {"fg": "#f0f6fc", "muted": "#9198a1", "track": "#3d444d"},
}


def graphql(token: str, query: str, variables: dict | None = None) -> dict:
    req = urllib.request.Request(
        API,
        data=json.dumps({"query": query, "variables": variables or {}}).encode(),
        headers={"Authorization": f"bearer {token}", "User-Agent": "profile-stats"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.load(resp)
    if body.get("errors"):
        raise SystemExit(f"GraphQL error: {body['errors']}")
    return body["data"]


def collect(token: str, login: str) -> dict:
    user_id = graphql(token, "query($l: String!) { user(login: $l) { id } }", {"l": login})["user"]["id"]
    since = (datetime.now(timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")
    commits = repos = private = 0
    languages: dict[str, dict] = {}
    cursor = None
    while True:
        variables = {"login": login, "cursor": cursor, "since": since, "author": {"id": user_id}}
        page = graphql(token, QUERY, variables)["user"]["repositories"]
        for repo in page["nodes"]:
            if repo["name"] in SKIP_REPOS:
                continue
            repos += 1
            private += repo["isPrivate"]
            target = (repo["defaultBranchRef"] or {}).get("target") or {}
            commits += target.get("history", {}).get("totalCount", 0)
            for edge in repo["languages"]["edges"]:
                name = edge["node"]["name"]
                if name in EXCLUDE:
                    continue
                entry = languages.setdefault(name, {"size": 0, "color": edge["node"]["color"]})
                entry["size"] += edge["size"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    return {"commits": commits, "repos": repos, "private": private, "languages": languages}


def top_languages(languages: dict) -> list[tuple[str, float, str]]:
    total = sum(v["size"] for v in languages.values()) or 1
    ranked = sorted(languages.items(), key=lambda kv: kv[1]["size"], reverse=True)
    out = [(name, v["size"] / total, v["color"] or "#8b949e") for name, v in ranked[:TOP_N]]
    rest = sum(v["size"] for _, v in ranked[TOP_N:]) / total
    if rest >= 0.005:
        out.append(("Other", rest, None))
    return out


def plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def render(stats: dict, theme: str) -> str:
    t = THEMES[theme]
    w = 820
    c, r, p = stats["commits"], stats["repos"], stats["private"]
    langs = top_languages(stats["languages"])

    def num(n: int) -> str:
        return f'<tspan fill="{t["fg"]}" font-weight="600">{n:,}</tspan>'

    repo_word = plural(r, "repository", "repositories")
    line1 = f"{num(c)} {plural(c, 'commit', 'commits')} in the past year"
    if p:
        line2 = f"across {num(r)} {repo_word}, {num(p)} of them private."
    else:
        line2 = f"across {num(r)} {repo_word}."
    summary = (
        f"{c:,} commits in the past year across {r} repositories, {p} private. "
        + "Languages: "
        + ", ".join(f"{n} {s:.0%}" for n, s, _ in langs)
    )

    # Language bar: segments with a 2px gap, rounded ends via clip path.
    bar_y, bar_h, gap = 112, 8, 2
    segs, x = [], 0.0
    usable = w - gap * (len(langs) - 1)
    for i, (name, share, color) in enumerate(langs):
        seg_w = usable * share if i < len(langs) - 1 else w - x
        segs.append(
            f'<rect x="{x:.1f}" y="{bar_y}" width="{max(seg_w, 0):.1f}" height="{bar_h}" '
            f'fill="{color or t["track"]}"/>'
        )
        x += seg_w + gap

    # Legend on a fixed grid, so no text measuring is needed.
    slot = w / max(len(langs), 1) if len(langs) > 4 else 150
    legend = []
    for i, (name, share, color) in enumerate(langs):
        lx = i * slot
        legend.append(
            f'<circle cx="{lx + 5:.1f}" cy="149" r="5" fill="{color or t["track"]}"/>'
            f'<text x="{lx + 16:.1f}" y="154" font-size="14" fill="{t["fg"]}">{escape(name)} '
            f'<tspan fill="{t["muted"]}">{share:.0%}</tspan></text>'
        )

    font = "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Noto Sans', Helvetica, Arial, sans-serif"
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="168" viewBox="0 0 {w} 168" role="img" aria-labelledby="t">
<title id="t">{escape(summary)}</title>
<g font-family="{font}">
<text x="0" y="34" font-size="26" fill="{t["muted"]}">{line1}</text>
<text x="0" y="70" font-size="26" fill="{t["muted"]}">{line2}</text>
<clipPath id="bar"><rect x="0" y="{bar_y}" width="{w}" height="{bar_h}" rx="{bar_h / 2}"/></clipPath>
<g clip-path="url(#bar)">{''.join(segs)}</g>
{''.join(legend)}
</g>
</svg>
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    args = ap.parse_args()

    token = os.environ.get("GH_TOKEN")
    login = os.environ.get("GH_LOGIN")
    if not token or not login:
        raise SystemExit("Set GH_TOKEN and GH_LOGIN.")

    stats = collect(token, login)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for theme in THEMES:
        (out / f"stats-{theme}.svg").write_text(render(stats, theme), encoding="utf-8")
    langs = ", ".join(f"{n} {s:.0%}" for n, s, _ in top_languages(stats["languages"]))
    print(f"{stats['commits']} commits, {stats['repos']} repos ({stats['private']} private); {langs}")


if __name__ == "__main__":
    main()
