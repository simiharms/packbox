"""
knapsack_report_marks - the numbered issue markers of the build report (knapsack 7).

    issues = collect_issues(job, rows)          # the issues of a build: audit rows, unplaced copies, material mismatches
    anchor_issues(job, issues, views)           # where each one sits in the build, and the view that shows it
    number_issues(issues, code_rank)            # 1..N: severity, kind, consumer, height, x
    images = place_view(rect, anchors)          # one view's images: the view, its overflow views and zoomed crops,
                                                # each with its markers laid out without clutter
    draw_markers(page, image, issues, x, y)     # the numbered circles with their arrows, on a layer above the image

Every issue with a position gets exactly one numbered marker, in the view that shows it best (iso, then top, then
front); the same number is used in the issue list, on the fused-area chart and on the unpacking page. An issue without
a position (the whole build, unplaced copies) is listed only. A view holds at most 30 markers; the rest go to overflow
views of the same camera, and a crowded spot (more than 12 markers within 40 x 40 mm of the page, or more than 6
within 15 x 15 mm) gets a zoomed crop. The further issues of one copy point at different spots of it.

Marker layout (layout_markers): each label is a circle of 2.4 mm radius placed greedily in issue order (severity
first) at 7, 11 or 15 mm from its anchor, up-right first; a label keeps 5.6 mm from every other label and 3 mm from
every other anchor, its arrow crosses no earlier arrow and passes no closer than 2.4 mm to another label. Of the places
that meet these rules the first one on free ground is taken (no part under the label), else the first one. A label that
finds no such place goes to a margin rail beside the image (slots 5.8 mm apart), in the order of the anchors' height.

Severity colours (the report's status tokens): ERROR #7f1d1d, FAIL #b91c1c, WARN #b45309, AMBIG #6d28d9 (shown as
CHECK). A marker is filled with its severity colour, with a thin ink edge inside a white halo, so it stands out on any
consumer colour; the number, the icon in the list and the halo carry the distinction, never the hue alone. An anchor
that no view shows (inside the build) gets a hollow marker and a dashed arrow in the iso view.
"""
from __future__ import annotations

import logging
import math

import numpy as np

import knapsack_report as kr
import knapsack_rules as rb

log = logging.getLogger("knapsack.report")

SEVERITIES = ("ERROR", "FAIL", "WARN", "AMBIG")
SEV_COLOR = {"ERROR": "#7f1d1d", "FAIL": "#b91c1c", "WARN": "#b45309", "AMBIG": "#6d28d9"}
SEV_ICON = {"ERROR": "✕", "FAIL": "✕", "WARN": "▲", "AMBIG": "?"}
SEV_WORD = {"ERROR": "ERROR", "FAIL": "FAIL", "WARN": "WARN", "AMBIG": "CHECK"}
KIND_RANK = {"face": 0, "copy": 0, "pair": 0, "height": 1, "build": 2, "unplaced": 2}
GAP_RULES = ("INV-gap", "C-GAP", "C-DENSEGAP")
HEIGHT_RULES = ("P-JUMPS", "JUMPS")
INERT_RULES = ("ORI-lock",)          # relaxed / hand-turned / loosened copies: inert in knapsack 7 (operator orientation)
RULE_BIT = {d["rule"]: d["key"] for d in rb.ISSUES}
RULE_BIT["O-FIRST"] = "capil"        # the capil bit holds the flat first layers too (knapsack_audit.ISSUE_TERMS)
VIEW_ORDER = ("iso", "top", "front")

# marker geometry, mm on the page
MARK_R = 2.4                         # label circle radius (4.8 mm across)
HALO = 0.42                          # the white halo around it (1.2 pt)
LABEL_SEP = 5.6                      # between label centres
ANCHOR_SEP = 3.0                     # a label from every other anchor
LEADER_PASS = 2.4                    # an arrow from another label's centre
MARGIN = 1.0                         # a label inside its image
RADII = (7.0, 11.0, 15.0)
ANGLES = (45, 135, 315, 225, 90, 0, 180, 270, 30, 150, 330, 210)    # degrees, up-right first
RAIL_GAP = 4.0                       # the margin rail's centre line from the image edge
RAIL_STEP = 5.8
MAX_PER_IMAGE = 30
CLUSTER_MM, CLUSTER_N = 40.0, 12     # more than 12 anchors within a 40 x 40 mm square: a zoomed crop
KNOT_MM, KNOT_N = 15.0, 6            # and more than 6 within 15 x 15 mm: their labels would hide the parts around
ZOOM_PAD = 10.0                      # mm around a zoomed cluster
HEIGHT_MERGE_MM = 5.0                # fused-area violations within 5 mm of each other: one issue


# =========================================================================== issues
def _issue(**kw):
    d = dict(n=None, severity="WARN", rule="", title="", what="", action="", source="", consumer=None, consumers=[],
             template=None, copies=[], kind="build", bit=None, pair=None, z_mm=None, anchor_mm=None, view=None,
             view_key=None, visible=False, marker_copy=None, screen=None, image=None, nested=False)
    d.update(kw)
    return d


def rule_title(rid):
    r = rb.RULE_BY_ID.get(str(rid))
    if r:
        return r["title"]
    return kr._invariant_title(str(rid)) or str(rid)


def short_source(rid):
    """the first source of a rule, cut to the document and page ('HP56 p14'); 'knapsack default (PB)' for PB"""
    r = rb.RULE_BY_ID.get(str(rid))
    src = (r or {}).get("sources") or []
    if not src:
        return ""
    s = str(src[0])
    if s.startswith("PB"):
        return "knapsack default (PB)"
    return s.split(" (")[0].split(",")[0].strip()


def _fix_of(rid, bit=None):
    d = next((x for x in rb.ISSUES if x["key"] == bit), None) if bit else None
    d = d or next((x for x in rb.ISSUES if x["rule"] == rid), None)
    return d["fix"] if d else ""


TILT_ACTION = "change the part's tilt in the part dialog (its rule panel shows this rule)"


def _relabel(job, text):
    """an audit text with the copies and part types named as the report names them ('B cover-plate 1' for the copy
    name 'pa12_hp-Ben_Beispiel-100002_O1-cover-plate_1'): the audit writes file stems"""
    rx, names = getattr(job, "_relabel", (None, None))
    if names is None:
        names = {p.name: job.label_of(p) for p in job.placed}
        for t, c in job.unplaced_t:
            names.setdefault(f"{t.name}_{c}", f"{job.code_of(t)} {job.part_label(t)} {c}".strip())
        for t in job.templates:
            names.setdefault(t.name, f"{job.code_of(t)} {job.part_label(t)}".strip())
        import re
        rx = re.compile("|".join(re.escape(k) for k in sorted(names, key=len, reverse=True))) if names else None
        try:
            job._relabel = (rx, names)
        except Exception:
            pass
    return rx.sub(lambda m: names[m.group(0)], text) if rx is not None and text else text


def _clip(s, n):
    return s if len(s) <= n else s[:n].rstrip() + " ..."


def _value(job, row):
    return _clip(_relabel(job, str(row.get("value") or "").strip()), 220)


def _expected(row):
    e = str(row.get("expected") or "").strip()
    return f" (expected {e})" if e and e not in ("-", "") else ""


def _what(job, row):
    return _value(job, row) + _expected(row)


def _action(job, row, rid, bit=None):
    """what to do about a row: the rule book's fix; for an orientation rule without one the operator's own remedy
    (in knapsack 7 the operator sets the tilt, so the audit's notes on the packer's choice do not apply); else the
    audit's note"""
    fix = _fix_of(rid, bit)
    if fix:
        return fix
    if rid.startswith("O-"):
        return TILT_ACTION
    return _clip(_relabel(job, str(row.get("note") or "").strip()), 200)


def _edge_text(job, row, cps):
    """P-EDGE for the copies of one part type: each copy's distance to the nearest side wall (the audit's one row
    lists every part in the band)"""
    X, Y = job.box[0], job.box[1]
    ds = []
    for q in sorted(cps, key=lambda q: q.copy):
        lo, hi = kr._bounds(q)
        ds.append((q.copy, float(min(lo[0], lo[1], X - hi[0], Y - hi[1]))))
    n = len(ds)
    return (f"{n} cop{'y' if n == 1 else 'ies'} close to a side wall: " + ", ".join(
        f"copy {c} at {d:.1f} mm" for c, d in ds[:6]) + (" ..." if n > 6 else ""))


def _row_subject(job, row, by_name):
    """(template, copies) of a row that names its subject in the 'part' field only (FLOOR: 'could drop 52 mm' of a
    copy, 'its bounding box fits' of an unplaced part type), else (None, [])"""
    part = str(row.get("part") or "").strip()
    if part in by_name:
        return by_name[part].template, [part]
    best = None
    for t in job.templates:
        if part == t.name or part.startswith((t.name + " (", t.name + ": ")):
            best = t if best is None or len(t.name) > len(best.name) else best
    return best, []


def worse(a, b):
    """the worse of two statuses (None counts as nothing)"""
    if a is None:
        return b
    if b is None:
        return a
    return a if kr.STATUS_RANK.get(a, 0) >= kr.STATUS_RANK.get(b, 0) else b


def collect_issues(job, rows):
    """the issues of a build, unnumbered (spec 5.3): audit rows with status ERROR, FAIL, WARN or AMBIG (copy-level rows
    of one template and rule merged; every violating pair of a gap row its own issue; fused-area violations clustered
    within 5 mm; other build-level rows listed), then the unplaced copies per part type (FAIL INV-count) and the
    material mismatches per part type (WARN B-MATERIAL). Rows that are inert in knapsack 7 (the orientation lock's
    relaxed / hand-turned / loosened copies) and INFO / PASS rows are left out. job: the report's _Job (placed,
    unplaced_t, jumps, consumer_key(t), label_of(p))."""
    rows = [r for r in rows or [] if isinstance(r, dict)]
    by_name = {p.name: p for p in job.placed}
    out, merged, height_rows, pair_of = [], {}, [], {}
    for r in rows:
        st = str(r.get("status", "")).upper()
        if st not in SEVERITIES:
            continue
        rid = str(r.get("rule", ""))
        if rid in INERT_RULES:
            continue
        if rid in HEIGHT_RULES:
            height_rows.append((st, r))
            continue
        pairs = [pr for pr in (r.get("pairs") if isinstance(r.get("pairs"), list) else [])
                 if isinstance(pr, (list, tuple)) and len(pr) >= 4] if rid in GAP_RULES else []
        if pairs:                                       # a flagged gap row without a pair (a build gap set below
            for pr in pairs:                            # 5 mm, no pair too close) is listed like any other row
                a, b, d, need = str(pr[0]), str(pr[1]), kr._num(pr[2]), kr._num(pr[3])
                pk = frozenset((a, b))
                if pk in pair_of:                       # the same pair from another gap rule: one issue, the larger
                    have = pair_of[pk]                  # requirement and the worse status, both rule ids named
                    if rid not in have["rules"]:
                        have["rules"].append(rid)
                        have["rule"] = " / ".join(sorted(have["rules"], key=GAP_RULES.index))
                    have["severity"] = worse(have["severity"], st)
                    if need is not None and need > have["need"] + 1e-9:
                        have["need"] = need
                        have["what"] = have["what"].rsplit(" (min ", 1)[0] + f" (min {kr._f(need, 1)} mm)"
                    continue
                pa, pb = by_name.get(a), by_name.get(b)
                ka = job.consumer_key(pa.template) if pa is not None else None
                kb = job.consumer_key(pb.template) if pb is not None else None
                la = job.label_of(pa) if pa is not None else a
                lb = job.label_of(pb) if pb is not None else b
                iss = _issue(severity=st, rule=rid, title=rule_title(rid), kind="pair", pair=(a, b),
                             copies=[a, b], template=pa.template.name if pa is not None else None,
                             consumer=ka, consumers=[ka, kb], rules=[rid], need=need or 0.0,
                             what=(f"{kr._f(d, 2)} mm between {la} and {lb} (min {kr._f(need, 1)} mm)"),
                             action="move one of them or pack again with more room", source=short_source(rid))
                pair_of[pk] = iss
                out.append(iss)
            continue
        cps = [str(c) for c in (r.get("copies") or []) if str(c) in by_name]
        if cps:
            kind = "face" if rid in RULE_BIT else "copy"
            by_t = {}
            for c in cps:
                by_t.setdefault(id(by_name[c].template), []).append(c)
            for cs in by_t.values():
                t = by_name[cs[0]].template
                cage = job.is_cage(t)
                key = (rid, id(t), kind, st)
                val = _edge_text(job, r, [by_name[c] for c in cs]) if rid == "P-EDGE" else _value(job, r)
                if key in merged:
                    have = merged[key]["copies"]
                    have.extend(c for c in cs if c not in have)
                    merged[key]["values"].setdefault(val, []).extend(cs)
                    continue
                iss = _issue(severity=st, rule=rid, title=rule_title(rid), kind=kind, bit=RULE_BIT.get(rid),
                             template=t.name, copies=list(cs), consumer="build" if cage else job.consumer_key(t),
                             what=val + _expected(r), action=_action(job, r, rid, RULE_BIT.get(rid)),
                             source=short_source(rid), nested=rid == "P-NEST", values={val: list(cs)},
                             expected=_expected(r))
                merged[key] = iss
                out.append(iss)
            continue
        t, cs = _row_subject(job, r, by_name)             # a build-level row (no marker); its part named when it has one
        out.append(_issue(severity=st, rule=rid, title=rule_title(rid), kind="build", copies=cs,
                          template=t.name if t is not None else None,
                          consumer="build" if t is None or job.is_cage(t) else job.consumer_key(t),
                          what=_what(job, r), action=_action(job, r, rid), source=short_source(rid),
                          nested=rid == "P-NEST"))
    for iss in merged.values():                         # copies of one part type with different values: each value
        vals, exp = iss.pop("values"), iss.pop("expected")   # with its copies (the first three), the expected once
        if len(vals) > 1:
            num = lambda cs: ", ".join(str(by_name[c].copy) for c in cs)
            iss["what"] = "; ".join(f"cop{'y' if len(cs) == 1 else 'ies'} {num(cs)}: {w}"
                                    for w, cs in list(vals.items())[:3]) + (" ..." if len(vals) > 3 else "") + exp
    out += _height_issues(job, height_rows)
    # unplaced copies, per part type
    unpl = {}
    for t, c in job.unplaced_t:
        unpl.setdefault(id(t), (t, []))[1].append(f"{t.name}_{c}")
    for t, names in unpl.values():
        n = len(names)
        out.append(_issue(severity="FAIL", rule="INV-count", title="Every requested copy placed", kind="unplaced",
                          template=t.name, copies=names, consumer=job.consumer_key(t),
                          what=f"{n} cop{'y' if n == 1 else 'ies'} not placed",
                          action="split the job, reduce the quantity or check that the part fits the box in a turn about Z",
                          source="knapsack default (PB)"))
    # material mismatches (summary.material_check), per part type
    tmap = {t.name: t for t in job.templates}
    for m in job.s.get("material_check") or [] if isinstance(job.s.get("material_check"), list) else []:
        if not isinstance(m, dict) or m.get("status") != "mismatch":
            continue
        t = tmap.get(str(m.get("template")))
        out.append(_issue(severity="WARN", rule="B-MATERIAL", title="File material and build material", kind="build",
                          template=t.name if t is not None else m.get("template"),
                          copies=[p.name for p in job.placed if t is not None and p.template is t],
                          consumer=job.consumer_key(t) if t is not None else None,
                          what=str(m.get("text") or "the file names another material"),
                          action="check the material of the file or of the build", source="knapsack default (PB)"))
    return out


def _jump_text(v, jm):
    kind, z = str(v.get("kind", "")).lower(), kr._num(v.get("z_mm"))
    val, lim = kr._num(v.get("value")), kr._num(v.get("limit"))
    pc_ = lambda x: "-" if x is None else f"{100 * x:.0f} %"
    if kind in ("1mm", "5mm"):
        return (f"fused area changes {pc_(val)} {'within 1 mm' if kind == '1mm' else 'over 5 mm'} at {kr._f(z, 0)} mm "
                f"(limit {pc_(lim)})")
    if kind in ("peak", "onset", "finish"):
        lab = {"peak": "peak layer", "onset": "large start", "finish": "large finish"}[kind]
        return f"{lab} {'-' if val is None else f'{val:.2f}×'} the reference area at {kr._f(z, 0)} mm (limit {'-' if lim is None else f'{lim:g}×'})"
    if "gap" in kind:
        return f"near-zero fused area at {kr._f(z, 0)} mm"
    return f"fused-area check {kind} at {kr._f(z, 0)} mm"


def _height_issues(job, height_rows):
    """P-JUMPS: one issue per cluster of violations within 5 mm (the worst value / limit kept, at its height); the
    rows' worst status. Without violations to place, each flagged row is a build-level issue."""
    if not height_rows:
        return []
    sev = None
    for st, _ in height_rows:
        sev = worse(sev, st)
    viol = sorted([v for v in ((job.jumps or {}).get("violations") or []) if kr._num(v.get("z_mm")) is not None],
                  key=lambda v: kr._num(v["z_mm"]))
    if not viol:
        return [_issue(severity=st, rule=str(r.get("rule")), title=rule_title(r.get("rule")), kind="build",
                       consumer="build", what=_what(job, r), action=_action(job, r, str(r.get("rule"))),
                       source=short_source(r.get("rule"))) for st, r in height_rows]
    clusters, cur = [], [viol[0]]
    for v in viol[1:]:
        if kr._num(v["z_mm"]) - kr._num(cur[-1]["z_mm"]) <= HEIGHT_MERGE_MM:
            cur.append(v)
        else:
            clusters.append(cur)
            cur = [v]
    clusters.append(cur)
    sevr = lambda v: (kr._num(v.get("value")) or 0.0) / max(kr._num(v.get("limit")) or 1.0, 1e-9)
    out = []
    for cl in clusters:
        w = max(cl, key=sevr)
        z = kr._num(w["z_mm"])
        out.append(_issue(severity=sev, rule="P-JUMPS", title=rule_title("P-JUMPS"), kind="height", consumer="build",
                          z_mm=z, what=_jump_text(w, job.jumps) + (f"; {len(cl)} violations within {HEIGHT_MERGE_MM:g} mm"
                                                                   if len(cl) > 1 else ""),
                          action="re-pack with the cross-section optimiser on, or spread the parts over the height",
                          source=short_source("P-JUMPS"), cluster=[kr._num(v["z_mm"]) for v in cl]))
    return out


# =========================================================================== anchors
def _bounds(p):
    return kr._bounds(p)


def copy_point(p):
    """the 3-D fallback anchor of a copy: its bounding-box centre raised to 75 % of its height"""
    lo, hi = _bounds(p)
    c = (lo + hi) / 2.0
    c[2] = lo[2] + 0.75 * (hi[2] - lo[2])
    return c


def face_point(job, p, bit, cache):
    """the anchor of a face issue on copy p: the flagged faces of its issue_map (cached per template and rounded R),
    their largest connected group by area, the flagged face nearest that group's area-weighted centroid; None when
    no face is flagged"""
    t = p.template
    R = np.asarray(p.R, float)
    key = (id(t), np.round(R, 4).tobytes())
    if key not in cache:
        try:
            cache[key] = rb.issue_map(t, R, job.sns, rb.part_weights(t, job.sns))["mask"]
        except Exception as ex:
            log.debug("issue map of %s: %s", t.name, ex)
            cache[key] = None
    m = cache[key]
    if m is None or bit not in rb.ISSUE_BIT:
        return None
    f = ((m >> np.uint16(rb.ISSUE_BIT[bit])) & 1).astype(bool)
    idx = np.flatnonzero(f)
    if not len(idx):
        return None
    mesh = t.mesh
    area = np.asarray(mesh.area_faces, float)
    cen = np.asarray(mesh.triangles_center, float)
    try:
        import trimesh
        adj = np.asarray(mesh.face_adjacency)
        sel = f[adj[:, 0]] & f[adj[:, 1]] if len(adj) else np.zeros(0, bool)
        comps = trimesh.graph.connected_components(adj[sel], nodes=idx, min_len=1)
        best = np.asarray(max(comps, key=lambda c: float(area[np.asarray(c, int)].sum())), int)
    except Exception:
        best = idx
    w = area[best]
    c = (cen[best] * w[:, None]).sum(0) / max(float(w.sum()), 1e-12)
    j = best[int(np.argmin(((cen[best] - c) ** 2).sum(1)))]
    return R @ cen[j] + np.asarray(p.t, float)


def _fcl_obj(p):
    import fcl
    t = p.template
    b = getattr(t, "bvh", None)
    if b is None:
        b = fcl.BVHModel()
        b.beginModel(len(t.mesh.vertices), len(t.mesh.faces))
        b.addSubModel(np.asarray(t.mesh.vertices, np.float64), np.asarray(t.mesh.faces, np.int32))
        b.endModel()
    return fcl.CollisionObject(b, fcl.Transform(np.asarray(p.R, float), np.asarray(p.t, float)))


def pair_ends(pa, pb):
    """the nearest points of two copies, one on each (FCL, as the audit measures); (None, None) when that fails"""
    try:
        import fcl
        r = fcl.DistanceResult()
        d = fcl.distance(_fcl_obj(pa), _fcl_obj(pb), fcl.DistanceRequest(enable_nearest_points=True), r)
        a, b = np.asarray(r.nearest_points[0], float), np.asarray(r.nearest_points[1], float)
        if d >= 0 and np.all(np.isfinite(a)) and np.all(np.isfinite(b)):
            return a, b
    except Exception as ex:
        log.debug("nearest points of %s / %s: %s", pa.name, pb.name, ex)
    return None, None


def pair_point(pa, pb, ends=None):
    """the anchor of a gap issue: the midpoint of the nearest points of the two copies (pair_ends); the midpoint
    between the two boxes' closest faces when that fails"""
    a, b = ends if ends is not None else pair_ends(pa, pb)
    if a is not None:
        return (a + b) / 2.0
    la, ha = _bounds(pa)
    lb, hb = _bounds(pb)
    out = np.zeros(3)
    for k in range(3):
        lo, hi = max(la[k], lb[k]), min(ha[k], hb[k])
        out[k] = (lo + hi) / 2.0 if lo <= hi else ((ha[k] + lb[k]) / 2.0 if ha[k] < lb[k] else (hb[k] + la[k]) / 2.0)
    return out


def to_pixel(view, P):
    """screen mm (sx, sy) and supersampled pixel (row, col) of a 3-D point in a render_view(keep=True) result"""
    sx, sy, _ = view["cam"].project(np.asarray(P, float)[None, :])
    sx, sy = float(sx[0]), float(sy[0])
    xa, xb, ya, yb = view["extent"]
    ps = view["px"] / view["ss"]
    return (sx, sy), (int(math.floor((yb - sy) / ps)), int(math.floor((sx - xa) / ps)))


def seen_at(view, P, items):
    """is the 3-D point P visible in the view: within a 5 x 5 output-pixel window around its pixel, the per-pixel item
    index is one of items"""
    cid = view.get("cid")
    if cid is None:
        return False
    _, (r, c) = to_pixel(view, P)
    h = int(math.ceil(2.5 * view["ss"]))
    H, W = cid.shape
    r0, r1, c0, c1 = max(r - h, 0), min(r + h + 1, H), max(c - h, 0), min(c + h + 1, W)
    if r0 >= r1 or c0 >= c1:
        return False
    return bool(np.isin(cid[r0:r1, c0:c1], list(items)).any())


def pair_seen(view, P, ends, ks, counts, min_px=12):
    """is the gap between two copies (items ks) in view: its anchor P (the midpoint of the nearest points) lies on
    one of them, or one of the nearest points shows on its own copy, or - a gap wider than a few pixels - the anchor
    lies in the open (no third part in front of it) and both copies are in view"""
    if seen_at(view, P, set(ks)):
        return True
    if any(e is not None and seen_at(view, e, {k}) for e, k in zip(ends, ks)):
        return True
    cid = view.get("cid")
    if cid is None or min(counts[k] for k in ks) < min_px:
        return False
    _, (r, c) = to_pixel(view, P)
    return bool(0 <= r < cid.shape[0] and 0 <= c < cid.shape[1] and cid[r, c] < 0)


def visible_point(view, k, centres, counts, min_px=12, taken=()):
    """screen mm of the visible pixel of item k nearest the centroid of its visible pixels, or None when fewer than
    min_px supersampled pixels of it are visible. taken: the points other issues of this copy already point at; the
    next one gets the visible pixel of the copy farthest from them (and off its outline when it can), so the arrows
    of several issues of one copy end side by side and not in one point."""
    if counts[k] < min_px or not np.all(np.isfinite(centres[k])):
        return None
    xa, xb, ya, yb = view["extent"]
    ss = view["ss"]
    ps = view["px"] / ss
    cid = view["cid"]
    cx, cy = centres[k]
    r, c = int((yb - cy) / ps), int((cx - xa) / ps)
    H, W = cid.shape
    if not taken and 0 <= r < H and 0 <= c < W and cid[r, c] == k:
        return float(cx), float(cy)
    jj, ii = np.nonzero(cid == k)
    if not len(jj):
        return None
    if taken:
        ol = view.get("outline")
        inner = ~ol[jj, ii] if ol is not None else np.ones(len(jj), bool)
        if inner.sum() >= min_px:
            jj, ii = jj[inner], ii[inner]
    px_, py_ = xa + (ii + 0.5) * ps, yb - (jj + 0.5) * ps
    if taken:
        T = np.asarray(taken, float)
        d2 = ((px_[:, None] - T[None, :, 0]) ** 2 + (py_[:, None] - T[None, :, 1]) ** 2).min(1)
        j = int(np.argmax(d2))
    else:
        j = int(np.argmin((px_ - cx) ** 2 + (py_ - cy) ** 2))
    return float(px_[j]), float(py_[j])


def anchor_issues(job, issues, views, im_cache=None):
    """anchor_mm, view, visible, marker_copy and screen (sx, sy in the chosen view's screen mm) of every issue (spec
    5.4). views: the report's iso / top / front renders (keep=True, one item per job.placed in order). The marker copy
    of a face or copy issue is its copy with the most visible pixels in the iso view (then top, then front). The view
    is the first of iso, top, front that shows the anchor; none: the iso view with a hollow marker (view 'hidden').
    A gap pair is shown by the first view in which its gap is in view (pair_seen): a pair 14 mm apart in the open
    has its anchor on the floor between the two, and is no hidden issue.
    Height issues always go to the front view, at the box's front-left vertical edge (x = y = 0) at their height."""
    im_cache = {} if im_cache is None else im_cache
    idx = {p.name: k for k, p in enumerate(job.placed)}
    vs = [v for v in VIEW_ORDER if views and v in views and views[v].get("cid") is not None]
    cnt = {v: kr.item_centres(views[v], len(job.placed)) for v in vs}
    taken = {}                                          # (view, item): the points its copy issues point at
    for iss in issues:
        kind = iss["kind"]
        if kind in ("build", "unplaced"):
            continue
        if kind == "height":
            z = float(iss["z_mm"])
            iss.update(anchor_mm=[0.0, 0.0, z], view="front", view_key="front", visible=True)
            if "front" in vs:
                iss["screen"] = to_pixel(views["front"], np.array([0.0, 0.0, z]))[0]
            continue
        if kind == "pair":
            ks = [idx[c] for c in iss["copies"] if c in idx]
            if len(ks) < 2:
                continue
            pa, pb = job.placed[ks[0]], job.placed[ks[1]]
            ends = pair_ends(pa, pb)
            P = pair_point(pa, pb, ends)
            iss.update(anchor_mm=[round(float(x), 2) for x in P], marker_copy=pa.name)
            items = set(ks)
        else:
            ks = [idx[c] for c in iss["copies"] if c in idx]
            if not ks:
                continue
            best = None
            for v in vs:
                k = max(ks, key=lambda k_: cnt[v][1][k_])
                if cnt[v][1][k] > 0:
                    best = k
                    break
            best = ks[0] if best is None else best
            p = job.placed[best]
            iss["marker_copy"] = p.name
            P = face_point(job, p, iss["bit"], im_cache) if kind == "face" else None
            if P is None:
                P = copy_point(p)
                if kind == "face":
                    iss["kind"] = kind = "copy"            # no flagged face in the copy's pose: the copy itself
            iss["anchor_mm"] = [round(float(x), 2) for x in P]
            items = {best}
        done = False
        for v in vs:
            if kind == "copy":
                k = next(iter(items))
                sp = visible_point(views[v], k, *cnt[v], taken=taken.get((v, k), ()))
                if sp is not None:
                    taken.setdefault((v, k), []).append(sp)
                    iss.update(view=v, view_key=v, visible=True, screen=sp)
                    done = True
                    break
            elif pair_seen(views[v], P, ends, ks[:2], cnt[v][1]) if kind == "pair" else seen_at(views[v], P, items):
                iss.update(view=v, view_key=v, visible=True, screen=to_pixel(views[v], P)[0])
                done = True
                break
        if not done:
            iss.update(view="hidden", view_key="iso", visible=False,
                       screen=to_pixel(views["iso"], P)[0] if "iso" in vs else None)
    return issues


def number_issues(issues, code_rank=None):
    """sort (severity, kind: face / copy / pair before height before build and unplaced, consumer code, the anchor's z
    bottom-up, then x) and number 1..N in place; returns the list"""
    code_rank = code_rank or (lambda key: 0)

    def key(i):
        a = i.get("anchor_mm")
        z = a[2] if a is not None else (i.get("z_mm") if i.get("z_mm") is not None else 1e9)
        x = a[0] if a is not None else 1e9
        return (-kr.STATUS_RANK.get(i["severity"], 0), KIND_RANK.get(i["kind"], 3), code_rank(i.get("consumer")), z, x)
    issues.sort(key=key)
    for n, i in enumerate(issues, 1):
        i["n"] = n
    return issues


# =========================================================================== layout
def _cross(p1, p2, q1, q2, eps=1e-9):
    """do segments p1-p2 and q1-q2 cross (a shared end point is no crossing)"""
    def orient(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    if min(math.dist(p1, q1), math.dist(p1, q2), math.dist(p2, q1), math.dist(p2, q2)) < 1e-6:
        return False
    d1, d2 = orient(q1, q2, p1), orient(q1, q2, p2)
    d3, d4 = orient(p1, p2, q1), orient(p1, p2, q2)
    return ((d1 > eps and d2 < -eps) or (d1 < -eps and d2 > eps)) and ((d3 > eps and d4 < -eps) or (d3 < -eps and d4 > eps))


def _pt_seg(p, a, b):
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    L2 = dx * dx + dy * dy
    u = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.hypot(p[0] - ax - u * dx, p[1] - ay - u * dy)


def _leader(c, a):
    """the arrow of a label at c to its anchor a: from the circle's edge"""
    L = math.dist(c, a)
    if L <= MARK_R:
        return c, a
    return (c[0] + (a[0] - c[0]) / L * MARK_R, c[1] + (a[1] - c[1]) / L * MARK_R), a


def layout_markers(rect, anchors, on_part=None):
    """label positions for anchors [(x, y)] (page mm, in issue order) in the image rect (x, y, w, h). Returns a list,
    one dict per anchor: x, y (label centre), ax, ay (anchor), rail (bool: on the margin rail beside the image), clean
    (False when no place met the rules and the nearest free rail slot was taken; place_view then splits the image).
    on_part: (x, y) -> does a part show there; a label then takes the first place that meets the rules and covers
    no part (its centre and four points of its rim on free ground), and only without one the first that meets them.
    See the module docstring for the rules. layout_markers.bounds(rect) is the area the labels stay in (the image and its two
    rails)."""
    x0, y0, w, h = (float(v) for v in rect)
    A = [(float(a[0]), float(a[1])) for a in anchors]
    lo_x, hi_x = x0 + MARK_R + MARGIN, x0 + w - MARK_R - MARGIN
    lo_y, hi_y = y0 + MARK_R + MARGIN, y0 + h - MARK_R - MARGIN
    labels, leaders, cents = [None] * len(A), [], []

    def fits(c, i, leader):
        for q in cents:
            if math.dist(c, q) < LABEL_SEP - 1e-9:
                return False
        for j, a in enumerate(A):
            if j != i and math.dist(c, a) < ANCHOR_SEP - 1e-9:
                return False
        s0, s1 = leader
        for l0, l1 in leaders:
            if _cross(s0, s1, l0, l1):
                return False
            if _pt_seg(c, l0, l1) < LEADER_PASS - 1e-9:     # an earlier arrow through this label
                return False
        for q in cents:
            if _pt_seg(q, s0, s1) < LEADER_PASS - 1e-9:
                return False
        return True

    def covers(c):
        k = 0.75 * MARK_R
        return any(on_part(c[0] + dx, c[1] + dy) for dx, dy in ((0, 0), (k, 0), (-k, 0), (0, k), (0, -k)))

    rest = []
    for i, a in enumerate(A):
        pick = None
        for r in RADII:
            for th in ANGLES:
                c = (a[0] + r * math.cos(math.radians(th)), a[1] - r * math.sin(math.radians(th)))
                if not (lo_x <= c[0] <= hi_x and lo_y <= c[1] <= hi_y):
                    continue
                ld = _leader(c, a)
                if fits(c, i, ld):
                    if on_part is None or not covers(c):
                        pick = (c, ld)
                        break
                    pick = pick or (c, ld)              # the first place that meets the rules, if none is free
            if pick is not None and (on_part is None or not covers(pick[0])):
                break
        if pick is None:
            rest.append(i)
            continue
        c, ld = pick
        labels[i] = dict(x=c[0], y=c[1], ax=a[0], ay=a[1], rail=False, clean=True)
        leaders.append(ld)
        cents.append(c)
    if rest:
        n_slots = max(1, int((h - 2 * MARK_R) // RAIL_STEP) + 1)
        ys = [y0 + MARK_R + k * RAIL_STEP for k in range(n_slots)]
        xs = {"left": x0 - RAIL_GAP, "right": x0 + w + RAIL_GAP}
        free = {(s, y) for s in xs for y in ys}
        for i in sorted(rest, key=lambda i: (A[i][1], i)):
            a = A[i]
            near = "left" if a[0] - x0 <= x0 + w - a[0] else "right"
            cands = sorted(free, key=lambda sy: (sy[0] != near, abs(sy[1] - a[1])))
            pick, clean = None, True
            for s, y in cands:
                c = (xs[s], y)
                ld = _leader(c, a)
                if fits(c, i, ld):
                    pick = (s, y)
                    break
            if pick is None and cands:                          # nothing clean: the nearest free slot
                pick, clean = cands[0], False
            if pick is None:                                    # no slot left: on top of the nearest rail end
                pick, clean = (near, ys[-1]), False
            free.discard(pick)
            c = (xs[pick[0]], pick[1])
            labels[i] = dict(x=c[0], y=c[1], ax=a[0], ay=a[1], rail=True, clean=clean)
            leaders.append(_leader(c, a))
            cents.append(c)
    return labels


def layout_bounds(rect):
    """(x0, y0, x1, y1): where layout_markers keeps its labels' centres - the image and its margin rails"""
    x0, y0, w, h = (float(v) for v in rect)
    return (x0 - RAIL_GAP - 1e-6, y0 + MARK_R - 1e-6, x0 + w + RAIL_GAP + 1e-6, y0 + h - MARK_R + 1e-6)


layout_markers.bounds = layout_bounds


def place_view(rect, anchors, zoom_max_h=None, on_part=None):
    """the images of one view (spec 5.5): anchors [(x, y)] in page mm on the main image rect (x, y, w, h), in issue
    order. Clusters (more than CLUSTER_N anchors within a CLUSTER_MM square, or more than KNOT_N within a KNOT_MM
    square) get zoomed crops; the rest goes to the main
    image and, beyond MAX_PER_IMAGE, to overflow images of the same camera. An image whose layout cannot keep the rules
    for every label is split in two (issue order) until it can, so every marker keeps them. Returns [dict(kind 'main' |
    'overflow' | 'zoom', k (1, 2, ... per kind), idx (anchor indices), crop (x0, y0, x1, y1) in the main image's page
    mm for a zoom, size (w, h) of the image as drawn, scale, pts (anchors in image-local mm), labels (layout_markers in
    image-local mm))]. The main image is always the first entry, even without anchors. on_part: (x, y) in page mm on
    the main image -> does a part show there (layout_markers keeps the labels off the parts where it can)."""
    x0, y0, w, h = (float(v) for v in rect)
    A = np.asarray(anchors, float).reshape(-1, 2)
    rest = list(range(len(A)))
    clusters = []
    for size, n_max in ((CLUSTER_MM, CLUSTER_N), (KNOT_MM, KNOT_N)):
        half = size / 2.0
        while len(rest) > n_max:
            R_ = A[rest]
            inside = (np.abs(R_[:, None, 0] - R_[None, :, 0]) <= half) & (np.abs(R_[:, None, 1] - R_[None, :, 1]) <= half)
            cnt = inside.sum(1)
            j = int(np.argmax(cnt))
            if cnt[j] <= n_max:
                break
            members = [rest[k] for k in np.flatnonzero(inside[j])]
            clusters.append(sorted(members))
            rest = [i for i in rest if i not in set(members)]
    cap = zoom_max_h or h

    def full(ch):
        pts = A[ch] - np.array([x0, y0]) if ch else np.zeros((0, 2))
        op = None if on_part is None else (lambda x, y: on_part(x0 + x, y0 + y))
        return dict(crop=None, size=(w, h), scale=1.0, pts=pts, labels=layout_markers((0.0, 0.0, w, h), pts, op))

    def zoom(ch):
        bx0, by0 = np.maximum(A[ch].min(0) - ZOOM_PAD, [x0, y0])
        bx1, by1 = np.minimum(A[ch].max(0) + ZOOM_PAD, [x0 + w, y0 + h])
        cw, chh = max(bx1 - bx0, 1.0), max(by1 - by0, 1.0)
        sc = w / cw
        if chh * sc > cap:
            sc = cap / chh
        zw, zh = cw * sc, chh * sc
        pts = (A[ch] - np.array([bx0, by0])) * sc
        return dict(crop=(float(bx0), float(by0), float(bx1), float(by1)), size=(zw, zh), scale=sc, pts=pts,
                    labels=layout_markers((0.0, 0.0, zw, zh), pts,
                                          None if on_part is None else (lambda x, y: on_part(bx0 + x / sc, by0 + y / sc))))

    def fit(ch, make):
        """images for the anchors ch, each at most MAX_PER_IMAGE and with every label clean"""
        if len(ch) > MAX_PER_IMAGE:
            return [x for k in range(0, len(ch), MAX_PER_IMAGE) for x in fit(ch[k:k + MAX_PER_IMAGE], make)]
        img = make(ch)
        if len(ch) > 1 and not all(l["clean"] for l in img["labels"] if l is not None):
            m = len(ch) // 2
            return fit(ch[:m], make) + fit(ch[m:], make)
        img["idx"] = list(ch)
        return [img]

    images = []
    main = sorted(rest)
    for k, img in enumerate(fit(main, full) if main else [dict(full([]), idx=[])]):
        images.append(dict(img, kind="main" if k == 0 else "overflow", k=k + 1))
    zk = 0
    for cl in clusters:
        for img in fit(cl, zoom):
            zk += 1
            images.append(dict(img, kind="zoom", k=zk))
    return images


def image_name(view, img):
    return view if img["kind"] == "main" else (f"{view} {img['k']}" if img["kind"] == "overflow"
                                               else f"{view} (zoom {img['k']})")


# =========================================================================== drawing
def overlay(page):
    """a page-sized axes above everything drawn so far (mm, y downwards)"""
    ov = page.fig.add_axes([0, 0, 1, 1])
    ov.set_xlim(0, kr.PAGE_W)
    ov.set_ylim(kr.PAGE_H, 0)
    ov.set_axis_off()
    ov.patch.set_alpha(0.0)
    return ov


def draw_marker(ov, ty, x, y, n, severity, hollow=False, ax=None, ay=None, z=8):
    """one numbered marker at (x, y) with its arrow to (ax, ay) (page mm, on an overlay axes)"""
    from matplotlib.patches import Circle
    import matplotlib.patheffects as pe
    col = SEV_COLOR.get(severity, kr.MUTED)
    if ax is not None and math.dist((x, y), (ax, ay)) > MARK_R + 0.4:
        (sx, sy), _ = _leader((x, y), (ax, ay))
        ov.annotate("", xy=(ax, ay), xytext=(sx, sy), zorder=z,
                    arrowprops=dict(arrowstyle="-|>,head_length=0.4,head_width=0.2", lw=0.6, color=kr.INK,
                                    mutation_scale=11, shrinkA=0, shrinkB=0, linestyle=(0, (2.2, 1.4)) if hollow else "-",
                                    path_effects=[pe.Stroke(linewidth=1.6, foreground="white"), pe.Normal()]))
    ov.add_patch(Circle((x, y), MARK_R + HALO, fc="white", ec="none", zorder=z + 1))
    ov.add_patch(Circle((x, y), MARK_R, fc="white" if hollow else col, ec=col if hollow else kr.INK,
                        lw=0.9 if hollow else 0.5, zorder=z + 2))
    s = str(n)
    ov.text(x, y + 0.05, s, fontsize=6.5 if len(s) < 3 else 5.4, fontweight="bold", color=col if hollow else "white",
            ha="center", va="center", zorder=z + 3, fontfamily=ty.families, parse_math=False)


def draw_markers(page, img, issues, x, y, ov=None):
    """the markers of one planned image drawn at (x, y) (the image's top-left, page mm). issues: the issue of each
    anchor index of the view (the list the anchors were made from). Returns the numbers drawn."""
    ov = ov or overlay(page)
    drawn = []
    for i, lab in zip(img["idx"], img["labels"]):
        if lab is None:
            continue
        iss = issues[i]
        draw_marker(ov, page.ty, x + lab["x"], y + lab["y"], iss["n"], iss["severity"], hollow=not iss["visible"],
                    ax=x + lab["ax"], ay=y + lab["ay"])
        drawn.append(iss["n"])
    return drawn


def legend_markers(page, x, y, size=6.6):
    """'Markers  ● FAIL  ● WARN  ● CHECK  ○ inside the build' from (x, y) (baseline); returns the x after it"""
    from matplotlib.patches import Circle
    ty = page.ty
    page.text(x, y, "Markers", size, ty.semibold, kr.MUTED)
    x += ty.width("Markers", size, ty.semibold) + 2.5
    for sev, lab in (("FAIL", "FAIL"), ("WARN", "WARN"), ("AMBIG", "CHECK"), (None, "inside the build")):
        col = SEV_COLOR.get(sev or "WARN")
        page.ax.add_patch(Circle((x + 1.3, y - 0.9), 1.3, fc="white" if sev is None else col,
                                 ec=kr.MUTED if sev is None else kr.INK, lw=0.5, zorder=3))
        page.text(x + 3.4, y, lab, size, "normal", kr.INK)
        x += 3.4 + ty.width(lab, size) + 3.0
    return x
