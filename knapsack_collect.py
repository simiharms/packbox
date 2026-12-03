#!/usr/bin/env python3
"""
knapsack_collect - the knapsack collection server and the merge of learning stores. Python standard library only.

Installs of knapsack whose users agreed to share send flagged runs and labels as a submission zip (knapsack_share).
This server receives them, checks them and merges them into one central learning store - a folder with the layout of
a local learning folder (jobs/, parts/, labels.jsonl), so knapsack_learn trains on it directly
(python knapsack_learn.py --dir CENTRAL train).

    python knapsack_collect.py token                                   a new random submission token
    python knapsack_collect.py serve --dir CENTRAL [--port 8790] [--host 127.0.0.1] [--max-mb 100] [--keep-zips]
                                     token: env KNAPSACK_COLLECT_TOKEN, --token-file FILE or --token TOKEN
    python knapsack_collect.py merge SRC [SRC ...] --dir CENTRAL [--install ID] [--strict]
                                     SRC: a submission zip, an exported learning zip or a learning folder
    python knapsack_collect.py status --dir CENTRAL

Endpoints of serve: POST /submit (Authorization: Bearer <token>, Content-Type application/zip, Content-Length at most
--max-mb), GET /health (no token), GET /status (token). Run it behind an HTTPS reverse proxy (docs/LEARNING_DATA.md):
it binds 127.0.0.1 by default and speaks plain HTTP.

Every submission is treated as hostile: it is never extracted by its own paths and nothing in it is executed. Only
the entry names manifest.json, labels.jsonl, jobs/<id>.json and parts/<sha1>.stl are accepted (no other path, no
duplicate, symbolic link or encrypted entry, stored or deflated only), every size is capped (body, entries, each
entry, the total, the JSON, the compression ratio, the upload time), JSON is parsed with finite numbers only and
checked field by field, a mesh must be a binary STL whose size matches its triangle count, whose coordinates are
finite and bounded and whose SHA-1 is its file name. One bad entry refuses the whole submission. Provenance is the
random per-install id of the manifest (knapsack_share.install_id); the server never stores an IP address or an e-mail
address, and its log has neither.

Merge: parts deduplicated by content hash (their file name), jobs by id, labels by id; every merged job and label
carries the install id it came from ('install').
"""
from __future__ import annotations

import argparse
import array
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import stat
import sys
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FORMAT = "knapsack-submission"   # manifest.json 'format' of a submission zip (knapsack_share)
FORMAT_VERSION = 1
LABEL_KINDS = ("orient_pair", "print", "build", "run_flag", "layout_edit", "orient_edit", "adjustment")
WINNERS = ("a", "b", "tie", "both_bad")
EDIT_SOURCES = ("result", "training")
ORIENT_WINNERS = ("to", "from", "tie")              # orient_edit: the turned orientation (to) or its start is better
ORIENT_SOURCES = ("label", "training", "result")
SESSION_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")      # an editor session of an adjustment label
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")          # job ids (file names inside a store, never paths)
LABEL_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
MESH_RE = re.compile(r"[0-9a-f]{16}")               # parts/<first 16 hex digits of the SHA-1 of the STL>.stl
INSTALL_RE = re.compile(r"[0-9a-f]{32}")            # a random per-install id (uuid4 hex)
ENTRY_RE = {                                        # the only entry names a zip or a folder may contribute
    "manifest": re.compile(r"manifest\.json"),
    "labels": re.compile(r"labels\.jsonl"),
    "install_id": re.compile(r"install_id"),
    "job": re.compile(r"jobs/([A-Za-z0-9_-]{1,80})\.json"),
    "part": re.compile(r"parts/([0-9a-f]{16})\.stl"),
}
LIMITS = dict(
    body=100_000_000,           # bytes of one submission (serve --max-mb)
    entries=20_000,             # entries of a zip
    json=16_000_000,            # one job record / manifest
    labels=64_000_000,          # labels.jsonl
    label_line=4_000_000,       # one label
    labels_n=200_000,           # labels per source
    stl=84 + 50 * 3_000_000,    # one mesh (a binary STL of 'triangles' triangles)
    total=1_000_000_000,        # all entries of a zip, uncompressed (a learning folder exported for a merge)
    submission_total=400_000_000,   # all entries of a submission, uncompressed: a 100 MB body of meshes
    submission_json=64_000_000,     # the JSON of a submission (manifest, job records, labels): parsed JSON takes
    #                                 several times its size in memory, and the server holds a submission's records
    #                                 until they are merged
    ratio=200,                  # uncompressed / compressed size of an entry above 1 MB
    min_rate=20_000,            # bytes / s: a body that arrives slower on average than this ...
    min_time=120.0,             # ... and takes longer than this (s) is dropped
    max_time=900.0,             # s: every body is dropped after this, however large it is declared (a 100 MB body
    #                             needs 111 kB/s): four slow uploads hold the four upload slots for 15 min at most
    triangles=3_000_000,        # per mesh
    coord=1e5,                  # mm: |coordinate| of a mesh vertex
    depth=12,                   # JSON nesting
    str_len=20_000,             # one JSON string
    parts=5_000, candidates=5_000, copies=100_000, edit_parts=20_000, moves=5_000,
    adjust_steps=10_000,        # step number of an adjustment label (knapsack records at most 300 per session)
)
# the term names of knapsack_rules (ORIENT_TERMS, L1_TERMS) and of J (knapsack_core.OBJ_W): this module is standard
# library only, so they are copied here (a unit test keeps them in step). A term dict of a record may hold only these.
ORIENT_TERMS = ("stair", "top", "last", "first", "xsec", "bleed", "height", "warp", "long", "longy", "cyl", "smallup",
                "thinwall", "ribs", "hollow", "dense", "tiger", "matsurf", "ramp")     # ramp: rule book 6.1 (O-RAMP)
L1_TERMS = ("faces", "load", "holes")
J_TERMS = ("unplaced", "height", "quality", "jumps", "homog", "center", "low", "group")
# value ranges of what knapsack writes, with a wide margin (training reads these numbers: a record outside them is no
# record of a real job). Orientation terms are shares and cosines (real: 0 .. about 3.5), goal weights up to about 3;
# raw J terms are >= 0 (1000 per copy that did not fit, the thermal cost up to about 15 000)
RANGES = dict(term=(-1e-3, 10.0), weight=(0.0, 20.0), pen=(-1.0, 1e4), J=(-1e-3, 1e9), mult=(0.0, 10.0))
INT64 = (-2 ** 63, 2 ** 63 - 1)
_lock = threading.Lock()       # merges of this process; other processes: StoreLock's lock file


class Bad(ValueError):
    """a source or record that does not pass the checks (the message says why; it never echoes file content)"""


# =========================================================================== JSON checks
def _no_constant(name):
    raise Bad(f"non-finite number {name} in JSON")


def loads(data: bytes, what="JSON"):
    """JSON from bytes: UTF-8, finite numbers only (NaN / Infinity / 1e999 refused), nesting and string lengths
    capped. Raises Bad."""
    try:
        txt = data.decode("utf-8")
        obj = json.loads(txt, parse_constant=_no_constant)
    except Bad:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError) as ex:
        raise Bad(f"{what}: not valid JSON ({type(ex).__name__})")
    plain(obj, what)
    return obj


def plain(o, what="JSON", depth=0):
    """o is plain JSON data within the limits: dict (str keys) / list / str / finite number / bool / None"""
    if depth > LIMITS["depth"]:
        raise Bad(f"{what}: nested too deeply")
    if o is None or isinstance(o, bool):
        return
    if isinstance(o, int):
        if not INT64[0] <= o <= INT64[1]:                    # a 64-bit integer (Parquet, pandas, numpy)
            raise Bad(f"{what}: integer out of range")
        return
    if isinstance(o, float):
        if not math.isfinite(o):
            raise Bad(f"{what}: non-finite number")
        return
    if isinstance(o, str):
        if len(o) > LIMITS["str_len"]:
            raise Bad(f"{what}: string too long")
        return
    if isinstance(o, list):
        for x in o:
            plain(x, what, depth + 1)
        return
    if isinstance(o, dict):
        for k, v in o.items():
            if not isinstance(k, str) or len(k) > 200:
                raise Bad(f"{what}: bad key")
            plain(v, what, depth + 1)
        return
    raise Bad(f"{what}: unexpected value type {type(o).__name__}")


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _need(cond, what):
    if not cond:
        raise Bad(what)


def _str(v, n=300, opt=False):
    return (opt and v is None) or (isinstance(v, str) and len(v) <= n)


def _numdict(d, n=400):
    return isinstance(d, dict) and len(d) <= n and all(_num(v) for v in d.values())


def _numlist(v, n=None, maxlen=64):
    return isinstance(v, list) and (len(v) == n if n is not None else len(v) <= maxlen) and all(_num(x) for x in v)


def _mat3(v):
    return isinstance(v, list) and len(v) == 3 and all(_numlist(r, 3) for r in v)


def _strlist(v, n=64, each=80):
    return isinstance(v, list) and len(v) <= n and all(isinstance(x, str) and len(x) <= each for x in v)


def _scalar(v, n=300):
    return v is None or isinstance(v, bool) or _num(v) or (isinstance(v, str) and len(v) <= n)


def _opt(d, k, test):
    """d[k] is missing, None or passes test"""
    return d.get(k) is None or test(d[k])


def _ranged(d, keys, rng, n=64):
    """d is a dict of numbers within rng (RANGES) whose keys are term names of keys"""
    lo, hi = RANGES[rng]
    return isinstance(d, dict) and len(d) <= n and all(k in keys and _num(v) and lo <= v <= hi for k, v in d.items())


def _jval(v):
    return _num(v) and RANGES["J"][0] <= v <= RANGES["J"][1]


def _tiers(t):
    """objective tiers: J values, and dicts of J values (J1_terms)"""
    return isinstance(t, dict) and len(t) <= 40 and all(
        _jval(v) or (isinstance(v, dict) and len(v) <= 40 and all(_jval(x) for x in v.values())) for v in t.values())


SETTING_LISTS = dict(box=3)      # job settings that are lists of numbers (length); emphasis is a number dict


def check_settings(s, j):
    """the settings of a job record: scalars, box a list of 3 numbers, emphasis a number dict"""
    _need(isinstance(s, dict) and len(s) <= 200, f"{j}: bad settings")
    for k, v in s.items():
        if k in SETTING_LISTS:
            _need(v is None or _numlist(v, SETTING_LISTS[k]), f"{j}: bad setting {k}")
        elif k == "emphasis":
            _need(v is None or _numdict(v, 10), f"{j}: bad setting {k}")
        else:
            _need(_scalar(v), f"{j}: bad setting {k}")


def check_job(rec, file_id=None):
    """a job record of a learning store (knapsack_learn.job_record): the fields training reads are checked by type"""
    _need(isinstance(rec, dict), "job: object expected")
    _need(isinstance(rec.get("id"), str) and ID_RE.fullmatch(rec["id"]), "job: bad id")
    _need(file_id is None or rec["id"] == file_id, "job: id differs from its file name")
    j = f"job {rec['id']}"
    _need(rec.get("schema") is None or (_int(rec["schema"]) and 1 <= rec["schema"] <= 99), f"{j}: bad schema")
    for k, n in (("time", 40), ("name", 300), ("rulebook", 20)):
        _need(_str(rec.get(k), n, opt=True), f"{j}: bad {k}")
    _need(rec.get("install") is None or (isinstance(rec["install"], str) and INSTALL_RE.fullmatch(rec["install"])),
          f"{j}: bad install id")
    for k in ("settings", "learned", "build"):
        _need(rec.get(k) is None or isinstance(rec[k], dict), f"{j}: {k} must be an object")
    if rec.get("settings") is not None:
        check_settings(rec["settings"], j)
    lw = rec.get("learned")
    _need(lw is None or (_opt(lw, "version", _int) and _opt(lw, "orient", lambda d: _ranged(d, ORIENT_TERMS, "mult"))
                         and _opt(lw, "build", lambda d: _ranged(d, J_TERMS, "mult"))), f"{j}: bad learned weights")
    parts = rec.get("parts", [])
    _need(isinstance(parts, list) and len(parts) <= LIMITS["parts"], f"{j}: bad parts")
    for p in parts:
        _need(isinstance(p, dict), f"{j}: part object expected")
        _need(_str(p.get("key")) and _str(p.get("name"), opt=True), f"{j}: bad part key / name")
        _need(isinstance(p.get("mesh"), str) and MESH_RE.fullmatch(p["mesh"]), f"{j}: bad mesh hash")
        _need(p.get("qty") is None or (_int(p["qty"]) and 0 <= p["qty"] <= 1_000_000), f"{j}: bad qty")
        _need(p.get("classes") is None or _strlist(p["classes"]), f"{j}: bad classes")
        _need(p.get("dims") is None or _numlist(p["dims"], maxlen=3), f"{j}: bad dims")
        _need(p.get("weights") is None or _ranged(p["weights"], ORIENT_TERMS, "weight"), f"{j}: bad weights")
        _need(p.get("quality") is None or _num(p["quality"]), f"{j}: bad quality")
        _need(p.get("rules") is None or isinstance(p["rules"], dict), f"{j}: bad rules")
        cands = p.get("candidates", [])
        _need(isinstance(cands, list) and len(cands) <= LIMITS["candidates"], f"{j}: bad candidates")
        for c in cands:
            _need(isinstance(c, dict) and _int(c.get("i")) and _mat3(c.get("R"))
                  and _ranged(c.get("terms") or {}, ORIENT_TERMS + L1_TERMS, "term")
                  and (c.get("pen") is None or (_num(c["pen"]) and RANGES["pen"][0] <= c["pen"] <= RANGES["pen"][1])),
                  f"{j}: bad candidate")
        cps = p.get("copies", [])
        _need(isinstance(cps, list) and len(cps) <= LIMITS["copies"], f"{j}: bad copies")
        for c in cps:
            _need(isinstance(c, dict) and _int(c.get("copy")) and _int(c.get("i"))
                  and _numlist(c.get("lo"), 3) and _numlist(c.get("hi"), 3)
                  and (c.get("R") is None or _mat3(c["R"])) and (c.get("t") is None or _numlist(c["t"], 3)),
                  f"{j}: bad copy")
    b = rec.get("build") or {}
    _need(b.get("terms") is None or _ranged(b["terms"], J_TERMS, "J"), f"{j}: bad build terms")
    _need(_opt(b, "tiers", _tiers), f"{j}: bad tiers")
    for k in ("requested", "placed"):
        _need(b.get(k) is None or _int(b[k]), f"{j}: bad {k}")
    _need(b.get("height_mm") is None or _num(b["height_mm"]), f"{j}: bad height_mm")
    _need(b.get("J") is None or _jval(b["J"]), f"{j}: bad J")
    _need(_opt(b, "density", lambda v: _num(v) or (isinstance(v, dict) and len(v) <= 40 and all(
        _num(x) or _numlist(x) for x in v.values()))), f"{j}: bad density")
    _need(_opt(b, "jumps", lambda v: isinstance(v, dict) and len(v) <= 40 and all(_scalar(x, 80) for x in v.values())),
          f"{j}: bad fused-area figures")
    _need(_opt(b, "relaxed", lambda v: _strlist(v, LIMITS["parts"], 300)), f"{j}: bad relaxed parts")
    return rec


def _move(m):
    """an editor move (knapsack_edit.clean_moves): {op: move, part, d} | {op: rotate, part, deg, axis?} | {op: orient,
    part, R}"""
    if not isinstance(m, dict) or not _str(m.get("part")) or not m["part"] or len(m) > 4:
        return False
    op = m.get("op")
    if op == "move":
        return _numlist(m.get("d"), 3) and all(abs(x) <= 1e5 for x in m["d"])
    if op == "rotate":
        return _num(m.get("deg")) and m.get("axis", "z") in ("x", "y", "z")
    return op == "orient" and _mat3(m.get("R"))


def _objective_ok(ob):
    """the objective of a layout (layout_edit, adjustment): J, the raw and compressed terms, the tiers"""
    return ob is None or (isinstance(ob, dict) and (ob.get("J") is None or _jval(ob["J"]))
                          and all(ob.get(x) is None or _ranged(ob[x], J_TERMS, "J") for x in ("terms", "terms_raw"))
                          and _opt(ob, "tiers", _tiers))


def _turn_ok(t):
    """a turn rated on the server (orient_edit; the turn of an adjustment): the part with its mesh, both rotations,
    the weights and terms within their ranges, the penalties, learnable and why"""
    return (isinstance(t, dict) and _str(t.get("part")) and isinstance(t.get("mesh"), str) and MESH_RE.fullmatch(t["mesh"])
            and (t.get("copy") is None or _int(t["copy"])) and _mat3(t.get("R_from")) and _mat3(t.get("R_to"))
            and (t.get("weights") is None or _ranged(t["weights"], ORIENT_TERMS, "weight"))
            and all(isinstance(t.get(x), dict) and _ranged(t[x], ORIENT_TERMS + L1_TERMS, "term")
                    for x in ("terms_from", "terms_to"))
            and all(t.get(x) is None or (_num(t[x]) and RANGES["pen"][0] <= t[x] <= RANGES["pen"][1])
                    for x in ("pen_from", "pen_to", "d"))
            and (t.get("learnable") is None or isinstance(t["learnable"], bool)) and _str(t.get("why"), 300, opt=True))


def check_label(r):
    """one label line of labels.jsonl (knapsack_learn: orient_pair, print, build, run_flag, layout_edit,
    orient_edit, adjustment)"""
    _need(isinstance(r, dict), "label: object expected")
    _need(r.get("kind") in LABEL_KINDS, "label: unknown kind")
    _need(isinstance(r.get("id"), str) and LABEL_ID_RE.fullmatch(r["id"]), "label: bad id")
    _need(isinstance(r.get("job"), str) and ID_RE.fullmatch(r["job"]), "label: bad job id")
    _need(_str(r.get("time"), 40, opt=True) and (r.get("schema") is None or _int(r["schema"])), "label: bad time / schema")
    _need(r.get("install") is None or (isinstance(r["install"], str) and INSTALL_RE.fullmatch(r["install"])),
          "label: bad install id")
    _need(_str(r.get("note"), 1000, opt=True), "label: bad note")
    _need(r.get("defects") is None or _strlist(r["defects"]), "label: bad defects")
    k = r["kind"]
    if k == "orient_pair":
        _need(_str(r.get("part")) and _int(r.get("ia")) and _int(r.get("ib")) and r.get("winner") in WINNERS,
              "label: bad orientation pair")
        _need(r.get("mesh") is None or (isinstance(r["mesh"], str) and MESH_RE.fullmatch(r["mesh"])), "label: bad mesh")
        _need(all(r.get(x) is None or _mat3(r[x]) for x in ("Ra", "Rb")), "label: bad orientation")
        _need(r.get("weights") is None or _ranged(r["weights"], ORIENT_TERMS, "weight"), "label: bad weights")
        _need(all(r.get(x) is None or _ranged(r[x], ORIENT_TERMS + L1_TERMS, "term") for x in ("terms_a", "terms_b")),
              "label: bad terms")
    elif k == "print":
        _need(_str(r.get("part")) and _int(r.get("copy")) and isinstance(r.get("ok"), bool), "label: bad print feedback")
    elif k == "build":
        _need(_int(r.get("rating")) and 1 <= r["rating"] <= 5, "label: bad build rating")
    elif k == "run_flag":
        _need(r.get("rating") is None or (_int(r["rating"]) and 1 <= r["rating"] <= 5), "label: bad flag rating")
        _need(r.get("reasons") is None or _strlist(r["reasons"], 20, 40), "label: bad flag reasons")
        _need(_str(r.get("comment"), 1000, opt=True), "label: bad flag comment")
    elif k == "layout_edit":
        _need(r.get("source") in EDIT_SOURCES, "label: bad edit source")
        for side in ("original", "edited"):
            lay = r.get(side)
            _need(isinstance(lay, dict) and isinstance(lay.get("parts"), list)
                  and len(lay["parts"]) <= LIMITS["edit_parts"], f"label: bad {side} layout")
            for p in lay["parts"]:
                _need(isinstance(p, dict) and _str(p.get("name")) and _str(p.get("template"), opt=True)
                      and all(_num(p.get(x)) for x in ("rx_deg", "ry_deg", "rz_deg", "tx", "ty", "tz")),
                      f"label: bad {side} part")
            _need(_objective_ok(lay.get("objective")), f"label: bad {side} objective")
        _need(isinstance(r.get("moves", []), list) and len(r.get("moves", [])) <= LIMITS["moves"], "label: bad moves")
        _need(_opt(r, "n_moves", _int), "label: bad move count")
    elif k == "orient_edit":
        _need(_str(r.get("part")) and r.get("winner") in ORIENT_WINNERS and r.get("source") in ORIENT_SOURCES
              and (r.get("copy") is None or _int(r["copy"])), "label: bad orientation edit")
        _need(isinstance(r.get("mesh"), str) and MESH_RE.fullmatch(r["mesh"]), "label: bad mesh")
        _need(_mat3(r.get("R_from")) and _mat3(r.get("R_to")), "label: bad orientation")
        _need(r.get("weights") is None or _ranged(r["weights"], ORIENT_TERMS, "weight"), "label: bad weights")
        _need(all(isinstance(r.get(x), dict) and _ranged(r[x], ORIENT_TERMS + L1_TERMS, "term")
                  for x in ("terms_from", "terms_to")), "label: bad terms")
        _need(all(r.get(x) is None or (_num(r[x]) and RANGES["pen"][0] <= r[x] <= RANGES["pen"][1])
                  for x in ("pen_from", "pen_to", "d")), "label: bad penalty")
        _need(r.get("learnable") is None or isinstance(r["learnable"], bool), "label: bad learnable flag")
        _need(_str(r.get("why"), 300, opt=True), "label: bad reason")
    elif k == "adjustment":                           # a step of an editor session's trail (knapsack 6.2)
        _need(r.get("source") in EDIT_SOURCES and isinstance(r.get("session"), str) and SESSION_RE.fullmatch(r["session"])
              and _int(r.get("step")) and 0 <= r["step"] <= LIMITS["adjust_steps"] and _int(r.get("keep"))
              and 0 <= r["keep"] <= LIMITS["moves"] and _int(r.get("n_moves")) and 0 <= r["n_moves"] <= LIMITS["moves"]
              and (r.get("resets") is None or (_int(r["resets"]) and 0 <= r["resets"] <= LIMITS["adjust_steps"])),
              "label: bad adjustment")
        _need(r.get("add") is None or (isinstance(r["add"], list) and len(r["add"]) <= LIMITS["moves"]
                                       and all(_move(m) for m in r["add"])), "label: bad adjustment moves")
        _need(r.get("move") is None or _move(r["move"]), "label: bad adjustment move")
        _need(_objective_ok(r.get("objective")), "label: bad adjustment objective")
        _need(r.get("turn") is None or _turn_ok(r["turn"]), "label: bad adjustment turn")
    return r


def check_manifest(m):
    _need(isinstance(m, dict) and m.get("format") == FORMAT, "manifest: not a knapsack submission")
    _need(m.get("version") == FORMAT_VERSION, "manifest: unsupported submission version")
    _need(isinstance(m.get("install"), str) and INSTALL_RE.fullmatch(m["install"]), "manifest: bad install id")
    c = m.get("consent")
    _need(isinstance(c, dict) and c.get("given") is True, "manifest: the user's consent is not recorded")
    f = m.get("files")
    _need(isinstance(f, dict) and len(f) <= LIMITS["entries"] and all(
        isinstance(v, dict) and isinstance(v.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", v["sha256"])
        and _int(v.get("size")) for v in f.values()), "manifest: bad file list")
    return m


def check_stl(data: bytes, mesh_hash: str):
    """a binary STL whose SHA-1 starts with mesh_hash, size 84 + 50 n, 1 <= n <= LIMITS triangles, finite bounded
    coordinates. Returns n."""
    _need(hashlib.sha1(data).hexdigest()[:16] == mesh_hash, f"mesh {mesh_hash}: content does not match its hash")
    _need(len(data) >= 134, f"mesh {mesh_hash}: too short")
    n = int.from_bytes(data[80:84], "little")
    _need(1 <= n <= LIMITS["triangles"] and len(data) == 84 + 50 * n,
          f"mesh {mesh_hash}: not a binary STL (size and triangle count disagree)")
    h = array.array("H")
    h.frombytes(data[84:])                       # 25 uint16 per triangle; the 25th is the attribute word
    del h[24::25]
    f = array.array("f")
    f.frombytes(h.tobytes())                     # normal + 3 vertices, 12 float32 per triangle
    if sys.byteorder == "big":
        f.byteswap()
    s = math.fsum(f) if len(f) < 4096 else sum(f)   # inf / nan make the sum non-finite (float32 sums cannot overflow)
    _need(math.isfinite(s), f"mesh {mesh_hash}: non-finite coordinates")
    _need(max(f) <= LIMITS["coord"] and min(f) >= -LIMITS["coord"], f"mesh {mesh_hash}: coordinates out of range")
    return n


# =========================================================================== sources (zip or folder)
def _classify(name):
    for kind, rx in ENTRY_RE.items():
        m = rx.fullmatch(name)
        if m:
            return kind, (m.group(1) if m.groups() else None)
    return None, None


def _cap(kind):
    return {"manifest": LIMITS["json"], "job": LIMITS["json"], "labels": LIMITS["labels"], "part": LIMITS["stl"],
            "install_id": 200}[kind]


def _zip_entry_count(path, cap):
    """the number of entries of a zip file, read before zipfile parses its central directory (a small body can hold
    millions of entries, each a Python object in memory): the count its end-of-central-directory record declares, and
    the entries of the central directory walked as zipfile reads it - by the directory's size, whatever the declared
    count (zip64 records included) - counting headers only and stopping after cap + 1. Returns the larger of the two;
    None: no end record."""
    u16 = lambda b, i: int.from_bytes(b[i:i + 2], "little")
    u32 = lambda b, i: int.from_bytes(b[i:i + 4], "little")
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        start = max(0, size - 65_557)
        fh.seek(start)
        tail = fh.read()
        i = tail.rfind(b"PK\x05\x06")
        if i < 0 or len(tail) - i < 22:
            return None
        declared, cd_size, cd_end = u16(tail, i + 10), u32(tail, i + 12), start + i
        if declared == 0xFFFF or cd_size == 0xFFFFFFFF or u32(tail, i + 16) == 0xFFFFFFFF:
            fh.seek(max(0, cd_end - 20))                       # zip64: its end record, located by the locator
            loc = fh.read(20)
            if len(loc) == 20 and loc[:4] == b"PK\x06\x07" and cd_end >= 76:
                fh.seek(cd_end - 76)
                z = fh.read(56)
                if z[:4] == b"PK\x06\x06":                   # its count replaces the 0xFFFF mark
                    declared = int.from_bytes(z[32:40], "little")
                    cd_size, cd_end = int.from_bytes(z[40:48], "little"), cd_end - 76
        n, pos = 0, cd_end - cd_size                           # where zipfile reads the directory (prefixed data too)
        if pos >= 0:
            fh.seek(pos)
            done = 0
            while done < cd_size and n <= cap:
                h = fh.read(46)
                if len(h) < 46 or h[:4] != b"PK\x01\x02":     # zipfile refuses such a directory itself
                    break
                k = 46 + u16(h, 28) + u16(h, 30) + u16(h, 32)
                n += 1
                done += k
                fh.seek(k - 46, os.SEEK_CUR)
    return max(declared, n)


class Source:
    """the entries of a zip or a learning folder that knapsack accepts: (kind, key, bytes). strict = a submission:
    any other entry refuses the whole source."""

    def __init__(self, path, strict=False):
        self.path, self.strict = Path(path), strict
        self.entries = []                        # (kind, key, name, size)
        self._zip = None
        if self.path.is_dir():
            self._scan_dir()
        else:
            self._scan_zip()

    def _scan_zip(self):
        cap = LIMITS["entries"] * (1 if self.strict else 10)      # a submission / an exported learning folder
        try:
            n = _zip_entry_count(self.path, cap)
        except OSError as ex:
            raise Bad(f"not a readable file ({type(ex).__name__})")
        _need(n is not None, "not a readable zip file (no end of central directory)")
        _need(n <= cap, "too many entries in the zip")
        try:
            self._zip = zipfile.ZipFile(self.path)
            infos = self._zip.infolist()
        except Exception as ex:                  # zipfile raises many types on a malformed file
            raise Bad(f"not a readable zip file ({type(ex).__name__})")
        _need(len(infos) <= cap, "too many entries in the zip")
        seen, total, js = set(), 0, 0
        max_total = LIMITS["submission_total"] if self.strict else LIMITS["total"]
        for info in infos:
            name = info.filename
            _need(name not in seen, "duplicate entry names in the zip")
            seen.add(name)
            if info.flag_bits & 0x1:
                raise Bad("encrypted zip entries are not accepted")
            if stat.S_ISLNK(info.external_attr >> 16):
                raise Bad("symbolic links are not accepted")
            if info.is_dir():
                continue
            kind, key = _classify(name)
            if kind is None:
                if self.strict:
                    raise Bad("unexpected entry in the submission")
                continue                         # other files of an exported learning folder (models/ ...): never read
            _need(info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED), "unsupported zip compression")
            _need(0 <= info.file_size <= _cap(kind), f"entry too large ({kind})")
            total += info.file_size
            _need(total <= max_total, "zip content too large")
            if kind != "part":
                js += info.file_size
                _need(not self.strict or js <= LIMITS["submission_json"], "too much JSON in the submission")
            if info.file_size > 1_000_000:
                _need(info.file_size <= LIMITS["ratio"] * max(1, info.compress_size), "suspicious compression ratio")
            self.entries.append((kind, key, info, info.file_size))

    def _scan_dir(self):
        root = self.path
        cand = [root / "manifest.json", root / "labels.jsonl", root / "install_id"]
        for sub, pat in (("jobs", "*.json"), ("parts", "*.stl")):
            d = root / sub
            if d.is_dir() and not d.is_symlink():
                cand += sorted(d.glob(pat))
        _need(len(cand) <= LIMITS["entries"] * 10, "too many files in the folder")
        total, js = 0, 0
        for f in cand:
            try:
                st = f.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):     # symbolic links, devices, folders: never followed
                continue
            kind, key = _classify(f.relative_to(root).as_posix())
            if kind is None:
                continue
            if st.st_size > _cap(kind):
                if self.strict:
                    raise Bad(f"file too large ({kind})")
                continue
            if self.strict:                      # a folder checked as a submission: the submission's totals
                total += st.st_size
                js += st.st_size if kind != "part" else 0
                _need(total <= LIMITS["submission_total"], "folder content too large")
                _need(js <= LIMITS["submission_json"], "too much JSON in the submission")
            self.entries.append((kind, key, f, st.st_size))

    def read(self, entry):
        kind, key, ref, size = entry
        cap = _cap(kind)
        if self._zip is not None:
            try:
                with self._zip.open(ref) as fh:
                    data = fh.read(cap + 1)
            except Bad:
                raise
            except Exception as ex:              # CRC errors, truncated data, zlib errors
                raise Bad(f"unreadable zip entry ({type(ex).__name__})")
            _need(len(data) <= cap and len(data) == ref.file_size, "zip entry size differs from its header")
            return data
        with open(ref, "rb") as fh:
            data = fh.read(cap + 1)
        _need(len(data) <= cap, f"file too large ({kind})")
        return data

    def close(self):
        if self._zip is not None:
            self._zip.close()


def load_source(path, strict=False, log=None):
    """read and check a source. strict (a submission, the server): a manifest is required, every entry must be listed
    in it with its SHA-256, and any problem refuses the whole source. Otherwise (merge of learning folders and
    exports): bad records are skipped and reported. Returns dict(manifest, install, jobs {id: rec}, parts {hash: bytes},
    labels [rec], problems [str], sha256 {name: hex})."""
    src = Source(path, strict=strict)
    out = dict(manifest=None, install=None, jobs={}, parts={}, labels=[], problems=[], sha256={})

    def problem(msg):
        if strict:
            raise Bad(msg)
        out["problems"].append(msg)
    try:
        data = {}
        for e in src.entries:
            kind, key, ref, _ = e
            name = ref.filename if src._zip is not None else Path(ref).relative_to(src.path).as_posix()
            try:
                b = src.read(e)
            except Bad as ex:
                problem(str(ex))
                continue
            out["sha256"][name] = hashlib.sha256(b).hexdigest()
            data[name] = (kind, key, b)
        man = next((b for k, _, b in data.values() if k == "manifest"), None)
        if strict:
            _need(man is not None, "the submission has no manifest.json")
        if man is not None:
            m = check_manifest(loads(man, "manifest"))
            listed = set(m["files"])
            have = {n for n, (k, _, _) in data.items() if k != "manifest"}
            if strict:
                _need(listed == have, "the manifest does not list the submission's entries")
            for n in listed & have:
                _need(m["files"][n]["sha256"] == out["sha256"][n] and m["files"][n]["size"] == len(data[n][2]),
                      "an entry differs from its manifest checksum")
            out["manifest"], out["install"] = m, m["install"]
        for name, (kind, key, b) in data.items():
            try:
                if kind == "install_id" and out["install"] is None:
                    iid = b.decode("ascii", "replace").strip()
                    if INSTALL_RE.fullmatch(iid):
                        out["install"] = iid
                elif kind == "job":
                    out["jobs"][key] = check_job(loads(b, f"jobs/{key}.json"), key)
                elif kind == "part":
                    check_stl(b, key)
                    out["parts"][key] = b
                elif kind == "labels":
                    lines = b.split(b"\n")
                    _need(len(lines) <= LIMITS["labels_n"] + 1, "too many labels")
                    for line in lines:
                        if not line.strip():
                            continue
                        try:
                            _need(len(line) <= LIMITS["label_line"], "label line too long")
                            out["labels"].append(check_label(loads(line, "label")))
                        except Bad as ex:
                            problem(str(ex))
            except Bad as ex:
                problem(str(ex))
    finally:
        src.close()
    if log and out["problems"]:
        log(f"knapsack_collect: {path}: {len(out['problems'])} records skipped: " + "; ".join(out["problems"][:5]))
    return out


# =========================================================================== merge into a central store
class StoreLock:
    """one merge at a time per store: a thread lock and a lock file (O_EXCL; a lock older than 15 min is stale)"""

    def __init__(self, root, wait=120.0):
        self.f, self.wait = Path(root) / ".merge.lock", wait

    def __enter__(self):
        _lock.acquire()
        self.f.parent.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        while True:
            try:
                fd = os.open(self.f, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.f.stat().st_mtime > 900:
                        self.f.unlink()
                        continue
                except OSError:
                    continue
                if time.time() - t0 > self.wait:
                    _lock.release()
                    raise TimeoutError(f"the store is locked by another merge ({self.f})")
                time.sleep(0.2)

    def __exit__(self, *a):
        try:
            self.f.unlink()
        except OSError:
            pass
        _lock.release()


def _write_atomic(f: Path, data: bytes):
    tmp = f.with_name(f".{f.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, f)


def label_ids(root):
    """the ids of the labels in a store's labels.jsonl"""
    f = Path(root) / "labels.jsonl"
    out = set()
    if f.exists():
        with open(f, "rb") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    if isinstance(r, dict) and isinstance(r.get("id"), str):
                        out.add(r["id"])
                except ValueError:
                    continue
    return out


def _install_of(f):
    try:
        v = json.loads(f.read_text()).get("install")
    except (OSError, ValueError, AttributeError):
        return None
    return v if isinstance(v, str) else None


def _candidates_of(f):
    """{part key: the candidate indices} of a stored job record"""
    try:
        rec = json.loads(f.read_text())
        return {p["key"]: {c.get("i") for c in p.get("candidates") or [] if isinstance(c, dict)}
                for p in rec.get("parts") or [] if isinstance(p, dict) and isinstance(p.get("key"), str)}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def _parts_of(f):
    """{part key: (mesh hash, the copy numbers)} of a stored job record"""
    try:
        rec = json.loads(f.read_text())
        return {p["key"]: (p.get("mesh"), {c.get("copy") for c in p.get("copies") or [] if isinstance(c, dict)})
                for p in rec.get("parts") or [] if isinstance(p, dict) and isinstance(p.get("key"), str)}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def merge_loaded(root, src, install=None, submission=False):
    """merge a checked source (load_source) into the store at root. Returns counts of new and duplicate records.
    submission (the server, and merge() for a source with a manifest): every record is recorded with the install id
    of the manifest, whatever a record says, and a label may only be about a job of that install (sent now or before;
    labels_foreign_job otherwise) - an install can neither label another install's jobs nor pass itself off as
    another install. In every merge a label about a job id this source holds with other content than the store
    (jobs_conflict: the store keeps its first record) is about the source's job, not the stored one, and a label
    that names its install (an exported central store) must name its job's: labels_foreign_job otherwise."""
    root = Path(root)
    iid = src.get("install") or install
    rep = dict(install=iid, jobs_new=0, jobs_dup=0, jobs_conflict=0, parts_new=0, parts_dup=0, labels_new=0,
               labels_dup=0, labels_unknown_job=0, labels_foreign_job=0, labels_bad_part=0,
               problems=list(src.get("problems") or []))
    own = (lambda r: iid) if submission else (lambda r: r.get("install") or iid)
    with StoreLock(root):
        (root / "jobs").mkdir(parents=True, exist_ok=True)
        (root / "parts").mkdir(parents=True, exist_ok=True)
        conflict = set()                                     # job ids stored with other content than this source's
        for h, b in src["parts"].items():                    # content hash = file name: one copy per mesh
            f = root / "parts" / f"{h}.stl"
            if f.exists():
                rep["parts_dup"] += 1
            else:
                _write_atomic(f, b)
                rep["parts_new"] += 1
        for jid, rec in src["jobs"].items():
            f = root / "jobs" / f"{jid}.json"
            rec = dict(rec)
            if own(rec):
                rec["install"] = own(rec)
            if f.exists():
                try:
                    old = json.loads(f.read_text())
                except (OSError, ValueError):
                    old = None
                same = isinstance(old, dict) and {k: v for k, v in old.items() if k != "install"} == \
                    {k: v for k, v in rec.items() if k != "install"}
                rep["jobs_dup" if same else "jobs_conflict"] += 1   # the first record of an id is kept
                if not same:
                    conflict.add(jid)
                continue
            _write_atomic(f, json.dumps(rec, separators=(",", ":")).encode())
            rep["jobs_new"] += 1
        have = label_ids(root)
        new, owner, cands, parts = [], {}, {}, {}
        for r in src["labels"]:
            if r["id"] in have:
                rep["labels_dup"] += 1
                continue
            jf = root / "jobs" / f"{r['job']}.json"
            if r["job"] in conflict:                         # about this source's record, not the stored one
                rep["labels_foreign_job"] += 1
                continue
            if r["job"] not in src["jobs"] and not jf.exists():
                rep["labels_unknown_job"] += 1
                continue
            if submission or r["job"] not in src["jobs"] or r.get("install"):
                if r["job"] not in owner:                    # the job as stored now (this source's, or older)
                    owner[r["job"]] = _install_of(jf)
                if owner[r["job"]] != own(r):
                    rep["labels_foreign_job"] += 1
                    continue
            if r["kind"] == "orient_pair":                   # two candidates of a part of its job record (training
                if r["job"] not in cands:                    # reads their terms and weights from the record)
                    cands[r["job"]] = _candidates_of(jf)
                c = cands[r["job"]].get(r["part"]) or ()
                if r["ia"] == r["ib"] or r["ia"] not in c or r["ib"] not in c:
                    rep["labels_bad_part"] += 1
                    continue
            elif r["kind"] == "orient_edit":                 # a part of its job record, with the record's mesh and
                if r["job"] not in parts:                    # (when it names one) one of its copies
                    parts[r["job"]] = _parts_of(jf)
                pm = parts[r["job"]].get(r["part"])
                if pm is None or pm[0] != r.get("mesh") or (r.get("copy") is not None and r["copy"] not in pm[1]):
                    rep["labels_bad_part"] += 1
                    continue
            elif r["kind"] == "adjustment" and r.get("turn") is not None:   # its turned part: as an orient_edit's
                if r["job"] not in parts:
                    parts[r["job"]] = _parts_of(jf)
                t = r["turn"]
                pm = parts[r["job"]].get(t["part"])
                if pm is None or pm[0] != t.get("mesh") or (t.get("copy") is not None and t["copy"] not in pm[1]):
                    rep["labels_bad_part"] += 1
                    continue
            r = dict(r)
            if own(r):
                r["install"] = own(r)
            have.add(r["id"])
            new.append(json.dumps(r, separators=(",", ":")))
        if new:
            with open(root / "labels.jsonl", "a", encoding="utf-8") as fh:
                fh.write("\n".join(new) + "\n")
            rep["labels_new"] += len(new)
    return rep


def merge(root, sources, install=None, strict=False, log=print):
    """merge submission zips, exported learning zips and learning folders into the store at root (created if
    missing). A source with a manifest (a submission zip) is merged by the server's rules (merge_loaded
    submission=True); a source without one takes its provenance from its install_id file, else install, else a new
    random id. Returns one report per source."""
    out = []
    for s in sources:
        try:
            src = load_source(s, strict=strict, log=log)
        except Bad as ex:
            out.append(dict(source=str(s), error=str(ex)))
            if log:
                log(f"knapsack_collect: {s}: refused - {ex}")
            continue
        iid = src.get("install") or install
        if not iid:
            iid = secrets.token_hex(16)
            if log:
                log(f"knapsack_collect: {s}: no install id - recorded as {iid}")
        rep = dict(source=str(s), **merge_loaded(root, src, iid, submission=src.get("manifest") is not None))
        out.append(rep)
        if log:
            skipped = "".join(f", {k.replace('labels_', '').replace('_', ' ')} {rep[k]}"
                              for k in ("labels_unknown_job", "labels_foreign_job", "labels_bad_part") if rep[k])
            log(f"knapsack_collect: {s}: jobs +{rep['jobs_new']} (dup {rep['jobs_dup']}"
                f"{', conflict ' + str(rep['jobs_conflict']) if rep['jobs_conflict'] else ''}), parts +{rep['parts_new']} "
                f"(dup {rep['parts_dup']}), labels +{rep['labels_new']} (dup {rep['labels_dup']}{skipped})")
    return out


def status(root):
    """counts of a central store: jobs, parts, labels by kind, installs, submissions, bytes"""
    root = Path(root)
    kinds, installs, n_lab = {}, set(), 0
    f = root / "labels.jsonl"
    if f.exists():
        with open(f, "rb") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    n_lab += 1
                    kinds[str(r.get("kind"))] = kinds.get(str(r.get("kind")), 0) + 1
                    if isinstance(r.get("install"), str):
                        installs.add(r["install"])
    jobs = sorted((root / "jobs").glob("*.json")) if (root / "jobs").exists() else []
    for j in jobs:
        try:
            iid = json.loads(j.read_text()).get("install")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(iid, str):
            installs.add(iid)
    subs = sorted((root / "submissions").glob("*.json")) if (root / "submissions").exists() else []
    last = None
    if subs:
        try:
            last = json.loads(max(subs, key=lambda p: p.stat().st_mtime).read_text()).get("time")
        except (OSError, ValueError):
            pass
    size = sum(p.stat().st_size for p in root.rglob("*") if p.is_file()) if root.exists() else 0
    return dict(dir=str(root), jobs=len(jobs), parts=len(list((root / "parts").glob("*.stl"))) if (root / "parts").exists() else 0,
                labels=n_lab, labels_by_kind=kinds, installs=len(installs), submissions=len(subs), last_submission=last,
                bytes=size)


# =========================================================================== the server
class CollectServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, root, token, max_bytes=LIMITS["body"], keep_zips=False, log=print):
        if not isinstance(token, str) or len(token) < 16:
            raise ValueError("a submission token of at least 16 characters is needed (python knapsack_collect.py token)")
        self.root, self.token, self.max_bytes, self.keep_zips, self.logf = Path(root), token.encode(), int(max_bytes), \
            bool(keep_zips), log
        self.slots = threading.BoundedSemaphore(4)          # concurrent uploads (bodies are written to disk)
        self.checking = threading.Lock()                     # one submission is read, checked and merged at a time:
        #                                                      the memory of the checks stays that of one submission
        for d in ("jobs", "parts", "submissions", "incoming"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        super().__init__(addr, CollectHandler)


class CollectHandler(BaseHTTPRequestHandler):
    server_version = "knapsack-collect/1"
    timeout = 60                                             # seconds of silence before a connection is dropped

    def log_message(self, fmt, *args):                       # no client address in the log (provenance policy)
        pass

    def _say(self, msg):
        if self.server.logf:
            self.server.logf(time.strftime("%Y-%m-%d %H:%M:%S ") + msg)

    def _json(self, obj, code=200, headers=None):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        h = self.headers.get("Authorization") or ""
        tok = h[7:].strip().encode() if h[:7].lower() == "bearer " else b""
        return bool(tok) and hmac.compare_digest(tok, self.server.token)

    def do_GET(self):
        if self.path == "/health":
            return self._json(dict(ok=True, service="knapsack-collect", format=FORMAT, version=FORMAT_VERSION))
        if self.path == "/status":
            if not self._authorized():
                return self._json({"error": "unauthorized"}, 401, {"WWW-Authenticate": "Bearer"})
            d = status(self.server.root)
            d.pop("dir", None)
            return self._json(d)
        return self._json({"error": "not found"}, 404)

    def do_PUT(self):
        self.close_connection = True
        return self._json({"error": "method not allowed"}, 405)

    do_DELETE = do_PATCH = do_PUT

    def do_POST(self):
        self.close_connection = True                         # an unread body never becomes the next request
        if self.path != "/submit":
            return self._json({"error": "not found"}, 404)
        if not self._authorized():
            return self._json({"error": "unauthorized"}, 401, {"WWW-Authenticate": "Bearer"})
        if self.headers.get("Transfer-Encoding"):
            return self._json({"error": "Content-Length required"}, 411)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in ("application/zip", "application/octet-stream"):
            return self._json({"error": "a zip body expected (Content-Type application/zip)"}, 415)
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._json({"error": "Content-Length required"}, 411)
        if n <= 0:
            return self._json({"error": "empty body"}, 400)
        if n > self.server.max_bytes:
            return self._json({"error": f"submission too large (at most {self.server.max_bytes // 1_000_000} MB)"}, 413)
        if not self.server.slots.acquire(blocking=False):
            return self._json({"error": "busy, try again later"}, 503, {"Retry-After": "60"})
        tmp = []                                             # the upload's temporary file, removed before the answer
        try:
            res = self._receive(n, tmp)
        except TimeoutError:                                 # the store is locked by a long merge: try again later
            res = ({"error": "busy, try again later"}, 503, {"Retry-After": "60"})
        except (ConnectionError, OSError) as ex:
            self._say(f"submission failed: {type(ex).__name__}")
            res = ({"error": "upload failed"}, 500, None)
        finally:
            self.server.slots.release()
            for f in tmp:
                try:
                    os.unlink(f)
                except OSError:
                    pass
        try:
            return self._json(*res)
        except OSError:
            return None

    def _receive(self, n, tmp):
        """read, check and merge one submission of n bytes: (answer, HTTP code, headers)"""
        fd, f = tempfile.mkstemp(dir=self.server.root / "incoming", suffix=".part")
        tmp.append(f)
        h = hashlib.sha256()
        # a body that trickles in (or stalls) is dropped at its deadline: it never holds an upload slot for long
        deadline = time.monotonic() + min(LIMITS["max_time"], max(LIMITS["min_time"], n / LIMITS["min_rate"]))
        try:
            with os.fdopen(fd, "wb") as fh:
                left = n
                while left > 0:
                    rest = deadline - time.monotonic()
                    if rest <= 0:
                        return {"error": "upload too slow"}, 408, None
                    self.connection.settimeout(min(float(self.timeout), rest))
                    try:
                        chunk = self.rfile.read1(min(left, 1 << 16))
                    except TimeoutError:
                        return {"error": "upload too slow"}, 408, None
                    if not chunk:
                        return {"error": "body ended early"}, 400, None
                    fh.write(chunk); h.update(chunk); left -= len(chunk)
        finally:
            self.connection.settimeout(self.timeout)
        sha = h.hexdigest()
        with self.server.checking:
            return self._check_merge(f, n, sha, tmp)

    def _check_merge(self, f, n, sha, tmp):
        rec_f = self.server.root / "submissions" / f"{sha}.json"
        if rec_f.exists():                                   # a retry after a lost answer: already merged
            old = json.loads(rec_f.read_text())
            return dict(ok=True, duplicate=True, submission=old.get("id"), merged=old.get("merged")), 200, None
        try:
            src = load_source(f, strict=True)
        except Bad as ex:
            self._say(f"refused submission: {ex}")
            return {"error": f"submission refused: {ex}"}, 400, None
        rep = merge_loaded(self.server.root, src, submission=True)
        m = src["manifest"]
        short = lambda d, keys: {k: d[k] for k in keys if isinstance(d, dict) and _str(d.get(k), 80)}
        receipt = dict(id=sha[:16], sha256=sha, time=time.strftime("%Y-%m-%dT%H:%M:%S"), install=m["install"],
                       app=short(m.get("app"), ("knapsack", "rulebook")), bytes=n,
                       consent=dict(short(m["consent"], ("version", "time")), given=True), jobs=sorted(src["jobs"]),
                       merged=rep)
        _write_atomic(rec_f, json.dumps(receipt, indent=1).encode())
        if self.server.keep_zips:
            os.replace(f, self.server.root / "submissions" / f"{sha}.zip")
            tmp.remove(f)
        self._say(f"submission {sha[:16]} from install {m['install'][:8]}…: jobs +{rep['jobs_new']}, "
                  f"parts +{rep['parts_new']}, labels +{rep['labels_new']}")
        return dict(ok=True, duplicate=False, submission=sha[:16], merged=rep), 200, None


def make_server(root, token, host="127.0.0.1", port=8790, max_bytes=LIMITS["body"], keep_zips=False, log=print):
    """the collection server (call serve_forever()); port 0 = any free port (server.server_address[1])"""
    return CollectServer((host, port), root, token, max_bytes, keep_zips, log)


def _token(a):
    if a.token_file:
        return Path(a.token_file).read_text().strip()
    return a.token or os.environ.get("KNAPSACK_COLLECT_TOKEN", "")


def main(argv=None):
    ap = argparse.ArgumentParser(description="knapsack collection server and learning-store merge (stdlib only)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("token", help="print a new random submission token")
    s = sub.add_parser("serve", help="receive submissions and merge them into --dir")
    s.add_argument("--dir", required=True, help="central learning store")
    s.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1: put an HTTPS proxy in front)")
    s.add_argument("--port", type=int, default=8790)
    s.add_argument("--token", help="submission token (prefer KNAPSACK_COLLECT_TOKEN or --token-file)")
    s.add_argument("--token-file")
    s.add_argument("--max-mb", type=float, default=LIMITS["body"] / 1e6, help="largest submission in MB")
    s.add_argument("--keep-zips", action="store_true", help="keep every accepted submission zip in DIR/submissions")
    m = sub.add_parser("merge", help="merge submission zips, exported learning zips or learning folders into --dir")
    m.add_argument("sources", nargs="+")
    m.add_argument("--dir", required=True)
    m.add_argument("--install", help="install id for sources that carry none (32 hex digits)")
    m.add_argument("--strict", action="store_true", help="refuse a whole source on the first bad record")
    t = sub.add_parser("status", help="counts of a central store")
    t.add_argument("--dir", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "token":
        print(secrets.token_urlsafe(32))
    elif a.cmd == "serve":
        tok = _token(a)
        srv = make_server(a.dir, tok, a.host, a.port, int(a.max_mb * 1e6), a.keep_zips)
        print(f"knapsack_collect: serving {a.dir} at http://{a.host}:{srv.server_address[1]}/submit "
              f"(max {a.max_mb:g} MB) - Ctrl+C stops")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
    elif a.cmd == "merge":
        if a.install and not INSTALL_RE.fullmatch(a.install):
            ap.error("--install: 32 hexadecimal digits expected")
        reps = merge(a.dir, a.sources, a.install, a.strict)
        if any("error" in r for r in reps):
            return 1
    elif a.cmd == "status":
        print(json.dumps(status(a.dir), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
