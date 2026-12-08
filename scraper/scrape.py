"""Pull Jr. B Tier I lacrosse stats (all seasons, all divisions) from the
league's SportzSoft stats widget and write them to docs/data/ for the website.

Standard library only, so it runs on GitHub Actions or any PC with Python 3.9+.

    python scraper/scrape.py            # pull everything, update docs/data/
    python scraper/scrape.py --fixture tests/fixture_2025_regu.html   # offline parse test
"""
import argparse
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
# Widget 3846 is the league page's combined widget: every division's tables in one page.
URL = ("https://www.sportzsoft.com/team/teamWeb.dll/GetWidgetHtml?SessionId=&Op=GetHtml"
       "&Id=3846&target=ssContent4&ViewStandings={view}{season}")
VIEWS = {"regu": "R", "plyo": "P"}  # regular season, playoffs
SKATER_COLS = ["season", "type", "div", "team", "player", "ap", "no", "gp", "g", "pp", "sh", "a", "pts", "pim"]
GOALIE_COLS = ["season", "type", "div", "team", "goalie", "ap", "gp", "min", "sog", "ga", "sv"]
# League season IDs, so a run never depends on reading the season list. New seasons are added
# automatically when a season page lists them.
KNOWN_SEASONS = {2009: "303", 2010: "351", 2011: "471", 2012: "703", 2013: "896", 2014: "1128",
                 2015: "1474", 2016: "1835", 2017: "2247", 2018: "2905", 2019: "3428", 2020: "3784",
                 2021: "4424", 2022: "4956", 2023: "5620", 2024: "6628", 2025: "7235", 2026: "7757",
                 2027: "8027"}
TEAM_ALIASES = json.loads((Path(__file__).parent / "teams.json").read_text(encoding="utf-8"))


class StatsPage(HTMLParser):
    """Collects (table title, header, row cells) from the widget HTML, plus the season list."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.title, self.in_title = [], "", False
        self.rows, self.seasons, self.in_option, self.option_value = [], {}, False, None
        self.in_season_select = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "div" and a.get("class") == "colHead":
            self.in_title, self.title = True, ""
        elif tag == "select" and a.get("id") == "cbSeason":
            self.in_season_select = True
        elif tag == "option" and self.in_season_select:
            self.in_option, self.option_value = True, a.get("value")
        elif tag == "tr":
            if self.stack:
                self.stack[-1]["nested"] = True
            self.stack.append({"cells": [], "cur": None, "nested": False})
        elif tag in ("td", "th") and self.stack:
            self.stack[-1]["cur"] = []

    def handle_endtag(self, tag):
        if tag == "div" and self.in_title:
            self.in_title = False
        elif tag == "select":
            self.in_season_select = False
        elif tag == "option":
            self.in_option = False
        elif tag in ("td", "th") and self.stack and self.stack[-1]["cur"] is not None:
            top = self.stack[-1]
            top["cells"].append("".join(top["cur"]).strip())
            top["cur"] = None
        elif tag == "tr" and self.stack:
            row = self.stack.pop()
            if not row["nested"]:
                self.rows.append((self.title.strip(), row["cells"]))

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.in_option and self.option_value and data.strip().isdigit():
            self.seasons[int(data.strip())] = self.option_value
        if self.stack and self.stack[-1]["cur"] is not None:
            self.stack[-1]["cur"].append(data)


def num(v):
    try:
        return int(v)
    except ValueError:
        try:
            return float(v)
        except ValueError:
            return None  # blank on the site stays blank, never 0


def parse(html, season, gtype):
    p = StatsPage()
    p.feed(html)
    skaters, goalies, header = [], [], None
    for title, c in p.rows:
        if c and c[0] in ("Player", "Goalie"):
            header = c
            continue
        if not header or len(c) != len(header) or not c[0]:
            continue  # rows with no player name exist on the site (2009-10); skip them
        m = re.search(r"Tier I (\w+) (Player|Goalie) Stats", title)
        if not m or m.group(1) == "Provincials":
            continue  # 2009's Provincials table duplicates South; 2022+ Provincials kept out for now
        div = m.group(1)
        r = dict(zip(header, c))
        name = r[header[0]]
        ap = 1 if name.endswith("(AP)") else 0
        name = re.sub(r"\s*\(AP\)$", "", name).strip()
        team = TEAM_ALIASES.get(r["Team"], r["Team"])
        if header[0] == "Player":
            skaters.append([season, gtype, div, team, name, ap, r.get("No", ""),
                            num(r["GP"]), num(r["G"]), num(r["PP"]), num(r["SH"]),
                            num(r["A"]), num(r["Pts"]), num(r["PIM"])])
        else:
            goalies.append([season, gtype, div, team, name, ap, num(r["GP"]), num(r["Min"]),
                            num(r["SOG"]), num(r["GA"]), num(r["SV"])])
    return skaters, goalies, p.seasons


def fetch(view, season_id=None, tries=3):
    url = URL.format(view=view, season=f"&ViewSeason={season_id}" if season_id else "")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (lacrosse-stats updater)"})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # network hiccup: wait and retry
            print(f"  retry {i + 1} {view} {season_id}: {e}", file=sys.stderr)
            time.sleep(5 * (i + 1))
    return None


def load(name):
    f = DATA / name
    return json.loads(f.read_text(encoding="utf-8"))["rows"] if f.exists() else []


def save(name, cols, rows):
    rows[:] = [list(r) for r in dict.fromkeys(map(tuple, rows))]  # the league site lists a few lines twice
    rows.sort(key=lambda r: (-r[0], r[1], r[2], r[3], r[4]))
    (DATA / name).write_text(json.dumps({"cols": cols, "rows": rows}, separators=(",", ":")), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", help="parse a saved HTML page instead of fetching (test)")
    args = ap.parse_args()

    if args.fixture:
        s, g, seasons = parse(Path(args.fixture).read_text(encoding="utf-8"), 2025, "R")
        assert seasons.get(2025) == "7235", seasons
        dane = [r for r in s if r[4] == "Dane Hansen"]
        assert dane and dane[0][7:13] == [17, 38, 8, 1, 30, 68], dane
        assert len(s) > 400 and len(g) > 30, (len(s), len(g))
        print(f"fixture OK: {len(s)} skaters, {len(g)} goalies, seasons {min(seasons)}-{max(seasons)}")
        return

    DATA.mkdir(parents=True, exist_ok=True)
    latest = KNOWN_SEASONS[max(KNOWN_SEASONS)]
    first = fetch("regu", latest)
    if not first:
        sys.exit("Could not reach the stats site; existing data left unchanged.")
    seasons = {**KNOWN_SEASONS, **parse(first, 0, "R")[2]}
    print(f"site answered {len(first)} bytes; seasons {min(seasons)}-{max(seasons)}")
    old_s, old_g = load("skaters.json"), load("goalies.json")
    new_s, new_g, done = [], [], set()
    for year, sid in sorted(seasons.items()):
        for view, gtype in VIEWS.items():
            html = fetch(view, sid)
            time.sleep(1)  # be polite to the league's server
            if html is None:
                continue
            s, g, _ = parse(html, year, gtype)
            if not s and "Player" not in html:
                print(f"  {year} {gtype}: page had no stats tables, starts: {html[:200]!r}", file=sys.stderr)
            had_before = any(r[0] == year and r[1] == gtype for r in old_s)
            if not s and had_before:
                print(f"  {year} {gtype}: site returned no rows, keeping previous data", file=sys.stderr)
                continue
            new_s += s
            new_g += g
            done.add((year, gtype))
            print(f"{year} {gtype}: {len(s)} skaters, {len(g)} goalies")
    # Anything not refreshed this run keeps its previous rows, so a bad night never wipes data.
    new_s += [r for r in old_s if (r[0], r[1]) not in done]
    new_g += [r for r in old_g if (r[0], r[1]) not in done]
    # Sanity check: a full pull has ~11,000 skater rows. Far fewer means the site changed; keep old data.
    if len(new_s) < 5000:
        sys.exit(f"Only {len(new_s)} skater rows found; the league site may have changed. Data not saved.")
    save("skaters.json", SKATER_COLS, new_s)
    save("goalies.json", GOALIE_COLS, new_g)
    played = sorted({r[0] for r in new_s if (r[7] or 0) > 0})
    meta = {"updated": datetime.now(timezone.utc).isoformat(timespec="minutes"),
            "seasons": played, "current": played[-1] if played else None}
    (DATA / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    print(f"done: {len(new_s)} skater rows, {len(new_g)} goalie rows, latest season {meta['current']}")


if __name__ == "__main__":
    main()
