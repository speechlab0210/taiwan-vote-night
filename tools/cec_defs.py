# -*- coding: utf-8 -*-
"""Enumerate every race of the 2026 local elections from the Commission's own definition tree.

The counting site (https://vote.cec.gov.tw/2026-local/) describes its menus in one JSON file
(assets/def/tree-compiled.2026-local.min.json). This module reads that file and lists, for each of the
five kinds of election, the units that have their own result page:

  mayor     直轄市長、縣市長                  22 units   (county)
  council   直轄市議員、縣市議員              one per constituency (incl. indigenous constituencies)
  township  鄉鎮市長、直轄市山地原住民區長    one per township / indigenous district
  rep       鄉鎮市民代表、原住民區民代表      one per constituency inside a township
  village   村里長                            one per village

A page address is  <prefix>/<c:5><y:2><d:3><v:3><b:4>.html  (c county, y constituency, d township,
v village, b polling station).  Each unit carries the prefix of its vote page (T?) and of its
candidate-list page (C?).
"""
import json

KINDS = ("mayor", "council", "township", "rep", "village")
ROOT_KEY = {"mayor": "pbd0", "council": "qbd0", "township": "Gfd0", "rep": "Ifd0", "village": "Osd0"}
CAND_PREFIX = {"mayor": "CC", "council": "CT", "township": "CD", "rep": "CR", "village": "CV"}
VOTE_PREFIX = {"mayor": "TC", "council": "T1", "township": "TD", "rep": "T4", "village": "TV"}
PARTY_PREFIX = {"mayor": "PC", "council": "PT", "township": "PD", "rep": "PR", "village": "PV"}
OUTLINE_PREFIX = {"mayor": "SC", "council": "ST", "township": "SD", "rep": "SR", "village": "SV"}
# templates a constituency node may inherit; they change the vote-page prefix and (for councils) the name
INHERIT = {"rbd0": ("T2", "平地原住民"), "sbd0": ("T3", "山地原住民"), "Kfd0": ("T5", ""), "Lfd0": ("T6", "")}
TITLE = {"mayor": "直轄市長、縣市長", "council": "直轄市議員、縣市議員", "township": "鄉鎮市長、直轄市山地原住民區長",
         "rep": "鄉鎮市民代表、直轄市山地原住民區民代表", "village": "村里長"}
NO_TOWNSHIP_ELECTION = ("63000", "67000", "10017", "10018", "10020")   # no township-level offices there


def load(path):
    return json.load(open(path, encoding="utf-8"))


def _decode(tree, key):
    """Return a node as a dict. List nodes are packed with the shapes in tree['_SHAPES']."""
    node = tree[key]
    if isinstance(node, dict):
        return node
    shape = tree["_SHAPES"][node[0]]
    out = json.loads(json.dumps(shape["tpl"]))
    for path, value in zip(shape["paths"], node[1:]):
        cur, parts = out, path.split(".")
        for p in parts[:-1]:
            cur = cur[p]
        cur[parts[-1]] = value
    return out


def _next_under(tree, node, root_key):
    """The node's children when it is reached under the given election (applies the node's overrides)."""
    nxt = node.get("next") or []
    for ov in node.get("overrides") or []:
        anc = (ov.get("conditions") or {}).get("ancestors")
        if isinstance(anc, list) and root_key in anc and "next" in (ov.get("mutations") or {}):
            m = ov["mutations"]["next"]
            if isinstance(m, dict):
                if "select" in m:
                    nxt = [k for k in (node.get("next") or []) if k in m["select"]]
            else:
                nxt = m
    return list(nxt)


def counties(tree):
    out = []
    for key in tree["_AREAROOT"]["next"]:
        n = tree[key]
        out.append({"key": key, "code": n["serial"]["c"], "name": n["zh"], "tags": n["tags"], "node": n})
    return out


def _towns(tree, county_node, keys=None):
    out = []
    for tk in (keys if keys is not None else county_node["next"]):
        t = _decode(tree, tk)
        if "D" not in (t.get("tags") or []):
            continue
        villages = []
        for vk in t.get("next") or []:
            v = _decode(tree, vk)
            if "V" in (v.get("tags") or []):
                villages.append({"v": v["serial"]["v"], "name": v["zh"]})
        out.append({"key": tk, "d": t["serial"]["d"], "name": t["zh"], "villages": villages, "node": t})
    return out


def units(tree, kind):
    """All units of one kind, in the tree's own order. Each unit:
    {kind, county, cname, y, d, v, name, vote_prefix, cand_prefix, code (17 digits), towns:[{d,name}], tag}"""
    root = ROOT_KEY[kind]
    out = []
    for c in counties(tree):
        code, cname, cn = c["code"], c["name"], c["node"]
        if kind == "mayor":
            out.append(_unit(kind, code, cname, name=cname, towns=[{"d": t["d"], "name": t["name"]} for t in _towns(tree, cn)]))
        elif kind == "council":
            for yk in _next_under(tree, cn, root):
                y = _decode(tree, yk)
                if "Y" not in (y.get("tags") or []):
                    continue
                prefix, label = INHERIT.get(y.get("inherit"), ("T1", ""))
                name = f"第{y['num']}選舉區" + (f"（{label}）" if label else "")
                towns = [{"d": t["d"], "name": t["name"]} for t in _towns(tree, cn, y.get("next") or [])]
                out.append(_unit(kind, code, cname, y=y["serial"]["y"], name=name, vote_prefix=prefix, towns=towns, tag=label))
        elif kind in ("township", "rep"):
            if code in NO_TOWNSHIP_ELECTION:
                continue
            for t in _towns(tree, cn, _next_under(tree, cn, root)):
                if kind == "township":
                    out.append(_unit(kind, code, cname, d=t["d"], name=t["name"], towns=[{"d": t["d"], "name": t["name"]}]))
                    continue
                for yk in _next_under(tree, t["node"], root):
                    y = _decode(tree, yk)
                    if "Y" not in (y.get("tags") or []):
                        continue
                    prefix, _ = INHERIT.get(y.get("inherit"), ("T4", ""))
                    name = t["name"] + ("選舉區" if y["num"] == 0 else f"第{y['num']}選舉區")
                    # T5 / T6 are separate page prefixes the site uses for some constituencies; the candidate pages
                    # give them no extra label, so none is invented here
                    out.append(_unit(kind, code, cname, y=y["serial"]["y"], d=t["d"], name=name, vote_prefix=prefix,
                                     towns=[{"d": t["d"], "name": t["name"]}]))
        elif kind == "village":
            for t in _towns(tree, cn):
                for v in t["villages"]:
                    out.append(_unit(kind, code, cname, d=t["d"], v=v["v"], name=v["name"], towns=[{"d": t["d"], "name": t["name"]}]))
    return out


def _unit(kind, c, cname, y="00", d="000", v="000", name="", vote_prefix=None, towns=None, tag=""):
    return {"kind": kind, "county": c, "cname": cname, "y": y, "d": d, "v": v, "name": name, "tag": tag,
            "vote_prefix": vote_prefix or VOTE_PREFIX[kind], "cand_prefix": CAND_PREFIX[kind],
            "code": f"{c}{y}{d}{v}0000", "towns": towns or []}


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    tree = load(sys.argv[1])
    for k in KINDS:
        us = units(tree, k)
        prefixes = {}
        for u in us:
            prefixes[u["vote_prefix"]] = prefixes.get(u["vote_prefix"], 0) + 1
        print(k, len(us), prefixes)
        for u in us[:2] + us[-1:]:
            print("   ", u["cand_prefix"] + "/" + u["code"], u["cname"], u["name"], [t["name"] for t in u["towns"]][:6])
