# -*- coding: utf-8 -*-
"""Helpers for reading the Central Election Commission counting site (https://vote.cec.gov.tw/).

The site publishes HTML fragments addressed by area codes (found by reading the site's own
definition tree). Data licence: 政府資料開放授權條款－第1版 (see the Commission's 網站資料開放宣言).
This module only READS public pages, slowly; it never logs in and never sends anything.

Page address:  <base>/<prefix>/<c:5><y:2><d:3><v:3><b:4>.html
  prefix  TC = 縣市長 候選人得票數,  CC = 縣市長 候選人簡歷
  c county code, y constituency (00 for mayors), d district, v village, b polling station
"""
import html as _html
import http.client
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://vote.cec.gov.tw/2026-local/zh-TW"
TREE_URL = "https://vote.cec.gov.tw/2026-local/assets/def/tree-compiled.2026-local.min.json"
UA = "Mozilla/5.0 (compatible; open-data-reader)"

try:
    import certifi
    _CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:  # pragma: no cover
    _CTX = ssl.create_default_context()


_CONNS = {}   # one kept-alive HTTPS connection per host: no new TLS handshake for every page (kinder to the server)


def fetch(url, timeout=25, etag=None, retries=2):
    """GET a URL over a reused connection. Returns (status, text, etag).
    status 304 when unchanged, 404 when the page does not exist yet, 403 when refused (never retried)."""
    u = urllib.parse.urlsplit(url)
    path = u.path + ("?" + u.query if u.query else "")
    headers = {"User-Agent": UA, "Accept-Encoding": "identity", "Connection": "keep-alive"}
    if etag:
        headers["If-None-Match"] = etag
    last = None
    for attempt in range(retries + 1):
        conn = _CONNS.get(u.netloc)
        if conn is None:
            conn = _CONNS[u.netloc] = http.client.HTTPSConnection(u.netloc, timeout=timeout, context=_CTX)
        try:
            conn.request("GET", path, headers=headers)
            r = conn.getresponse()
            body = r.read()            # always drain, or the connection cannot be reused
            if r.status == 200:
                return 200, body.decode("utf-8", "replace"), r.getheader("ETag")
            if r.status in (304, 404, 403):
                return r.status, "", etag
            last = RuntimeError(f"HTTP {r.status}")
        except Exception as e:  # timeouts, resets, a connection the server closed
            last = e
        try:
            conn.close()
        except Exception:
            pass
        _CONNS.pop(u.netloc, None)
        if attempt < retries:
            time.sleep(0.5 if attempt == 0 else 2.0)
    raise RuntimeError(f"fetch failed: {url}: {last}")


def page_url(prefix, c, d="000", v="000", b="0000", y="00"):
    return f"{BASE}/{prefix}/{c}{y}{d}{v}{b}.html"


def areas_from_tree(tree):
    """[{code, name, towns:[{d, name, villages:[{v, name}]}]}] for the 22 counties, in the tree's own order."""
    out = []
    for key in tree["_AREAROOT"]["next"]:
        node = tree[key]
        county = {"code": node["serial"]["c"], "name": node["zh"], "towns": []}
        for tk in node["next"]:
            t = tree[tk]
            if not isinstance(t, list):
                continue
            town = {"d": t[1], "name": t[2], "villages": []}
            for vk in (t[4] if len(t) > 4 and isinstance(t[4], list) else []):
                v = tree.get(vk)
                if isinstance(v, list) and len(v) > 2:
                    town["villages"].append({"v": v[1], "name": v[2]})
            county["towns"].append(town)
        out.append(county)
    return out


_TAG = re.compile(r"<[^>]+>")


def _text(s):
    return re.sub(r"\s+", " ", _html.unescape(_TAG.sub(" ", s))).strip()


def parse_fragment(fragment):
    """Parse one HTML fragment into {title, subtitle, footer, tables:[{headers, rows}], text}.
    Header-driven and tolerant: it does not assume column positions."""
    def block(cls):
        m = re.search(r'<div[^>]*(?:id|class)="%s"[^>]*>(.*?)</div>\s*(?:</div>|<div)' % re.escape(cls), fragment, re.S)
        return _text(m.group(1)) if m else ""
    tables = []
    for tm in re.finditer(r"<table\b.*?</table>", fragment, re.S | re.I):
        t = tm.group(0)
        headers = [_text(h) for h in re.findall(r"<th\b[^>]*>(.*?)</th>", t, re.S | re.I)]
        rows = []
        body = re.search(r"<tbody\b[^>]*>(.*?)</tbody>", t, re.S | re.I)
        for rm in re.finditer(r"<tr\b[^>]*>(.*?)</tr>", body.group(1) if body else t, re.S | re.I):
            cells = [_text(c) for c in re.findall(r"<td\b[^>]*>(.*?)</td>", rm.group(1), re.S | re.I)]
            if cells:
                rows.append(cells)
        tables.append({"headers": headers, "rows": rows})
    return {"title": block("vote-table-header-title"), "subtitle": block("vote-table-header-subtitle"),
            "footer_left": block("vote-table-footer-left"), "footer_right": block("vote-table-footer-right"),
            "tables": tables, "text": _text(fragment)}


def _num(s):
    s = (s or "").replace(",", "").replace("，", "").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return (float(m.group(0)) if "." in m.group(0) else int(m.group(0))) if m else None


def col(headers, *keys):
    for i, h in enumerate(headers):
        if any(k in h for k in keys):
            return i
    return -1


def parse_candidates(fragment):
    """候選人簡歷 (CC) page -> [{no, name, party}]"""
    p = parse_fragment(fragment)
    for t in p["tables"]:
        i_no, i_name, i_party = col(t["headers"], "號次"), col(t["headers"], "姓名"), col(t["headers"], "政黨")
        if min(i_no, i_name, i_party) < 0:
            continue
        return [{"no": int(_num(r[i_no])), "name": r[i_name], "party": r[i_party]} for r in t["rows"]
                if len(r) > max(i_no, i_name, i_party) and _num(r[i_no]) is not None]
    return []


def parse_votes(fragment):
    """候選人得票數 (TC) page -> {cands:[{no,name,party,votes,pct,elected}], done, total, time, raw}.
    Returns None when the page has no recognisable vote table.
    NOTE: written before the count pages existed; `find_progress` and the column names are confirmed
    against the real pages at the start of the count (see tools/record_live.py --probe)."""
    p = parse_fragment(fragment)
    for t in p["tables"]:
        h = t["headers"]
        i_no, i_name, i_votes = col(h, "號次"), col(h, "姓名"), col(h, "得票數", "票數")
        if min(i_no, i_name, i_votes) < 0:
            continue
        i_party, i_pct, i_mark = col(h, "政黨"), col(h, "得票率"), col(h, "當選")
        cands = []
        for r in t["rows"]:
            if len(r) <= max(i_no, i_name, i_votes) or _num(r[i_no]) is None:
                continue
            votes = _num(r[i_votes])
            mark = r[i_mark].strip() if 0 <= i_mark < len(r) else ""
            # the page seen at 16:01 has no 當選 column; if a mark later shows up inside the number or name cell
            # (◎ / * …) it is recorded as the Commission's mark and removed from the name
            inline = "".join(ch for ch in (r[i_no] + r[i_name]) if ch in "◎＊*★☆●○✓√")
            cands.append({"no": int(_num(r[i_no])), "name": clean_name(r[i_name]) if inline else r[i_name],
                          "party": r[i_party] if 0 <= i_party < len(r) else "",
                          "votes": int(votes) if votes is not None else 0,
                          "pct": _num(r[i_pct]) if 0 <= i_pct < len(r) else None,
                          "elected": (bool(mark) and mark not in ("-", "－", "否")) or bool(inline),
                          "mark": mark or inline})
        if cands:
            prog = find_progress(p["text"])
            return {"cands": cands, "done": prog[0], "total": prog[1], "time": find_time(p["text"]), "title": p["title"],
                    "subtitle": p["subtitle"], "footer": (p["footer_left"] + " " + p["footer_right"]).strip(), "headers": h}
    return None


def find_progress(text):
    """(done, total) polling stations reported, from phrases such as '投開票所數 已送/應送: 12/1,755'."""
    for pat in (r"已送投票所數\s*[/／]\s*總投票所數\s*[:：]?\s*([\d,]+)\s*[/／]\s*([\d,]+)",   # 2026 pages (seen 16:01)
                r"已送\s*[/／]\s*應送\s*[:：]?\s*([\d,]+)\s*[/／]\s*([\d,]+)",
                r"投開票所數[^\d]{0,20}([\d,]+)\s*[/／]\s*([\d,]+)",
                r"已完成[^\d]{0,12}([\d,]+)[^\d]{1,12}(?:總|應)[^\d]{0,12}([\d,]+)"):
        m = re.search(pat, text)
        if m:
            return int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))
    return None, None


def find_time(text):
    m = (re.search(r"資料更新時間\s*[:：]?\s*(\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2})", text)          # 2026 pages: "資料更新時間: 11/28 16:03"
         or re.search(r"(\d{2,4}[/-]\d{1,2}[/-]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)", text) or re.search(r"(\d{1,2}:\d{2}:\d{2})", text))
    return m.group(1) if m else None


MARKS = "◎＊*★☆●○✓√!！?？"


def clean_name(s):
    """Candidate name without spaces or any elected/tie mark that a page may attach to it."""
    return "".join(ch for ch in (s or "") if ch not in MARKS and not ch.isspace())


def load_tree(path=None):
    if path:
        return json.load(open(path, encoding="utf-8"))
    status, text, _ = fetch(TREE_URL, timeout=60)
    if status != 200:
        raise RuntimeError(f"tree HTTP {status}")
    return json.loads(text)
