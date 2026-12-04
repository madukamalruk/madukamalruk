"""
Live telemetry for the profile README.

Pulls data from the GitHub GraphQL + REST APIs and renders self-hosted SVG cards,
so the README never depends on a shared public stats instance going down again.

  dist/diagnostics.svg    contribution / repo counters
  dist/languages.svg      top language shares across public non-fork repositories
  dist/repo-<name>.svg    pinned-project cards (live stars, forks, last push)
  dist/snippet.svg        daily excerpt from a public profile generator
  dist/licenses.svg       license mix across owned public non-forks
  dist/octocat-stats.svg  compact public repo and contribution counters

Env:
  GH_TOKEN  token used for the API (GITHUB_TOKEN in Actions, or a PAT with
            `repo` + `read:user` to include private repos in the diagnostics diversity score)
  GH_USER   defaults to madukamalruk

    python scripts/telemetry.py --out dist
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import datetime as dt
import html
import json
import math
import os
import sys
import urllib.request
from pathlib import Path

USER = os.environ.get("GH_USER", "madukamalruk")
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")

FEATURED = [
    "Micromouse-V2.0",
    "uom-maze-solver-2025",
    "robo-mouse-v5-pcb",
    "Neo-Mouse-PCB",
    "jac-personal-planner",
    "unipathlk-v1",
]
# Keep the diagnostics diversity score comparable with previous runs.
DIVERSITY_EXCLUDE = {"Jupyter Notebook", "HTML", "CSS", "TeX", "Makefile", "CMake", "Batchfile"}

TZ = dt.timezone(dt.timedelta(hours=5, minutes=30), "SLST")
MONO = "'JetBrains Mono','SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace"

BG = "#0A0D14"        # card surface (obsidian)
PANEL = "#06070A"     # tiles
LINE = "#1C2330"
CYAN = "#00E5FF"
AMBER = "#FFB52E"
GREEN = "#3DD68C"
RED = "#E5484D"
TEXT = "#E6EDF5"
DIM = "#5A6E85"       # muted slate for secondary labels
HAIR = 'stroke="#FFFFFF" stroke-opacity=".08" stroke-width="1"'   # 1px hairline border

PUBLIC_REPOS = """
fragment PublicRepos on RepositoryConnection {
  totalCount
  pageInfo { hasNextPage endCursor }
  nodes {
    name description url stargazerCount forkCount pushedAt
    primaryLanguage { name color }
    licenseInfo { spdxId }
    languages(first:100) { edges { size node { name } } }
  }
}
"""

# ---------------------------------------------------------------- API ----
def _req(url: str, body: dict | None = None):
    headers = {"User-Agent": "profile-telemetry", "Accept": "application/vnd.github+json"}
    if TOKEN:
        headers["Authorization"] = f"bearer {TOKEN}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=40) as res:
        return json.loads(res.read())


def gql(query: str, **variables):
    out = _req("https://api.github.com/graphql", {"query": query, "variables": variables})
    if out.get("errors"):
        raise RuntimeError(json.dumps(out["errors"], indent=2))
    return out["data"]


def fetch():
    base = gql(
        """query($login:String!){
          user(login:$login){
            name createdAt
            followers{totalCount}
            public: repositories(ownerAffiliations:OWNER, privacy:PUBLIC, isFork:false, first:100){
              ...PublicRepos
            }
            owned: repositories(ownerAffiliations:OWNER, isFork:false, first:100){
              nodes{ languages(first:12, orderBy:{field:SIZE, direction:DESC}){
                       edges{ size node{ name } } } }
            }
            contributed: repositoriesContributedTo(first:1, includeUserRepositories:false, contributionTypes:[COMMIT,PULL_REQUEST,ISSUE]){ totalCount }
          }
        }""" + PUBLIC_REPOS,
        login=USER,
    )["user"]
    public = base["public"]
    page = public["pageInfo"]
    while page["hasNextPage"]:
        batch = gql(
            """query($login:String!,$cursor:String!){
              user(login:$login){
                public: repositories(ownerAffiliations:OWNER, privacy:PUBLIC, isFork:false, first:100, after:$cursor){
                  ...PublicRepos
                }
              }
            }""" + PUBLIC_REPOS,
            login=USER, cursor=page["endCursor"],
        )["user"]["public"]
        public["nodes"].extend(batch["nodes"])
        page = batch["pageInfo"]

    now = dt.datetime.now(dt.timezone.utc)
    first_year = int(base["createdAt"][:4])
    years = {}
    for y in range(first_year, now.year + 1):
        start = f"{y}-01-01T00:00:00Z"
        end = now.strftime("%Y-%m-%dT%H:%M:%SZ") if y == now.year else f"{y}-12-31T23:59:59Z"
        years[y] = gql(
            """query($login:String!,$from:DateTime!,$to:DateTime!){
              user(login:$login){ contributionsCollection(from:$from,to:$to){
                totalCommitContributions totalPullRequestContributions totalIssueContributions
                totalPullRequestReviewContributions restrictedContributionsCount
                contributionCalendar{ totalContributions weeks{ contributionDays{ date contributionCount } } }
              } } }""",
            login=USER, **{"from": start, "to": end},
        )["user"]["contributionsCollection"]

    return base, years


# ----------------------------------------------------------- helpers ----
def esc(s) -> str:
    return html.escape(str(s), quote=True)


def fmt(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 10000 else f"{n:,}"


def stamp() -> str:
    return dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M SLST")


def ago(iso: str) -> str:
    then = dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    d = (dt.datetime.now(dt.timezone.utc) - then).days
    if d <= 0:
        return "today"
    if d == 1:
        return "yesterday"
    if d < 30:
        return f"{d}d ago"
    if d < 365:
        return f"{d // 30}mo ago"
    return f"{d // 365}y ago"


def wrap(text: str, width: int, lines: int) -> list[str]:
    words, out, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + (1 if cur else 0) > width:
            out.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}" if cur else w
    if cur:
        out.append(cur)
    if len(out) > lines:
        out = out[:lines]
        out[-1] = out[-1][: width - 1].rstrip() + "…"
    return out


def frame(w: int, h: int, title: str, ref: str, body: str, label: str, sync: bool = True) -> str:
    sync_line = (f'<text x="{w - 16}" y="{h - 12}" font-size="9" fill="{DIM}" text-anchor="end">'
                 f'updated {esc(stamp())}</text>' if sync else "")
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="{esc(label)}">
<title>{esc(label)}</title>
<style>
  text {{ font-family: {MONO}; }}
  .fade {{ animation: fade .7s ease-out both; }}
  @keyframes fade {{ from {{ opacity: 0 }} }}
</style>
<rect x=".5" y=".5" width="{w - 1}" height="{h - 1}" rx="8" fill="{BG}" {HAIR}/>
<rect x="16" y="18" width="6" height="6" rx="1" fill="{CYAN}"/>
<text x="30" y="24.5" font-size="11" font-weight="600" fill="{TEXT}" letter-spacing="2.5">{esc(title)}</text>
<text x="{w - 16}" y="24.5" font-size="9" fill="{DIM}" text-anchor="end" letter-spacing="1">{esc(ref)}</text>
<line x1="16" y1="38.5" x2="{w - 16}" y2="38.5" {HAIR}/>
{body}
{sync_line}
</svg>"""


# ------------------------------------------------------------- data ----
def all_days(years) -> list[tuple[str, int]]:
    days = []
    for y in sorted(years):
        for wk in years[y]["contributionCalendar"]["weeks"]:
            for d in wk["contributionDays"]:
                days.append((d["date"], d["contributionCount"]))
    today = dt.datetime.now(TZ).date().isoformat()
    return sorted({d: c for d, c in days if d <= today}.items())


def streaks(days):
    longest = run = 0
    for _, c in days:
        run = run + 1 if c else 0
        longest = max(longest, run)
    seq = list(days)
    if seq and seq[-1][1] == 0:  # today not committed yet: streak still alive
        seq = seq[:-1]
    current = 0
    for _, c in reversed(seq):
        if not c:
            break
        current += 1
    return current, longest


def lang_totals(repos, excluded=()):
    totals = Counter()
    for repo in repos:
        for edge in repo["languages"]["edges"]:
            name = edge["node"]["name"]
            if edge["size"] > 0 and name not in excluded:
                totals[name] += edge["size"]
    grand = sum(totals.values()) or 1
    ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    return [(name, size / grand) for name, size in ranked]


def diversity(langs) -> float:
    """Normalised Shannon index: 0 = one language, 1 = perfectly even mix."""
    if len(langs) < 2:
        return 0.0
    h = -sum(p * math.log(p) for _, p in langs)
    return h / math.log(len(langs))


# ------------------------------------------------------------- cards ----
def tile(x, y, w, h, label) -> str:
    return (f'<rect x="{x + .5}" y="{y + .5}" width="{w}" height="{h}" rx="6" fill="{PANEL}" {HAIR}/>'
            f'<text x="{x + 14}" y="{y + 20}" font-size="9" fill="{DIM}" letter-spacing="1.5">{esc(label)}</text>')


def card_diag(base, years, days) -> str:
    w, h = 490, 290
    year = max(years)
    cur = years[year]
    total_all = sum(v["contributionCalendar"]["totalContributions"] for v in years.values())
    this_year = cur["contributionCalendar"]["totalContributions"]
    commits = cur["totalCommitContributions"]
    prs = cur["totalPullRequestContributions"]
    stars = sum(r["stargazerCount"] for r in base["public"]["nodes"])
    repos = base["public"]["totalCount"]
    cur_streak, best_streak = streaks(days)
    langs = lang_totals(base["owned"]["nodes"], DIVERSITY_EXCLUDE)
    idx = diversity(langs)

    tw, th, gap = 224, 100, 10
    xs, ys = (16, 16 + tw + gap), (52, 52 + th + gap)
    out = []

    # A · total contributions (hero metric)
    x, y = xs[0], ys[0]
    out.append(tile(x, y, tw, th, "TOTAL CONTRIBUTIONS"))
    out.append(f'<text x="{x + 14}" y="{y + 64}" font-size="36" font-weight="700" fill="{TEXT}" class="fade">{fmt(total_all)}</text>')
    out.append(f'<text x="{x + 14}" y="{y + 86}" font-size="10" fill="{CYAN}">+{fmt(this_year)} in {year}</text>')
    out.append(f'<text x="{x + tw - 14}" y="{y + 86}" font-size="9" fill="{DIM}" text-anchor="end">since {base["createdAt"][:4]}</text>')

    # B · commits + streak ring
    x, y = xs[1], ys[0]
    out.append(tile(x, y, tw, th, f"COMMITS · {year}"))
    out.append(f'<text x="{x + 14}" y="{y + 64}" font-size="30" font-weight="700" fill="{TEXT}" class="fade">{fmt(commits)}</text>')
    sub = f"best streak {best_streak}d" + (f" · {prs} PRs" if prs else "")
    out.append(f'<text x="{x + 14}" y="{y + 86}" font-size="9" fill="{DIM}">{esc(sub)}</text>')
    cx, cy, rr = x + tw - 44, y + 52, 26
    circ = 2 * math.pi * rr
    frac = min(cur_streak / best_streak, 1) if best_streak else 0
    out.append(f'<circle cx="{cx}" cy="{cy}" r="{rr}" fill="none" stroke="#FFFFFF" stroke-opacity=".08" stroke-width="4"/>')
    out.append(f'<circle cx="{cx}" cy="{cy}" r="{rr}" fill="none" stroke="{CYAN}" stroke-width="4" stroke-linecap="round" '
               f'stroke-dasharray="{circ * frac:.1f} {circ:.1f}" transform="rotate(-90 {cx} {cy})"/>')
    out.append(f'<text x="{cx}" y="{cy + 4}" font-size="14" font-weight="700" fill="{TEXT}" text-anchor="middle">{cur_streak}d</text>')
    out.append(f'<text x="{cx}" y="{cy + 40}" font-size="8" fill="{DIM}" text-anchor="middle" letter-spacing="1">STREAK</text>')

    # C · repositories + stars
    x, y = xs[0], ys[1]
    out.append(tile(x, y, tw, th, "SHIPPED"))
    half = tw // 2
    out.append(f'<text x="{x + 14}" y="{y + 64}" font-size="30" font-weight="700" fill="{TEXT}" class="fade">{repos}</text>')
    out.append(f'<text x="{x + 14}" y="{y + 86}" font-size="9" fill="{DIM}">public repos</text>')
    out.append(f'<line x1="{x + half + .5}" y1="{y + 36}" x2="{x + half + .5}" y2="{y + 88}" {HAIR}/>')
    out.append(f'<text x="{x + half + 14}" y="{y + 64}" font-size="30" font-weight="700" fill="{AMBER}" class="fade">{stars}</text>')
    out.append(f'<text x="{x + half + 14}" y="{y + 86}" font-size="9" fill="{DIM}">stars earned</text>')

    # D · stack diversity
    x, y = xs[1], ys[1]
    out.append(tile(x, y, tw, th, "STACK DIVERSITY"))
    out.append(f'<text x="{x + 14}" y="{y + 64}" font-size="30" font-weight="700" fill="{TEXT}" class="fade">{idx:.2f}</text>')
    out.append(f'<text x="{x + tw - 14}" y="{y + 64}" font-size="10" fill="{DIM}" text-anchor="end">{len(langs)} languages</text>')
    lit = round(idx * 10)
    for k in range(10):
        on = k < lit
        out.append(f'<rect x="{x + 14 + k * 20}" y="{y + 80}" width="16" height="4" rx="1" '
                   f'fill="{CYAN if on else "#FFFFFF"}" fill-opacity="{1 if on else .08}"/>')

    out.append(f'<text x="16" y="{h - 12}" font-size="9" fill="{DIM}">github.com/{USER}</text>')
    return frame(w, h, "TELEMETRY", "MM-T1", "\n".join(out), "GitHub statistics for " + USER)


def card_langs(base) -> str:
    top = lang_totals(base["public"]["nodes"])[:8]
    w, inset, first_y, row_h, track = 760, 34, 98, 30, 516
    h = first_y + max(1, len(top)) * row_h + 13
    rows = []
    for i, (name, share) in enumerate(top):
        y = first_y + i * row_h
        label = name if len(name) <= 17 else name[:16] + "…"
        rows.extend([
            f'<text x="{inset}" y="{y + 5}" font-weight="600">{esc(label)}</text>',
            f'<rect x="158" y="{y - 6}" width="{track}" height="12" rx="6" fill="#27252F"/>',
            f'<rect x="158" y="{y - 6}" width="{track * share:.2f}" height="12" rx="6" fill="url(#bar)"/>',
            f'<text x="{w - inset}" y="{y + 5}" text-anchor="end" fill="#C0BACB">{share:.1%}</text>',
        ])
    if not rows:
        rows.append(f'<text x="{inset}" y="{first_y + 5}" fill="#AAA5B3">No language data available</text>')
    description = ", ".join(f"{name} {share:.1%}" for name, share in top) or "No language data available"
    body = "\n  ".join(rows)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}"
     role="img" aria-labelledby="title description">
  <title id="title">Top Languages</title>
  <desc id="description">Share of language bytes in public non-fork repositories. {esc(description)}.</desc>
  <defs>
    <linearGradient id="bar">
      <stop offset="0" stop-color="#8960F6"/>
      <stop offset="1" stop-color="#DE60A1"/>
    </linearGradient>
  </defs>
  <rect width="{w}" height="{h}" rx="12" fill="#131218"/>
  <g font-family="system-ui,Segoe UI,sans-serif" font-size="13" fill="#F5F2F8">
    <text x="{inset}" y="40" font-size="22" font-weight="700">Top Languages</text>
    <text x="{inset}" y="63" fill="#AAA5B3">Aggregated from public owned repositories</text>
    {body}
  </g>
</svg>'''


def card_repo(repo) -> str:
    w, h = 490, 150
    lang = repo["primaryLanguage"] or {"name": "Hardware / KiCad", "color": "#C9A227"}
    desc = repo["description"] or "PCB design files — schematics, layout and fabrication outputs."
    lines = wrap(desc, 62, 3)
    out = [f'<text x="22" y="{60 + i * 16}" font-size="11" fill="#9AA9BC">{esc(l)}</text>' for i, l in enumerate(lines)]
    out.append(f'<circle cx="28" cy="126" r="5" fill="{lang["color"] or "#8b949e"}"/>')
    out.append(f'<text x="40" y="130" font-size="11" fill="{TEXT}">{esc(lang["name"])}</text>')
    out.append(f'<text x="210" y="130" font-size="11" fill="{AMBER}">★ {repo["stargazerCount"]}</text>')
    out.append(f'<text x="262" y="130" font-size="11" fill="{DIM}">⑂ {repo["forkCount"]}</text>')
    out.append(f'<text x="310" y="130" font-size="10" fill="{DIM}">push {ago(repo["pushedAt"])}</text>')
    # tiny QFP chip in the corner
    cx, cy = w - 54, 84
    out.append(f'<rect x="{cx - 14}" y="{cy - 14}" width="28" height="28" rx="2" fill="#111" stroke="#444"/>')
    for k in range(4):
        o = -9 + k * 6
        out += [f'<rect x="{cx + o}" y="{cy - 19}" width="3" height="5" fill="#C9A227"/>',
                f'<rect x="{cx + o}" y="{cy + 14}" width="3" height="5" fill="#C9A227"/>',
                f'<rect x="{cx - 19}" y="{cy + o}" width="5" height="3" fill="#C9A227"/>',
                f'<rect x="{cx + 14}" y="{cy + o}" width="5" height="3" fill="#C9A227"/>']
    out.append(f'<circle cx="{cx - 8}" cy="{cy - 8}" r="2" fill="#333"/>')
    body = "\n".join(out)
    return frame(w, h, repo["name"], "REPO", body, f"{repo['name']} repository", sync=False)


def card_snippet(today: dt.date) -> str:
    # Rotate through curated public functions without fetching or displaying arbitrary files.
    samples = (
        ("build_banner.py", "sine_path"),
        ("build_banner.py", "square_path"),
        ("telemetry.py", "diversity"),
        ("telemetry.py", "streaks"),
    )
    filename, function = samples[today.toordinal() % len(samples)]
    source = Path(__file__).with_name(filename).read_text(encoding="utf-8")
    node = next(node for node in ast.parse(source).body
                if isinstance(node, ast.FunctionDef) and node.name == function)
    lines = source.splitlines()[node.lineno - 1:node.end_lineno]
    shown = lines[:8] + (["    …"] if len(lines) > 8 else [])
    body = [
        f'<text x="18" y="60" font-size="11" fill="{CYAN}">'
        f'{esc(f"scripts/{filename}:{node.lineno}")}</text>',
    ]
    for offset, line in enumerate(shown):
        y = 83 + offset * 16
        line = line if len(line) <= 79 else line[:78] + "…"
        code = line.lstrip(" ")
        x = 44 + round((len(line) - len(code)) * 7.2, 1)
        body.append(f'<text x="{x}" y="{y}" font-size="12" fill="{TEXT}">{esc(code)}</text>')
        if offset < min(len(lines), 8):
            body.append(f'<text x="32" y="{y}" font-size="10" fill="#9AA9BC" text-anchor="end">{node.lineno + offset}</text>')
    return frame(700, 100 + 16 * len(shown), "CODE SNIPPET OF THE DAY", today.isoformat(),
                 "\n".join(body), f"{function} from scripts/{filename}", sync=False)


SANS = "-apple-system,BlinkMacSystemFont,'SF Pro Display','SF Pro Text','Segoe UI',Roboto,sans-serif"


def apple_frame(w: int, h: int, title: str, subtitle: str, body: str, label: str) -> str:
    """Clean Apple-inspired dark widget frame with sans-serif typography."""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'role="img" aria-label="{esc(label)}">\n'
        f'<title>{esc(label)}</title>\n'
        f'<style>\n'
        f'  text {{ font-family: {SANS}; font-variant-numeric: tabular-nums; }}\n'
        f'</style>\n'
        f'<rect x=".5" y=".5" width="{w - 1}" height="{h - 1}" rx="18" fill="#14161B" '
        f'stroke="#FFFFFF" stroke-opacity=".10" stroke-width="1"/>\n'
        f'<line x1="20" y1="1.5" x2="{w - 20}" y2="1.5" stroke="#FFFFFF" stroke-opacity=".06" stroke-width="1"/>\n'
        f'<text x="22" y="34" font-size="14" font-weight="600" fill="#F5F5F7" letter-spacing="-0.2">{esc(title)}</text>\n'
        f'<text x="{w - 22}" y="34" font-size="12" font-weight="500" fill="#8E95A2" text-anchor="end">{esc(subtitle)}</text>\n'
        f'{body}\n'
        f'</svg>\n'
    )


def card_licenses(repos) -> str:
    counts = Counter()
    for repo in repos:
        license_info = repo["licenseInfo"]
        if license_info is None:
            name = "Unspecified"
        elif license_info["spdxId"] in (None, "NOASSERTION"):
            name = "Other"
        else:
            name = license_info["spdxId"]
        counts[name] += 1
    ranked = sorted(counts.items(), key=lambda entry: (-entry[1], entry[0]))
    rows = ranked[:4]
    if len(ranked) > 4:
        rows.append(("Other", sum(count for _, count in ranked[4:])))
    palette = ("#0A84FF", "#30D158", "#5E5CE6", "#FF9F0A", "#8E95A2")
    body = []
    total = max(len(repos), 1)
    for i, (name, count) in enumerate(rows):
        y = 74 + i * 34
        width = max(round(200 * count / total, 1), 6.0)
        col = palette[i % len(palette)]
        body.append(f'<text x="22" y="{y}" font-size="13" font-weight="500" fill="#E5E5EA">{esc(name)}</text>')
        body.append(f'<rect x="210" y="{y - 9}" width="200" height="8" rx="4" fill="#23262F"/>')
        body.append(f'<rect x="210" y="{y - 9}" width="{width}" height="8" rx="4" fill="{col}"/>')
        body.append(f'<text x="468" y="{y}" font-size="13" font-weight="600" fill="#F5F5F7" text-anchor="end">{count}</text>')
    if not rows:
        body.append('<text x="22" y="74" font-size="13" fill="#8E95A2">No public repositories</text>')
    return apple_frame(490, 248, "Licenses", f"{len(repos)} public repos", "\n".join(body), "Repository licenses by GitHub detection")


def card_octocat(base, years) -> str:
    metrics = (
        ("Total Stars", sum(repo["stargazerCount"] for repo in base["public"]["nodes"]), "#FF9F0A"),
        ("Commits", sum(year["totalCommitContributions"] for year in years.values()), "#0A84FF"),
        ("Pull Requests", sum(year["totalPullRequestContributions"] for year in years.values()), "#30D158"),
        ("Issues", sum(year["totalIssueContributions"] for year in years.values()), "#5E5CE6"),
        ("Contributed to", base["contributed"]["totalCount"], "#64D2FF"),
    )
    body = []
    for i, (label, count, col) in enumerate(metrics):
        y = 72 + i * 32
        body.append(f'<circle cx="26" cy="{y - 4}" r="3.5" fill="{col}"/>')
        body.append(f'<text x="38" y="{y}" font-size="13" font-weight="500" fill="#E5E5EA">{label}</text>')
        body.append(f'<text x="468" y="{y}" font-size="14" font-weight="600" fill="#F5F5F7" text-anchor="end">{count:,}</text>')
        if i < len(metrics) - 1:
            body.append(f'<line x1="22" y1="{y + 12}" x2="468" y2="{y + 12}" stroke="#FFFFFF" stroke-opacity=".06" stroke-width="1"/>')
    label = ", ".join(f"{name}: {count:,}" for name, count, _ in metrics)
    return apple_frame(490, 248, "GitHub Summary", "All time", "\n".join(body), label)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    args = ap.parse_args()
    if not TOKEN:
        sys.exit("GH_TOKEN is not set")

    base, years = fetch()
    days = all_days(years)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    cards = {
        "diagnostics.svg": card_diag(base, years, days),
        "languages.svg": card_langs(base),
        "snippet.svg": card_snippet(dt.datetime.now(TZ).date()),
        "licenses.svg": card_licenses(base["public"]["nodes"]),
        "octocat-stats.svg": card_octocat(base, years),
    }
    by_name = {r["name"]: r for r in base["public"]["nodes"]}
    for name in FEATURED:
        if name in by_name:
            cards[f"repo-{name}.svg"] = card_repo(by_name[name])
    for fn, svg in cards.items():
        (out / fn).write_text(svg, encoding="utf-8")
    print(f"wrote {len(cards)} cards to {out}/")


if __name__ == "__main__":
    main()
