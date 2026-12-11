"""
knapsack_v7 - what knapsack 7 adds around the engine (knapsack_core): the operator orients every part, the packer only
turns it about Z.

  coerce_rules    the per-part rules of knapsack 7: orientation 'upright' in the operator's rotation (rules 'R', set with
                  the rings of the part dialog) and the grouping; every other part setting is dropped (knapsack 6 job
                  files, old app payloads). The one place for the app and the command line. rotation_problem says
                  why an R that is not a rotation was dropped (the part is then packed as imported).
  V7_PINNED       the build settings knapsack 7 fixes (no learning, no relaxed orientations, no LOOSEN, the goal mix
  pin_settings    and the quality); pin_settings applies them on every path (app, command line, testbench).
  tilt_of         the tilt readout of a rotation: the angle between the part's CAD +Z and the build's up axis, and
                  which side of the part points up. Turns about Z never change it.
  enrich_summary  the data the rule panel and the reports read from a packed job: build, consumers (from the file
                  names, knapsack_names), template and copy fields, the unpacking list and the material check. It runs
                  after pack() and rewrites the job's <stem>_report.json.

No engine code here: knapsack_core and knapsack_rules carry the knapsack 7 engine edits (marked "v7:").
"""
from __future__ import annotations

import json, math, re
from datetime import datetime
from pathlib import Path

import numpy as np

import knapsack_core as pc
import knapsack_rules as rb

# ============================================================================ per-part rules
PART_KEYS = ("orientation", "R", "grouping")     # what coerce_rules keeps


def _rot(v):
    """a rotation matrix (3 x 3, orthonormal, det +1 within 1e-3; made exactly orthonormal), else None"""
    try:
        R = np.asarray(v, float).reshape(3, 3)
    except (TypeError, ValueError):
        return None
    if not np.all(np.isfinite(R)) or np.abs(R @ R.T - np.eye(3)).max() > 1e-3 or np.linalg.det(R) < 0.5:
        return None
    U, _, Vt = np.linalg.svd(R)
    R = U @ Vt
    return [[round(float(x), 9) for x in row] for row in R]


def rotation_problem(v):
    """None when v (a part's rules 'R') is absent or a rotation that coerce_rules keeps (the identity included), else
    why coerce_rules drops it: the part is then packed as imported (tilt 0), and the operator should be told"""
    if v is None:
        return None
    try:
        R = np.asarray(v, float).reshape(3, 3)
    except (TypeError, ValueError):
        return "not a 3 x 3 matrix"
    if not np.all(np.isfinite(R)):
        return "not a finite matrix"
    orthonormal = np.abs(R @ R.T - np.eye(3)).max() <= 1e-3
    if orthonormal and np.linalg.det(R) < 0:
        return "a mirror image, not a rotation"
    if not orthonormal or np.linalg.det(R) < 0.5:
        return "not a rotation (scaled or skewed)"
    return None


def coerce_rules(p):
    """v7 per-part rules: the operator's orientation (upright + R) and grouping; every other key is dropped. 'auto',
    'free', 'fixed' and the legacy 'orientations' all become 'upright'; R is kept when it is a rotation other than the
    identity; grouping when it is 'grouped' or 'scattered' (else the build's grouping applies)"""
    p = p if isinstance(p, dict) else {}
    r = {"orientation": "upright"}
    R = _rot(p.get("R"))
    if R is not None and np.abs(np.asarray(R) - np.eye(3)).max() > 1e-6:
        r["R"] = R
    if p.get("grouping") in ("grouped", "scattered"):
        r["grouping"] = p["grouping"]
    return r


# ============================================================================ pinned build settings
# quality and search as chosen by the release comparison against knapsack 6.3 (tools/bench_v7.py, spec 2.10; the table
# is in NOTES.md): fast search at quality 0.5 with turns in 90 deg steps was lowest and had the fewest P-JUMPS violations
V7_PINNED = dict(learn_log=False, use_learned="off", learned_weights=None,
                 loosen="off", relax_orientation=False,           # inert for upright parts; pinned so logs and reports say so
                 priority="balanced", emphasis=None,               # no goal UI in v7
                 quality=0.5, search="fast",                       # chosen by the release comparison
                 optimize=True)


# defaults of knapsack 7 that the operator can still change (app, command line); the step of the turns about Z is the
# one the release comparison chose. Settings keeps its own default, which the 6.x tests and the testbench rely on
V7_DEFAULTS = dict(orient_level="fast")


def pinned_text(settings=None):
    """the operator report's Setup line on the pinned values (spec 2.6)"""
    step = rb.V7_STEP.get(str(getattr(settings, "orient_level", V7_DEFAULTS["orient_level"])),
                          rb.V7_STEP[V7_DEFAULTS["orient_level"]])
    return (f"Orientation: set by the operator; the packer turns parts about Z only ({step:g}° steps). Goal mix "
            f"{V7_PINNED['priority']} and quality {V7_PINNED['quality']:g} are fixed in knapsack 7.")


def _value_text(v):
    return "none" if v is None else ("on" if v is True else "off" if v is False else str(v))


def pin_settings(s, given=(), log=None):
    """the build settings knapsack 7 fixes (V7_PINNED), set on s, which is changed in place and returned. given: the
    keys a job file or the command line set; each pinned one among them gets one log line 'knapsack 7: <key> is fixed
    at <value>'"""
    for k, v in V7_PINNED.items():
        if log is not None and k in given:
            log(f"knapsack 7: {k} is fixed at {_value_text(v)}")
        setattr(s, k, dict(v) if isinstance(v, dict) else v)
    return s


# ============================================================================ build ID
BUILD_ID_MAX = 60
_BUILD_ID_RE = re.compile(r"[A-Za-z0-9_.-]{1,%d}" % BUILD_ID_MAX)
BUILD_ID_FORMAT = (f"The build ID must be 1-{BUILD_ID_MAX} characters of A-Z, a-z, 0-9, '_', '.' and '-', not "
                   f"starting with a dot.")


def default_build_id(now=None, file_names=None):
    """build_YYYYMMDD_HHMM in local time (never the output file name, which is often a customer's file name). With the
    job's file_names, the first of these that passes the privacy check (an order number has 3-10 digits, so the date
    or the time can be one): build_YYYYMMDD_HHMM, build_YYYYMMDD_HHMMSS, build_YYYYMMDDHHMM (12 digits, never an
    order number); the first form when all fail (build_id_error then says why)"""
    now = now or datetime.now()
    forms = [now.strftime(f) for f in ("build_%Y%m%d_%H%M", "build_%Y%m%d_%H%M%S", "build_%Y%m%d%H%M")]
    if file_names is None:
        return forms[0]
    return next((b for b in forms if build_id_error(b, file_names) is None), forms[0])


def sanitize_build_id(text):
    """text made a valid build ID: letters folded to ASCII, every other run of characters -> '_', no leading dot, at
    most BUILD_ID_MAX characters; the default build ID when nothing is left"""
    s = str(text or "")
    try:
        import knapsack_names as kn
        s = kn.ascii_fold(s)
    except Exception:
        pass
    s = re.sub(r"[^A-Za-z0-9_.-]+", "_", s).lstrip(".")[:BUILD_ID_MAX].strip("_")
    return s or default_build_id()


def build_id_error(build_id, file_names=()):
    """None when build_id may be used, else the message: the format (BUILD_ID_FORMAT, with a suggestion that passes
    both checks), then the privacy check of knapsack_names.build_id_problem (a consumer's name or order number of the
    job's files would appear in every consumer's report)"""
    import knapsack_names as kn
    b, names = str(build_id or ""), [str(f) for f in file_names or ()]
    if not _BUILD_ID_RE.fullmatch(b) or b.startswith("."):
        for example in (sanitize_build_id(b), default_build_id(), default_build_id(file_names=names)):
            if (_BUILD_ID_RE.fullmatch(example) and not example.startswith(".")
                    and kn.build_id_problem(example, names) is None):
                return f"{BUILD_ID_FORMAT} For example: {example}"
        return BUILD_ID_FORMAT
    return kn.build_id_problem(b, names)


# ============================================================================ tilt readout
_SIGN = {1: "+", -1: "−"}                     # U+2212 minus, as in the dialog
# the six CAD axes; on a tie the first one wins (Z before Y before X, + before -)
_AXES = [(f"{_SIGN[sg]}{n}", sg * np.eye(3)[k]) for n, k in (("Z", 2), ("Y", 1), ("X", 0)) for sg in (1, -1)]


def tilt_of(R):
    """the fixed tilt readout of rotation R (part (CAD) frame -> build frame, as rules 'R'; the imported orientation is
    the identity):
      tilt_deg  angle between the part's CAD +Z and the build's up axis, degrees(arccos(R[2][2]))
      up_part   u = R[2], the build's up direction in CAD coordinates (unit vector)
      axis_up   the CAD axis (+X, -X, +Y, -Y, +Z, -Z; minus as U+2212) closest to u: the side that points up
      lean_deg  the angle between u and axis_up
      lean_to   the CAD axis (not +-axis_up) towards which u leans, None when lean_deg < 0.05
      text      [line 1, line 2] as the dialog shows them (web/rater.js tiltText)
    Turns about Z by the packer (left multiplication) do not change R[2]; a turn about the part's own Z before the
    tilt (right multiplication) changes u but not the tilt. Test vectors: test/data/tilt_cases.json."""
    R = np.asarray(R, float).reshape(3, 3)
    u = R[2] / max(float(np.linalg.norm(R[2])), 1e-12)
    tau = math.degrees(math.acos(float(np.clip(R[2, 2], -1.0, 1.0))))
    dots = np.round([float(u @ a) for _, a in _AXES], 9)
    i = int(np.argmax(dots))
    name, a = _AXES[i]
    delta = math.degrees(math.acos(float(np.clip(u @ a, -1.0, 1.0))))
    lean_to = None
    if delta >= 0.05:
        v = u - float(u @ a) * a
        others = [(n, b) for n, b in _AXES if abs(float(b @ a)) < 0.5]
        lean_to = others[int(np.argmax(np.round([float(v @ b) for _, b in others], 9)))][0]
    if tau < 0.05:
        text = ["Tilt from imported 0.0°", "As imported (CAD +Z up)"]
    elif tau > 179.95:
        text = ["Tilt from imported 180.0°", "Upside down (CAD −Z up)"]
    elif lean_to is None:
        text = [f"Tilt from imported {tau:.1f}°", f"Up: CAD {name}"]
    else:
        text = [f"Tilt from imported {tau:.1f}°", f"Up: CAD {name}, {delta:.1f}° towards CAD {lean_to}"]
    return dict(tilt_deg=round(tau, 4), up_part=[round(float(x), 6) for x in u], axis_up=name,
                lean_deg=round(delta, 4), lean_to=lean_to, text=text)


def spin_deg(R, B=None):
    """the packer's turn about Z of a copy in pose R whose operator rotation is B: atan2((R B^T)[1,0], (R B^T)[0,0])"""
    S = np.asarray(R, float) @ (np.eye(3) if B is None else np.asarray(B, float)).T
    return round(math.degrees(math.atan2(S[1, 0], S[0, 0])), 3)


# ============================================================================ engine data for the panel and reports
def _names():
    try:
        import knapsack_names as kn
        import knapsack_consumers as kc
    except ImportError as ex:
        raise RuntimeError(f"knapsack 7 needs knapsack_names and knapsack_consumers ({ex})") from ex
    return kn, kc


def _key(t):
    return t.uid or t.name


def _all_templates(templates, placed, unplaced):
    """the job's templates: the given ones, then those only the placements know (the small-parts cage)"""
    out, ids = [], set()
    for t in list(templates or []) + [p.template for p in placed or []] + [t for t, _ in unplaced or []]:
        if id(t) not in ids:
            ids.add(id(t))
            out.append(t)
    return out


def _is_cage(t):
    return t.source == rb.CAGE_SRC


def _box_centre(p):
    if p.lo is not None and p.hi is not None:
        lo, hi = np.asarray(p.lo, float), np.asarray(p.hi, float)
    else:
        V = np.asarray(p.template.mesh.vertices, float) @ np.asarray(p.R, float).T + np.asarray(p.t, float)
        lo, hi = V.min(0), V.max(0)
    return (lo + hi) / 2.0


def axis_text(d, frame=""):
    """a direction as the dominant axis with its sign ('+Z'), or two axes in X, Y, Z order when the second component
    is >= 0.38 ('−X+Z'); frame 'box' adds ' (up)' / ' (down)' to a pure +Z / -Z"""
    d = np.asarray(d, float)
    n = float(np.linalg.norm(d))
    if n < 1e-12:
        return None
    d = d / n
    order = np.argsort(-np.abs(d), kind="stable")
    use = sorted([int(order[0])] + ([int(order[1])] if abs(d[order[1]]) >= 0.38 else []))
    txt = "".join(f"{_SIGN[1 if d[k] > 0 else -1]}{'XYZ'[k]}" for k in use)
    if frame == "box" and use == [2]:
        txt += " (up)" if d[2] > 0 else " (down)"
    return txt


def unpacking(summary, placed, consumer_of=None):
    """summary['unpacking'] (spec 5.8): the nested copies in the engine's verified take-apart order, each with its host
    chain and its way out (box frame and the host's CAD frame), the small-parts cage and its contents, the copies the
    final check left out and whether the layout comes apart part by part. consumer_of(template) -> consumer key or
    None. Built from summary['nesting'], summary['nest_check'], summary['cage'] and the placements only."""
    consumer_of = consumer_of or (lambda t: None)
    by_name = {p.name: p for p in placed or []}
    nest = [r for r in (summary.get("nesting") or []) if isinstance(r, dict) and r.get("copy")]
    nc = summary.get("nest_check") or {}
    host_of = {r["copy"]: r.get("host") for r in nest}
    rank = {}
    for item in nc.get("order") or []:
        name = item[0] if isinstance(item, (list, tuple)) and item else item
        if name in host_of and name not in rank:
            rank[name] = len(rank)
    rows = []
    for n, r in enumerate(nest):
        p, h = by_name.get(r["copy"]), by_name.get(r.get("host"))
        chain, seen, k = [], {r["copy"]}, r.get("host")
        while k and k not in seen:                       # the host, the host's host, ...
            chain.append(k)
            seen.add(k)
            k = host_of.get(k)
        d = r.get("direction")
        dbox = np.asarray(d, float) / max(float(np.linalg.norm(d)), 1e-12) if d is not None else None
        dhost = (np.asarray(h.R, float).T @ dbox) if (dbox is not None and h is not None) else None
        anchor = _box_centre(p) if p is not None else None
        path = r.get("path_mm")
        exit_ = anchor + (float(path) + 10.0) * dbox if (anchor is not None and dbox is not None and path is not None) else None
        rows.append(dict(
            step=(rank.get(r["copy"], len(rank)), n), copy=r["copy"], template=p.template.name if p is not None else None,
            consumer=consumer_of(p.template) if p is not None else None,
            host=r.get("host"), host_template=h.template.name if h is not None else None,
            host_consumer=consumer_of(h.template) if h is not None else None,
            chain=chain, depth=len(chain),
            dir_box=[round(float(x), 4) for x in dbox] if dbox is not None else None,
            dir_text=axis_text(dbox, "box") if dbox is not None else None,
            dir_host=[round(float(x), 4) for x in dhost] if dhost is not None else None,
            dir_host_text=f"along the host's CAD {axis_text(dhost)}" if dhost is not None else None,
            anchor_mm=[round(float(x), 1) for x in anchor] if anchor is not None else None,
            exit_mm=[round(float(x), 1) for x in exit_] if exit_ is not None else None,
            path_mm=path, clearance_mm=r.get("clearance_mm"), required_mm=r.get("required_mm")))
    # the engine's take-apart order; copies it does not list (none expected) come last, in their summary order
    rows.sort(key=lambda x: x["step"])
    for i, x in enumerate(rows):
        x["step"] = i + 1
    cage_p = next((p for p in placed or [] if _is_cage(p.template)), None)
    cs = summary.get("cage") or {}
    cage = dict(present=cage_p is not None,
                size_mm=list(cs.get("size_mm")) if cs.get("size_mm") is not None else (
                    [round(float(x), 1) for x in np.asarray(cage_p.template.mesh.extents)] if cage_p is not None else None),
                anchor_mm=[round(float(x), 1) for x in _box_centre(cage_p)] if cage_p is not None else None,
                contents=[dict(copy=p.name, template=p.template.name, consumer=consumer_of(p.template))
                          for p in placed or [] if (p.template.info or {}).get("in_cage") and not _is_cage(p.template)])
    return dict(nested=rows, cage=cage, removed=list(nc.get("removed") or []), order_ok=bool(nc.get("order_ok", True)))


def _terms_text(terms, prio, n=3):
    """'term (rule id) contribution; ...' of the n largest weighted terms (as the engine's report rows)"""
    ex = [e for e in rb.explain_terms(terms, prio) if e[4] > 0.005][:n]
    return "; ".join(f"{k} ({rid}) {c:.2f}" for k, rid, v, w, c in ex)


def enrich_summary(summary, placed, unplaced, templates, settings, meta=None):
    """the engine data of knapsack 7 for the rule panel and the reports, added to summary (changed in place and
    returned) after pack(); the job's <stem>_report.json (summary['files']['json']) is rewritten with it.
    meta = {build_id, printer, material_check ('warn' | 'off'), logo, company} (app payload / command line). Adds:
      build           {id, packed_at (ISO local, minutes), printer, material, material_label, profile, version,
                      release_date}
      templates[i]    consumer (key or None), source (file name), volume, order, part_label, material_token,
                      material_family, material_check ('ok' | 'mismatch' | 'unknown' | 'off'), near_miss
      consumers       knapsack_consumers.consumer_table rows plus copies_requested and copies_placed
      parts           pc.report_rows when absent; each row gets consumer, tilt_deg, up_part, spin_deg, nested_in, and
                      hp_penalty / hp_terms recomputed from the copy's pose (the engine's are 0 for upright parts)
      unpacking       the unpacking list (unpacking(), spec 5.8)
      material_check  [{template, key, token, family, build, status, text}] per part type (spec 4.5)
    The consumer always comes from the file name (knapsack_names.consumer_of(t), from t.source), never from t.info."""
    kn, kc = _names()
    meta = dict(meta or {})
    mode = "off" if str(meta.get("material_check") or "warn").lower() == "off" else "warn"
    material = str(getattr(settings, "material", "PA12") or "PA12")
    tlist = _all_templates(templates, placed, unplaced)
    users = [t for t in tlist if not _is_cage(t)]
    fns = {id(t): kn.consumer_of(t) for t in users}

    def ckey(t):
        f = fns.get(id(t))
        if f is None and not _is_cage(t):
            f = fns[id(t)] = kn.consumer_of(t)
        return f.consumer_key if f is not None and f.recognised else None

    summary["build"] = dict(id=meta.get("build_id") or default_build_id(),
                            packed_at=datetime.now().isoformat(timespec="minutes"), printer=meta.get("printer"),
                            material=material, material_label=pc.MATERIALS.get(material, material),
                            profile=getattr(settings, "print_profile", None), version=pc.__version__,
                            release_date=getattr(pc, "__date__", None))
    # ---- part types
    checks = {}
    for t in users:
        f = fns[id(t)]
        checks[id(t)] = kn.material_check(f.material_token, material, mode)
    by_name = {t.name: t for t in tlist}
    by_key = {_key(t): t for t in tlist}
    trows = summary.get("templates")
    if not isinstance(trows, list):
        trows = [dict(key=_key(t), name=t.name) for t in tlist]
    for row in trows:
        t = by_name.get(row.get("name")) or by_key.get(row.get("key"))
        if t is None:
            continue
        if _is_cage(t):
            row.update(consumer=None, source=Path(str(t.source)).name, volume=None, order=None, part_label=None,
                       material_token=None, material_family=None, material_check=None, near_miss=None, cage=True)
            continue
        f, mc = fns[id(t)], checks[id(t)]
        row.update(consumer=ckey(t), source=f.source, volume=f.volume, order=f.order, part_label=f.part_label,
                   material_token=f.material_token, material_family=kn.material_family(f.material_token),
                   material_check=mc.get("status"), near_miss=f.near_miss)
    summary["templates"] = trows
    summary["material_check"] = [dict(template=t.name, key=_key(t), token=fns[id(t)].material_token,
                                      family=checks[id(t)].get("family"), build=material,
                                      status=checks[id(t)].get("status"), text=checks[id(t)].get("text"))
                                 for t in users]
    # ---- consumers
    cons = kc.consumer_table([(_key(t), Path(str(t.source)).name) for t in users])
    for c in cons:
        keys = set(c.get("templates") or [])
        ids = {id(t) for t in users if _key(t) in keys}
        c["copies_requested"] = int(sum(int(t.qty) for t in users if id(t) in ids))
        c["copies_placed"] = sum(1 for p in placed or [] if id(p.template) in ids)
    summary["consumers"] = cons
    # ---- copies
    rows = summary.get("parts")
    if not isinstance(rows, list):
        rows = pc.report_rows(placed, unplaced, settings)
    hosts = {r.get("copy"): r.get("host") for r in (summary.get("nesting") or []) if isinstance(r, dict)}
    pmap = {p.name: p for p in placed or []}
    umap = {f"{t.name}_{c}": t for t, c in unplaced or []}
    prios, pens = {}, {}
    for row in rows:
        name = row.get("part")
        p = pmap.get(name) if row.get("placed", True) else None
        t = p.template if p is not None else umap.get(name)
        if t is None:
            continue
        B = rb.base_rotation(t.rules)
        row["consumer"] = ckey(t)
        if p is None:                                    # not placed: the operator's tilt, no pose
            tl = tilt_of(np.eye(3) if B is None else B)
            row.update(tilt_deg=tl["tilt_deg"], up_part=tl["up_part"], spin_deg=None)
            continue
        tl = tilt_of(p.R)
        row.update(tilt_deg=tl["tilt_deg"], up_part=tl["up_part"], spin_deg=spin_deg(p.R, B))
        row.setdefault("nested_in", hosts.get(name, "") or "")
        if _is_cage(t):
            continue
        if id(t) not in prios:
            prios[id(t)] = rb.part_weights(t, settings)
        k = (id(t), np.round(np.asarray(p.R, float), 6).tobytes())
        if k not in pens:                                # copies of one part share a few poses
            pens[k] = rb.hp_penalty(t, p.R, prios[id(t)], with_xsec=False)
        pen, terms = pens[k]
        row.update(hp_penalty=round(float(pen), 3), hp_terms=_terms_text(terms, prios[id(t)]))
    summary["parts"] = rows
    summary["unpacking"] = unpacking(summary, placed, ckey)
    _rewrite_json(summary)
    return summary


V7_KEYS = ("build", "templates", "consumers", "parts", "unpacking", "material_check")


def _rewrite_json(summary):
    """the knapsack 7 keys into the job's <stem>_report.json (as the engine adds its timing there); a missing or
    unreadable file is left alone"""
    jp = (summary.get("files") or {}).get("json")
    if not jp or not Path(jp).is_file():
        return
    try:
        jd = json.loads(Path(jp).read_text())
        for k in V7_KEYS:
            jd[k] = summary[k]
        Path(jp).write_text(json.dumps(jd, indent=1, default=float))
    except Exception:
        pass
