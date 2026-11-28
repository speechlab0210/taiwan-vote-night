# -*- coding: utf-8 -*-
"""Build the 2022 files for the four elections that have many races per county
(councils, township mayors, township representatives, village chiefs) from the Commission's election database.

  python -I tools/build_2022_board.py --cec <dir> --base data/2022.json --out data/2022

<cec> holds the folders of "2022-111年地方公職人員選舉" in votedata.zip (https://data.cec.gov.tw/):
  T1/{prv,city} T2/{prv,city} T3/{prv,city}   議員（區域／平地原住民／山地原住民）
  D1 D2                                         鄉鎮市長／直轄市山地原住民區長
  R1 R2 R3                                      鄉鎮市民代表（區域／平地原住民）／直轄市山地原住民區民代表
  V1                                            村里長
each with elbase.csv, elcand.csv, elctks.csv, elprof.csv, elpaty.csv.

For every kind it writes two files in the layout the page already reads for 2026:
  <out>/<kind>.json         races, candidates, positions (no numbers)
  <out>/<kind>-final.json   final votes per race, the Commission's elected marks, seats
Every race is checked against the Commission's own totals (valid votes, number of candidates, number elected);
any mismatch stops the build.
"""
import argparse, csv, hashlib, json, math, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_defs_2026 import ORDER, META, PARTY_FIRST, norm

sys.stdout.reconfigure(encoding="utf-8")
SOURCES = {
    "council": [("T1/prv", ""), ("T1/city", ""), ("T2/prv", "平地原住民"), ("T2/city", "平地原住民"), ("T3/prv", "山地原住民"), ("T3/city", "山地原住民")],
    "township": [("D1", ""), ("D2", "")],
    "rep": [("R1", ""), ("R2", "平地原住民"), ("R3", "")],
    "village": [("V1", "")],
}
TITLE = {"council": "直轄市議員、縣市議員", "township": "鄉鎮市長、直轄市山地原住民區長",
         "rep": "鄉鎮市民代表、直轄市山地原住民區民代表", "village": "村里長"}
NOPARTY = "無黨籍及未經政黨推薦"


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [[c.strip() for c in row] for row in csv.reader(f) if row]


def load(cec, kind):
    """-> list of races {county, cname, area, dept, li, tag, cands:[{no,name,party,female,mark,votes}], towns:[(dept,name)],
    stations, valid, n_elected_official, n_cands_official}"""
    out = []
    for sub, tag in SOURCES[kind]:
        d = os.path.join(cec, sub)
        base = {tuple(r[:5]): r[5] for r in read_csv(os.path.join(d, "elbase.csv"))}
        parties = {r[0]: r[1] for r in read_csv(os.path.join(d, "elpaty.csv"))}
        races = {}
        for r in read_csv(os.path.join(d, "elcand.csv")):
            key = tuple(r[:5])
            race = races.setdefault(key, {"key": key, "county": r[0] + r[1], "cname": base[(r[0], r[1], "00", "000", "0000")],
                                          "area": r[2], "dept": r[3], "li": r[4], "tag": tag, "cands": {}, "towns": [], "stations": 0})
            race["cands"][int(r[5])] = {"no": int(r[5]), "name": r[6], "party": parties.get(r[7], NOPARTY), "female": 1 if r[8] == "2" else 0,
                                        "mark": r[14], "votes": None}
        for r in read_csv(os.path.join(d, "elctks.csv")):
            if r[5] != "0000":
                continue
            race = races.get(tuple(r[:5]))
            if race is not None:                       # the race's own total row
                race["cands"][int(r[6])]["votes"] = int(r[7])
        # which race does a lower-level row belong to?
        def owner(r):
            if kind == "council":
                return races.get((r[0], r[1], r[2], "000", "0000"))
            if kind == "township":
                return races.get((r[0], r[1], "00", r[3], "0000"))
            if kind == "rep":
                return races.get((r[0], r[1], r[2], r[3], "0000"))
            return races.get((r[0], r[1], "00", r[3], r[4]))
        for r in read_csv(os.path.join(d, "elprof.csv")):
            race = races.get(tuple(r[:5])) if r[5] == "0000" else None
            if race is not None:
                race["valid"], race["n_cands_official"], race["n_elected_official"] = int(r[6]), int(r[13]), int(r[16])
                race["electors"], race["ballots"] = int(r[9]), int(r[8])
            elif r[5] != "0000":
                o = owner(r)
                if o is not None:
                    o["stations"] += 1
        if kind == "council":
            for k, name in base.items():
                if k[3] != "000" and k[4] == "0000":
                    race = races.get((k[0], k[1], k[2], "000", "0000"))
                    if race is not None:
                        race["towns"].append((k[3], name))
        for race in races.values():
            if kind != "council":
                race["towns"] = [(race["dept"], base[(race["key"][0], race["key"][1], "00", race["dept"], "0000")])]
            if kind == "village":
                race["name"] = base[race["key"]]
            elif kind == "township":
                race["name"] = race["towns"][0][1]
            elif kind == "rep":
                race["name"] = race["towns"][0][1] + ("選舉區" if race["area"] == "00" else f"第{int(race['area'])}選舉區")
            else:
                race["name"] = f"第{int(race['area'])}選舉區" + (f"（{tag}）" if tag else "")
            race["towns"].sort()
            out.append(race)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cec", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--kinds", default="council,township,rep,village")
    a = ap.parse_args()
    base = json.load(open(a.base, encoding="utf-8"))
    town_pos, town_w, vill_pos = {}, {}, {}
    for r in base["races"]:
        for t in r["towns"]:
            town_pos[(r["code"], norm(t["name"]))] = (t["lon"], t["lat"])
            town_w[(r["code"], norm(t["name"]))] = max(1, t.get("valid") or 1)
    for row in base["lights"]:
        r = base["races"][row[0]]
        if not row[9]:
            vill_pos[(r["code"], norm(r["towns"][row[1]]["name"]), norm(row[4]))] = (row[2], row[3])
    os.makedirs(a.out, exist_ok=True)
    for kind in a.kinds.split(","):
        races_in = load(a.cec, kind)
        races_in.sort(key=lambda u: (ORDER.index(u["county"]), u["dept"], u["area"], u["li"]) if kind in ("rep", "village")
                      else (ORDER.index(u["county"]), {"": 0, "平地原住民": 1, "山地原住民": 2}[u["tag"]], u["area"], u["dept"]))
        problems = []
        counts = {}
        for u in races_in:
            cs = [u["cands"][k] for k in sorted(u["cands"])]
            u["clist"] = cs
            where = f"{u['cname']}{u['name']}"
            if any(c["votes"] is None for c in cs):
                problems.append(f"{where}: a candidate has no total row")
                continue
            if sum(c["votes"] for c in cs) != u.get("valid"):
                problems.append(f"{where}: candidate votes {sum(c['votes'] for c in cs)} != official valid votes {u.get('valid')}")
            if len(cs) != u.get("n_cands_official"):
                problems.append(f"{where}: {len(cs)} candidates != official {u.get('n_cands_official')}")
            elected = sum(1 for c in cs if c["mark"] in ("*", "!"))
            pending = sum(1 for c in cs if c["mark"] == "?")
            if elected != u.get("n_elected_official") and not pending:
                problems.append(f"{where}: {elected} elected marks != official {u.get('n_elected_official')}")
            if u["stations"] < 1:
                problems.append(f"{where}: no polling stations found")
            for c in cs:
                counts[c["party"]] = counts.get(c["party"], 0) + 1
        if problems:
            for p in problems[:30]:
                print("MISMATCH", p)
            raise SystemExit(f"{kind}: {len(problems)} races do not match the official totals — nothing written")
        parties = [p for p in PARTY_FIRST if p in counts] + sorted((p for p in counts if p not in PARTY_FIRST), key=lambda p: (-counts[p], p))
        pidx = {p: i for i, p in enumerate(parties)}
        groups, gidx, towns, tidx, races, rows, el, seats, nofind, ring, pend = [], {}, [], {}, [], [], {}, {}, [], {}, {}
        per_town = {}
        for u in races_in:
            per_town[(u["county"], u["dept"])] = per_town.get((u["county"], u["dept"]), 0) + 1
        for u in races_in:
            if u["county"] not in gidx:
                gidx[u["county"]] = len(groups)
                groups.append({"code": u["county"], "name": u["cname"]})
            g = gidx[u["county"]]
            ts = []
            for dcode, tname in u["towns"]:
                key = (u["county"], dcode)
                if key not in tidx:
                    p = town_pos.get((u["county"], norm(tname)))
                    if p is None:
                        raise SystemExit(f"no position for township {u['cname']}{tname}")
                    tidx[key] = len(towns)
                    towns.append({"g": g, "d": dcode, "name": tname, "lon": p[0], "lat": p[1]})
                ts.append(tidx[key])
            if kind == "council":
                ws = [town_w.get((u["county"], norm(towns[i]["name"])), 1) for i in ts]
                sw = sum(ws)
                lon = sum(towns[i]["lon"] * w for i, w in zip(ts, ws)) / sw
                lat = sum(towns[i]["lat"] * w for i, w in zip(ts, ws)) / sw
                if u["tag"]:
                    k = ring.get((u["county"], "ind"), 0)
                    ring[(u["county"], "ind")] = k + 1
                    lon += 0.035 * math.cos(2.4 * k + 0.7)
                    lat += 0.03 * math.sin(2.4 * k + 0.7)
            elif kind == "rep":
                tp = towns[ts[0]]
                k = ring.get((u["county"], u["dept"]), 0)
                ring[(u["county"], u["dept"])] = k + 1
                n_here = per_town[(u["county"], u["dept"])]
                ang = 2 * math.pi * k / n_here + 0.5
                lon, lat = (tp["lon"], tp["lat"]) if n_here == 1 else (tp["lon"] + 0.012 * math.cos(ang), tp["lat"] + 0.011 * math.sin(ang))
            elif kind == "village":
                tp = towns[ts[0]]
                p = vill_pos.get((u["county"], norm(tp["name"]), norm(u["name"])))
                if p is None:
                    k = ring.get((u["county"], u["dept"]), 0)
                    ring[(u["county"], u["dept"])] = k + 1
                    rad = 0.004 * math.sqrt(k + 1)
                    p = (tp["lon"] + rad * math.cos(2.39996 * k), tp["lat"] + rad * 0.92 * math.sin(2.39996 * k))
                    nofind.append(u["cname"] + tp["name"] + u["name"])
                lon, lat = p
            else:
                lon, lat = towns[ts[0]]["lon"], towns[ts[0]]["lat"]
            race = {"g": g, "t": ts, "name": u["name"]}
            if u["tag"]:
                race["tag"] = u["tag"]
            race["lon"], race["lat"] = round(lon, 4), round(lat, 4)
            race["c"] = [[c["no"], c["name"], pidx[c["party"]], c["female"]] for c in u["clist"]]
            i = len(races)
            races.append(race)
            rows.append([u["stations"], u["stations"]] + [c["votes"] for c in u["clist"]])
            won = [k for k, c in enumerate(u["clist"]) if c["mark"] in ("*", "!")]
            if won:
                el[str(i)] = won
            tied = [k for k, c in enumerate(u["clist"]) if c["mark"] == "?"]      # equal votes: decided by drawing lots, not in the database
            if tied:
                pend[str(i)] = tied
            elif META[kind]["multi"]:
                seats[str(i)] = u["n_elected_official"]
        doc = {"type": kind, "title": "2022 年" + TITLE[kind] + "選舉", "date": "2022-11-26", **META[kind], "parties": parties, "groups": groups,
               "towns": towns, "races": races, "fallbackPositions": len(nofind),
               "source": {"name": "中央選舉委員會 選舉資料庫（votedata.zip）", "url": "https://data.cec.gov.tw/", "license": "政府資料開放授權條款－第1版"}}
        ver = hashlib.sha1(json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:10]
        doc = {"type": kind, "ver": ver, **{k: v for k, v in doc.items() if k != "type"}}
        json.dump(doc, open(os.path.join(a.out, kind + ".json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        votes = sum(sum(r[2:]) for r in rows)
        final = {"type": kind, "ver": ver, "status": "done", "final": True, "updated": "2022-11-26",
                 "tot": {"races": len(rows), "withData": sum(1 for r in rows if sum(r[2:]) > 0), "done": len(rows), "votes": votes},
                 "r": rows, "el": el, "seats": seats, "pend": pend, "hist": [], "warn": []}
        json.dump(final, open(os.path.join(a.out, kind + "-final.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        ties = sum(1 for u in races_in if any(c["mark"] == "?" for c in u["clist"]))
        print(f"{kind}: ver {ver}, groups {len(groups)}, towns {len(towns)}, races {len(races)}, candidates {sum(len(r['c']) for r in races)}, "
              f"valid votes {votes}, elected marks {sum(len(v) for v in el.values())} (of which reserved-for-women marks "
              f"{sum(1 for u in races_in for c in u['clist'] if c['mark'] == '!')}), races waiting for a tie-break {ties}, "
              f"stations {sum(r[0] for r in rows)}, positions not found {len(nofind)}, "
              f"{os.path.getsize(os.path.join(a.out, kind + '.json')) // 1024}+{os.path.getsize(os.path.join(a.out, kind + '-final.json')) // 1024} KB")


if __name__ == "__main__":
    main()
