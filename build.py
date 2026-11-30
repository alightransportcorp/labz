"""Build Prop Lab data from footballguys dumps.

raw/<DEF>.txt  (game logs AGAINST a defense):  POS|Player|week|teamcol|v1,v2,...
off/<TEAM>.txt (team offense game logs):      POS|Player|wk|OPP|line1|line2

Both sources are merged per (player, week); the against-pages add targets,
completions and attempts where they exist. Defense 'allowed' numbers are
rebuilt from the merged player games, so a gap in one source is filled by the other.
"""
import json, os, re, sys
from collections import defaultdict, Counter

HERE = os.path.dirname(os.path.abspath(__file__))
FIELDS = {
    "QB": ["cmp", "att", "pyd", "ptd", "int", "rsh", "rshyd", "rshtd"],
    "RB": ["rsh", "rshyd", "rshtd", "targ", "rec", "recyd", "rectd"],
    "WR": ["rsh", "rshyd", "rshtd", "targ", "rec", "recyd", "rectd"],
    "TE": ["targ", "rec", "recyd", "rectd"],
}
ALL = ["cmp", "att", "pyd", "ptd", "int", "rsh", "rshyd", "rshtd", "targ", "rec", "recyd", "rectd"]
OPTIONAL = {"cmp", "att", "targ"}  # not on offense pages
ALIAS = {"ken walker": "kenneth walker"}
SUFFIX = {"jr", "sr", "ii", "iii", "iv", "v"}


def norm(name):
    n = name.lower().replace(".", "").replace(",", "")
    toks = [t for t in n.split() if t not in SUFFIX]
    n = " ".join(toks)
    return ALIAS.get(n, n)


def nums(s):
    """'2--3-0' -> [2,-3,0]"""
    return [int(x) for x in re.findall(r"-?\d+", s.replace("--", "|-").replace("-", "|").replace("|", " ").replace("  ", " -"))] if False else \
        [int(x) for x in re.findall(r"(?:(?<=^)|(?<=-))(-?\d+)", re.sub(r"--", "-~", s).replace("~", "-"))]


def parse_line(s):
    s = s.strip()
    if not s:
        return [0, 0, 0]
    out, cur, i = [], "", 0
    # split on single '-' separators; a '-' directly after a separator is a sign
    parts = re.split(r"(?<=\d)-", s)
    for p in parts:
        out.append(int(p))
    while len(out) < 3:
        out.append(0)
    return out[:3]


def fpts(s):
    g = lambda k: s.get(k) or 0
    return round(g("pyd") * 0.04 + g("ptd") * 4 - g("int") * 1 + g("rshyd") * 0.1 + g("rshtd") * 6
                 + g("rec") * 1 + g("recyd") * 0.1 + g("rectd") * 6, 2)


def load():
    games = {}  # (normname, week) -> record
    names = defaultdict(Counter)
    # against pages first (richer fields)
    for fn in sorted(os.listdir(os.path.join(HERE, "raw"))):
        d = fn[:-4]
        for line in open(os.path.join(HERE, "raw", fn)):
            line = line.strip()
            if not line or line.startswith("TEAM|"):
                continue
            pos, name, wk, tc, vals = line.split("|")
            s = {k: 0 for k in ALL}
            s.update(zip(FIELDS[pos], [int(float(v)) for v in vals.split(",")]))
            key = (norm(name), int(wk))
            names[key[0]][name] += 1
            games[key] = {"k": key[0], "pos": pos, "w": int(wk), "tm": tc.split()[-1], "opp": d,
                          "h": 1 if tc.startswith("@") else 0, "s": s, "src": "a"}
    added = 0
    for fn in sorted(os.listdir(os.path.join(HERE, "off"))):
        team = fn[:-4]
        for line in open(os.path.join(HERE, "off", fn)):
            line = line.strip()
            if not line:
                continue
            parts = line.split("|")
            pos, name, wk, opp = parts[0], parts[1], parts[2], parts[3]
            l1 = parts[4] if len(parts) > 4 else ""
            l2 = parts[5] if len(parts) > 5 else ""
            wk = int(re.sub(r"\D", "", wk))
            opp = opp.split()[-1].upper()
            key = (norm(name), wk)
            names[key[0]][name] += 1
            if key in games:
                continue
            a, b = parse_line(l1), parse_line(l2)
            s = {k: (None if k in OPTIONAL else 0) for k in ALL}
            if pos == "QB":
                s.update(pyd=a[0], ptd=a[1], int=a[2], rsh=b[0], rshyd=b[1], rshtd=b[2])
            elif pos == "TE":
                s.update(rec=a[0], recyd=a[1], rectd=a[2])
            else:
                s.update(rsh=a[0], rshyd=a[1], rshtd=a[2], rec=b[0], recyd=b[1], rectd=b[2])
            games[key] = {"k": key[0], "pos": pos, "w": wk, "tm": team, "opp": opp, "h": None, "s": s, "src": "o"}
            added += 1
    return games, names, added


def main(slate_path):
    games, names, added = load()
    for g in games.values():
        g["fp"] = fpts(g["s"])

    # players
    by_player = defaultdict(list)
    for g in games.values():
        by_player[g["k"]].append(g)
    players = []
    for k, gl in by_player.items():
        gl.sort(key=lambda g: g["w"])
        pos = Counter(g["pos"] for g in gl).most_common(1)[0][0]
        disp = max(names[k].items(), key=lambda kv: (kv[1], len(kv[0])))[0]
        players.append({
            "n": disp, "pos": pos, "tm": gl[-1]["tm"],
            "logs": [[g["w"], g["opp"], g["h"]] + [g["s"][f] for f in ALL] + [g["fp"]] for g in gl],
        })
    players.sort(key=lambda p: (p["tm"], p["pos"], p["n"]))

    # defense allowed per week per position
    dd = defaultdict(lambda: defaultdict(dict))
    for g in games.values():
        wk = dd[g["opp"]][g["w"]]
        wk.setdefault("vs", g["tm"])
        cur = wk.get(g["pos"])
        if cur is None:
            cur = {f: 0 for f in ALL}
            cur["fp"] = 0
            cur["_partial"] = set()
            wk[g["pos"]] = cur
        for f in ALL:
            v = g["s"][f]
            if v is None:
                cur["_partial"].add(f)
            else:
                cur[f] += v
        cur["fp"] += g["fp"]
    dout = {}
    for t, wks in dd.items():
        rows = []
        for w in sorted(wks):
            row = {"w": w, "vs": wks[w]["vs"]}
            for pos in ("QB", "RB", "WR", "TE"):
                v = wks[w].get(pos)
                if not v:
                    row[pos] = None
                    continue
                arr = [None if f in v["_partial"] else v[f] for f in ALL] + [round(v["fp"], 1)]
                row[pos] = arr
            rows.append(row)
        dout[t] = rows

    slate = json.load(open(slate_path))
    out = {"built": slate.get("built"), "thru": slate.get("thru"), "fields": ALL + ["fp"],
           "players": players, "defense": dout, "slates": slate["slates"], "teams": slate["teams"]}
    js = "window.LAB_DATA=" + json.dumps(out, separators=(",", ":")).replace("<", "\\u003c") + ";"
    open(os.path.join(HERE, "data.js"), "w").write(js)
    json.dump(out, open(os.path.join(HERE, "data.json"), "w"), separators=(",", ":"))
    print("games", len(games), "(from offense pages:", added, ") players", len(players), "bytes", len(js))
    for t in sorted(dout):
        ws = [r["w"] for r in dout[t]]
        print(t, len(ws), "g, wks", ws[0], "-", ws[-1], "missing:", [w for w in range(1, max(ws) + 1) if w not in ws])


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "slate.json"))
