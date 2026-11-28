# -*- coding: utf-8 -*-
"""Turn the compiled candidate lists (tools/build_rosters.py) into the static definition files the page reads:
data/2026/<kind>.json for council, township, rep and village. No vote numbers in here.

  python tools/build_defs_2026.py --rosters <dir> --base data/2022.json --out data/2026

Positions: a township sits at the vote-weighted centre of its villages in 2022 (data/2022.json);
a village sits where the same-named village was in 2022, otherwise next to its township's centre;
a council constituency sits at the centre of its townships weighted by their 2022 valid votes;
the constituencies of one township's representative election are spread on a small ring around it.

File layout (kept compact because the village file has 7,781 races):
  {type, ver, title, date, office, unit, multi, parties:[name], groups:[{code,name}],
   towns:[{g, d, name, lon, lat}],
   races:[{g, t:[townIdx], name, tag?, y?, v?, lon, lat, c:[[no, name, partyIdx, female(0/1)], ...]}]}
`ver` is a hash of the content; the live file repeats it so the page can tell when the two do not match.
"""
import argparse, hashlib, json, math, os, re, sys

sys.stdout.reconfigure(encoding="utf-8")
PLACEHOLDER = re.compile(r".零[一二三四五六七八九十]")      # names of the rehearsal candidates (see `left_out` below)
ORDER = ["63000", "65000", "68000", "66000", "67000", "64000", "10017", "10018", "10004", "10005", "10007",
         "10008", "10009", "10020", "10010", "10013", "10002", "10015", "10014", "10016", "09020", "09007"]
META = {
    "council": {"office": "議員", "unit": "選舉區", "multi": True},
    "township": {"office": "鄉鎮市區長", "unit": "鄉鎮市區", "multi": False},
    "rep": {"office": "代表", "unit": "選舉區", "multi": True},
    "village": {"office": "村里長", "unit": "村里", "multi": False},
}
PARTY_FIRST = ["無黨籍及未經政黨推薦", "中國國民黨", "民主進步黨", "台灣民眾黨"]


def norm(s):
    return s.replace("台", "臺").replace(" ", "").strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rosters", required=True)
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
        t = r["towns"][row[1]]
        if row[9]:            # 2022 fallback position (not a real village centre)
            continue
        vill_pos[(r["code"], norm(t["name"]), norm(row[4]))] = (row[2], row[3])
    os.makedirs(a.out, exist_ok=True)
    for kind in a.kinds.split(","):
        src = json.load(open(os.path.join(a.rosters, kind + ".json"), encoding="utf-8"))
        units = sorted(src["units"], key=lambda u: (ORDER.index(u["county"]), u["code"][7:10], u["code"][5:7], u["code"][10:13])) \
            if kind in ("rep", "village") else sorted(src["units"], key=lambda u: (ORDER.index(u["county"]), u["code"]))
        # Rehearsal leftovers. On 2026-11-28 five village pages of the source site still carried data from a
        # rehearsal on 11/13: every candidate is named 「○零一」「○零二」, the votes are made up, 資料更新時間 says
        # 11/13, and the township's 選舉概況 page does not list the village. They are not results of this
        # election, so these races are left out (their names are kept in `leftOut` for the page to mention).
        left_out = [u for u in units if u["cands"] and all(PLACEHOLDER.fullmatch(c[1].strip()) for c in u["cands"])]
        units = [u for u in units if not (u["cands"] and all(PLACEHOLDER.fullmatch(c[1].strip()) for c in u["cands"]))]
        counts = {}
        for u in units:
            for c in u["cands"]:
                if c[1].strip():                 # a ballot number left empty (candidate withdrawn after the draw) has no name
                    counts[c[3]] = counts.get(c[3], 0) + 1
        parties = [p for p in PARTY_FIRST if p in counts] + sorted((p for p in counts if p not in PARTY_FIRST), key=lambda p: (-counts[p], p))
        pidx = {p: i for i, p in enumerate(parties)}
        groups, gidx, towns, tidx = [], {}, [], {}
        races, nofind, ring = [], [], {}
        for u in units:
            if u["county"] not in gidx:
                gidx[u["county"]] = len(groups)
                groups.append({"code": u["county"], "name": u["cname"]})
            g = gidx[u["county"]]
            ts = []
            for t in u["towns"]:
                key = (u["county"], t["d"])
                if key not in tidx:
                    p = town_pos.get((u["county"], norm(t["name"])))
                    if p is None:
                        raise SystemExit(f"no position for township {u['cname']}{t['name']}")
                    tidx[key] = len(towns)
                    towns.append({"g": g, "d": t["d"], "name": t["name"], "lon": p[0], "lat": p[1]})
                ts.append(tidx[key])
            if kind == "council":
                ws = [town_w.get((u["county"], norm(towns[i]["name"])), 1) for i in ts] or [1]
                sw = sum(ws)
                lon = sum(towns[i]["lon"] * w for i, w in zip(ts, ws)) / sw
                lat = sum(towns[i]["lat"] * w for i, w in zip(ts, ws)) / sw
                if u["tag"]:                     # indigenous constituencies overlap the ordinary ones: nudge them aside
                    k = ring.get((u["county"], "ind"), 0)
                    ring[(u["county"], "ind")] = k + 1
                    ang = 2.4 * k + 0.7
                    lon += 0.035 * math.cos(ang)
                    lat += 0.03 * math.sin(ang)
            elif kind == "rep":
                tp = towns[ts[0]]
                k = ring.get((u["county"], u["d"]), 0)
                ring[(u["county"], u["d"])] = k + 1
                n_here = sum(1 for x in units if x["county"] == u["county"] and x["d"] == u["d"])
                if n_here == 1:
                    lon, lat = tp["lon"], tp["lat"]
                else:
                    ang = 2 * math.pi * k / n_here + 0.5
                    lon, lat = tp["lon"] + 0.012 * math.cos(ang), tp["lat"] + 0.011 * math.sin(ang)
            elif kind == "village":
                tp = towns[ts[0]]
                p = vill_pos.get((u["county"], norm(tp["name"]), norm(u["name"])))
                if p is None:
                    k = ring.get((u["county"], u["d"]), 0)
                    ring[(u["county"], u["d"])] = k + 1
                    ang = 2.39996 * k                      # golden-angle spiral around the township centre
                    rad = 0.004 * math.sqrt(k + 1)
                    p = (tp["lon"] + rad * math.cos(ang), tp["lat"] + rad * 0.92 * math.sin(ang))
                    nofind.append(u["cname"] + tp["name"] + u["name"])
                lon, lat = p
            else:
                lon, lat = towns[ts[0]]["lon"], towns[ts[0]]["lat"]
            race = {"g": g, "t": ts, "name": u["name"] if kind != "rep" else u["name"]}
            if u["tag"]:
                race["tag"] = u["tag"]
            if u["y"] != "00":
                race["y"] = u["y"]
            if u["v"] != "000":
                race["v"] = u["v"]
            if u["vote_prefix"] not in ("T1", "TD", "T4", "TV"):
                race["p"] = u["vote_prefix"]
            race["lon"], race["lat"] = round(lon, 4), round(lat, 4)
            race["c"] = [[c[0], c[1].strip(), pidx[c[3]] if c[1].strip() else -1, 1 if c[2] == "女" else 0] for c in u["cands"]]
            races.append(race)
        doc = {"type": kind, "title": src["title"], "date": "2026-11-28", **META[kind], "parties": parties, "groups": groups,
               "towns": towns, "races": races, "fallbackPositions": len(nofind),
               **({"leftOut": [u["cname"] + (u["towns"][0]["name"] if u["towns"] else "") + u["name"] for u in left_out]} if left_out else {}),
               "source": {"name": "中央選舉委員會 計票資訊查詢網站（候選人簡歷）", "url": "https://vote.cec.gov.tw/",
                          "license": "政府資料開放授權條款－第1版", "generated": src["generated"]}}
        ver = hashlib.sha1(json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:10]
        doc = {"type": kind, "ver": ver, **{k: v for k, v in doc.items() if k != "type"}}
        path = os.path.join(a.out, kind + ".json")
        json.dump(doc, open(path, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        ncand = sum(1 for r in races for c in r["c"] if c[1])
        print(f"{kind}: ver {ver}, groups {len(groups)}, towns {len(towns)}, races {len(races)}, candidates {ncand}, "
              f"parties {len(parties)}, positions not found {len(nofind)}, {os.path.getsize(path) / 1024:.0f} KB")
        print("   parties:", "、".join(f"{p}×{counts[p]}" for p in parties[:12]), "…" if len(parties) > 12 else "")
        if left_out:
            print("   LEFT OUT (rehearsal data on the source site):", "、".join(doc.get("leftOut", [])))
        if nofind:
            print("   no 2022 position (placed by township):", "、".join(nofind[:12]), "…" if len(nofind) > 12 else "")


if __name__ == "__main__":
    main()
