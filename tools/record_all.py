# -*- coding: utf-8 -*-
"""Record the 2026 count for everything that is not a mayoral race:
the national referendum (case 22), councils, township mayors, township representatives and village chiefs.
(The 22 mayoral races are recorded by tools/record_live.py.)

  python tools/record_all.py --defs data/2026 --base data/2022.json --state <dir> --out <dir> [--push <git dir>]
  python tools/record_all.py --defs data/2026 --base data/2022.json --probe council:0     # look at one page
  python tools/record_all.py --defs data/2026 --base data/2022.json --probe ref:63000

How it behaves
  * ONE request at a time, never faster than --rate per second (default 3), over one connection that is kept
    open. Every request is conditional (If-None-Match); on the night of the count that saved nothing, because
    the Commission rewrites every page once a minute.
  * Pages are revisited on a schedule: referendum totals every 5 minutes, councils and township mayors
    every 15, referendum townships and representatives every 30. The village-chief pages (more than seven
    thousand) are not swept one after another: every 15 minutes the 368 township overview pages are read,
    and only the villages whose valid votes have moved are fetched, those that show nothing yet first.
    A race that is fully counted is rarely revisited.
  * Every page is checked against the official candidate list before it is used. A page that fails keeps
    the previous good numbers; nothing is ever guessed or interpolated.
  * HTTP 403 / 429 stops the recorder (it does not try another way in).
  * Every --publish seconds the JSON files the web page reads are rewritten; with --push they are committed
    to the given checkout of the `live-all` branch and pushed.

Create a file named STOP in <state> to end the loop cleanly. State is saved, so a restart continues.
"""
import argparse, datetime, gzip, heapq, json, os, re, ssl, subprocess, sys, time
import html as _html
import http.client, urllib.error, urllib.parse, urllib.request

UA = "Mozilla/5.0 (compatible; open-data-reader)"      # the same agent string as tools/cec_live.py; no personal details

sys.stdout.reconfigure(encoding="utf-8")
TPE = datetime.timezone(datetime.timedelta(hours=8))
REAL_LOCAL = "https://vote.cec.gov.tw/2026-local/zh-TW"
REAL_REF = "https://vote.cec.gov.tw/2026-ref/zh-TW"
BOARD_KINDS = ("council", "township", "rep", "village")
DEFAULT_PREFIX = {"council": "T1", "township": "TD", "rep": "T4", "village": "TV"}
# (priority, seconds between visits while counting, seconds once the race is fully counted)
SCHEDULE = {"ref_top": (0, 300, 600), "township": (1, 900, 3600), "council": (1, 900, 3600),
            "ref_town": (2, 1800, 3600), "rep": (2, 1800, 5400), "village": (3, 1500, 7200),
            # 村里長選舉概況 (one page per township, 368 in all): it lists every village's valid votes, so the
            # recorder can tell which of the 7,776 village pages have new numbers and fetch those first.
            # (every 15 minutes: at the peak more villages change per round than can be fetched, so looking
            # more often would only lengthen the queue)
            "village_idx": (1, 900, 3600)}
HEARTBEAT = 420           # seconds: an output file is rewritten at least this often while its pages are being read
TRIGGER_PRIO = 2          # a village that shows nothing yet but has votes on its overview line is fetched at this priority
UPDATE_PRIO = 2.5         # a village that already shows numbers and has newer ones waiting: after the above, before the plain sweep
RETRY_AFTER = 75          # seconds before a village page that is still behind its overview line is asked for again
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


_CONN = {}        # (scheme, host) -> a connection that is kept open


def http_get(url, etag=None, timeout=12):
    """(status, text, etag). 200, 304 and 404 are normal answers; 403/429 raise Blocked; other trouble raises.
    One connection per host is kept open and reused: a new TLS handshake for every page costs the server more
    than the page itself, and made each request take longer than the pause between requests."""
    u = urllib.parse.urlsplit(url)
    key = (u.scheme, u.netloc)
    headers = {"User-Agent": UA, "Accept-Encoding": "identity", "Connection": "keep-alive"}
    if etag:
        headers["If-None-Match"] = etag
    path = u.path + ("?" + u.query if u.query else "")
    for attempt in (0, 1):
        conn = _CONN.get(key)
        if conn is None:
            conn = http.client.HTTPSConnection(u.netloc, timeout=timeout, context=_CTX) if u.scheme == "https" \
                else http.client.HTTPConnection(u.netloc, timeout=timeout)
            _CONN[key] = conn
        try:
            conn.request("GET", path, headers=headers)
            r = conn.getresponse()
            body = r.read()
            status, new_etag = r.status, r.getheader("ETag")
        except (http.client.HTTPException, OSError):
            conn.close()
            _CONN.pop(key, None)
            if attempt == 0:
                continue          # the server had closed the kept connection: open a new one and ask once more
            raise
        if status == 200:
            return 200, body.decode("utf-8", "replace"), new_etag
        if status in (304, 404):
            return status, "", etag
        if status in (403, 429):
            raise Blocked(f"HTTP {status} for {url}")
        raise RuntimeError(f"HTTP {status} for {url}")


# ---------------------------------------------------------------- parsing
# Self-contained on purpose: tools/cec_live.py belongs to the mayoral recorder and changes on its own schedule.

_TAG = re.compile(r"<[^>]+>")


def _text(s):
    return re.sub(r"\s+", " ", _html.unescape(_TAG.sub(" ", s))).strip()


def _num(s):
    s = (s or "").replace(",", "").replace("，", "").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return (float(m.group(0)) if "." in m.group(0) else int(m.group(0))) if m else None


def _col(headers, *keys):
    for i, h in enumerate(headers):
        if any(k in h for k in keys):
            return i
    return -1


def read_fragment(fragment):
    """One HTML fragment of the counting site -> {title, subtitle, head, foot, footer_left, footer_right, tables, text}.
    Each table = {headers: [text], rows: [[text]], raw: [[cell html]], attrs: [(tr attributes, [td attributes])]}.
    `head` is everything printed above the table (title, notices, 應選人數, 已送投票所數/總投票所數), `foot` everything below it."""
    def block(cls):
        m = re.search(r'<div[^>]*(?:id|class)="%s"[^>]*>(.*?)</div>\s*(?:</div>|<div)' % re.escape(cls), fragment, re.S)
        return _text(m.group(1)) if m else ""
    tables = []
    for tm in re.finditer(r"<table\b.*?</table>", fragment, re.S | re.I):
        t = tm.group(0)
        headers = [_text(h) for h in re.findall(r"<th\b[^>]*>(.*?)</th>", t, re.S | re.I)]
        rows, raw, attrs = [], [], []
        body = re.search(r"<tbody\b[^>]*>(.*?)</tbody>", t, re.S | re.I)
        for rm in re.finditer(r"<tr\b([^>]*)>(.*?)</tr>", body.group(1) if body else t, re.S | re.I):
            cells = re.findall(r"<td\b([^>]*)>(.*?)</td>", rm.group(2), re.S | re.I)
            if cells:
                raw.append([c[1] for c in cells])
                rows.append([_text(c[1]) for c in cells])
                attrs.append((rm.group(1).strip(), [c[0].strip() for c in cells]))
        tables.append({"headers": headers, "rows": rows, "raw": raw, "attrs": attrs})
    i, j = fragment.find("<table"), fragment.rfind("</table>")
    return {"title": block("vote-table-header-title"), "subtitle": block("vote-table-header-subtitle"),
            "footer_left": block("vote-table-footer-left"), "footer_right": block("vote-table-footer-right"),
            "head": _text(fragment[:i]) if i >= 0 else "", "foot": _text(fragment[j + 8:]) if j >= 0 else "",
            "tables": tables, "text": _text(fragment)}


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
    p = read_fragment(fragment)
    cells = _cells(p)
    out = {}
    for key, header in REF_FIELDS.items():
        if header not in cells:
            return None
        v = _num(cells[header])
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


COUNT_DAYS = {(11, 28), (11, 29), (11, 30)}


def stale(page_time):
    """True when a page's 資料更新時間 is not from the count. On 2026-11-28 the source site still served five
    village pages that were rehearsal leftovers (資料更新時間 11/13 17:31, made-up names and votes): a page is only
    used when its own time stamp says it was written during this count."""
    m = re.match(r"\s*(\d{1,2})/(\d{1,2})\b", page_time or "")
    return not m or (int(m.group(1)), int(m.group(2))) not in COUNT_DAYS


def find_time(text):
    m = re.search(r"資料(?:更新)?時間\s*[:：]?\s*(\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)", text) or \
        re.search(r"(\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)", text)
    return m.group(1) if m else None


# The real pages (seen 2026-11-28 16:00) say 「已送投票所數/總投票所數: 0/364」 above the table. Only labelled
# "a/b" forms are accepted: the page also carries 「本頁得票資料均為已完成投票所之累計資料」 and 「應選人數: 12」,
# which a looser pattern would happily read as progress.
PROGRESS_PATTERNS = (
    r"已送投票所數\s*[/／]\s*總投票所數\s*[:：]?\s*([\d,]+)\s*[/／]\s*([\d,]+)",
    r"已送\s*[/／]\s*應送\s*[:：]?\s*([\d,]+)\s*[/／]\s*([\d,]+)",
    r"投開票所數?[^\d]{0,24}([\d,]+)\s*[/／]\s*([\d,]+)",
    r"已開票所數?\s*[/／]\s*總票所數?\s*[:：]?\s*([\d,]+)\s*[/／]\s*([\d,]+)",
)
PARSER_VERSION = 3        # bump when the reader changes: saved ETags of count pages are dropped so every page is read again in full


def find_progress(parsed):
    """(done, total) polling stations: the labelled figure above the table, else a labelled table cell."""
    for text in (parsed.get("head", ""), parsed["text"]):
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
    done = next((_num(v) for h, v in cells.items() if re.search(r"已(送|開|完成).{0,6}(投開?票所|票所)", h) or h in ("已送", "已開票所數", "已完成投開票所數")), None)
    total = next((_num(v) for h, v in cells.items() if re.search(r"(應送|總|全部).{0,6}(投開?票所|票所)", h) or h in ("應送", "總票所數", "投開票所數")), None)
    if isinstance(done, int) and isinstance(total, int):
        return done, total
    for h, v in cells.items():
        if ("票所" in h or "已送" in h) and re.fullmatch(r"\s*[\d,]+\s*[/／]\s*[\d,]+\s*", v or ""):
            a, b = re.split(r"[/／]", v)
            return int(a.replace(",", "")), int(b.replace(",", ""))
    return None, None


def find_seats(parsed):
    for text in (parsed.get("head", ""), parsed["text"]):
        m = re.search(r"應選(?:出)?(?:名額|人數|席次)\s*[:：]?\s*(\d+)", text)
        if m:
            return int(m.group(1))
    return None


# Elected marks. At 16:00 on 2026-11-28 the count pages carry none (six columns: 號次 姓名 性別 得票數 得票率%
# 推薦之政黨), so how the Commission prints them was not known when this was written. The reader therefore
#   (1) never lets a mark break the roster check: symbols are taken off the name before it is compared;
#   (2) calls a candidate elected only when the page itself says so: a column whose header says 當選, a legend
#       printed on the page that explains the symbol, an image whose alt/title says 當選, the word 當選 next to
#       the name, or one of the usual symbols;
#   (3) reports everything it does not understand (`unknown`) instead of guessing.
MARK_CHARS = "◎＊*★☆○●◯▲△※!！?？#＃✓✔√"
USUAL_ELECTED = "◎＊*★"
_MARKS = re.compile("[" + re.escape(MARK_CHARS) + "]")
_NOT_ELECTED = ("未當選", "落選", "同票", "抽籤")
_PLAIN_TD = ("", 'class="numeric"', 'class="numeric percentage"')
_WORD = re.compile(r"[（(\[【]?\s*(?:自然|婦女保障|婦女)?當選\s*[）)\]】]?")


def find_legend(text):
    """{symbol: meaning} from a legend such as 「◎:當選 ▲:婦女保障當選」 printed above or below the table."""
    out = {}
    for m in re.finditer("([" + re.escape(MARK_CHARS) + r"])\s*(?:[:：=﹦]|表示|代表|為|係)?\s*([^\s" + re.escape(MARK_CHARS) + r"、，,;；。()（）:：]{2,14})", text):
        out.setdefault(m.group(1), m.group(2))
    return out


def _says_elected(s):
    return "當選" in s and not any(w in s for w in _NOT_ELECTED)


def _row_marks(cells, raw, attrs, i_no, i_name, mark_cols, legend):
    """One candidate row -> (name without marks, elected?, marks seen [(where, what)], marks not understood [str])."""
    name = cells[i_name] if i_name < len(cells) else ""
    marks, unknown, elected = [], [], False

    def symbol(sym, where):
        nonlocal elected
        marks.append((where, sym))
        meaning = legend.get(sym)
        if meaning is not None:
            if _says_elected(meaning):
                elected = True
            else:
                unknown.append(f"{sym}={meaning}")
        elif sym in USUAL_ELECTED:
            elected = True
        else:
            unknown.append(f"{where}:{sym}")

    for j, where in ((i_no, "號次"), (i_name, "姓名")):
        if 0 <= j < len(cells):
            for sym in _MARKS.findall(cells[j]):
                symbol(sym, where)
    w = _WORD.search(name)
    if w:
        before = name[max(0, w.start() - 1):w.start()]
        marks.append(("姓名", w.group(0).strip()))
        if before not in ("未",):
            elected = True
        name = name[:w.start()] + name[w.end():]
    name = _MARKS.sub("", name).strip()
    for j, header in mark_cols:
        text = cells[j].strip() if j < len(cells) else ""
        if not text or text in ("-", "－", "否", "0"):
            continue
        if len(text) == 1 and text in MARK_CHARS:
            if "當選" in header and text not in legend and text not in "?？":
                marks.append((header, text))
                elected = True                      # the column itself is the Commission's elected mark
            else:
                symbol(text, header)
        else:
            marks.append((header, text))
            if _says_elected(text) or ("當選" in header and not any(x in text for x in _NOT_ELECTED)):
                elected = True
            else:
                unknown.append(f"{header}:{text}")
    elected_cols = {j for j, header in mark_cols if "當選" in header}
    for j, c in enumerate(raw):
        for im in re.finditer(r"<img\b[^>]*>", c, re.I):
            bits = [x.group(1) for x in (re.search(r'%s="([^"]*)"' % a, im.group(0), re.I) for a in ("alt", "title", "src")) if x and x.group(1)]
            what = "|".join(bits)
            marks.append(("img", what))
            if any(_says_elected(b) for b in bits) or re.search(r"elect|winner", what, re.I) or \
                    (j in elected_cols and not any(x in what for x in _NOT_ELECTED)):
                elected = True
            else:
                unknown.append("img:" + what)
        inner = [t for t in re.findall(r"<([a-zA-Z][a-zA-Z0-9]*)\b[^>]*>", c) if t.lower() not in ("img", "br")]
        if inner:
            unknown.append("tag:" + ",".join(sorted(set(inner))))
    tr, tds = attrs
    odd = [a for a in tds if a not in _PLAIN_TD]
    if tr or odd:
        unknown.append("attr:" + (tr or "") + "|" + ",".join(sorted(set(odd))))
    return name, elected, marks, unknown


def parse_votes_page(fragment):
    """候選人得票數 page -> {cands:[{no,name,votes,elected}], done, total, seats, time, title, headers, marks, unknown, legend} or None.
    Header-driven: it looks for columns by name, not by position."""
    p = read_fragment(fragment)
    legend = find_legend(p["head"] + " " + p["foot"])
    for t in p["tables"]:
        h = t["headers"]
        i_no, i_name, i_votes = _col(h, "號次"), _col(h, "姓名"), _col(h, "得票數", "票數")
        if min(i_no, i_name, i_votes) < 0:
            continue
        mark_cols = [(j, x) for j, x in enumerate(h) if ("當選" in x or "註記" in x) and j not in (i_no, i_name, i_votes)]
        cands, marks, unknown = [], [], []
        for r, raw, attrs in zip(t["rows"], t["raw"], t["attrs"]):
            if len(r) <= max(i_no, i_votes) or _num(r[i_no]) is None:
                continue
            votes = _num(r[i_votes])
            name, elected, m, u = _row_marks(r, raw, attrs, i_no, i_name, mark_cols, legend)
            marks += [x for x in m if x not in marks]
            unknown += [x for x in u if x not in unknown]
            cands.append({"no": int(_num(r[i_no])), "name": name, "votes": int(votes) if isinstance(votes, int) else 0, "elected": elected})
        if cands:
            done, total = find_progress(p)
            return {"cands": cands, "done": done, "total": total, "seats": find_seats(p), "headers": h,
                    "marks": marks, "unknown": unknown, "legend": legend, "foot": p["foot"],
                    "time": find_time(p["footer_right"] + " " + p["footer_left"] + " " + p["foot"]), "title": p["title"]}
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
        if c[1] and re.sub(r"\s+", "", _MARKS.sub("", g["name"])) != re.sub(r"\s+", "", _MARKS.sub("", c[1])):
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
        self.format_seen = {}
        self._held = set()         # kinds whose elected marks are being held back (logged once)
        self._final_probe_at = 0.0
        self.final_seen = False    # the Commission's site has moved on to its "final" stage
        self.reads = {}            # kind -> pages read since that kind's output file was last written
        self.written_at = {}       # kind -> when its output file was last written
        self._saved_at = 0.0       # when the state file was last written in full
        self._push = None          # the upload that is running in the background, if any
        self.unpushed = False      # a commit that has not been handed to an upload yet
        self.vmap = {}             # town index -> {village name: race index}
        self.vseen = {}            # race index -> [ballots, valid votes] last read on the township's overview page
        self.stats = {"req": 0, "ok": 0, "same": 0, "404": 0, "rejected": 0, "err": 0, "trig": 0, "retry": 0, "behind": 0}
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
            if k == "village" and not self.a.no_overview:
                for r_i, r in enumerate(d["races"]):
                    self.vmap.setdefault(r["t"][0], {})[re.sub(r"\s+", "", r["name"])] = r_i
                for ti in sorted(self.vmap):
                    t = d["towns"][ti]
                    code = d["groups"][t["g"]]["code"]
                    self.pages[f"vidx:{ti}"] = {"cls": "village_idx", "kind": "village", "town": ti, "n404": 0, "etag": None,
                                                "url": f"{self.a.base_local}/SV/{code}00{t['d']}0000000.html",
                                                "due": t0 + 5 + ti * 0.001, "name": d["groups"][t["g"]]["name"] + t["name"] + "村里長選舉概況"}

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
        if s.get("simulated") != self.simulated:
            self.log("saved state belongs to another source — starting fresh")
            return
        # a kind whose definition file changed starts again from nothing (its race numbers no longer mean the same races)
        saved_vers = s.get("vers") or {}
        keep = {k for k, d in self.defs.items() if saved_vers.get(k) == d["ver"]} | {"ref"}
        dropped = sorted(k for k in self.defs if k not in keep)
        if dropped:
            self.log("the definition file changed for", dropped, "— starting again from nothing for", dropped)
        same_reader = s.get("parser") == PARSER_VERSION
        for pid, saved in s["pages"].items():
            if pid in self.pages and self.pages[pid]["kind"] in keep and (same_reader or self.pages[pid]["kind"] == "ref"):
                self.pages[pid]["etag"] = saved
        if not same_reader:
            self.log("the page reader changed since the state was saved — every count page will be read again in full")
        elif s.get("due"):                      # keep each page's own timetable, so a restart does not ask for everything at once
            for pid, due in s["due"].items():
                if pid in self.pages and self.pages[pid]["kind"] in keep:
                    self.pages[pid]["due"] = float(due)
        else:                                   # a state file from before timetables were saved: pages already read come due a quarter period from now
            n = {}
            for pid, p in self.pages.items():
                if p["etag"] and p["cls"] != "ref_top":
                    n[p["cls"]] = n.get(p["cls"], 0) + 1
                    p["due"] = time.time() + SCHEDULE[p["cls"]][1] * 0.25 + n[p["cls"]] * 0.4
        self.rows.update({k: v for k, v in s["rows"].items() if k in self.rows and k in keep and len(v) == len(self.rows[k])})
        self.elected.update({k: {int(i): v for i, v in e.items()} for k, e in s["elected"].items() if k in self.elected and k in keep})
        self.seats.update({k: {int(i): v for i, v in e.items()} for k, e in s["seats"].items() if k in self.seats and k in keep})
        self.hist.update({k: v for k, v in s["hist"].items() if k in self.hist and k in keep})
        self.started.update({k: v for k, v in s["started"].items() if k in keep})
        self.ref = s["ref"]
        self.question = s.get("question")
        self.vseen = {int(i): v for i, v in (s.get("vseen") or {}).items()} if "village" in keep else {}
        fp = os.path.join(self.state_dir, "ref-frames.jsonl")
        if os.path.exists(fp):
            self.ref_frames = [json.loads(l) for l in open(fp, encoding="utf-8") if l.strip()]
        self.log(f"state restored: ref pages {len(self.ref)}, ref frames {len(self.ref_frames)}, " +
                 ", ".join(f"{k} {sum(1 for r in v if r)}/{len(v)}" for k, v in self.rows.items()))

    def _save_state(self, full=True):
        if not self.state_dir:
            return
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
        if not full and time.time() - self._saved_at < 280:
            return                              # the big state file is written every five minutes or so, and always on the way out
        self._saved_at = time.time()
        s = {"vers": {k: d["ver"] for k, d in self.defs.items()}, "simulated": self.simulated, "parser": PARSER_VERSION,
             "pages": {pid: p["etag"] for pid, p in self.pages.items() if p["etag"]},
             "due": {pid: round(p["due"], 1) for pid, p in self.pages.items()},
             "rows": self.rows, "elected": self.elected, "seats": self.seats, "hist": self.hist,
             "started": self.started, "ref": self.ref, "question": self.question, "vseen": self.vseen}
        tmp = self._state_path() + ".tmp"
        json.dump(s, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, self._state_path())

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
            if p.get("hot"):
                p["prio_next"] = p.get("trig_prio", TRIGGER_PRIO)      # a page being chased stays ahead of the sweep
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
            p.pop("hot", None)
            return
        p["n404"] = 0
        self.reads[p["kind"]] = self.reads.get(p["kind"], 0) + 1
        if p["kind"] != "ref" and not self.open[p["kind"]]:
            self.open_kind(p["kind"])
        if status == 304:
            self.stats["same"] += 1
        else:
            self.stats["ok"] += 1
            self.raw_buf.append({"url": p["url"], "at": now().isoformat(timespec="seconds"), "html": text})
            if p["kind"] == "ref":
                accepted = self._take_ref(p, text)
            elif cls == "village_idx":
                accepted = self._take_overview(p, text)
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
        elif cls == "village":
            self._village_followup(p)
        elif cls == "village_idx":
            self._chase(p["town"])                 # also when the overview page itself has not changed (304)

    def _chase(self, town):
        """Every village of this township whose count page is behind its overview line is fetched ahead of the sweep."""
        t, n = time.time(), 0
        for idx in self.vmap.get(town, {}).values():
            want = self.vseen.get(idx)
            if not want:
                continue
            row = self.rows["village"][idx]
            if want[1] <= (sum(row[2:]) if row else 0):
                continue
            q = self.pages[f"village:{idx}"]
            if q.get("hot") or q.get("behind"):
                continue                           # already on its way, or tried four times for this very line
            # a village that shows nothing yet goes before one whose numbers only need bringing up to date:
            # at the peak there are more changed villages than requests, and a light that comes on matters more
            prio = TRIGGER_PRIO if not (row and sum(row[2:]) > 0) else UPDATE_PRIO
            q["hot"] = True
            q["trig_prio"] = prio
            q["due"] = t + n * 0.001
            heapq.heappush(self.heaps.setdefault(prio, []), (q["due"], f"village:{idx}"))
            n += 1
        self.stats["trig"] += n
        return n

    def _take_overview(self, p, text):
        """村里長選舉概況 of one township: remembers every village's valid votes; _chase() then fetches the count
        pages that are behind (instead of leaving them to the slow sweep)."""
        fr = read_fragment(text)
        table = next((t for t in fr["tables"] if min(_col(t["headers"], "行政區"), _col(t["headers"], "投票數"), _col(t["headers"], "有效票數")) >= 0), None)
        if table is None:
            if self.stats["rejected"] < 12:
                self.log("REJECTED overview", p["name"], "no table with 行政區／投票數／有效票數", p["url"])
            return False
        if not self.simulated and stale(find_time(fr["foot"])):
            if self.stats["rejected"] < 12:
                self.log("REJECTED overview", p["name"], "its time stamp is not from this count:", fr["foot"][:60], p["url"])
            return False
        h = table["headers"]
        i_name, i_ball, i_valid = _col(h, "行政區"), _col(h, "投票數"), _col(h, "有效票數")
        names = self.vmap.get(p["town"], {})
        matched, strangers = 0, []
        for r in table["rows"]:
            if len(r) <= max(i_name, i_ball, i_valid):
                continue
            idx = names.get(re.sub(r"\s+", "", r[i_name]))
            b, v = _num(r[i_ball]), _num(r[i_valid])
            if idx is None:
                strangers.append(r[i_name])
                continue
            if not isinstance(b, int) or not isinstance(v, int) or v < 0 or b < v:
                continue
            matched += 1
            if self.vseen.get(idx) != [b, v]:
                self.vseen[idx] = [b, v]
                q = self.pages[f"village:{idx}"]
                q["tries"] = 0                     # a new line: the count page gets its four tries again
                q.pop("behind", None)
        if (strangers or matched < len(names)) and not p.get("noted"):
            p["noted"] = True
            if sum(1 for q in self.pages.values() if q.get("noted")) <= 15:
                self.log("NOTE overview", p["name"], f"matches {matched} of {len(names)} villages; names not in the roster: {strangers[:6]}", p["url"])
        return matched > 0

    def _village_followup(self, p):
        """A village page that is still behind its line on the township's overview page is asked for again soon."""
        want = self.vseen.get(p["idx"])
        row = self.rows["village"][p["idx"]]
        have = sum(row[2:]) if row else 0
        if want and want[1] > have:
            if p.get("tries", 0) < 4:
                p["tries"] = p.get("tries", 0) + 1
                p["due"] = time.time() + RETRY_AFTER
                p["prio_next"] = p.get("trig_prio", TRIGGER_PRIO)
                p["hot"] = True
                self.stats["retry"] += 1
                return
            p.pop("hot", None)
            if not p.get("behind"):
                p["behind"] = True
                self.stats["behind"] += 1
                if self.stats["behind"] <= 10:
                    self.log("NOTE village page still behind its overview line after 4 tries:", p["name"], "overview valid", want[1], "page", have, p["url"])
            return
        p["tries"] = 0
        p.pop("behind", None)
        p.pop("hot", None)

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
        if p["cls"] == "village_idx":
            rows = self.rows["village"]
            return all(rows[i] and rows[i][1] and rows[i][0] >= rows[i][1] for i in self.vmap[p["town"]].values())
        if p["kind"] == "ref":
            d = self.ref.get(p["key"])
            return bool(d and d["electors"] and d["done_el"] >= d["electors"])
        row = self.rows[p["kind"]][p["idx"]]
        return bool(row and row[1] and row[0] >= row[1])

    def _take_ref(self, p, text):
        d = parse_ref(text)
        bad = check_ref(d)
        if not bad and not self.simulated and stale(d["time"]):
            bad = [f"資料更新時間 {d['time']!r} is not from this count"]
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
        if not problems and not self.simulated and stale(parsed["time"]):
            problems = [f"資料更新時間 {parsed['time']!r} is not from this count (a rehearsal leftover?)"]
        if problems:
            self.warn[k][i] = p["name"]
            if len(self.warn[k]) <= 12 or self.stats["rejected"] % 100 == 0:
                self.log("REJECTED", k, p["name"], "; ".join(problems)[:240])
            return False
        self.warn[k].pop(i, None)
        # format watch: anything the pages start to carry that was not there at 16:00 is written to the log once
        seen = self.format_seen.setdefault(k, {"headers": set(), "unknown": set(), "marks": 0, "legend": set()})
        if tuple(parsed["headers"]) not in seen["headers"]:
            seen["headers"].add(tuple(parsed["headers"]))
            self.log("HEADERS", k, parsed["headers"], p["url"])
        if parsed["legend"] and str(parsed["legend"]) not in seen["legend"]:
            seen["legend"].add(str(parsed["legend"]))
            self.log("LEGEND", k, parsed["legend"], "|", parsed["foot"][:160], p["url"])
        if parsed["marks"] and seen["marks"] < 6:
            seen["marks"] += 1
            self.log("MARK SEEN", k, p["name"], parsed["marks"], "-> elected", [race["c"][x][1] for x in elected], p["url"])
        for u in parsed["unknown"]:
            if u not in seen["unknown"] and len(seen["unknown"]) < 40:
                seen["unknown"].add(u)
                self.log("UNKNOWN MARK", k, p["name"], repr(u), p["url"])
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
        # Elected marks are recorded as soon as the pages carry them, but they only go out once a person has looked
        # at the real pages and agreed with how they were read (a file named MARKS-VERIFIED in the state directory).
        # On the night of the count no page carried a mark, so the reader's rules for them were written blind;
        # a misread mark would put the word 當選 next to the wrong name with nobody watching.
        marks_ok = self.simulated or (bool(self.state_dir) and os.path.exists(os.path.join(self.state_dir, "MARKS-VERIFIED")))
        if self.elected[k] and not marks_ok and k not in self._held:
            self._held.add(k)
            self.log(f"elected marks for {k} are recorded but held back ({len(self.elected[k])} races) — create MARKS-VERIFIED in the state directory after checking them")
        doc = {"type": k, "ver": d["ver"], "status": status, "updated": stamp.isoformat(timespec="seconds"), "tot": tot,
               "r": rows, "el": {str(i): v for i, v in sorted(self.elected[k].items())} if marks_ok else {},
               "seats": {str(i): v for i, v in sorted(self.seats[k].items())}, "hist": h[-200:], "warn": warn}
        if self.simulated:
            doc["simulated"] = True
        return doc

    def ref_frame(self, stamp):
        """A frame is written when a full round of the nation + 22 county pages has been read."""
        top = [self.ref.get(u["key"]) for u in self.ref_top]
        if any(x is None for x in top):
            return
        if not self.started["ref"] and (self.simulated or now() < COUNT_START):
            return          # before the count there is no frame; after 16:00 an all-zero frame is real information ("nothing reported yet")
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
            if per != next((f["t"] for f in reversed(self.ref_frames) if "t" in f), None):
                frame["t"] = per               # the page carries the latest township numbers forward, so an unchanged set is not repeated
            self.ref_round["town_fresh"] = False
        # rounds in a row in which every polling station had reported; counted before the "nothing changed" exit
        # below, because once the count is complete nothing changes any more and that is exactly the case to count
        self.done_rounds = self.done_rounds + 1 if n["electors"] and n["done_el"] >= n["electors"] else 0
        if self.done_rounds == 3:
            self.dirty.add("ref")              # the status in the output file turns to "done"
        last = self.ref_frames[-1] if self.ref_frames else None
        if last and last["n"] == frame["n"] and last["r"] == frame["r"] and "t" not in frame:
            return
        self.ref_frames.append(frame)
        if self.state_dir:
            with open(os.path.join(self.state_dir, "ref-frames.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n")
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

    def _probe_final(self):
        """The site has three stages (prior, count, final). The pages about elected candidates (當選人分析, e.g.
        AT/<county>…) do not exist during the count; when one answers, the final stage has begun and the count
        pages may start to carry elected marks. Asked for once every ten minutes; written to the log once."""
        if self.simulated or self.final_seen or time.time() - self._final_probe_at < 600:
            return
        self._final_probe_at = time.time()
        url = f"{self.a.base_local}/AT/63000000000000000.html"
        try:
            status, text, _ = http_get(url)
        except Blocked:
            raise
        except Exception:
            return
        if status == 200:
            self.final_seen = True
            self.raw_buf.append({"url": url, "at": now().isoformat(timespec="seconds"), "html": text})
            self.log("FINAL STAGE — the elected-candidates pages are published (", url, "); look at the count pages for elected marks")

    def publish(self, force=False, final=False):
        stamp = now()
        if not final:
            self._probe_final()
        if "ref" in self.kinds and len(self.ref_round["top"]) >= len(self.ref_top):
            self.ref_frame(stamp)
            self.ref_round["top"] = set()
        wrote = []
        if self.a.out:
            os.makedirs(self.a.out, exist_ok=True)
            for k in self.kinds:
                # Also rewritten when nothing changed, provided the recorder has read pages of the kind since the
                # last write: the page warns "no update since HH:MM" when `updated` gets old, and numbers that
                # simply have not moved must not look like a recorder that has stopped.
                alive = self.reads.get(k, 0) > 0 and time.time() - self.written_at.get(k, 0) >= HEARTBEAT
                if not (force or k in self.dirty or alive):
                    continue
                doc = self.ref_doc(stamp) if k == "ref" else self.board_doc(k, stamp)
                path = os.path.join(self.a.out, k + ".json")
                tmp = path + ".tmp"
                json.dump(doc, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
                os.replace(tmp, path)
                wrote.append(k)
                self.written_at[k] = time.time()
                self.reads[k] = 0
        self.dirty -= set(wrote)
        self._save_state(full=force or final)
        s = self.stats
        parts = []
        for k in self.kinds:
            if k == "ref":
                n = self.ref.get("N")
                parts.append(f"ref {n['yes']}/{n['no']} ({len(self.ref_frames)} frames)" if n else "ref -")
            else:
                rows = self.rows[k]
                parts.append(f"{k} {sum(1 for r in rows if r)}/{len(rows)} done {sum(1 for r in rows if r and r[1] and r[0] >= r[1])}")
        self.log(f"publish [{','.join(wrote) or '-'}] | req {s['req']} ok {s['ok']} same {s['same']} 404 {s['404']} rejected {s['rejected']} err {s['err']} trig {s['trig']} retry {s['retry']} behind {s['behind']} | " + " | ".join(parts))
        if self.a.push and (wrote or self.unpushed or self._push is not None):
            self.git_push(f"live-all {stamp.strftime('%H:%M')}: " + (", ".join(wrote) or "upload"), wait=final)
        return wrote

    def git_push(self, message, wait=False):
        """Commit the output files, then upload them in the background: an upload can take a minute or two on a
        busy evening, and the recorder reads one page at a time, so it must not stand still for that long."""
        repo = self.a.push
        try:
            subprocess.run(["git", "-C", repo, "add", "-A", "."], check=True, capture_output=True, timeout=120)
            if subprocess.run(["git", "-C", repo, "diff", "--cached", "--quiet"], timeout=120).returncode != 0:
                subprocess.run(["git", "-C", repo, "commit", "-q", "-m", message], check=True, capture_output=True, timeout=120)
                self.unpushed = True
            prev = self._push
            if prev is not None:
                if prev.poll() is None:
                    if not wait:
                        return True                # still uploading: this commit goes out with the next upload
                    prev.wait(timeout=300)
                if prev.returncode not in (0, None):
                    self.log("PUSH FAILED (exit %s) — the next upload carries these files too" % prev.returncode)
                    self.unpushed = True
                self._push = None
            if self.unpushed:
                err = open(os.path.join(self.state_dir, "push-errors.log"), "ab") if self.state_dir else subprocess.DEVNULL
                self._push = subprocess.Popen(["git", "-C", repo, "push", "-q", "origin", "live-all"], stdout=subprocess.DEVNULL, stderr=err)
                if self.state_dir:
                    err.close()                    # the child keeps its own handle; what git complains about ends up in the file
                self.unpushed = False
                if wait:
                    self._push.wait(timeout=300)
                    if self._push.returncode != 0:
                        self.log("PUSH FAILED (exit %s)" % self._push.returncode)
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
                self.question = re.sub(r"\s+", "", _text(m.group(1))) if m else None
        except Exception as e:
            self.log("could not read the referendum question:", str(e)[:100])

    def _spread(self):
        """Pages of one class that have bunched up (they were all first read in one go, or a restart found them
        all overdue) are spread evenly over that class's period: the load on the source site stays even, and
        the classes that share a priority no longer shut each other out for minutes at a time."""
        t, moved = time.time(), []
        for cls in ("council", "township", "rep", "ref_town", "village_idx"):
            ps = sorted((p for p in self.pages.values() if p["cls"] == cls and (p["kind"] == "ref" or self.open.get(p["kind"]))), key=lambda p: p["due"])
            period = SCHEDULE[cls][1]
            if len(ps) < 10:
                continue
            for i, p in enumerate(ps):          # in the order they were due, so each page keeps roughly its own turn
                p["due"] = t + period * i / len(ps)
            moved.append(f"{cls} {len(ps)}")
        if moved:
            self.log("spread over their periods:", ", ".join(moved))

    def run(self):
        a = self.a
        gap = 1.0 / a.rate
        self.fetch_question()
        self.log(f"recorder start: kinds {self.kinds}, pages {len(self.pages)}, rate <= {a.rate}/s, simulated={self.simulated}")
        if not a.once:
            self._spread()
        heaps = self.heaps
        for pid, p in self.pages.items():
            if a.init and p["kind"] != "ref":      # --init: only the referendum pages exist before the count starts
                continue
            if p["kind"] != "ref" and not self.open[p["kind"]] and not p.get("sentinel"):
                continue                           # scheduled by open_kind() once the kind's pages exist
            # the few sentinel pages of a kind that is not open yet go first, so a restart does not delay that kind
            prio = 0 if (p["kind"] != "ref" and not self.open[p["kind"]]) else SCHEDULE[p["cls"]][0]
            heaps.setdefault(prio, []).append((p["due"], pid))
        for prio in {v[0] for v in SCHEDULE.values()} | {TRIGGER_PRIO, UPDATE_PRIO}:
            heaps.setdefault(prio, [])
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
                for due, pid in h:
                    self.pages[pid]["due"] = due
                heapq.heapify(h)
            self.log("polls are closed — starting")
        if self.vseen and self.open.get("village"):
            n = sum(self._chase(town) for town in self.vmap)
            if n:
                self.log(f"{n} village pages are behind their overview line — they are fetched ahead of the sweep")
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
                    while h and (a.once or h[0][0] <= t):
                        due, cand = heapq.heappop(h)
                        if due == self.pages[cand]["due"]:      # an entry whose page has been rescheduled since is dropped
                            pid = cand
                            break
                    if pid is not None:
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
                    heapq.heappush(heaps[p.pop("prio_next", SCHEDULE[p["cls"]][0])], (p["due"], pid))
        except Blocked as e:
            self.blocked = str(e)
            self.log("BLOCKED —", e, "— stopping; not trying any other way in")
        except KeyboardInterrupt:
            self.log("interrupted")
        self.publish(force=True, final=True)

    def board_done(self, k):
        rows = self.rows[k]
        return all(r and r[1] and r[0] >= r[1] for r in rows)


def probe(a):
    kind, _, which = a.probe.partition(":")
    if kind != "ref" and a.base_local == REAL_LOCAL and now() < COUNT_START:
        raise SystemExit("polls are still open — count pages are not read before 16:00")
    if kind == "url":                      # --probe url:ST/63000010000000000  -> any page of the local-election site, as parsed tables
        url = f"{a.base_local}/{which}.html"
        status, text, etag = http_get(url)
        print("URL", url, "HTTP", status, "bytes", len(text), "etag", etag)
        if status == 200:
            p = read_fragment(text)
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
    p = read_fragment(text)
    print("TITLE   ", p["title"])
    print("SUBTITLE", p["subtitle"])
    print("FOOTER  ", p["footer_left"], "|", p["footer_right"])
    for t in p["tables"]:
        print("HEADERS ", t["headers"])
        for row in t["rows"][:30]:
            print("   ", row)
    print("HEAD    ", p["head"])
    print("FOOT    ", p["foot"])
    v = parse_votes_page(text)
    print("PARSED  ", json.dumps(v, ensure_ascii=False)[:1200] if v else None)
    if v:
        print("PROGRESS", v["done"], "/", v["total"], "| SEATS", v["seats"], "| TIME", v["time"], "| MARKS", v["marks"], "| UNKNOWN", v["unknown"], "| LEGEND", v["legend"])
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
    ap.add_argument("--no-overview", action="store_true", help="do not read the 村里長選舉概況 pages; village pages are then only swept one after another")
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
        globals()["RETRY_AFTER"] = RETRY_AFTER / a.speed
    Recorder(a).run()


if __name__ == "__main__":
    main()
