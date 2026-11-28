# -*- coding: utf-8 -*-
"""Record the 2026 count for everything that is not a mayoral race:
the national referendum (case 22), councils, township mayors, township representatives and village chiefs.
(The 22 mayoral races are recorded by tools/record_live.py.)

  python tools/record_all.py --defs data/2026 --base data/2022.json --state <dir> --out <dir> [--push <git dir>]
  python tools/record_all.py --defs data/2026 --base data/2022.json --probe council:0     # look at one page
  python tools/record_all.py --defs data/2026 --base data/2022.json --probe ref:63000

How it behaves
  * ONE request at a time, never faster than --rate per second (default 3). Every request is conditional
    (If-None-Match), so an unchanged page costs the Commission's servers almost nothing.
  * Pages are revisited on a schedule: referendum totals every 5 minutes, councils and township mayors
    every 15, referendum townships every 20, representatives every 30; the 7,781 village-chief pages use
    whatever is left of the budget, one after another. A race that is fully counted is rarely revisited.
  * Every page is checked against the official candidate list before it is used. A page that fails keeps
    the previous good numbers; nothing is ever guessed or interpolated.
  * HTTP 403 / 429 stops the recorder (it does not try another way in).
  * Every --publish seconds the JSON files the web page reads are rewritten; with --push they are committed
    to the given checkout of the `live-all` branch and pushed.

Create a file named STOP in <state> to end the loop cleanly. State is saved, so a restart continues.
"""
import argparse, datetime, gzip, heapq, json, os, re, ssl, subprocess, sys, time
import urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cec_live as cec

sys.stdout.reconfigure(encoding="utf-8")
TPE = datetime.timezone(datetime.timedelta(hours=8))
REAL_LOCAL = "https://vote.cec.gov.tw/2026-local/zh-TW"
REAL_REF = "https://vote.cec.gov.tw/2026-ref/zh-TW"
BOARD_KINDS = ("council", "township", "rep", "village")
DEFAULT_PREFIX = {"council": "T1", "township": "TD", "rep": "T4", "village": "TV"}
# (priority, seconds between visits while counting, seconds once the race is fully counted)
SCHEDULE = {"ref_top": (0, 300, 600), "township": (1, 900, 3600), "council": (1, 900, 3600),
            "ref_town": (2, 1200, 3600), "rep": (2, 1800, 5400), "village": (3, 1500, 7200)}
REF_NO = 22
COUNT_START = datetime.datetime(2026, 11, 28, 16, 0, 0, tzinfo=TPE)     # polls close; nothing is read or shown before this
SENTINELS = 6             # pages per kind that are tried while the kind's count pages do not exist yet

try:
    import certifi
    _CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:  # pragma: no cover
    _CTX = ssl.create_default_context()


class Blocked(Exception):
    pass


def now():
    return datetime.datetime.now(TPE)


def http_get(url, etag=None, timeout=12):
    """(status, text, etag). 200, 304 and 404 are normal answers; 403/429 raise Blocked; other trouble raises."""
    req = urllib.request.Request(url, headers={"User-Agent": cec.UA, "Accept-Encoding": "identity"})
    if etag:
        req.add_header("If-None-Match", etag)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_CTX if url.startswith("https") else None) as r:
            return r.status, r.read().decode("utf-8", "replace"), r.headers.get("ETag")
    except urllib.error.HTTPError as e:
        if e.code in (304, 404):
            return e.code, "", etag
        if e.code in (403, 429):
            raise Blocked(f"HTTP {e.code} for {url}")
        raise


# ---------------------------------------------------------------- parsing

def _cells(parsed):
    """{header text: first-row cell} over every table of a parsed fragment."""
    out = {}
    for t in parsed["tables"]:
        if not t["rows"]:
            continue
        for i, h in enumerate(t["headers"]):
            if i < len(t["rows"][0]):
                out[re.sub(r"\s+", "", h)] = t["rows"][0][i]
    return out


REF_FIELDS = {"yes": "同意票數", "no": "不同意票數", "valid": "有效票數", "invalid": "無效票數", "ballots": "投票數",
              "done_el": "已完成投票所投票權人數", "electors": "投票權人總數"}


def parse_ref(fragment):
    """Referendum result page -> {yes,no,valid,invalid,ballots,done_el,electors,time} or None."""
    p = cec.parse_fragment(fragment)
    cells = _cells(p)
    out = {}
    for key, header in REF_FIELDS.items():
        if header not in cells:
            return None
        v = cec._num(cells[header])
        if v is None or isinstance(v, float):
            return None
        out[key] = v
    out["time"] = find_time(p["footer_right"] + " " + p["footer_left"] + " " + p["subtitle"])
    out["title"] = p["title"]
    return out


def check_ref(d):
    if d is None:
        return ["no result table found"]
    bad = []
    if any(d[k] < 0 for k in REF_FIELDS):
        bad.append("negative number")
    if d["yes"] + d["no"] != d["valid"]:
        bad.append(f"yes {d['yes']} + no {d['no']} != valid {d['valid']}")
    if d["valid"] + d["invalid"] != d["ballots"]:
        bad.append(f"valid {d['valid']} + invalid {d['invalid']} != ballots {d['ballots']}")
    if d["done_el"] > d["electors"]:
        bad.append(f"electors of finished stations {d['done_el']} > electors {d['electors']}")
    if d["ballots"] > d["electors"]:
        bad.append(f"ballots {d['ballots']} > electors {d['electors']}")
    return bad


def find_time(text):
    m = re.search(r"資料時間\s*[:：]?\s*(\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)", text) or \
        re.search(r"(\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)", text)
    return m.group(1) if m else None


PROGRESS_PATTERNS = (
    r"已送\s*[/／]\s*應送\s*[:：]?\s*([\d,]+)\s*[/／]\s*([\d,]+)",
    r"投開票所數?[^\d]{0,24}([\d,]+)\s*[/／]\s*([\d,]+)",
    r"已開票所數?\s*[/／]\s*總票所數?\s*[:：]?\s*([\d,]+)\s*[/／]\s*([\d,]+)",
    r"已開[^\d]{0,12}([\d,]+)[^\d]{1,14}(?:總|應|共)[^\d]{0,12}([\d,]+)",
    r"已完成[^\d]{0,12}([\d,]+)[^\d]{1,12}(?:總|應)[^\d]{0,12}([\d,]+)",
)


def find_progress(parsed):
    """(done, total) polling stations, searched in the text and in two-number table cells."""
    text = " ".join([parsed["subtitle"], parsed["footer_left"], parsed["footer_right"], parsed["text"]])
    for pat in PROGRESS_PATTERNS:
        m = re.search(pat, text)
        if m:
            return int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))
    cells = {}
    for t in parsed["tables"]:
        if t["rows"] and len(t["rows"]) == 1:
            for i, h in enumerate(t["headers"]):
                if i < len(t["rows"][0]):
                    cells[re.sub(r"\s+", "", h)] = t["rows"][0][i]
    done = next((cec._num(v) for h, v in cells.items() if re.search(r"已(送|開|完成).{0,6}(投開?票所|票所)", h) or h in ("已送", "已開票所數", "已完成投開票所數")), None)
    total = next((cec._num(v) for h, v in cells.items() if re.search(r"(應送|總|全部).{0,6}(投開?票所|票所)", h) or h in ("應送", "總票所數", "投開票所數")), None)
    if isinstance(done, int) and isinstance(total, int):
        return done, total
    for h, v in cells.items():
        if ("票所" in h or "已送" in h) and re.fullmatch(r"\s*[\d,]+\s*[/／]\s*[\d,]+\s*", v or ""):
            a, b = re.split(r"[/／]", v)
            return int(a.replace(",", "")), int(b.replace(",", ""))
    return None, None


def find_seats(parsed):
    m = re.search(r"應選(?:出)?(?:名額|人數|席次)?\s*[:：]?\s*(\d+)\s*(?:名|人|席)?", parsed["text"])
    return int(m.group(1)) if m else None


def parse_votes_page(fragment):
    """候選人得票數 page -> {cands:[{no,name,votes,elected}], done, total, seats, time, title} or None.
    Header-driven: it looks for columns by name, not by position."""
    p = cec.parse_fragment(fragment)
    for t in p["tables"]:
        h = t["headers"]
        i_no, i_name, i_votes = cec.col(h, "號次"), cec.col(h, "姓名"), cec.col(h, "得票數", "票數")
        if min(i_no, i_name, i_votes) < 0:
            continue
        i_mark = cec.col(h, "當選")
        cands = []
        for r in t["rows"]:
            if len(r) <= max(i_no, i_votes) or cec._num(r[i_no]) is None:
                continue
            votes = cec._num(r[i_votes])
            mark = r[i_mark].strip() if 0 <= i_mark < len(r) else ""
            cands.append({"no": int(cec._num(r[i_no])), "name": r[i_name] if i_name < len(r) else "",
                          "votes": int(votes) if votes is not None else 0,
                          "elected": bool(mark) and mark not in ("-", "－", "否", "0")})
        if cands:
            done, total = find_progress(p)
            return {"cands": cands, "done": done, "total": total, "seats": find_seats(p), "headers": h,
                    "time": find_time(p["footer_right"] + " " + p["footer_left"] + " " + p["subtitle"]), "title": p["title"]}
    return None


def check_votes(parsed, roster):
    """roster = def candidates [[no, name, partyIdx, female], ...]. Returns (votes in roster order, elected idx list, problems)."""
    if parsed is None:
        return None, None, ["no vote table found"]
    got = {c["no"]: c for c in parsed["cands"]}
    named = {c[0] for c in roster if c[1]}
    if not named.issubset(got) or not set(got).issubset({c[0] for c in roster}):
        return None, None, [f"ballot numbers differ: page {sorted(got)} vs official {sorted(named)}"]
    votes, elected, problems = [], [], []
    for i, c in enumerate(roster):
        g = got.get(c[0])
        if g is None:                       # an empty ballot number that the page leaves out
            votes.append(0)
            continue
        if c[1] and re.sub(r"\s+", "", g["name"]) != re.sub(r"\s+", "", c[1]):
            problems.append(f"name differs for no.{c[0]}: page {g['name']!r} vs official {c[1]!r}")
        if not isinstance(g["votes"], int) or g["votes"] < 0:
            problems.append(f"bad vote count for no.{c[0]}: {g['votes']!r}")
        votes.append(g["votes"])
        if g["elected"]:
            elected.append(i)
    d, t = parsed.get("done"), parsed.get("total")
    if d is not None and t is not None and (d < 0 or d > t):
        problems.append(f"stations done {d} > total {t}")
    return (None, None, problems) if problems else (votes, elected, [])


# ---------------------------------------------------------------- definitions

def load_defs(defs_dir, kinds):
    out = {}
    for k in kinds:
        path = os.path.join(defs_dir, k + ".json")
        if os.path.exists(path):
            out[k] = json.load(open(path, encoding="utf-8"))
    return out


def race_code(d, race):
    c = d["groups"][race["g"]]["code"]
    town = d["towns"][race["t"][0]]["d"] if d["type"] in ("township", "rep", "village") else "000"
    return f"{c}{race.get('y', '00')}{town}{race.get('v', '000')}0000"


def ref_units(council_def):
    """Nation, 22 counties and 368 townships, in the order the page uses (groups / towns of the council file)."""
    top = [{"key": "N", "code": "0" * 17, "name": "全國"}]
    top += [{"key": "C%d" % gi, "code": g["code"] + "0" * 12, "name": g["name"]} for gi, g in enumerate(council_def["groups"])]
    towns = [{"key": "T%d" % ti, "code": council_def["groups"][t["g"]]["code"] + "00" + t["d"] + "0" * 7,
              "name": council_def["groups"][t["g"]]["name"] + t["name"]} for ti, t in enumerate(council_def["towns"])]
    return top, towns


# ---------------------------------------------------------------- the recorder

class Recorder:
    def __init__(self, a):
        self.a = a
        self.state_dir = a.state
        self.defs = load_defs(a.defs, BOARD_KINDS)
        if "council" not in self.defs:
            raise SystemExit("data/2026/council.json is needed (it also carries the list of counties and townships)")
        self.base = json.load(open(a.base, encoding="utf-8"))
        self.simulated = not (a.base_local == REAL_LOCAL and a.base_ref == REAL_REF)
        if self.simulated and a.push:
            raise SystemExit("refusing to --push: the base URLs are not the Commission's site (test data must never be published)")
        self.kinds = [k for k in a.kinds.split(",") if k == "ref" or k in self.defs]
        self.pages = {}            # id -> {cls, kind, idx, url, etag, due, seen}
        self.rows = {k: [None] * len(d["races"]) for k, d in self.defs.items()}
        self.elected = {k: {} for k in self.defs}
        self.seats = {k: {} for k in self.defs}
        self.hist = {k: [] for k in self.defs}
        self.started = {k: False for k in list(self.defs) + ["ref"]}
        self.ref = {}              # key -> parsed dict
        self.ref_frames = []
        self.ref_round = {"top": set(), "town": set(), "town_fresh": False}
        self.dirty = set()
        self.warn = {k: {} for k in list(self.defs) + ["ref"]}
        self.changes = {k: {} for k in self.defs}
        self.stats = {"req": 0, "ok": 0, "same": 0, "404": 0, "rejected": 0, "err": 0}
        self.raw_buf = []
        self.blocked = None
        self.ref_top, self.ref_towns = ref_units(self.defs["council"])
        self.question = None
        self.done_rounds = 0
        self.heaps = {}
        self._build_pages()
        self._load_state()
        # seats per race, when they were collected separately (<state>/seats-<kind>.json = {"race index": seats})
        for k in self.defs:
            sp = os.path.join(self.state_dir, f"seats-{k}.json") if self.state_dir else None
            if sp and os.path.exists(sp):
                extra = {int(i): int(v) for i, v in json.load(open(sp, encoding="utf-8")).items() if int(v) > 0}
                if any(self.seats[k].get(i) != v for i, v in extra.items()):
                    self.seats[k].update(extra)
                    self.dirty.add(k)
        # a kind is "open" once one of its count pages has answered; until then only a few sentinel pages are tried
        self.open = {k: bool(self.started.get(k)) for k in self.defs}

    # ---- setup
    def _build_pages(self):
        t0 = time.time()
        if "ref" in self.kinds:
            for u in self.ref_top:
                self.pages["ref:" + u["key"]] = {"cls": "ref_top", "kind": "ref", "key": u["key"], "url": f"{self.a.base_ref}/F1/{u['code']}.html", "etag": None, "due": t0, "name": u["name"]}
            for i, u in enumerate(self.ref_towns):
                self.pages["ref:" + u["key"]] = {"cls": "ref_town", "kind": "ref", "key": u["key"], "url": f"{self.a.base_ref}/F1/{u['code']}.html", "etag": None, "due": t0 + 20 + i * 0.01, "name": u["name"]}
        for k in self.kinds:
            if k == "ref":
                continue
            d = self.defs[k]
            for i, r in enumerate(d["races"]):
                prefix = r.get("p") or DEFAULT_PREFIX[k]
                step = max(1, len(d["races"]) // SENTINELS)
                self.pages[f"{k}:{i}"] = {"cls": k, "kind": k, "idx": i, "url": f"{self.a.base_local}/{prefix}/{race_code(d, r)}.html",
                                          "sentinel": i % step == 0 and i // step < SENTINELS, "n404": 0,
                                          "etag": None, "due": t0 + (0 if k != "village" else 30) + i * 0.001,
                                          "name": d["groups"][r["g"]]["name"] + (d["towns"][r["t"][0]]["name"] if k == "village" else "") + r["name"]}

    def _state_path(self):
        return os.path.join(self.state_dir, "state.json")

    def _load_state(self):
        if not self.state_dir:
            return
        os.makedirs(os.path.join(self.state_dir, "raw"), exist_ok=True)
        p = self._state_path()
        if not os.path.exists(p):
            return
        s = json.load(open(p, encoding="utf-8"))
        if s.get("vers") != {k: d["ver"] for k, d in self.defs.items()} or s.get("simulated") != self.simulated:
            self.log("saved state belongs to other definition files or another source — starting fresh")
            return
        for pid, saved in s["pages"].items():
            if pid in self.pages:
                self.pages[pid]["etag"] = saved
        self.rows.update({k: v for k, v in s["rows"].items() if k in self.rows and len(v) == len(self.rows[k])})
        self.elected.update({k: {int(i): v for i, v in e.items()} for k, e in s["elected"].items() if k in self.elected})
        self.seats.update({k: {int(i): v for i, v in e.items()} for k, e in s["seats"].items() if k in self.seats})
        self.hist.update({k: v for k, v in s["hist"].items() if k in self.hist})
        self.started.update(s["started"])
        self.ref = s["ref"]
        self.question = s.get("question")
        fp = os.path.join(self.state_dir, "ref-frames.jsonl")
        if os.path.exists(fp):
            self.ref_frames = [json.loads(l) for l in open(fp, encoding="utf-8") if l.strip()]
        self.log(f"state restored: ref pages {len(self.ref)}, ref frames {len(self.ref_frames)}, " +
                 ", ".join(f"{k} {sum(1 for r in v if r)}/{len(v)}" for k, v in self.rows.items()))

    def _save_state(self):
        if not self.state_dir:
            return
        s = {"vers": {k: d["ver"] for k, d in self.defs.items()}, "simulated": self.simulated,
             "pages": {pid: p["etag"] for pid, p in self.pages.items() if p["etag"]},
             "rows": self.rows, "elected": self.elected, "seats": self.seats, "hist": self.hist,
             "started": self.started, "ref": self.ref, "question": self.question}
        tmp = self._state_path() + ".tmp"
        json.dump(s, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, self._state_path())
        if self.raw_buf:
            with gzip.open(os.path.join(self.state_dir, "raw", now().strftime("%Y%m%d-%H") + ".jsonl.gz"), "at", encoding="utf-8") as f:
                for item in self.raw_buf:
                    f.write(json.dumps(item, ensure_ascii=False) + "\n")
            self.raw_buf = []
        for k, ch in self.changes.items():
            if ch:
                with open(os.path.join(self.state_dir, f"changes-{k}.jsonl"), "a", encoding="utf-8") as f:
                    f.write(json.dumps({"ts": now().isoformat(timespec="seconds"), "r": ch}, ensure_ascii=False, separators=(",", ":")) + "\n")
                self.changes[k] = {}

    def log(self, *a):
        line = now().strftime("%H:%M:%S") + " " + " ".join(str(x) for x in a)
        print(line, flush=True)
        if self.state_dir:
            os.makedirs(self.state_dir, exist_ok=True)
            with open(os.path.join(self.state_dir, "recorder.log"), "a", encoding="utf-8") as f:
                f.write(line + "\n")

    # ---- one page
    def visit(self, pid):
        p = self.pages[pid]
        self.stats["req"] += 1
        try:
            status, text, etag = http_get(p["url"], p["etag"])
        except Blocked:
            raise
        except Exception as e:
            self.stats["err"] += 1
            p["due"] = time.time() + 120
            p["failed"] = p.get("failed", 0) + 1
            if self.stats["err"] <= 20 or self.stats["err"] % 50 == 0:
                self.log("FETCH PROBLEM", p["name"], str(e)[:120])
            return
        p["failed"] = 0
        cls = p["cls"]
        period, slow = SCHEDULE[cls][1], SCHEDULE[cls][2]
        if status == 404:
            self.stats["404"] += 1
            p["n404"] = p.get("n404", 0) + 1
            if p["kind"] != "ref" and not self.open[p["kind"]]:
                p["due"] = time.time() + 60                     # a sentinel: look again in a minute
            else:                                               # the kind is open but this page is not there (yet): back off
                p["due"] = time.time() + min(1800, (120 if cls != "village" else 600) * 2 ** min(4, p["n404"] - 1))
            return
        p["n404"] = 0
        if p["kind"] != "ref" and not self.open[p["kind"]]:
            self.open_kind(p["kind"])
        if status == 304:
            self.stats["same"] += 1
        else:
            self.stats["ok"] += 1
            self.raw_buf.append({"url": p["url"], "at": now().isoformat(timespec="seconds"), "html": text})
            if p["kind"] == "ref":
                accepted = self._take_ref(p, text)
            else:
                accepted = self._take_votes(p, text)
            if accepted:
                p["etag"] = etag                       # a rejected page is asked for again in full next time
            else:
                self.stats["rejected"] += 1
        finished = self._finished(p)
        p["due"] = time.time() + (slow if finished else period)
        if p["kind"] == "ref":
            self.ref_round["top" if cls == "ref_top" else "town"].add(p["key"])

    def open_kind(self, k):
        self.open[k] = True
        t = time.time()
        n = 0
        for pid, q in self.pages.items():
            if q["kind"] == k and not q.get("sentinel"):
                q["due"] = t + n * 0.001
                heapq.heappush(self.heaps.setdefault(SCHEDULE[q["cls"]][0], []), (q["due"], pid))
                n += 1
        self.log(f"count pages of {k} are published — {n + SENTINELS} pages scheduled")

    def _finished(self, p):
        if p["kind"] == "ref":
            d = self.ref.get(p["key"])
            return bool(d and d["electors"] and d["done_el"] >= d["electors"])
        row = self.rows[p["kind"]][p["idx"]]
        return bool(row and row[1] and row[0] >= row[1])

    def _take_ref(self, p, text):
        d = parse_ref(text)
        bad = check_ref(d)
        if bad:
            self.warn["ref"][p["key"]] = p["name"]
            self.log("REJECTED ref", p["name"], "; ".join(bad))
            return False
        self.warn["ref"].pop(p["key"], None)
        old = self.ref.get(p["key"])
        if old and (d["yes"] < old["yes"] or d["no"] < old["no"]):
            self.log("NOTE ref numbers went down", p["name"], old["yes"], old["no"], "->", d["yes"], d["no"])
        d.pop("title", None)
        self.ref[p["key"]] = d
        if d["ballots"] > 0 or d["done_el"] > 0:
            self.started["ref"] = True
        if p["cls"] == "ref_town":
            self.ref_round["town_fresh"] = True
        self.dirty.add("ref")
        return True

    def _take_votes(self, p, text):
        k, i = p["kind"], p["idx"]
        race = self.defs[k]["races"][i]
        parsed = parse_votes_page(text)
        votes, elected, problems = check_votes(parsed, race["c"])
        if problems:
            self.warn[k][i] = p["name"]
            if len(self.warn[k]) <= 12 or self.stats["rejected"] % 100 == 0:
                self.log("REJECTED", k, p["name"], "; ".join(problems)[:240])
            return False
        self.warn[k].pop(i, None)
        prev = self.rows[k][i]
        done = parsed["done"] if parsed["done"] is not None else (prev[0] if prev else 0)
        total = parsed["total"] if parsed["total"] is not None else (prev[1] if prev else 0)
        row = [done, total] + votes
        if prev and any(v < pv for v, pv in zip(votes, prev[2:])):
            self.log("NOTE votes went down", k, p["name"], prev[2:], "->", votes)
        if row != prev:
            self.rows[k][i] = row
            self.changes[k][str(i)] = row
            self.dirty.add(k)
        if elected != self.elected[k].get(i, []):
            if elected:
                self.elected[k][i] = elected
            else:
                self.elected[k].pop(i, None)
            self.dirty.add(k)
        if parsed["seats"] and self.seats[k].get(i) != parsed["seats"]:
            self.seats[k][i] = parsed["seats"]
            self.dirty.add(k)
        self.started[k] = True
        return True

    # ---- output
    def board_doc(self, k, stamp):
        d, rows = self.defs[k], self.rows[k]
        with_data = sum(1 for r in rows if r and sum(r[2:]) > 0)
        done = sum(1 for r in rows if r and r[1] and r[0] >= r[1])
        votes = sum(sum(r[2:]) for r in rows if r)
        status = "prior" if not self.started[k] else ("done" if done == len(rows) else "counting")
        tot = {"races": len(rows), "withData": with_data, "done": done, "votes": votes, "pages": sum(1 for r in rows if r)}
        h = self.hist[k]
        if self.started[k] and (not h or h[-1][1:] != [with_data, done, votes]):
            h.append([stamp.strftime("%H:%M"), with_data, done, votes])
        warn = []
        if self.warn[k]:
            names = list(self.warn[k].values())
            warn.append(f"有 {len(names)} 個{d['unit']}的頁面沒通過核對，暫時維持上一次的數字：" + "、".join(names[:6]) + ("…" if len(names) > 6 else ""))
        doc = {"type": k, "ver": d["ver"], "status": status, "updated": stamp.isoformat(timespec="seconds"), "tot": tot,
               "r": rows, "el": {str(i): v for i, v in sorted(self.elected[k].items())},
               "seats": {str(i): v for i, v in sorted(self.seats[k].items())}, "hist": h[-200:], "warn": warn}
        if self.simulated:
            doc["simulated"] = True
        return doc

    def ref_frame(self, stamp):
        """A frame is written when a full round of the nation + 22 county pages has been read."""
        top = [self.ref.get(u["key"]) for u in self.ref_top]
        if any(x is None for x in top) or not self.started["ref"]:
            return
        n = top[0]
        frame = {"ts": stamp.isoformat(timespec="seconds"),
                 "n": [n["done_el"], n["electors"], n["yes"], n["no"], n["valid"], n["invalid"], n["ballots"]],
                 "r": [[c["done_el"], c["electors"], c["yes"], c["no"]] for c in top[1:]]}
        if self.ref_round["town_fresh"] and all(self.ref.get(u["key"]) for u in self.ref_towns):
            cd = self.defs["council"]
            per = [[] for _ in cd["groups"]]
            for ti, t in enumerate(cd["towns"]):
                x = self.ref["T%d" % ti]
                per[t["g"]].append([x["yes"], x["no"]])
            frame["t"] = per
            self.ref_round["town_fresh"] = False
        last = self.ref_frames[-1] if self.ref_frames else None
        if last and last["n"] == frame["n"] and last["r"] == frame["r"] and "t" not in frame:
            return
        self.ref_frames.append(frame)
        if self.state_dir:
            with open(os.path.join(self.state_dir, "ref-frames.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.done_rounds = self.done_rounds + 1 if n["electors"] and n["done_el"] >= n["electors"] else 0
        self.dirty.add("ref")

    def ref_doc(self, stamp):
        cd = self.defs["council"]
        pos = {r["code"]: (r["lon"], r["lat"]) for r in self.base["races"]}
        n = self.ref.get("N")
        electors = n["electors"] if n else 0
        races = []
        for gi, g in enumerate(cd["groups"]):
            c = self.ref.get("C%d" % gi)
            lon, lat = pos[g["code"]]
            races.append({"code": g["code"], "name": g["name"], "kind": f"公投第 {REF_NO} 案", "lon": lon, "lat": lat,
                          "cands": [{"no": 1, "name": "同意", "party": "同意", "elected": False}, {"no": 2, "name": "不同意", "party": "不同意", "elected": False}],
                          "stations": c["electors"] if c else 0, "electors": c["electors"] if c else 0,
                          "towns": [{"code": t["d"], "name": t["name"], "lon": t["lon"], "lat": t["lat"]} for t in cd["towns"] if t["g"] == gi]})
        status = "prior" if not self.ref_frames else ("done" if self.done_rounds >= 3 else "counting")
        notes = ["票數是每隔幾分鐘向中選會計票資訊查詢網站取得的，取得時間寫在畫面上；不是官方網站，以中選會公告為準。",
                 "每一格時間軸都是當時實際取得的數字，沒有內插，也沒有預測。",
                 "光點是鄉鎮市區（368 個），位置是 2022 年該區各村里以票數加權的中心。",
                 "公投的開票進度用「已完成投票所的投票權人數」表示，因為中選會的公投頁面沒有列投票所數。"]
        if self.warn["ref"]:
            names = list(self.warn["ref"].values())
            notes.append(f"有 {len(names)} 個地區的頁面沒通過核對，暫時維持上一次的數字：" + "、".join(names[:6]) + ("…" if len(names) > 6 else ""))
        doc = {"id": "2026-ref", "kind": "ref", "title": f"2026 年全國性公民投票第 {REF_NO} 案", "date": "2026-11-28", "final": False,
               "status": status, "updated": stamp.isoformat(timespec="seconds"), "insets": self.base["insets"],
               "source": {"name": "中央選舉委員會 計票資訊查詢網站", "url": "https://vote.cec.gov.tw/", "license": "政府資料開放授權條款－第1版",
                          "map": "鄉鎮市區位置：2022 年該區各村里以票數加權的中心（村里界圖來自內政部國土測繪中心）"},
               "ref": {"no": REF_NO, "question": self.question or "", "electors": electors, "threshold": -(-electors // 4) if electors else 0,
                       "dataTime": n["time"] if n else None},
               "electedMarks": False, "notes": notes, "races": races,
               "frames": [{k: v for k, v in f.items()} for f in self.ref_frames]}
        if self.simulated:
            doc["simulated"] = True
        return doc

    def publish(self, force=False):
        stamp = now()
        if "ref" in self.kinds and len(self.ref_round["top"]) >= len(self.ref_top):
            self.ref_frame(stamp)
            self.ref_round["top"] = set()
        wrote = []
        if self.a.out:
            os.makedirs(self.a.out, exist_ok=True)
            for k in self.kinds:
                if not (force or k in self.dirty):
                    continue
                doc = self.ref_doc(stamp) if k == "ref" else self.board_doc(k, stamp)
                path = os.path.join(self.a.out, k + ".json")
                tmp = path + ".tmp"
                json.dump(doc, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
                os.replace(tmp, path)
                wrote.append(k)
        self.dirty -= set(wrote)
        self._save_state()
        s = self.stats
        parts = []
        for k in self.kinds:
            if k == "ref":
                n = self.ref.get("N")
                parts.append(f"ref {n['yes']}/{n['no']} ({len(self.ref_frames)} frames)" if n else "ref -")
            else:
                rows = self.rows[k]
                parts.append(f"{k} {sum(1 for r in rows if r)}/{len(rows)} done {sum(1 for r in rows if r and r[1] and r[0] >= r[1])}")
        self.log(f"publish [{','.join(wrote) or '-'}] | req {s['req']} ok {s['ok']} same {s['same']} 404 {s['404']} rejected {s['rejected']} err {s['err']} | " + " | ".join(parts))
        if wrote and self.a.push:
            self.git_push(f"live-all {stamp.strftime('%H:%M')}: " + ", ".join(wrote))
        return wrote

    def git_push(self, message):
        repo = self.a.push
        try:
            subprocess.run(["git", "-C", repo, "add", "-A", "."], check=True, capture_output=True, timeout=60)
            if subprocess.run(["git", "-C", repo, "diff", "--cached", "--quiet"], timeout=60).returncode == 0:
                return True
            subprocess.run(["git", "-C", repo, "commit", "-q", "-m", message], check=True, capture_output=True, timeout=60)
            p = subprocess.run(["git", "-C", repo, "push", "-q", "origin", "live-all"], capture_output=True, timeout=180)
            if p.returncode != 0:
                self.log("PUSH FAILED", p.stderr.decode("utf-8", "replace")[:200])
                return False
            return True
        except Exception as e:
            self.log("PUSH ERROR", str(e)[:200])
            return False

    # ---- main loop
    def fetch_question(self):
        if self.question or "ref" not in self.kinds:
            return
        try:
            status, text, _ = http_get(f"{self.a.base_ref}/F1/question.html")
            if status == 200:
                m = re.search(r'<div id="vote-table-content">(.*?)</div>', text, re.S)
                self.question = re.sub(r"\s+", "", cec._text(m.group(1))) if m else None
        except Exception as e:
            self.log("could not read the referendum question:", str(e)[:100])

    def run(self):
        a = self.a
        gap = 1.0 / a.rate
        self.fetch_question()
        self.log(f"recorder start: kinds {self.kinds}, pages {len(self.pages)}, rate <= {a.rate}/s, simulated={self.simulated}")
        heaps = self.heaps
        for pid, p in self.pages.items():
            if a.init and p["kind"] != "ref":      # --init: only the referendum pages exist before the count starts
                continue
            if p["kind"] != "ref" and not self.open[p["kind"]] and not p.get("sentinel"):
                continue                           # scheduled by open_kind() once the kind's pages exist
            heaps.setdefault(SCHEDULE[p["cls"]][0], []).append((p["due"], pid))
        for h in heaps.values():
            heapq.heapify(h)
        if not self.simulated and not a.init and now() < COUNT_START:
            self.log(f"waiting until {COUNT_START.strftime('%H:%M')} (polls close) before reading anything")
            while now() < COUNT_START:
                if self.state_dir and os.path.exists(os.path.join(self.state_dir, "STOP")):
                    self.log("STOP file found — leaving")
                    return
                time.sleep(min(20, max(0.5, (COUNT_START - now()).total_seconds())))
            t = time.time()
            for h in heaps.values():               # everything is due from now on, in its original order
                h[:] = [(t + i * 0.001, pid) for i, (_, pid) in enumerate(sorted(h))]
                heapq.heapify(h)
            self.log("polls are closed — starting")
        last_req, next_pub = 0.0, time.time() + (a.publish if not a.once else 1e12)
        try:
            while True:
                t = time.time()
                if self.state_dir and os.path.exists(os.path.join(self.state_dir, "STOP")):
                    self.log("STOP file found — leaving")
                    break
                if t >= next_pub:
                    self.publish()
                    next_pub = time.time() + a.publish
                    if "ref" in self.kinds and self.done_rounds >= 6 and all(self.board_done(k) for k in self.kinds if k != "ref"):
                        self.log("everything fully reported — recorder finished")
                        break
                pid = None
                for prio in sorted(heaps):
                    h = heaps[prio]
                    if h and (a.once or h[0][0] <= t):
                        pid = heapq.heappop(h)[1]
                        break
                if pid is None:
                    if a.once:
                        break
                    time.sleep(0.5)
                    continue
                wait = gap - (time.time() - last_req)
                if wait > 0:
                    time.sleep(wait)
                last_req = time.time()
                self.visit(pid)
                p = self.pages[pid]
                if not a.once or 0 < p.get("failed", 0) < 3:        # in --once mode a page that failed is tried again, up to 3 times
                    heapq.heappush(heaps[SCHEDULE[p["cls"]][0]], (p["due"], pid))
        except Blocked as e:
            self.blocked = str(e)
            self.log("BLOCKED —", e, "— stopping; not trying any other way in")
        except KeyboardInterrupt:
            self.log("interrupted")
        self.publish(force=True)

    def board_done(self, k):
        rows = self.rows[k]
        return all(r and r[1] and r[0] >= r[1] for r in rows)


def probe(a):
    kind, _, which = a.probe.partition(":")
    if kind == "url":                      # --probe url:ST/63000010000000000  -> any page of the local-election site, as parsed tables
        url = f"{a.base_local}/{which}.html"
        status, text, etag = http_get(url)
        print("URL", url, "HTTP", status, "bytes", len(text), "etag", etag)
        if status == 200:
            p = cec.parse_fragment(text)
            print("TITLE   ", p["title"])
            print("SUBTITLE", p["subtitle"])
            print("FOOTER  ", p["footer_left"], "|", p["footer_right"])
            for t in p["tables"]:
                print("HEADERS ", t["headers"])
                for row in t["rows"][:40]:
                    print("   ", row)
            if a.save:
                os.makedirs(a.save, exist_ok=True)
                open(os.path.join(a.save, which.replace("/", "_") + ".html"), "w", encoding="utf-8").write(text)
        return
    if kind == "ref":
        code = (which or "0" * 5).ljust(17, "0")
        url = f"{a.base_ref}/F1/{code}.html"
        status, text, etag = http_get(url)
        print("URL", url, "HTTP", status, "bytes", len(text), "etag", etag)
        if status == 200:
            d = parse_ref(text)
            print("PARSED", json.dumps(d, ensure_ascii=False))
            print("CHECK ", check_ref(d))
        return
    d = load_defs(a.defs, [kind])[kind]
    i = int(which or 0)
    race = d["races"][i]
    url = f"{a.base_local}/{race.get('p') or DEFAULT_PREFIX[kind]}/{race_code(d, race)}.html"
    status, text, etag = http_get(url)
    print("RACE", d["groups"][race["g"]]["name"], race["name"], "| official:", [(c[0], c[1]) for c in race["c"]])
    print("URL", url, "HTTP", status, "bytes", len(text), "etag", etag)
    if status != 200:
        return
    p = cec.parse_fragment(text)
    print("TITLE   ", p["title"])
    print("SUBTITLE", p["subtitle"])
    print("FOOTER  ", p["footer_left"], "|", p["footer_right"])
    for t in p["tables"]:
        print("HEADERS ", t["headers"])
        for row in t["rows"][:30]:
            print("   ", row)
    v = parse_votes_page(text)
    print("PARSED  ", json.dumps(v, ensure_ascii=False)[:1200] if v else None)
    print("CHECK   ", check_votes(v, race["c"]))
    if a.save:
        os.makedirs(a.save, exist_ok=True)
        open(os.path.join(a.save, url.rsplit("/", 2)[-2] + "_" + url.rsplit("/", 1)[-1]), "w", encoding="utf-8").write(text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--defs", required=True)
    ap.add_argument("--base", required=True, help="data/2022.json (county positions and the two map insets)")
    ap.add_argument("--state")
    ap.add_argument("--out")
    ap.add_argument("--push")
    ap.add_argument("--kinds", default="ref,council,township,rep,village")
    ap.add_argument("--rate", type=float, default=3.0, help="requests per second, at most")
    ap.add_argument("--publish", type=float, default=150, help="seconds between rewrites of the output files")
    ap.add_argument("--once", action="store_true", help="visit every page once, publish, stop")
    ap.add_argument("--init", action="store_true", help="before the count: read the referendum pages once, write every output file in its 'not started' state, stop")
    ap.add_argument("--speed", type=float, default=1.0, help="testing only: divide every waiting time by this")
    ap.add_argument("--probe")
    ap.add_argument("--save")
    ap.add_argument("--base-local", default=REAL_LOCAL)
    ap.add_argument("--base-ref", default=REAL_REF)
    a = ap.parse_args()
    if a.rate > 6 and (a.base_local == REAL_LOCAL or a.base_ref == REAL_REF):
        raise SystemExit("--rate above 6 requests a second is not polite to a public site")
    if a.probe:
        return probe(a)
    if a.init:
        a.once = True
    if a.speed != 1.0:
        if a.base_local == REAL_LOCAL or a.base_ref == REAL_REF:
            raise SystemExit("--speed is for local test servers only")
        for k, (prio, period, slow) in list(SCHEDULE.items()):
            SCHEDULE[k] = (prio, period / a.speed, slow / a.speed)
    Recorder(a).run()


if __name__ == "__main__":
    main()
