# -*- coding: utf-8 -*-
"""Record the 2026 mayoral count from the Central Election Commission counting site, every few minutes.

Why: the Commission keeps only final results afterwards. A time series of the night exists only if
someone saves a snapshot every few minutes while the count is running. This script does that, politely.

  python tools/record_live.py --races races-2026.json --state <dir> --out <dir>/2026.json [--push <git dir>]
  python tools/record_live.py --races races-2026.json --probe 63000        # look at one page, print what was parsed

What it does each cycle:
  1. reads the 22 county pages (候選人得票數);  every TOWN_EVERY cycles also the 368 town pages;
  2. checks every page against the official candidate list (same ballot numbers and names) and basic
     sanity rules — a page that fails is NOT published, the previous good numbers stay;
  3. appends a frame to <state>/frames.jsonl, saves the raw pages (gzip) for later audit,
     and rewrites the JSON the web page reads;
  4. with --push, commits that JSON to the given git checkout (branch `live`) and pushes it.

Create a file named STOP in <state> to end the loop cleanly.
"""
import argparse, datetime, gzip, json, os, re, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cec_live as cec

sys.stdout.reconfigure(encoding="utf-8")
TPE = datetime.timezone(datetime.timedelta(hours=8))
COUNTY_PERIOD = 120       # seconds between county rounds (the site itself refreshes every 60 s)
TOWN_EVERY = 3            # a town sweep every 3rd county round (= every 6 minutes)
GAP = 0.3                 # pause between requests


def now():
    return datetime.datetime.now(TPE)


def log(state, *a):
    line = now().strftime("%H:%M:%S") + " " + " ".join(str(x) for x in a)
    print(line, flush=True)
    with open(os.path.join(state, "recorder.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def check_page(parsed, roster):
    """Return (votes_in_roster_order, problems). The page must list exactly the official candidates."""
    problems = []
    if parsed is None:
        return None, ["no vote table found"]
    got = {c["no"]: c for c in parsed["cands"]}
    want = {c["no"]: c for c in roster}
    if set(got) != set(want):
        problems.append(f"ballot numbers differ: page {sorted(got)} vs official {sorted(want)}")
        return None, problems
    votes = []
    for no in sorted(want):
        if cec.clean_name(got[no]["name"]) != cec.clean_name(want[no]["name"]):
            problems.append(f"name differs for no.{no}: page {got[no]['name']!r} vs official {want[no]['name']!r}")
        v = got[no]["votes"]
        if not isinstance(v, int) or v < 0:
            problems.append(f"bad vote count for no.{no}: {v!r}")
        votes.append(v)
    if problems:
        return None, problems
    # The Commission's site still carries a few rehearsal pages from before election day (fake numbers, an old
    # 資料更新時間). A page whose own data time is not from the count (11/28–11/30) is not accepted.
    stamp = parsed.get("time") or ""
    if stamp and not re.match(r"\s*11/(28|29|30)\b", stamp):
        return None, [f"page data time {stamp!r} is not from the count — rehearsal leftovers are not accepted"]
    d, t = parsed.get("done"), parsed.get("total")
    if d is not None and t is not None and (d < 0 or d > t):
        return None, [f"stations done {d} > total {t}"]
    return votes, []


def fetch_round(races, level, etags, raw_sink):
    """level 'county' -> {code: parsed}; level 'town' -> {(code, d): parsed}. 404 everywhere means not started."""
    out, n404, nerr = {}, 0, 0
    for r in races:
        targets = [(r["code"], "000")] if level == "county" else [(r["code"], t["code"]) for t in r["towns"]]
        for code, d in targets:
            url = cec.page_url("TC", code, d)
            try:
                status, text, etag = cec.fetch(url, etag=etags.get(url))
            except Exception as e:
                nerr += 1
                out[(code, d)] = ("error", str(e)[:120])
                time.sleep(GAP)
                continue
            if status == 404:
                n404 += 1
            elif status == 304:
                out[(code, d)] = ("same", None)
            elif status == 200:
                etags[url] = etag
                raw_sink.append({"url": url, "at": now().isoformat(timespec="seconds"), "html": text})
                out[(code, d)] = ("ok", cec.parse_votes(text))
            else:
                nerr += 1
                out[(code, d)] = ("error", f"HTTP {status}")
            time.sleep(GAP)
    return out, n404, nerr


def build_output(defn, frames, status, updated, warnings):
    races = []
    last = frames[-1] if frames else None
    for ri, r in enumerate(defn["races"]):
        row = last["r"][ri] if last else None
        rec = {k: r[k] for k in ("code", "name", "kind", "lon", "lat")}
        rec["cands"] = [dict(c) for c in r["cands"]]
        if last and last.get("e") and last["e"][ri]:
            for c, e in zip(rec["cands"], last["e"][ri]):
                c["elected"] = bool(e)
        rec["stations"] = row[1] if row and row[1] else 0
        rec["towns"] = [{"code": t["code"], "name": t["name"], "lon": t["lon"], "lat": t["lat"]} for t in r["towns"]]
        races.append(rec)
    return {
        "id": defn["id"], "title": defn["title"], "date": defn["date"], "final": False, "status": status,
        "updated": updated, "insets": defn["insets"], "source": defn["source"],
        "electedMarks": bool(last and last.get("e") and any(any(x) for x in last["e"] if x)),
        "sourceTime": next((f["src"] for f in reversed(frames) if f.get("src")), None),
        "notes": [
            "票數是每隔幾分鐘向中選會計票資訊查詢網站取得的，取得時間寫在畫面上；不是官方網站，以中選會公告為準。",
            "每一格時間軸都是當時實際取得的數字，沒有內插，也沒有預測。",
            "光點是鄉鎮市區（368 個），位置是 2022 年該區各村里以票數加權的中心。",
        ] + warnings,
        "races": races,
        # a county whose page has not passed the checks yet is published as zeros (never as a guess)
        "frames": [dict({"ts": f["ts"], "r": [row if row is not None else [0, 0] + [0] * len(defn["races"][ri]["cands"])
                                              for ri, row in enumerate(f["r"])]},
                        **({"t": f["t"]} if "t" in f else {}), **({"src": f["src"]} if f.get("src") else {})) for f in frames],
    }


_PUSH = None


def git_push(repo, message, state):
    try:
        subprocess.run(["git", "-C", repo, "add", "2026.json"], check=True, capture_output=True, timeout=60)
        diff = subprocess.run(["git", "-C", repo, "diff", "--cached", "--quiet"], timeout=60)
        if diff.returncode == 0:
            return True
        subprocess.run(["git", "-C", repo, "commit", "-q", "-m", message], check=True, capture_output=True, timeout=60)
        # push in the background: a slow push must not hold up the next round of reading. If the previous push
        # is still running, this commit goes out with the next one.
        global _PUSH
        if _PUSH is not None and _PUSH.poll() is None:
            return True
        if _PUSH is not None and _PUSH.returncode != 0:
            log(state, "PUSH FAILED (previous push exit code %s) — retrying with this round" % _PUSH.returncode)
        _PUSH = subprocess.Popen(["git", "-C", repo, "push", "-q", "origin", "live"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception as e:
        log(state, "PUSH ERROR", str(e)[:200])
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--races", required=True)
    ap.add_argument("--state")
    ap.add_argument("--out")
    ap.add_argument("--push")
    ap.add_argument("--probe")
    ap.add_argument("--probe-town", default="000")
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    defn = json.load(open(a.races, encoding="utf-8"))
    races = defn["races"]

    if a.probe:
        url = cec.page_url("TC", a.probe, a.probe_town)
        status, text, etag = cec.fetch(url)
        print("URL", url, "HTTP", status, "bytes", len(text), "etag", etag)
        if status == 200:
            p = cec.parse_fragment(text)
            print("TITLE   ", p["title"])
            print("SUBTITLE", p["subtitle"])
            print("FOOTER  ", p["footer_left"], "|", p["footer_right"])
            for t in p["tables"]:
                print("HEADERS ", t["headers"])
                for row in t["rows"][:12]:
                    print("   ", row)
            v = cec.parse_votes(text)
            print("PARSED  ", json.dumps(v, ensure_ascii=False)[:900] if v else None)
            roster = next(r for r in races if r["code"] == a.probe)["cands"]
            print("CHECK   ", check_page(v, roster))
        return

    state = a.state
    os.makedirs(os.path.join(state, "raw"), exist_ok=True)
    frames_path = os.path.join(state, "frames.jsonl")
    frames = [json.loads(l) for l in open(frames_path, encoding="utf-8")] if os.path.exists(frames_path) else []
    etags, cycle, done_rounds, town_latest = {}, 0, 0, (frames[-1].get("t_full") if frames else None)
    last_good = {r["code"]: None for r in races}
    if frames:
        for ri, r in enumerate(races):
            last_good[r["code"]] = frames[-1]["r"][ri]
    log(state, f"recorder start: {len(races)} races, {sum(len(r['towns']) for r in races)} towns, frames so far {len(frames)}")

    while True:
        t0 = time.time()
        if os.path.exists(os.path.join(state, "STOP")):
            log(state, "STOP file found — leaving")
            break
        cycle += 1
        stamp = now()
        raw = []
        warnings = []
        county, n404, nerr = fetch_round(races, "county", etags, raw)
        if n404 == len(races):
            log(state, "count pages not published yet (all 404)")
            if a.out:
                json.dump(build_output(defn, frames, "prior", stamp.isoformat(timespec="seconds"), []),
                          open(a.out, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
                if a.push and cycle == 1:
                    git_push(a.push, "live: waiting for the count to start", state)
            if a.once:
                break
            time.sleep(max(5, 60 - (time.time() - t0)))
            continue
        rows, erow, bad, src_times = [], [], 0, []
        for r in races:
            kind, parsed = county.get((r["code"], "000"), ("missing", None))
            prev = last_good[r["code"]]
            if kind == "ok":
                votes, problems = check_page(parsed, r["cands"])
                if problems:
                    bad += 1
                    log(state, "REJECTED", r["name"], "; ".join(problems))
                    rows.append(prev)
                    erow.append(None)
                    continue
                d = parsed["done"] if parsed["done"] is not None else (prev[0] if prev else 0)
                t = parsed["total"] if parsed["total"] is not None else (prev[1] if prev else 0)
                row = [d, t] + votes
                if prev and any(v < pv for v, pv in zip(votes, prev[2:])):
                    log(state, "NOTE votes went down", r["name"], prev[2:], "->", votes)
                rows.append(row)
                erow.append([1 if c["elected"] else 0 for c in sorted(parsed["cands"], key=lambda c: c["no"])])
                if parsed.get("time"):
                    src_times.append(parsed["time"])
                last_good[r["code"]] = row
            else:
                if kind == "error":
                    log(state, "FETCH PROBLEM", r["name"], parsed)
                rows.append(prev)
                erow.append(None)
        frame = {"ts": stamp.isoformat(timespec="seconds"), "r": rows, "e": erow}
        if src_times:
            frame["src"] = max(src_times)      # the pages' own 資料更新時間, e.g. "11/28 16:07"
        if any(x is not None for x in rows):
            if cycle % TOWN_EVERY == 1 or a.once:
                town, _, terr = fetch_round(races, "town", etags, raw)
                t_full = town_latest or [[None] * len(r["towns"]) for r in races]
                tbad = 0
                for ri, r in enumerate(races):
                    for ti, t in enumerate(r["towns"]):
                        kind, parsed = town.get((r["code"], t["code"]), ("missing", None))
                        if kind != "ok":
                            continue
                        votes, problems = check_page(parsed, r["cands"])
                        if problems:
                            tbad += 1
                            continue
                        t_full[ri][ti] = votes
                town_latest = t_full
                frame["t"] = [[v if v is not None else [0] * len(r["cands"]) for v in t_full[ri]] for ri, r in enumerate(races)]
                frame["t_full"] = t_full
                log(state, f"town sweep: rejected {tbad}, fetch errors {terr}")
            frames.append(frame)
            with open(frames_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n")
        with gzip.open(os.path.join(state, "raw", stamp.strftime("%Y%m%d-%H%M%S") + ".jsonl.gz"), "wt", encoding="utf-8") as f:
            for item in raw:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
        all_done = all(x is not None and x[1] and x[0] >= x[1] for x in rows)
        done_rounds = done_rounds + 1 if all_done else 0
        status = "done" if done_rounds >= 3 else "counting"
        if bad:
            warnings.append(f"最近一次有 {bad} 個縣市的頁面沒通過核對，那幾個縣市暫時維持上一次的數字。")
        if a.out and frames:
            missing = [r["name"] for r, x in zip(races, rows) if x is None]
            if missing:
                warnings.append("還沒有取得通過核對的票數的縣市：" + "、".join(missing) + "（畫面上暫時是 0，不代表沒有票）。")
            json.dump(build_output(defn, frames, status, stamp.isoformat(timespec="seconds"), warnings),
                      open(a.out, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
            if a.push:
                git_push(a.push, f"live {stamp.strftime('%H:%M')}: {sum(x[0] for x in rows if x)} / {sum(x[1] for x in rows if x)} stations", state)
        total_votes = sum(sum(x[2:]) for x in rows if x)
        log(state, f"cycle {cycle}: frames {len(frames)}, stations {sum(x[0] for x in rows if x)}/{sum(x[1] for x in rows if x)}, votes {total_votes}, rejected {bad}, fetch errors {nerr}, {time.time() - t0:.0f}s")
        if a.once:
            break
        if status == "done" and done_rounds >= 6:
            log(state, "all races fully reported for 6 rounds — recorder finished")
            break
        time.sleep(max(5, (COUNTY_PERIOD if status == "counting" else 300) - (time.time() - t0)))


if __name__ == "__main__":
    main()
