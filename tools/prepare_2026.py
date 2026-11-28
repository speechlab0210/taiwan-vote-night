# -*- coding: utf-8 -*-
"""Build the static definition of the 2026 mayoral races (no vote numbers):
candidates from the Commission's 候選人簡歷 pages, towns from the site's definition tree,
town positions from data/2022.json (vote-weighted centres of each town's villages).

usage: python tools/prepare_2026.py --base data/2022.json --out <races.json> [--tree tree.json]
"""
import argparse, json, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cec_live as cec

sys.stdout.reconfigure(encoding="utf-8")
KIND = {"63000": "直轄市長", "64000": "直轄市長", "65000": "直轄市長", "66000": "直轄市長", "67000": "直轄市長", "68000": "直轄市長"}
ORDER = ["63000", "65000", "68000", "66000", "67000", "64000", "10017", "10018", "10004", "10005", "10007",
         "10008", "10009", "10020", "10010", "10013", "10002", "10015", "10014", "10016", "09020", "09007"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--tree")
    a = ap.parse_args()
    base = json.load(open(a.base, encoding="utf-8"))
    pos = {}
    for r in base["races"]:
        for t in r["towns"]:
            pos[(r["code"], t["name"])] = (t["lon"], t["lat"])
        pos[(r["code"], None)] = (r["lon"], r["lat"])
    areas = {c["code"]: c for c in cec.areas_from_tree(cec.load_tree(a.tree))}
    races, missing = [], []
    for code in ORDER:
        area = areas[code]
        status, text, _ = cec.fetch(cec.page_url("CC", code))
        if status != 200:
            raise SystemExit(f"candidate page for {area['name']} returned HTTP {status}")
        cands = cec.parse_candidates(text)
        if len(cands) < 1:
            raise SystemExit(f"no candidates parsed for {area['name']}")
        towns = []
        for t in area["towns"]:
            p = pos.get((code, t["name"]))
            if p is None:
                missing.append(area["name"] + t["name"])
                p = pos[(code, None)]
            towns.append({"code": t["d"], "name": t["name"], "lon": p[0], "lat": p[1], "villages": len(t["villages"])})
        lon, lat = pos[(code, None)]
        races.append({"code": code, "name": area["name"], "kind": KIND.get(code, "縣市長"), "lon": lon, "lat": lat,
                      "cands": [{"no": c["no"], "name": c["name"], "party": c["party"], "elected": False} for c in cands],
                      "towns": towns})
        print(code, area["name"], "cands", len(cands), "towns", len(towns), "|", "、".join(c["name"] for c in cands))
        time.sleep(0.5)
    out = {"id": "2026-mayor", "title": "2026 年直轄市長、縣市長選舉", "date": "2026-11-28", "insets": base["insets"],
           "source": {"name": "中央選舉委員會 計票資訊查詢網站", "url": "https://vote.cec.gov.tw/",
                      "license": "政府資料開放授權條款－第1版",
                      "map": "鄉鎮市區位置：2022 年該區各村里以票數加權的中心（村里界圖來自內政部國土測繪中心）"},
           "races": races, "townsWithoutPosition": missing}
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    json.dump(out, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("wrote", a.out, "races", len(races), "towns", sum(len(r["towns"]) for r in races), "missing positions", missing)


if __name__ == "__main__":
    main()
