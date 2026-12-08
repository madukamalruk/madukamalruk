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
    "ALII-Discrete-DSP-System",
    "uom-maze-solver-2025",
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
    w, h = 490, 310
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

    tw, th, gap = 218, 108, 10
    xs, ys = (22, 22 + tw + gap), (58, 58 + th + gap)
    out = []

    def subtile(tx, ty, label):
        return (f'<rect x="{tx}" y="{ty}" width="{tw}" height="{th}" rx="12" fill="#1C1F26" '
                f'stroke="#FFFFFF" stroke-opacity=".06" stroke-width="1"/>\n'
                f'<text x="{tx + 14}" y="{ty + 22}" font-size="11" font-weight="500" fill="#8E95A2">{esc(label)}</text>')

    # A · total contributions
    x, y = xs[0], ys[0]
    out.append(subtile(x, y, "Total Contributions"))
    out.append(f'<text x="{x + 14}" y="{y + 66}" font-size="34" font-weight="700" fill="#F5F5F7">{fmt(total_all)}</text>')
    out.append(f'<text x="{x + 14}" y="{y + 92}" font-size="11" font-weight="500" fill="#0A84FF">+{fmt(this_year)} in {year}</text>')
    out.append(f'<text x="{x + tw - 14}" y="{y + 92}" font-size="11" fill="#8E95A2" text-anchor="end">since {base["createdAt"][:4]}</text>')

    # B · streak + commits (merged)
    x, y = xs[1], ys[0]
    out.append(subtile(x, y, f"Streak · {year}"))
    out.append(f'<text x="{x + 14}" y="{y + 66}" font-size="32" font-weight="700" fill="#30D158">{cur_streak}d</text>')
    sub = f"best {best_streak}d · {fmt(commits)} commits"
    out.append(f'<text x="{x + 14}" y="{y + 92}" font-size="11" fill="#8E95A2">{esc(sub)}</text>')
    cx, cy, rr = x + tw - 38, y + 52, 22
    circ = 2 * math.pi * rr
    frac = min(cur_streak / best_streak, 1) if best_streak else 0
    out.append(f'<circle cx="{cx}" cy="{cy}" r="{rr}" fill="none" stroke="#FFFFFF" stroke-opacity=".08" stroke-width="4.5"/>')
    out.append(f'<circle cx="{cx}" cy="{cy}" r="{rr}" fill="none" stroke="#30D158" stroke-width="4.5" stroke-linecap="round" '
               f'stroke-dasharray="{circ * frac:.1f} {circ:.1f}" transform="rotate(-90 {cx} {cy})"/>')
    out.append(f'<text x="{cx}" y="{cy + 4}" font-size="11" font-weight="600" fill="#F5F5F7" text-anchor="middle">{prs} PRs</text>')

    # C · repositories + stars
    x, y = xs[0], ys[1]
    out.append(subtile(x, y, "Shipped"))
    half = tw // 2
    out.append(f'<text x="{x + 14}" y="{y + 66}" font-size="30" font-weight="700" fill="#F5F5F7">{repos}</text>')
    out.append(f'<text x="{x + 14}" y="{y + 92}" font-size="11" fill="#8E95A2">public repos</text>')
    out.append(f'<line x1="{x + half}" y1="{y + 36}" x2="{x + half}" y2="{y + 94}" stroke="#FFFFFF" stroke-opacity=".08" stroke-width="1"/>')
    out.append(f'<text x="{x + half + 14}" y="{y + 66}" font-size="30" font-weight="700" fill="#FF9F0A">{stars}</text>')
    out.append(f'<text x="{x + half + 14}" y="{y + 92}" font-size="11" fill="#8E95A2">stars earned</text>')

    # D · stack diversity
    x, y = xs[1], ys[1]
    out.append(subtile(x, y, "Stack Diversity"))
    out.append(f'<text x="{x + 14}" y="{y + 66}" font-size="30" font-weight="700" fill="#F5F5F7">{idx:.2f}</text>')
    out.append(f'<text x="{x + tw - 14}" y="{y + 66}" font-size="11" fill="#8E95A2" text-anchor="end">{len(langs)} languages</text>')
    lit = round(idx * 10)
    for k in range(10):
        on = k < lit
        out.append(f'<rect x="{x + 14 + k * 19}" y="{y + 84}" width="15" height="5" rx="2.5" '
                   f'fill="{"#0A84FF" if on else "#FFFFFF"}" fill-opacity="{1 if on else .10}"/>')

    out.append(f'<text x="22" y="{h - 14}" font-size="11" fill="#6E7681">github.com/{USER}</text>')
    out.append(f'<text x="{w - 22}" y="{h - 14}" font-size="11" fill="#6E7681" text-anchor="end">Updated {esc(stamp())}</text>')
    return apple_frame(w, h, "Telemetry", f"Since {base['createdAt'][:4]}", "\n".join(out), "GitHub statistics for " + USER)


def card_langs(base) -> str:
    w, h = 490, 310
    top = lang_totals(base["public"]["nodes"])[:6]
    palette = ("#0A84FF", "#5E5CE6", "#30D158", "#FF9F0A", "#FF375F", "#64D2FF")
    out = []
    for i, (name, share) in enumerate(top):
        y = 78 + i * 36
        label = name if len(name) <= 16 else name[:15] + "…"
        col = palette[i % len(palette)]
        bar_w = max(round(220 * share, 1), 6.0)
        out.append(f'<text x="22" y="{y}" font-size="13" font-weight="500" fill="#E5E5EA">{esc(label)}</text>')
        out.append(f'<rect x="176" y="{y - 9}" width="220" height="10" rx="5" fill="#23262F"/>')
        out.append(f'<rect x="176" y="{y - 9}" width="{bar_w}" height="10" rx="5" fill="{col}"/>')
        out.append(f'<text x="{w - 22}" y="{y}" font-size="13" font-weight="600" fill="#F5F5F7" text-anchor="end">{share:.1%}</text>')
    if not top:
        out.append('<text x="22" y="78" font-size="13" fill="#8E95A2">No language data available</text>')
    out.append(f'<text x="22" y="{h - 14}" font-size="11" fill="#6E7681">Public non-fork repositories</text>')
    out.append(f'<text x="{w - 22}" y="{h - 14}" font-size="11" fill="#6E7681" text-anchor="end">By byte share</text>')
    description = ", ".join(f"{name} {share:.1%}" for name, share in top) or "No language data available"
    return apple_frame(w, h, "Top Languages", f"Top {len(top)}", "\n".join(out), description)


def card_repo(repo) -> str:
    w, h = 490, 122
    lang = repo["primaryLanguage"] or {"name": "Hardware / KiCad", "color": "#FF9F0A"}
    desc = repo["description"] or "PCB design files, schematics, and fabrication outputs."
    lines = wrap(desc, 58, 2)
    out = [f'<text x="22" y="{62 + i * 19}" font-size="12.5" fill="#98A0AD">{esc(l)}</text>' for i, l in enumerate(lines)]
    out.append(f'<circle cx="27" cy="{h - 19}" r="4.5" fill="{lang["color"] or "#8E95A2"}"/>')
    out.append(f'<text x="38" y="{h - 15}" font-size="12" font-weight="500" fill="#E5E5EA">{esc(lang["name"])}</text>')
    out.append(f'<text x="{w - 22}" y="{h - 15}" font-size="12" font-weight="600" fill="#FF9F0A" text-anchor="end">★ {repo["stargazerCount"]}</text>')
    return apple_frame(w, h, repo["name"], f"Updated {ago(repo['pushedAt'])}", "\n".join(out), f"{repo['name']} repository")


def card_snippet(today: dt.date) -> str:
    # Rotate through curated public functions inside the maduka@lab terminal window
    # with a single-path hopping pixel bot (GPU transform only, zero blur filters).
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

    pixels = (
        "00100000100",
        "00010001000",
        "00111111100",
        "01101110110",
        "11111111111",
        "10111111101",
        "10100000101",
        "00011011000",
    )
    robot = " ".join(
        f"M{48 + x * 11} {104 + y * 11}h11v11h-11Z"
        for y, row in enumerate(pixels) for x, bit in enumerate(row) if bit == "1"
    )
    palette_bars = "".join(
        f'<rect x="{44 + i * 33}" y="220" width="27" height="5" rx="2" fill="#E0A84A"/>'
        for i in range(4)
    )

    w, h = 844, max(284, 128 + 22 * len(shown))
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="Code Snippet of the Day">',
        f'<title>Code Snippet of the Day · {esc(function)}</title>',
        f'<style>',
        f'  text {{ font-family: {MONO}; font-size: 13px; fill: #E6EDF5; }}',
        f'  .bot {{ animation: hop 1.4s cubic-bezier(.36,.07,.19,.97) infinite; will-change: transform; }}',
        f'  @keyframes hop {{ 0%, 100% {{ transform: translateY(0); }} 45% {{ transform: translateY(-10px); }} 65% {{ transform: translateY(-3px); }} 80% {{ transform: translateY(-7px); }} }}',
        f'  .cur {{ animation: cur 1.1s steps(1) infinite; }}',
        f'  @keyframes cur {{ 50% {{ opacity: 0; }} }}',
        f'  @media (prefers-reduced-motion: reduce) {{ .bot, .cur {{ animation: none; }} }}',
        f'</style>',
        f'<rect x=".5" y=".5" width="{w - 1}" height="{h - 1}" rx="12" fill="#06070A" stroke="#1C2330"/>',
        f'<path d="M1 12a11 11 0 0 1 11-11h{w - 24}a11 11 0 0 1 11 11v24H1Z" fill="#0A0D14"/>',
        '<circle cx="20" cy="18" r="5" fill="#FF5F56"/><circle cx="38" cy="18" r="5" fill="#FFBD2E"/><circle cx="56" cy="18" r="5" fill="#27C93F"/>',
        f'<text x="{w // 2}" y="22" fill="#8E95A2" text-anchor="middle">maduka@lab — zsh</text>',
        '<rect x="26" y="76" width="166" height="132" rx="8" fill="#0A0D14" stroke="#1C2330"/>',
        f'<path class="bot" d="{robot}" fill="#00E5FF"/>',
        palette_bars,
        f'<text x="216" y="64" fill="#3DD68C">~ % <tspan fill="#E6EDF5">code-snippet --today</tspan>'
        f'<tspan fill="#6E7681">   # {esc(f"scripts/{filename}:{node.lineno}")}</tspan></text>',
    ]
    for offset, line in enumerate(shown):
        y = 94 + offset * 22
        line = line if len(line) <= 62 else line[:61] + "…"
        code = line.lstrip(" ")
        x = 252 + round((len(line) - len(code)) * 7.8, 1)
        if offset < min(len(lines), 8):
            out.append(f'<text x="238" y="{y}" fill="#6E7681" text-anchor="end">{node.lineno + offset}</text>')
        out.append(f'<text x="{x}" y="{y}" fill="#E6EDF5">{esc(code)}</text>')
    cy = 104 + 22 * len(shown)
    out.append(f'<text x="216" y="{cy}" fill="#3DD68C">~ %</text>')
    out.append(f'<rect class="cur" x="248" y="{cy - 13}" width="9" height="16" fill="#00E5FF"/>')
    out.append('</svg>')
    return "\n".join(out)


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


def card_octocat(base, years, days) -> str:
    """Unified Apple-themed GitHub Summary (left stats + right animated area graph + bottom Licenses)."""
    repos = base["public"]["nodes"]
    metrics = (
        ("Total Stars", sum(repo["stargazerCount"] for repo in repos), "#FF9F0A"),
        ("Commits", sum(year["totalCommitContributions"] for year in years.values()), "#0A84FF"),
        ("Pull Requests", sum(year["totalPullRequestContributions"] for year in years.values()), "#30D158"),
        ("Issues", sum(year["totalIssueContributions"] for year in years.values()), "#5E5CE6"),
        ("Contributed to", base["contributed"]["totalCount"], "#64D2FF"),
    )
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
    ranked_lic = sorted(counts.items(), key=lambda entry: (-entry[1], entry[0]))[:3]
    total_repos = max(len(repos), 1)

    w, h = 700, 272
    body = []

    # Left column: 5 GitHub summary metrics
    for i, (label, count, col) in enumerate(metrics):
        y = 74 + i * 24
        body.append(f'<circle cx="28" cy="{y - 4}" r="3.5" fill="{col}"/>')
        body.append(f'<text x="40" y="{y}" font-size="13" font-weight="500" fill="#E5E5EA">{label}</text>')
        body.append(f'<text x="256" y="{y}" font-size="14" font-weight="600" fill="#F5F5F7" text-anchor="end">{count:,}</text>')

    # Right column: 12-month smooth contribution area chart (color-cycling, zero blur)
    monthly = Counter()
    for date_str, c in days:
        monthly[date_str[:7]] += c
    months = sorted(monthly.keys())[-12:]
    if not months:
        months = ["2026-01"]
    vals = [monthly[m] for m in months]
    peak = max(vals) or 1
    nice_max = max(50, ((peak + 49) // 50) * 50)

    gx, gy, gw, gh = 292, 72, 354, 90
    body.append(f'<text x="{gx + gw}" y="60" font-size="11" fill="#8E95A2" text-anchor="end">contributions in the last year</text>')

    pts = []
    n = len(vals)
    for i, v in enumerate(vals):
        px = gx + (gw * i / max(n - 1, 1))
        py = gy + gh - (gh * v / nice_max)
        pts.append((px, py))

    # Smooth cubic Bezier spline through monthly points
    if len(pts) == 1:
        line_d = f"M{gx} {pts[0][1]:.1f} H{gx + gw}"
    else:
        segs = [f"M{pts[0][0]:.1f} {pts[0][1]:.1f}"]
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            cx = (x0 + x1) / 2
            segs.append(f"C{cx:.1f} {y0:.1f} {cx:.1f} {y1:.1f} {x1:.1f} {y1:.1f}")
        line_d = " ".join(segs)
    area_d = f"{line_d} L{pts[-1][0]:.1f} {gy + gh} L{pts[0][0]:.1f} {gy + gh} Z"

    hue_vals = "#FF7E67;#FF9F0A;#30D158;#0A84FF;#5E5CE6;#FF7E67"
    body.append(
        f'<path d="{area_d}" fill="#FF7E67" fill-opacity="0.32">'
        f'<animate attributeName="fill" values="{hue_vals}" dur="18s" repeatCount="indefinite"/></path>'
    )
    body.append(
        f'<path d="{line_d}" fill="none" stroke="#FF7E67" stroke-width="2" stroke-linecap="round">'
        f'<animate attributeName="stroke" values="{hue_vals}" dur="18s" repeatCount="indefinite"/></path>'
    )

    # Axes + ticks
    body.append(f'<line x1="{gx}" y1="{gy + gh}" x2="{gx + gw}" y2="{gy + gh}" stroke="#8E95A2" stroke-opacity=".45" stroke-width="1"/>')
    body.append(f'<line x1="{gx + gw}" y1="{gy}" x2="{gx + gw}" y2="{gy + gh}" stroke="#8E95A2" stroke-opacity=".45" stroke-width="1"/>')
    for frac in (0.0, 0.5, 1.0):
        ty = gy + gh - gh * frac
        tv = int(round(nice_max * frac))
        body.append(f'<line x1="{gx + gw}" y1="{ty:.1f}" x2="{gx + gw + 4}" y2="{ty:.1f}" stroke="#8E95A2" stroke-opacity=".55" stroke-width="1"/>')
        body.append(f'<text x="{gx + gw + 7}" y="{ty + 3:.1f}" font-size="9.5" fill="#8E95A2">{tv}</text>')
    for i, m in enumerate(months):
        if i % 2 == 0 or i == len(months) - 1:
            mx = gx + (gw * i / max(n - 1, 1))
            lbl = f"{m[2:4]}/{m[5:7]}"
            body.append(f'<line x1="{mx:.1f}" y1="{gy + gh}" x2="{mx:.1f}" y2="{gy + gh + 4}" stroke="#8E95A2" stroke-opacity=".55" stroke-width="1"/>')
            body.append(f'<text x="{mx:.1f}" y="{gy + gh + 14}" font-size="9.5" fill="#8E95A2" text-anchor="middle">{lbl}</text>')

    # Bottom Licenses bar (unchanged)
    body.append(f'<line x1="24" y1="192" x2="{w - 24}" y2="192" stroke="#FFFFFF" stroke-opacity=".08" stroke-width="1"/>')
    body.append('<text x="24" y="214" font-size="12" font-weight="600" fill="#8E95A2">Licenses</text>')
    body.append(f'<text x="{w - 24}" y="214" font-size="12" fill="#8E95A2" text-anchor="end">{len(repos)} public repos</text>')

    bar_x, bar_w, bar_y = 24, w - 48, 226
    lic_colors = ("#30D158", "#0A84FF", "#8E95A2")
    acc = 0.0
    legend_x = 24
    ordered_lic = sorted(ranked_lic, key=lambda kv: (0 if kv[0] == "MIT" else 1, -kv[1]))
    for idx, (lname, lcount) in enumerate(ordered_lic):
        seg = round(bar_w * lcount / total_repos, 1)
        col = lic_colors[idx % len(lic_colors)]
        body.append(f'<rect x="{bar_x + acc:.1f}" y="{bar_y}" width="{seg:.1f}" height="8" rx="4" fill="{col}"/>')
        acc += seg + 3
        body.append(f'<circle cx="{legend_x + 4}" cy="252" r="3.5" fill="{col}"/>')
        body.append(f'<text x="{legend_x + 14}" y="256" font-size="12" font-weight="500" fill="#E5E5EA">{esc(lname)} ({lcount})</text>')
        legend_x += 120 + len(lname) * 6

    label = ", ".join(f"{name}: {count:,}" for name, count, _ in metrics)
    return apple_frame(w, h, "GitHub Summary", "All time", "\n".join(body), label)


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
        "octocat-stats.svg": card_octocat(base, years, days),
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
