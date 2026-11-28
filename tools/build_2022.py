# -*- coding: utf-8 -*-
"""Build data/2022.json for 開票夜景 from official open data.

Inputs (all official / open-licensed, see README):
  --cec   dir holding the extracted CEC election-database files for the 2022 mayoral races:
            <cec>/prv/{elbase,elcand,elctks,elpaty,elprof}.csv    (直轄市長)
            <cec>/city/{...}.csv                                   (縣市長)
            <cec>/chiayi/{cand,prof}.csv                           (嘉義市長重行選舉, 2022-12-18)
  --atlas dir holding taiwan-atlas TopoJSON (villages-10t.json), derived from MOI 村里界圖
  --out   output json path

What it does:
  * reads final results down to village (村里) level, never invents a number;
  * places every village at the centroid of its polygon (largest ring); villages that cannot be
    matched by name fall back to their town's centre and are counted in meta.fallbackVillages;
  * attaches a *simulated* reveal order `t` in [0,1] to each village, used only by the clearly
    labelled demo replay (the CEC publishes no time series for 2022).

Run:  python -I tools/build_2022.py --cec <dir> --atlas <dir> --out data/2022.json
"""
import argparse, csv, hashlib, json, math, os, sys, datetime

sys.stdout.reconfigure(encoding="utf-8")

INSETS = {  # outlying counties are drawn in inset positions (degrees added to lon/lat); labelled on the map
    "09020": {"dx": 1.27, "dy": -0.27, "label": "金門縣・示意位置"},
    "09007": {"dx": -0.28, "dy": -1.27, "label": "連江縣・示意位置"},
}


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [[c.strip() for c in row] for row in csv.reader(f) if row]


def norm(s):
    s = (s or "").strip().replace("台", "臺").replace("　", "").replace(" ", "")
    # character variants seen between CEC names and MOI map names
    for a, b in (("鷄", "雞"), ("峯", "峰"), ("双", "雙"), ("磘", "窯"), ("廍", "部"), ("脚", "腳"), ("舘", "館"),
                 ("濓", "濂"), ("羗", "羌"), ("鄉", "鄉"), ("温", "溫"), ("曺", "曹"), ("銹", "鏽"), ("菓", "果"),
                 ("陜", "陝"), ("槺", "康"), ("塩", "鹽"), ("坂", "板"), ("猪", "豬"), ("鑛", "礦"), ("恒", "恆"),
                 ("邨", "村"), ("獅", "獅"), ("栅", "柵"), ("麫", "麵"), ("銑", "銑"), ("樑", "梁"), ("拕", "拖"),
                 ("﨑", "崎"), ("嵵", "時"), ("龜", "龜"), ("龟", "龜"), ("晋", "晉"), ("慷", "慷"), ("徳", "德")):
        s = s.replace(a, b)
    return s


# ---------- TopoJSON ----------
def decode_arcs(topo):
    sx, sy = topo["transform"]["scale"]
    tx, ty = topo["transform"]["translate"]
    out = []
    for arc in topo["arcs"]:
        x = y = 0
        pts = []
        for d in arc:
            x += d[0]
            y += d[1]
            pts.append((x * sx + tx, y * sy + ty))
        out.append(pts)
    return out


def ring_points(ring, arcs):
    pts = []
    for a in ring:
        seg = arcs[a] if a >= 0 else arcs[~a][::-1]
        pts.extend(seg if not pts else seg[1:])
    return pts


def ring_area_centroid(pts):
    a = cx = cy = 0.0
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        w = x0 * y1 - x1 * y0
        a += w
        cx += (x0 + x1) * w
        cy += (y0 + y1) * w
    if abs(a) < 1e-14:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return 0.0, (sum(xs) / len(xs), sum(ys) / len(ys))
    return abs(a) / 2, (cx / (3 * a), cy / (3 * a))


def geom_centroid(geom, arcs):
    polys = [geom["arcs"]] if geom["type"] == "Polygon" else geom["arcs"]
    best = None
    for poly in polys:
        area, c = ring_area_centroid(ring_points(poly[0], arcs))
        if best is None or area > best[0]:
            best = (area, c)
    return best[1]


def load_atlas(atlas_dir):
    topo = json.load(open(os.path.join(atlas_dir, "villages-10t.json"), encoding="utf-8"))
    arcs = decode_arcs(topo)
    villages, towns = {}, {}
    for g in topo["objects"]["villages"]["geometries"]:
        p = g["properties"]
        if not g.get("arcs"):
            continue
        key = (norm(p["COUNTYNAME"]), norm(p["TOWNNAME"]), norm(p["VILLNAME"]))
        villages[key] = geom_centroid(g, arcs)
    for g in topo["objects"]["towns"]["geometries"]:
        p = g["properties"]
        if not g.get("arcs"):
            continue
        towns[(norm(p["COUNTYNAME"]), norm(p["TOWNNAME"]))] = geom_centroid(g, arcs)
    return villages, towns


# ---------- CEC standard format ----------
def load_standard(d, kind):
    base = {}
    for r in read_csv(os.path.join(d, "elbase.csv")):
        base[(r[0], r[1], r[3], r[4])] = r[5]
    parties = {r[0]: r[1] for r in read_csv(os.path.join(d, "elpaty.csv"))}
    races = {}
    for r in read_csv(os.path.join(d, "elcand.csv")):
        code = r[0] + r[1]
        race = races.setdefault(code, {"code": code, "name": base[(r[0], r[1], "000", "0000")], "kind": kind,
                                       "cands": [], "towns": {}, "villages": {}})
        race["cands"].append({"no": int(r[5]), "name": r[6], "party": parties.get(r[7], "無黨籍及未經政黨推薦"),
                              "elected": r[14].strip() == "*"})
    for race in races.values():
        race["cands"].sort(key=lambda c: c["no"])
        race["idx"] = {c["no"]: i for i, c in enumerate(race["cands"])}
        race["votes"] = [0] * len(race["cands"])
    for r in read_csv(os.path.join(d, "elctks.csv")):
        code = r[0] + r[1]
        race = races.get(code)
        if race is None or r[5] != "0000" and r[5] != "0":
            continue  # polling-station rows are not needed (village totals are official rows)
        i = race["idx"][int(r[6])]
        v = int(r[7])
        dept, li = r[3], r[4]
        if dept == "000":
            race["votes"][i] = v
        elif li == "0000":
            t = race["towns"].setdefault(dept, {"code": dept, "name": base[(r[0], r[1], dept, "0000")],
                                                "votes": [0] * len(race["cands"])})
            t["votes"][i] = v
        else:
            vv = race["villages"].setdefault((dept, li), {"town": dept, "name": base[(r[0], r[1], dept, li)],
                                                           "votes": [0] * len(race["cands"]), "stations": 0})
            vv["votes"][i] = v
    for r in read_csv(os.path.join(d, "elprof.csv")):
        code = r[0] + r[1]
        race = races.get(code)
        if race is None:
            continue
        dept, li, tbox = r[3], r[4], r[5]
        prof = {"valid": int(r[6]), "invalid": int(r[7]), "ballots": int(r[8]), "electors": int(r[9])}
        if tbox not in ("0000", "0"):
            if (dept, li) in race["villages"]:
                race["villages"][(dept, li)]["stations"] += 1
            race["stations"] = race.get("stations", 0) + 1
            if dept in race["towns"]:
                race["towns"][dept]["stations"] = race["towns"][dept].get("stations", 0) + 1
        elif dept == "000":
            race["final"] = prof
        elif li == "0000":
            if dept in race["towns"]:
                race["towns"][dept].update(prof)
        elif (dept, li) in race["villages"]:
            race["villages"][(dept, li)].update(prof)
    return races


def load_chiayi(d):
    cands = [{"no": int(r[0]), "name": r[1], "party": "無黨籍及未經政黨推薦" if r[2] in ("無", "") else r[2],
              "elected": False} for r in read_csv(os.path.join(d, "cand.csv"))[1:]]
    n = len(cands)
    race = {"code": "10020", "name": "嘉義市", "kind": "縣市長", "cands": cands, "towns": {}, "villages": {},
            "votes": [0] * n, "stations": 0, "final": {"valid": 0, "invalid": 0, "ballots": 0, "electors": 0},
            "note": "嘉義市長選舉因候選人過世，依法延至 2022-12-18 重行選舉；此處為該次結果。"}
    rows = read_csv(os.path.join(d, "prof.csv"))
    head = rows[0]
    c0 = 3
    i_valid = next(i for i, h in enumerate(head) if h.startswith("有效票數"))
    i_invalid = next(i for i, h in enumerate(head) if h.startswith("無效票數"))
    i_ballots = next(i for i, h in enumerate(head) if h.startswith("投票數"))
    i_elec = next(i for i, h in enumerate(head) if h.startswith("選舉人數"))
    num = lambda s: int(s.replace(",", "") or 0)
    for r in rows[1:]:
        if not r[2].isdigit():
            continue  # subtotal lines
        town, vill = r[0], r[1]
        votes = [num(x) for x in r[c0:c0 + n]]
        prof = {"valid": num(r[i_valid]), "invalid": num(r[i_invalid]), "ballots": num(r[i_ballots]),
                "electors": num(r[i_elec])}
        t = race["towns"].setdefault(town, {"code": town, "name": town, "votes": [0] * n, "stations": 0,
                                            "valid": 0, "invalid": 0, "ballots": 0, "electors": 0})
        v = race["villages"].setdefault((town, vill), {"town": town, "name": vill, "votes": [0] * n, "stations": 0,
                                                       "valid": 0, "invalid": 0, "ballots": 0, "electors": 0})
        for tgt in (t, v, race["final"]):
            for k in ("valid", "invalid", "ballots", "electors"):
                tgt[k] += prof[k]
        for tgt in (t, v):
            tgt["stations"] += 1
            for i in range(n):
                tgt["votes"][i] += votes[i]
        race["stations"] += 1
        for i in range(n):
            race["votes"][i] += votes[i]
    # This file has no "elected" column. The site shows 當選 only where the Commission's own file marks it,
    # so nobody is marked here (an earlier version marked the top candidate itself; a fact-check caught that).
    race["note"] += "中選會這份檔案沒有當選註記欄，所以這裡不標當選。"
    return race


def sim_hash(key):
    """Stable pseudo-random number in [0,1] per village (for the DEMO replay order, not real timing)."""
    return int(hashlib.sha1(key.encode("utf-8")).hexdigest()[:8], 16) / 0xFFFFFFFF


def assign_sim_times(lights, col=8):
    """Replace the (ballots, hash) placeholder in each row by a simulated reveal time in [0.03, 0.97].
    Order = mostly stable noise, with a mild 'smaller villages finish earlier' tilt (20%); spread evenly
    over the timeline. Keeping the order close to random keeps each county's running share close to its
    final share, so the demo does not manufacture dramatic lead changes that never happened.
    This is an illustration of what a count looks like, NOT the real timing of that night."""
    n = len(lights)
    size_rank = [0.0] * n
    for k, i in enumerate(sorted(range(n), key=lambda i: (lights[i][col][0], i))):
        size_rank[i] = k / max(1, n - 1)
    score = [0.2 * size_rank[i] + 0.8 * lights[i][col][1] for i in range(n)]
    for k, i in enumerate(sorted(range(n), key=lambda i: (score[i], i))):
        lights[i][col] = round(0.03 + 0.94 * k / max(1, n - 1), 4)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cec", required=True)
    ap.add_argument("--atlas", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    vill_pos, town_pos = load_atlas(a.atlas)
    races = {}
    races.update(load_standard(os.path.join(a.cec, "prv"), "直轄市長"))
    races.update(load_standard(os.path.join(a.cec, "city"), "縣市長"))
    if "10020" not in races or not any(races["10020"]["votes"]):
        races["10020"] = load_chiayi(os.path.join(a.cec, "chiayi"))

    order = ["63000", "65000", "68000", "66000", "67000", "64000", "10017", "10018", "10004", "10005", "10007",
             "10008", "10009", "10020", "10010", "10013", "10002", "10015", "10014", "10016", "09020", "09007"]
    out_races, lights = [], []
    fallback, total_v, checks, moved = [], 0, [], []
    max_ballots = max((v.get("ballots", 0) for r in races.values() for v in r["villages"].values()), default=1)
    for ri, code in enumerate(order):
        r = races[code]
        cname = norm(r["name"])
        towns = sorted(r["towns"].values(), key=lambda t: t["code"])
        tidx = {t["code"]: i for i, t in enumerate(towns)}
        acc = {t["code"]: [0.0, 0.0, 0.0] for t in towns}
        vrows = []
        for (dept, li), v in sorted(r["villages"].items()):
            total_v += 1
            tname = norm(r["towns"][dept]["name"])
            pos = vill_pos.get((cname, tname, norm(v["name"])))
            fb = 0
            if pos is None:
                pos = town_pos.get((cname, tname))
                fb = 1
                fallback.append(f'{r["name"]}{r["towns"][dept]["name"]}{v["name"]}')
                if pos is None:
                    raise SystemExit(f"no position for town {r['name']} {r['towns'][dept]['name']}")
                # spread fallback villages a little around the town centre (deterministic)
                h = hashlib.sha1((code + dept + li).encode()).digest()
                pos = (pos[0] + (h[0] / 255 - 0.5) * 0.02, pos[1] + (h[1] / 255 - 0.5) * 0.02)
            if code == "09020" and r["towns"][dept]["name"] == "烏坵鄉":
                # 烏坵 lies ~130 km from Kinmen proper; inside the (already schematic) Kinmen inset it is
                # drawn just north-east of the main island instead of at its true position.
                pos = (118.52 + 0.012 * sum(1 for x in vrows if x[1] == tidx[dept]), 24.56)
                moved.append(f'{r["name"]}{r["towns"][dept]["name"]}{v["name"]}')
            w = max(1, v.get("valid", sum(v["votes"])))
            acc[dept][0] += pos[0] * w
            acc[dept][1] += pos[1] * w
            acc[dept][2] += w
            t = (v.get("ballots", sum(v["votes"])), sim_hash(code + dept + li))  # placeholder, see assign_sim_times
            vrows.append([ri, tidx[dept], round(pos[0], 4), round(pos[1], 4), v["name"], v.get("stations", 0),
                          v.get("electors", 0), v.get("invalid", 0), t, fb] + v["votes"])
        lights.extend(vrows)
        out_towns = []
        for t in towns:
            ax, ay, aw = acc[t["code"]]
            lon, lat = (ax / aw, ay / aw) if aw else town_pos[(cname, norm(t["name"]))]
            out_towns.append({"code": t["code"], "name": t["name"], "lon": round(lon, 4), "lat": round(lat, 4),
                              "votes": t["votes"], "valid": t.get("valid", sum(t["votes"])),
                              "electors": t.get("electors", 0), "stations": t.get("stations", 0)})
        # consistency checks: village sums must equal the official county totals
        vsum = [sum(v[10 + i] for v in vrows) for i in range(len(r["cands"]))]
        tsum = [sum(t["votes"][i] for t in out_towns) for i in range(len(r["cands"]))]
        checks.append((r["name"], vsum == r["votes"], tsum == r["votes"], sum(r["votes"]) == r["final"]["valid"]))
        wsum = sum(v[2] * max(1, sum(v[10:])) for v in vrows)
        wtot = sum(max(1, sum(v[10:])) for v in vrows)
        hsum = sum(v[3] * max(1, sum(v[10:])) for v in vrows)
        rec = {"code": code, "name": r["name"], "kind": r["kind"], "lon": round(wsum / wtot, 4),
               "lat": round(hsum / wtot, 4), "cands": r["cands"], "votes": r["votes"],
               "valid": r["final"]["valid"], "invalid": r["final"]["invalid"], "ballots": r["final"]["ballots"],
               "electors": r["final"]["electors"], "stations": r.get("stations", 0), "towns": out_towns}
        if r.get("note"):
            rec["note"] = r["note"]
        out_races.append(rec)

    assign_sim_times(lights)
    merged_rows = sum(1 for row in lights if "、" in row[4])
    bad = [c for c in checks if not all(c[1:])]
    print("races", len(out_races), "villages", total_v, "fallback", len(fallback))
    print("checks failing:", bad)
    if bad:
        raise SystemExit("consistency check failed — refusing to write data")
    data = {
        "id": "2022-mayor",
        "title": "2022 年直轄市長、縣市長選舉",
        "date": "2022-11-26",
        "final": True,
        "generated": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds"),
        "source": {
            "name": "中央選舉委員會 選舉資料庫（votedata.zip）",
            "url": "https://data.cec.gov.tw/",
            "license": "政府資料開放授權條款－第1版",
            "map": "村里位置：內政部國土測繪中心村里界圖（經 taiwan-atlas 簡化）",
        },
        "notes": [
            f"票數為中選會公布的最終結果，到村里層級，共 {total_v:,} 筆；幾乎每一筆是一個村里，其中 {merged_rows} 筆是連江縣把兩到四個村合成一筆公布的。",
            "中選會公開的選舉資料庫裡，2022 年只有最終結果，沒有分時開票的紀錄；回放時亮起的先後順序是模擬的（欄位 t），不是當晚真實的開票時間。",
            f"有 {len(fallback)} 筆在地圖檔裡找不到同名村里（含上面那 {merged_rows} 筆），票沒有漏算，位置改放在所屬鄉鎮市區的中心附近。",
            "光點的面積和有效票數成正比；小到畫不出來的點保留最小尺寸，改用亮度表示（票越少越暗）。",
            "金門縣、連江縣畫在示意位置的虛線框裡，不是真實的地理位置；金門縣烏坵鄉離金門本島約 130 公里，在框內改放在金門本島的右上方。",
        ],
        "insets": INSETS,
        "races": out_races,
        "lightFields": ["race", "town", "lon", "lat", "name", "stations", "electors", "invalid", "t", "fallback",
                        "votes…"],
        "lights": lights,
        "meta": {"villages": total_v, "fallbackVillages": len(fallback), "fallbackList": fallback},
    }
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print("wrote", a.out, os.path.getsize(a.out), "bytes")
    for r in out_races:
        top = sorted(range(len(r["cands"])), key=lambda i: -r["votes"][i])[:2]
        print(r["code"], r["name"], r["kind"], "stations", r["stations"], "towns", len(r["towns"]), "|",
              " / ".join(f'{r["cands"][i]["name"]} {r["votes"][i]}' + ("*" if r["cands"][i]["elected"] else "")
                         for i in top))


if __name__ == "__main__":
    main()
