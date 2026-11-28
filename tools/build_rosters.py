# -*- coding: utf-8 -*-
"""Download the official candidate lists (候選人簡歷 pages) of every 2026 local race and compile them.

  python tools/build_rosters.py --tree tree.json --cache <dir> --out <dir> [--kinds council,township,rep,village,mayor]

One request per race, a few per second, each page cached on disk (re-running only fetches what is missing).
Output: <out>/<kind>.json = {kind, title, generated, units:[{code, county, cname, y, d, v, name, tag,
vote_prefix, towns, title, cands:[[no, name, gender, party], ...]}], missing:[...]}
No vote numbers are involved: these pages only list who is standing.
"""
import argparse, concurrent.futures as cf, datetime, json, os, sys, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cec_live as cec
import cec_defs

sys.stdout.reconfigure(encoding="utf-8")
TPE = datetime.timezone(datetime.timedelta(hours=8))
PAUSE = 0.6            # seconds each worker waits after a request
WORKERS = 5


def parse_roster(fragment):
    p = cec.parse_fragment(fragment)
    for t in p["tables"]:
        h = t["headers"]
        i_no, i_name, i_party, i_sex = cec.col(h, "號次"), cec.col(h, "姓名"), cec.col(h, "政黨"), cec.col(h, "性別")
        if min(i_no, i_name, i_party) < 0:
            continue
        rows = []
        for r in t["rows"]:
            if len(r) <= max(i_no, i_name, i_party) or cec._num(r[i_no]) is None:
                continue
            rows.append([int(cec._num(r[i_no])), r[i_name], r[i_sex] if 0 <= i_sex < len(r) else "", r[i_party]])
        return p["title"], rows
    return p["title"], []


def get_page(unit, cache):
    path = os.path.join(cache, unit["cand_prefix"], unit["code"] + ".html")
    if os.path.exists(path):
        return open(path, encoding="utf-8").read(), True
    url = f"{cec.BASE}/{unit['cand_prefix']}/{unit['code']}.html"
    status, text, _ = cec.fetch(url)
    time.sleep(PAUSE)
    if status == 404:
        text = "<!-- 404 -->"
    elif status != 200:
        raise RuntimeError(f"HTTP {status} {url}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + f".{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    return text, False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", required=True)
    ap.add_argument("--cache", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--kinds", default="council,township,rep,mayor,village")
    a = ap.parse_args()
    tree = cec_defs.load(a.tree)
    os.makedirs(a.out, exist_ok=True)
    for kind in a.kinds.split(","):
        us = cec_defs.units(tree, kind)
        t0, done, fetched, errors = time.time(), 0, 0, []
        results = [None] * len(us)

        def work(i):
            for attempt in range(3):
                try:
                    return i, get_page(us[i], a.cache)
                except Exception as e:           # network trouble: wait and try again
                    err = e
                    time.sleep(3 * (attempt + 1))
            return i, err

        with cf.ThreadPoolExecutor(WORKERS) as ex:
            for i, res in ex.map(work, range(len(us))):
                done += 1
                if isinstance(res, Exception):
                    errors.append((us[i]["code"], str(res)[:100]))
                else:
                    results[i] = res[0]
                    fetched += 0 if res[1] else 1
                if done % 500 == 0:
                    print(f"  {kind}: {done}/{len(us)} ({fetched} fetched, {len(errors)} errors, {time.time() - t0:.0f}s)", flush=True)
        out_units, missing, ncand = [], [], 0
        for u, text in zip(us, results):
            if text is None or text.startswith("<!-- 404"):
                missing.append({"code": u["code"], "cname": u["cname"], "name": u["name"], "why": "error" if text is None else "404"})
                continue
            title, rows = parse_roster(text)
            if not rows:
                missing.append({"code": u["code"], "cname": u["cname"], "name": u["name"], "why": "no candidate table"})
                continue
            ncand += len(rows)
            out_units.append(dict({k: u[k] for k in ("code", "county", "cname", "y", "d", "v", "name", "tag", "vote_prefix", "towns")},
                                  title=title.replace(" 候選人簡歷", ""), cands=rows))
        doc = {"kind": kind, "title": "2026 年" + cec_defs.TITLE[kind] + "選舉", "generated": datetime.datetime.now(TPE).isoformat(timespec="seconds"),
               "source": cec.BASE + "/" + cec_defs.CAND_PREFIX[kind] + "/", "units": out_units, "missing": missing}
        json.dump(doc, open(os.path.join(a.out, kind + ".json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        print(f"{kind}: units {len(out_units)}/{len(us)}, candidates {ncand}, missing {len(missing)}, fetch errors {len(errors)}, {time.time() - t0:.0f}s", flush=True)
        for m in missing[:8]:
            print("   missing", m)


if __name__ == "__main__":
    main()
