# -*- coding: utf-8 -*-
"""Look at a few real counting pages, save them unchanged, and show what the parser makes of them.

  python tools/probe_pages.py --races races-2026.json --save <dir> [--county 63000] [--town 010]

Fetches (politely, a handful of requests): the county page, one town page, one village page and the town's
polling-station list for the mayoral race (prefix TC). Every page that exists is saved byte-for-byte as
<dir>/TC_<17 digits>.html (or _PS.json) so that other parsers can be written against the same sample.
"""
import argparse, json, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cec_live as cec
from record_live import check_page

sys.stdout.reconfigure(encoding="utf-8")


def show(label, url, save_dir, roster=None):
    status, text, etag = cec.fetch(url)
    print(f"\n=== {label}\nURL {url}\nHTTP {status}  bytes {len(text.encode('utf-8'))}  etag {etag}")
    if status != 200:
        return None
    name = url.rsplit("/", 2)[-2] + "_" + url.rsplit("/", 1)[-1]
    with open(os.path.join(save_dir, name), "w", encoding="utf-8", newline="") as f:
        f.write(text)
    if url.endswith(".json"):
        print("JSON  ", text[:300])
        return text
    p = cec.parse_fragment(text)
    print("TITLE   ", p["title"])
    print("SUBTITLE", p["subtitle"])
    print("FOOTER  ", p["footer_left"], "|", p["footer_right"])
    for t in p["tables"]:
        print("HEADERS ", t["headers"])
        for row in t["rows"][:10]:
            print("   ", row)
    v = cec.parse_votes(text)
    print("PARSED  ", json.dumps(v, ensure_ascii=False)[:700] if v else None)
    if roster is not None:
        print("CHECK   ", check_page(v, roster))
    print("TEXT    ", p["text"][:600])
    return text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--races", required=True)
    ap.add_argument("--save", required=True)
    ap.add_argument("--county", default="63000")
    ap.add_argument("--town")
    a = ap.parse_args()
    os.makedirs(a.save, exist_ok=True)
    defn = json.load(open(a.races, encoding="utf-8"))
    race = next(r for r in defn["races"] if r["code"] == a.county)
    town = a.town or race["towns"][0]["code"]
    print(time.strftime("%Y-%m-%d %H:%M:%S"), race["name"], "town", town)
    show("county", cec.page_url("TC", a.county), a.save, race["cands"])
    time.sleep(0.4)
    show("town", cec.page_url("TC", a.county, town), a.save, race["cands"])
    time.sleep(0.4)
    show("village 001 of that town", cec.page_url("TC", a.county, town, "001"), a.save, race["cands"])
    time.sleep(0.4)
    show("polling-station list of that town", cec.page_url("TC", a.county, town).replace(".html", "_PS.json"), a.save)


if __name__ == "__main__":
    main()
