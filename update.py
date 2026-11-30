"""Daily Labz data refresh, run by GitHub Actions (.github/workflows/refresh.yml).

1. Reads the current NFL season and week from Sleeper.
2. Scrapes Footballguys "game logs against" and team game-log pages for all 32 teams
   into raw/<TEAM>.txt and off/<TEAM>.txt (the format build.py reads).
3. Builds the slate (games still to play this week + next week) from ESPN's public scoreboard.
4. Runs build.py, which writes data.json for the app.
Standard library only.
"""
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.request
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
TEAMS = "ARI ATL BAL BUF CAR CHI CIN CLE DAL DEN DET GB HOU IND JAX KC LV LAC LAR MIA MIN NE NO NYG NYJ PHI PIT SF SEA TB TEN WAS".split()
NAMES = {"ARI": "Cardinals", "ATL": "Falcons", "BAL": "Ravens", "BUF": "Bills", "CAR": "Panthers", "CHI": "Bears",
         "CIN": "Bengals", "CLE": "Browns", "DAL": "Cowboys", "DEN": "Broncos", "DET": "Lions", "GB": "Packers",
         "HOU": "Texans", "IND": "Colts", "JAX": "Jaguars", "KC": "Chiefs", "LV": "Raiders", "LAC": "Chargers",
         "LAR": "Rams", "MIA": "Dolphins", "MIN": "Vikings", "NE": "Patriots", "NO": "Saints", "NYG": "Giants",
         "NYJ": "Jets", "PHI": "Eagles", "PIT": "Steelers", "SF": "49ers", "SEA": "Seahawks", "TB": "Buccaneers",
         "TEN": "Titans", "WAS": "Commanders"}
ESPN_FIX = {"WSH": "WAS", "JAC": "JAX", "LA": "LAR", "OAK": "LV", "SD": "LAC"}
POS_ORDER = ["QB", "RB", "WR", "TE"]
AGAINST_COLS = {
    "QB": ["cmp", "att", "pyd", "ptd", "int", "rsh", "rshyd", "rshtd"],
    "RB": ["rsh", "rshyd", "rshtd", "targ", "rec", "recyd", "rectd"],
    "WR": ["rsh", "rshyd", "rshtd", "targ", "rec", "recyd", "rectd"],
    "TE": ["targ", "rec", "recyd", "rectd"],
}
UA = {"User-Agent": "Mozilla/5.0 (Labz personal stats app; daily refresh)"}


def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            print("  retry", i + 1, url, e, file=sys.stderr)
            time.sleep(3 * (i + 1))
    raise RuntimeError("failed: " + url)


class Tables(HTMLParser):
    """Collects every <table> as {'head': [[cell..]..], 'body': [[cell..]..]}; <br> becomes '|'."""

    def __init__(self):
        super().__init__()
        self.tables, self.t, self.sec, self.row, self.cell = [], None, None, None, None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.t = {"head": [], "body": []}
        elif self.t is None:
            return
        elif tag in ("thead", "tbody"):
            self.sec = tag
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            if self.row is None:  # header cells written without a <tr>
                self.row = []
            self.cell = []
        elif tag == "br" and self.cell is not None:
            self.cell.append("|")

    def handle_endtag(self, tag):
        if self.t is None:
            return
        if tag in ("td", "th") and self.cell is not None and self.row is not None:
            self.row.append(re.sub(r"\s+", " ", "".join(self.cell)).strip())
            self.cell = None
        elif tag in ("tr", "thead", "tbody") and self.row is not None:
            (self.t["head"] if self.sec == "thead" else self.t["body"]).append(self.row)
            self.row = None
        elif tag == "table":
            self.tables.append(self.t)
            self.t = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def tables(html):
    p = Tables()
    p.feed(html)
    return p.tables


def scrape_against(year, team):
    html = get(f"https://www.footballguys.com/stats/game-logs-against/teams?year={year}&team={team}&type=game-logs-against")
    out = []
    for pos, t in zip(POS_ORDER, tables(html)):
        head = [h.lower() for h in (t["head"][0] if t["head"] else [])]
        for r in t["body"]:
            if len(r) < 3 or not r[0] or not r[1].isdigit():
                continue
            row = dict(zip(head, r))
            vals = []
            for c in AGAINST_COLS[pos]:
                v = row.get(c, "0") or "0"
                vals.append(v if re.fullmatch(r"-?\d+(\.\d+)?", v) else "0")
            out.append(f"{pos}|{r[0]}|{r[1]}|{row.get('team', r[2])}|{','.join(vals)}")
    return out


def scrape_offense(year, team):
    html = get(f"https://www.footballguys.com/stats/game-logs/teams?year={year}&team={team}")
    out = []
    for pos, t in zip(POS_ORDER, tables(html)):
        if len(t["head"]) < 2:
            continue
        weeks = [re.sub(r"\D", "", w) for w in t["head"][0][1:]]
        opps = [o.split()[-1].upper() if o and o != "-" else "" for o in t["head"][1][1:]]
        for r in t["body"]:
            name = r[0]
            for i, cell in enumerate(r[1:]):
                if i >= len(weeks) or not weeks[i] or not opps[i] or not cell or cell in ("0", "-"):
                    continue
                if not re.search(r"[1-9]", cell):
                    continue
                parts = cell.split("|")
                l1 = parts[0].strip()
                l2 = parts[1].strip() if len(parts) > 1 else ""
                out.append(f"{pos}|{name}|{weeks[i]}|{opps[i]}|{l1}|{l2}")
    return out


def espn_week(week):
    st, wk = (2, week) if week <= 18 else (3, week - 18)
    d = json.loads(get(f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?seasontype={st}&week={wk}"))
    games = []
    for ev in d.get("events", []):
        comp = ev["competitions"][0]
        teams = {c["homeAway"]: ESPN_FIX.get(c["team"]["abbreviation"], c["team"]["abbreviation"]) for c in comp["competitors"]}
        when = dt.datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
        games.append({"a": teams.get("away"), "h": teams.get("home"), "when": when,
                      "done": ev.get("status", {}).get("type", {}).get("state") != "pre", "week": week})
    return games


def et(when):
    # Eastern time without tz database: DST from 2nd Sun Mar to 1st Sun Nov
    y = when.year
    mar = dt.datetime(y, 3, 8, 7, tzinfo=dt.timezone.utc)
    mar += dt.timedelta(days=(6 - mar.weekday()) % 7)
    nov = dt.datetime(y, 11, 1, 6, tzinfo=dt.timezone.utc)
    nov += dt.timedelta(days=(6 - nov.weekday()) % 7)
    off = -4 if mar <= when < nov else -5
    return when + dt.timedelta(hours=off)


def label_time(when):
    t = et(when)
    return t.strftime("%a ") + t.strftime("%I:%M %p").lstrip("0")


def build_slate(week):
    games = []
    for wk in (week - 1, week, week + 1):
        if wk < 1:
            continue
        try:
            games += espn_week(wk)
        except Exception as e:  # noqa: BLE001
            print("schedule week", wk, "failed:", e)
    slates = []
    for wk in (week - 1, week, week + 1):
        if len(slates) == 2:
            break
        gs = sorted([g for g in games if g["week"] == wk and not g["done"] and g["a"] and g["h"]], key=lambda g: g["when"])
        if not gs:
            continue
        d0, d1 = et(gs[0]["when"]), et(gs[-1]["when"])
        span = d0.strftime("%a %b %-d") if d0.date() == d1.date() else d0.strftime("%b %-d") + "–" + (d1.strftime("%-d") if d0.month == d1.month else d1.strftime("%b %-d"))
        slates.append({"id": f"w{wk}-{d0:%m%d}", "label": f"Week {wk} · {span}",
                       "games": [{"a": g["a"], "h": g["h"], "t": label_time(g["when"])} for g in gs]})
    done = sorted([g for g in games if g["done"]], key=lambda g: g["when"])
    return slates, done


def main():
    state = json.loads(get("https://api.sleeper.app/v1/state/nfl"))
    year = state.get("league_season") or state.get("season")
    print("season", year, "week", state.get("week"))
    os.makedirs(os.path.join(HERE, "raw"), exist_ok=True)
    os.makedirs(os.path.join(HERE, "off"), exist_ok=True)
    for team in TEAMS:
        a = scrape_against(year, team)
        o = scrape_offense(year, team)
        print(team, "against rows", len(a), "offense rows", len(o))
        if a:
            open(os.path.join(HERE, "raw", team + ".txt"), "w").write("\n".join(a) + "\n")
        if o:
            open(os.path.join(HERE, "off", team + ".txt"), "w").write("\n".join(o) + "\n")
        time.sleep(1.5)

    now = dt.datetime.now(dt.timezone.utc)
    old = {}
    try:
        old = json.load(open(os.path.join(HERE, "slate.json")))
    except Exception:  # noqa: BLE001
        pass
    try:
        slates, done = build_slate(int(state.get("week") or 1))
    except Exception as e:  # noqa: BLE001
        print("schedule failed, keeping old slate:", e)
        slates, done = old.get("slates", []), []
    if not slates:
        slates = old.get("slates", [])
    thru = old.get("thru", "")
    if done:
        last = done[-1]
        thru = f"Week {last['week']} {et(last['when']).strftime('%A')} games"
    slate = {"built": et(now).strftime("%Y-%m-%d"), "thru": thru, "slates": slates, "teams": NAMES}
    json.dump(slate, open(os.path.join(HERE, "slate.json"), "w"), indent=1)

    sys.path.insert(0, HERE)
    import build  # noqa: E402
    build.main(os.path.join(HERE, "slate.json"))


if __name__ == "__main__":
    main()
