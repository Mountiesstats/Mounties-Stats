"""Pull every Jr. B Tier I game (schedule + box score) from the league's SportzSoft site.

Writes docs/data/games/<year>.json (the game list and each game's box score) and
docs/data/boxstats.json (primary/secondary assists and power-play points per player,
added up from the box scores). Standard library only.

    python scraper/games.py            # update: new or unfinished games only
    python scraper/games.py --test     # offline parse test against scraper/fixtures/
"""
import argparse
import html
import json
import re
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

from scrape import DATA, KNOWN_SEASONS, TEAM_ALIASES, VIEWS

GAMES = DATA / "games"
SCHED_URL = ("https://www.sportzsoft.com/team/teamWeb.dll/GetWidgetHtml?SessionId=&Op=GetHtml"
             "&Id=3844&target=ssContent4&ViewSeason={sid}&ViewStandings={view}")
SHEET_URL = "https://www.sportzsoft.com/team/teamWeb.dll/OpenGameSheet?GameId={gid}&SessionId=na"
ROSTER_URL = "https://www.sportzsoft.com/team/teamWeb.dll/TeamSite?SessionId=&TeamId={tid}&defPage=Roster"
FIX = Path(__file__).parent / "fixtures"


def get(url, tries=3):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (lacrosse-stats updater)"})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # network hiccup: wait and retry
            print(f"  retry {i + 1} {url}: {e}", file=sys.stderr)
            time.sleep(5 * (i + 1))
    return None


def text(h):
    """Tag-free, entity-decoded, single-spaced text."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h))).strip()


def team(name):
    return TEAM_ALIASES.get(name, name)


def clean(name):
    """Player name as the season stats spell it: no double spaces, no "(AP)"/"(C)"/"(A)" or " - AP"/" - C" tags."""
    name = re.sub(r"\s+", " ", name or "").strip()
    return re.sub(r"\s+-\s+[A-Za-z]{1,3}$", "", re.sub(r"\s*\([A-Z]{1,3}\)$", "", name))


def num(v):
    return int(v) if re.fullmatch(r"-?\d+", v or "") else None


# ---------- schedule ----------

def parse_schedule(h, year, gtype):
    """One row per game: id (None until a game sheet exists), number, date, teams, score, status."""
    games = []
    for part in re.split(r'<div class="groupBreak">', h)[1:]:
        m = re.match(r"Jr\. B Tier I (\w+)", text(part[:200]))
        if not m or m.group(1) == "Provincials":
            continue  # Provincials are left out, as in the season stats
        div = m.group(1)
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", part, re.S):
            cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
            if len(cells) < 8 or not re.match(r"[A-Z0-9]+-\w+", text(cells[0])) or text(cells[0]).startswith("EX"):
                continue  # exhibition games are left out, as in the season stats
            names = [text(n) for n in re.findall(r'class="scheduleTeamName">(.*?)</div>', row, re.S)]
            if len(names) != 2:
                continue
            gid = re.search(r"GetGameSheet\((\d+)\)", row)
            loc = re.search(r'title="([^"]*)"', cells[3])
            sc = re.match(r"(\d+)\s*-\s*(\d+)", text(cells[6]))
            games.append({
                "id": int(gid.group(1)) if gid else None, "no": text(cells[0]), "season": year,
                "type": gtype, "div": div, "date": text(cells[1]), "time": text(cells[2]),
                "loc": html.unescape(loc.group(1)) if loc else text(cells[3]),
                "home": team(names[0]), "vis": team(names[1]),
                "hs": int(sc.group(1)) if sc else None, "vs": int(sc.group(2)) if sc else None,
                "status": text(cells[7]),
            })
    return games


def team_ids(h):
    """{team: SportzSoft team id} from a schedule page, for the roster pages."""
    return {team(text(n)): t for t, n in re.findall(
        r"PresentTeam\('([0-9A-F]+)'\)\"><div class=\"scheduleTeamName\">(.*?)</div>", h)}


def parse_roster(h):
    """{player as listed, with any (C)/(A) captain mark: position or ""} from a team's roster page.
    Only number, name and position are read; age, height, weight and registration numbers are left alone on purpose."""
    heads = re.findall(r'<th[^>]*data-columnname="([^"]+)"', h)
    if "DisplayString" not in heads or "PositionName" not in heads:
        return {}
    ni, pi = heads.index("DisplayString"), heads.index("PositionName")
    out = {}
    for row in re.findall(r'<tr[^>]*class="teamRoster"[^>]*>(.*?)</tr>', h, re.S):
        c = [text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(c) > max(ni, pi) and c[ni]:
            out[re.sub(r"\s+", " ", c[ni]).strip()] = c[pi] if c[pi] != "Player" else ""
    return out


# ---------- game sheet ----------

# Teams spell positions differently; the site shows Offence / Defence / Transition / Goalie.
POS_NAMES = {"Offense": "Offence", "Attack": "Offence", "Creaseman": "Offence", "Defense": "Defence"}
GOAL = re.compile(r"^(\w+)\.\s+(.*?)\s*(?:\((es|pp|sh|en|ps)\))?\s*(?:\(([^)]*)\)|\))?\s*(\d*:\d\d)$")
PEN = re.compile(r"^(\w+)\.\s+(.*?),\s*([\d:]*)\s*-\s*([\d:]*)\s*-\s*(.*?),\s*(\d+)\s*min")


def abbrev(full):
    first, _, last = full.partition(" ")
    return f"{first[:1]}. {last}".lower() if last else full.lower()


def parse_sheet(h):
    """Box score of one game. Team order is the sheet's (home first)."""
    out = {}
    m = re.search(r'class="PeriodScoring".*?</table>', h, re.S)
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(0), re.S) if m else []
    if len(rows) < 3:
        return None
    out["phead"] = [text(c) for c in re.findall(r"<th[^>]*>(.*?)</th>", rows[0], re.S)][1:-1]
    teams, per = [], []
    for r in rows[1:3]:
        c = [text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)]
        teams.append(c[0])
        per.append([num(x) for x in c[1:]])
    out["teams"], out["per"] = [team(t) for t in teams], per

    # Rosters: "<short name> Roster" heading, then # / name / pos / G / A / PTS / PIM rows.
    ros = []
    for t in teams:
        m = re.search(re.escape(t) + r" Roster</div>(.*?)</table>", h, re.S)
        lines = []
        for r in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1) if m else "", re.S):
            c = [text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)]
            if len(c) >= 7 and c[1] and c[1] != "Totals":
                lines.append([c[0], re.sub(r"\s+", " ", c[1]).strip(), c[2], num(c[3]), num(c[4]), num(c[5]), num(c[6])])
        ros.append(lines)
    out["ros"] = ros

    # Full names in goal order, per team, from the timeline tooltips.
    tips = []
    for blk in re.findall(r'class="GameTimeLineTeam".*?</table>', h, re.S)[:2]:
        tips.append([[text(x) for x in re.split(r"<br\s*/?>", t)]
                     for t in re.findall(r'class="scoretip">(.*?)</div>', blk, re.S)])

    def full_names(tip):
        # ["Goal Scorer:", "Isaac Nickell at 2:05", "assisted by Cam Fewster", "and Isaac Nickell"]
        s = re.sub(r"\s+at\s+[\d:]*$", "", tip[1]) if len(tip) > 1 else ""
        a = [re.sub(r"^(assisted by|and)\s+", "", x) for x in tip[2:] if x]
        return [s] + a

    goals, pens = [], []
    tables = re.findall(r'<th[^>]*class="colHead4"[^>]*>(.*?)</th>.*?<tbody>(.*?)</tbody>', h, re.S)
    scoring = [b for t, b in tables if text(t).endswith("Scoring") and text(t) != "Scoring"]
    penalty = [b for t, b in tables if text(t).endswith("Penalties")]
    for i, body in enumerate(scoring[:2]):
        lookup = defaultdict(list)
        for line in ros[i] if i < len(ros) else []:
            lookup[abbrev(clean(line[1]))].append(clean(line[1]))

        def resolve(short):
            hits = lookup.get(short.strip().lower(), [])
            return hits[0] if len(hits) == 1 else short.strip()

        rows = [text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", body, re.S)]
        rows = [r for r in rows if r]
        mine = tips[i] if i < len(tips) else []
        for k, r in enumerate(rows):
            g = GOAL.match(r)
            if not g:
                continue
            per_, scorer, kind, assists, clock = g.groups()
            names = [scorer] + [a.strip() for a in (assists or "").split(",") if a.strip()]
            names = [resolve(n) for n in names]
            if len(mine) == len(rows):  # timeline has the same goals in the same order: use its full names
                tn = full_names(mine[k])
                if len(tn) == len(names):
                    names = tn
            names = [clean(n) for n in names]
            goals.append([i, per_, clock, kind or "es"] + names[:3] + [None] * (3 - len(names[:3])))
    for i, body in enumerate(penalty[:2]):
        lookup = {abbrev(clean(l[1])): clean(l[1]) for l in (ros[i] if i < len(ros) else [])}
        for r in re.findall(r"<td[^>]*>(.*?)</td>", body, re.S):
            p = PEN.match(text(r))
            if p:
                per_, who, start, end, what, mins = p.groups()
                who = who.strip(" .")
                pens.append([i, per_, clean(lookup.get(who.lower(), who)), start, end, what, int(mins)])
    out["goals"], out["pens"] = goals, pens
    return out


# ---------- per-player totals from the box scores ----------

def box_totals(games):
    """[season, type, team, player, games, a1, a2, ppg, ppa, shg, games listed as goalie] per player and team."""
    tot = {}
    for g in games:
        b = g.get("box")
        if not b:
            continue
        for i, lines in enumerate(b["ros"]):
            for l in lines:
                k = (g["season"], g["type"], team(b["teams"][i]), clean(l[1]))
                r = tot.setdefault(k, [0, 0, 0, 0, 0, 0, 0])
                r[0] += 1
                r[6] += l[2] == "GL"
        for t, _, _, kind, scorer, a1, a2 in b["goals"]:
            tm = team(b["teams"][t])  # aliases added later also apply to saved seasons
            for name, slot in ((scorer, None), (a1, 1), (a2, 2)):
                if not name:
                    continue
                r = tot.setdefault((g["season"], g["type"], tm, clean(name)), [0, 0, 0, 0, 0, 0, 0])
                if slot:
                    r[slot] += 1
                if kind == "pp":
                    r[4 if slot else 3] += 1
                if kind == "sh" and not slot:
                    r[5] += 1
    return [[*k, *v] for k, v in sorted(tot.items())]


def captains(games, pos):
    """{(team, player): "C" or "A"} for one season: the roster page's (C)/(A) mark, else the game sheets'
    " - C"/" - A" tag in at least half of the player's games."""
    out = {}
    for tm, players in pos.items():
        for raw in players:
            m = re.search(r"\((C|A)\)$", raw)
            if m:
                out[(team(tm), clean(raw))] = m.group(1)
    seen = defaultdict(lambda: [0, 0, 0])  # games, games as C, games as A
    for g in games:
        b = g.get("box")
        for i, lines in enumerate(b["ros"] if b else []):
            for l in lines:
                v = seen[(team(b["teams"][i]), clean(l[1]))]
                v[0] += 1
                m = re.search(r"\s-\s*(C|A)$", l[1])
                if m:
                    v[1 if m.group(1) == "C" else 2] += 1
    for k, (n, c, a) in seen.items():
        if k not in out and max(c, a) * 2 >= n:
            out[k] = "C" if c >= a else "A"
    return out


def missing_lines(games, listed):
    """Skater lines built from game sheets for players the league's stats table leaves out.
    listed: {(season, type, lower-case name)} already in skaters.json, on any team (traded players stay as listed)."""
    out = {}
    for g in games:
        b = g.get("box")
        if not b:
            continue
        for i, lines in enumerate(b["ros"]):
            tm = team(b["teams"][i])
            for no, raw, pos, gl, a, pts, pim in lines:
                name = clean(raw)
                if pos == "GL" or (g["season"], g["type"], name.lower()) in listed:
                    continue  # goalies need minutes and saves, which game sheets don't give
                r = out.setdefault((g["season"], g["type"], tm, name), {
                    "season": g["season"], "type": g["type"], "div": "", "team": tm, "player": name,
                    "ap": 1, "no": no, "gp": 0, "g": 0, "pp": 0, "sh": 0, "a": 0, "pts": 0, "pim": 0})
                r["ap"] &= bool(re.search(r"(\(AP\)|-\s*AP)$", raw, re.I))
                r["gp"] += 1
                for f, v in (("g", gl), ("a", a), ("pts", pts), ("pim", pim)):
                    r[f] += v or 0
        for t, _, _, kind, scorer, _, _ in b["goals"]:
            r = out.get((g["season"], g["type"], team(b["teams"][t]), scorer))
            if r and kind in ("pp", "sh"):
                r[kind] += 1
    return list(out.values())


# ---------- run ----------

def load_season(year, key="games"):
    f = GAMES / f"{year}.json"
    return json.loads(f.read_text(encoding="utf-8")).get(key, {} if key == "pos" else []) if f.exists() else (
        {} if key == "pos" else [])


def save_season(year, games, pos):
    games.sort(key=lambda g: (g["type"], g["div"], g["no"]))
    (GAMES / f"{year}.json").write_text(json.dumps({"games": games, "pos": pos}, separators=(",", ":")),
                                        encoding="utf-8")


def run(full=False):
    GAMES.mkdir(parents=True, exist_ok=True)
    current = max(int(f.stem) for f in GAMES.glob("*.json")) if list(GAMES.glob("*.json")) else None
    fetched = 0
    for year, sid in sorted(KNOWN_SEASONS.items()):
        old = {(g["type"], g["no"]): g for g in load_season(year)}
        # Finished seasons already on file are left alone; the latest season is always re-checked.
        if old and not full and current and year < current:
            continue
        sched, ids = [], {}
        for view, gtype in VIEWS.items():
            h = get(SCHED_URL.format(sid=sid, view=view))
            time.sleep(1)
            if h is None:
                print(f"{year} {gtype}: schedule unreachable, keeping saved games", file=sys.stderr)
                sched += [g for g in old.values() if g["type"] == gtype]
                continue
            got = parse_schedule(h, year, gtype)
            sched += got
            playing = {g["home"] for g in got} | {g["vis"] for g in got}
            ids.update({t: i for t, i in team_ids(h).items() if t in playing})
        sched = list({(g["type"], g["no"]): g for g in sched}.values())  # cross-division games are listed twice
        pos = load_season(year, "pos")
        for tm, tid in sorted(ids.items()):
            h = get(ROSTER_URL.format(tid=tid))
            time.sleep(1)
            if h:
                pos[tm] = parse_roster(h) or pos.get(tm, {})
        for g in sched:
            prev = old.get((g["type"], g["no"]))
            if prev and prev.get("box") and prev.get("status") == "Final" and g["status"] == "Final":
                g["box"] = prev["box"]
                continue
            if g["id"] and g["status"] not in ("", "Cancelled", "Postponed"):
                h = get(SHEET_URL.format(gid=g["id"]))
                time.sleep(1)
                fetched += 1
                g["box"] = parse_sheet(h) if h else (prev or {}).get("box")
        if sched:
            save_season(year, sched, pos)
            print(f"{year}: {len(sched)} games, {sum(1 for g in sched if g.get('box'))} box scores")
    rows, results = [], []
    for f in sorted(GAMES.glob("*.json")):
        games = load_season(int(f.stem))
        rows += box_totals(games)
        # Finished games only; defaults are left out because the league lists them as 0-0.
        results += [[g["season"], g["type"], g["date"], team(g["home"]), team(g["vis"]), g["hs"], g["vs"]] for g in games
                    if g["status"] in ("Final", "Box") and g["hs"] is not None]
    # Players on game sheets but missing from the league's season stats table.
    sk = json.loads((DATA / "skaters.json").read_text(encoding="utf-8"))
    ci = {c: i for i, c in enumerate(sk["cols"])}
    listed = {(x[ci["season"]], x[ci["type"]], clean(x[ci["player"]]).lower()) for x in sk["rows"]}
    extra = []
    for f in sorted(GAMES.glob("*.json")):
        extra += missing_lines(load_season(int(f.stem)), listed)
    (DATA / "extra.json").write_text(json.dumps({"cols": sk["cols"], "rows": [[r[c] for c in sk["cols"]] for r in extra]},
                                                separators=(",", ":")), encoding="utf-8")
    (DATA / "results.json").write_text(json.dumps({"cols": ["season", "type", "date", "home", "vis", "hs", "vs"],
                                                   "rows": results}, separators=(",", ":")), encoding="utf-8")
    # The page reads live game sheets itself; it needs the team-name aliases and season ids for that.
    (DATA / "live.json").write_text(json.dumps({"aliases": TEAM_ALIASES, "seasons": KNOWN_SEASONS}), encoding="utf-8")
    cols = ["season", "type", "team", "player", "bgp", "a1", "a2", "ppg", "ppa", "shg", "ggl"]
    (DATA / "boxstats.json").write_text(json.dumps({"cols": cols, "rows": rows}, separators=(",", ":")), encoding="utf-8")
    prow = []
    for f in sorted(GAMES.glob("*.json")):
        y, pos = int(f.stem), load_season(int(f.stem), "pos")
        caps = captains(load_season(y), pos)
        found = {(team(tm), clean(p)): POS_NAMES.get(v, v) for tm, players in pos.items() for p, v in players.items()}
        prow += [[y, tm, p, found.get((tm, p), ""), caps.get((tm, p), "")]
                 for tm, p in sorted(set(found) | set(caps)) if found.get((tm, p)) or caps.get((tm, p))]
    (DATA / "positions.json").write_text(json.dumps({"cols": ["season", "team", "player", "pos", "cap"], "rows": prow},
                                                    separators=(",", ":")), encoding="utf-8")
    print(f"done: {fetched} game sheets fetched, {len(rows)} player box-score lines, {len(prow)} positions")


def test():
    s = parse_schedule((FIX / "schedule_2025_plyo.html").read_text(encoding="utf-8"), 2025, "P")
    assert len(s) >= 15 and s[0]["no"] == "J1SPL-001" and s[0]["home"] == "Mounties", s[:1]
    assert s[0]["hs"] == 4 and s[0]["vs"] == 8 and s[0]["status"] == "Final", s[0]
    b = parse_sheet((FIX / "gamesheet_131977.html").read_text(encoding="utf-8"))
    assert b["teams"] == ["Silvertips", "Chill"] and b["per"][1] == [8, 2, 3, 13], b["per"]
    assert len(b["goals"]) == 19 and len(b["pens"]) == 9, (len(b["goals"]), len(b["pens"]))
    assert b["goals"][1] == [0, "1", "1:24", "es", "Cole Tweit", "Mason Schroeder", "Isaac Nickell"], b["goals"][1]
    assert b["goals"][11] == [1, "1", "2:28", "es", "Ethan Dumoulin", None, None], b["goals"][11]
    assert b["goals"][14][3] == "pp", b["goals"][14]
    assert b["pens"][0][2] == "Caius Adams", b["pens"][0]
    roster_a = {l[1]: l[4] for l in b["ros"][1]}
    t = box_totals([{"season": 2025, "type": "P", "box": b}])
    by = {r[3]: r for r in t if r[2] == "Chill"}
    for name, a in roster_a.items():  # A1 + A2 from the summary equals the sheet's A column
        assert (by[name][5] + by[name][6] if name in by else 0) == a, (name, a, by.get(name))
    assert by["Grayson Bateman"][5:7] == [3, 2] and by["Ethan Dumoulin"][7] == 1, by["Grayson Bateman"]
    r = parse_roster('<th data-columnname="FormattedPlayerNo">#</th><th data-columnname="DisplayString">Name</th>'
                     '<th data-columnname="PhotoTB"></th><th data-columnname="PositionName">Position</th>'
                     '<tr class="teamRoster" id="tp1"><td>66</td><td><div><a href="#">Grayson Adams</a></div></td>'
                     '<td><img></td><td><div title="Defence">Defence</div></td><td>19</td></tr>'
                     '<tr class="teamRoster"><td>2</td><td><a>No Pos</a></td><td></td><td><div></div></td></tr>')
    assert r == {"Grayson Adams": "Defence", "No Pos": ""}, r
    cap = captains([{"box": {"teams": ["Mounties"], "ros": [[["9", "Al Fox - C", "PL", 0, 0, 0, 0]]], "goals": []}}],
                   {"Mounties": {"Dane Hansen (A)": "Offence", "Bo Lee": ""}})
    assert cap == {("Mounties", "Dane Hansen"): "A", ("Mounties", "Al Fox"): "C"}, cap
    h = '<a href="#" onclick="PresentTeam(\'1FF0B2\')"><div class="scheduleTeamName">J Mounties</div></a>'
    assert clean("Ethan  Medernach - AP") == "Ethan Medernach" and clean("Reese Walsh - C") == "Reese Walsh"
    assert clean("Dane Hansen (A)") == "Dane Hansen" and clean("Justin Rea (C)") == "Justin Rea"
    assert by["Easton Martin"][10] == 1 and by["Grayson Bateman"][10] == 0  # goalie games from the sheet's GL
    assert clean("Jean-Luc Picard") == "Jean-Luc Picard" and clean("Al Smith (AP)") == "Al Smith"
    m = missing_lines([{"season": 2025, "type": "P", "div": "C", "box": b}], {(2025, "P", "cameron wallace")})
    w = {r["player"]: r for r in m}
    assert "Cameron Wallace" not in w and "Easton Martin" not in w, sorted(w)  # listed player and goalie skipped
    assert w["Ethan Dumoulin"]["g"] == 2 and w["Ethan Dumoulin"]["pp"] == 1 and w["Ethan Dumoulin"]["gp"] == 1, w["Ethan Dumoulin"]
    assert w["Ethan Dumoulin"]["ap"] == 0
    assert team_ids(h) == {"Mounties": "1FF0B2"}, team_ids(h)
    print(f"test OK: {len(s)} games in schedule, {len(b['goals'])} goals, {len(b['pens'])} penalties")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--full", action="store_true", help="re-check every season")
    a = ap.parse_args()
    test() if a.test else run(a.full)
