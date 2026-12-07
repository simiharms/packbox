"""
knapsack_audit - rule audit of a finished packing job (rule book 5: HP / HP-partner documents, the owner's requirements).

    rows = knapsack_audit.audit(summary, placed, unplaced, templates, settings)
    # [dict(rule, part, status, value, expected, note, source[, copies])]

One or more rows for every rule id of the rule book (knapsack_rules.RULES; an INFO 'not applicable' row with the reason
when no part of the job falls under it), plus the invariants INV-count, INV-box, INV-gap, INV-spin, INV-summary,
ORI-optimal, ORI-lock, AMB, JUMPS, GROUP, FLOOR and ISSUES (face-level problems of knapsack_rules.issue_map per placed
part and their consistency with hp_penalty). Every row carries the sources of its rule. A row of a check that judges
copies (the box, gaps, nesting, the orientation rows of a part, its lock, centre / low / edge) also carries 'copies':
the copy names it concerns (Placement.name, as in the 3MF), so the per-part report needs no parsing of the labels.

The audit measures the finished layout itself and does not trust the engine's bookkeeping: bounds, gaps (FCL on its
own BVH models), the fused-area profile, the base levels of grouped families and the XY volume distribution are
recomputed from the template meshes and each placement's R and t; orientation terms are recomputed with
knapsack_rules on the final R. Summary keys that the engine reports (jumps, groups, relaxed_orientation, scarcity,
density, objective, optimizer, conflicts_applied, templates) are compared with the measurement; a key the engine does
not report gives an INFO row.

Statuses: FAIL = a hard rule (L0) is broken or a bug (engine bookkeeping, rule book, an optimizer guarantee);
WARN = a rule is not met, but the settings allow it (goal mix, quality, a soft term traded); AMBIG = the guides do not
decide (the conflict id K* is cited); PASS; INFO = measurement or not applicable; ERROR = the check itself raised.
"""
from __future__ import annotations

import math, re, time, traceback
from types import SimpleNamespace

import numpy as np
import fcl
import scipy.signal
from scipy.ndimage import binary_dilation

import knapsack_rules as pr
from knapsack_rules import RULES, RULE_BY_ID, CONFLICT_BY_ID, TERM_RULE, L1_WEIGHT
from knapsack_geom import area_profile, surface_points, fill_holes

STATUSES = ("FAIL", "ERROR", "WARN", "AMBIG", "PASS", "INFO")
TOL = 1e-3                       # mm, geometric tolerance of the box and gap checks
GAP_FLOOR = 3.0                  # mm, K13: never below 3 mm between parts, whatever the gap settings (HPDG)
CAGE_SOURCE = "(generated cage)"
CS_DZ, CS_FINE = 1.0, 0.25       # mm, build profile resolution (DESIGN 3.4) and the per-part sampling below it
J_ROUND, TERM_ROUND = 1e-3, 1e-4  # reporting precision of summary objective J and of its terms (knapsack_core.objective)
SPIN_DEG = (37.0, 113.0)         # INV-spin test rotations about Z
SPIN_VARIANT = ("longy", "tiger")  # DESIGN 6: spin-dependent by definition (O-LONGY along Y, O-TIGER planes facing +-Y)
# P-JUMPS (K24): knapsack defaults where HP gives no number. The jump and peak limits come from the settings (jump_1mm,
# +0.10 in Fast, jump_5mm, peak_x); start and finish small: the first / last ONSET_MM at most ONSET_X x the reference
ONSET_MM, ONSET_X, GAP_MM = 3.0, 1.0, 5.0
LEVEL_TOL = 1.0                  # mm, U-GROUP: bottoms within this share one level (UNDEFINED_TERMS 'level')
# U-GROUP 'levels vs needed': the joint test re-places the copies of two under-filled levels together at one bottom
# height (the two level heights, then the layers between, one audit pitch apart). A copy counts as placed when every
# exact (FCL) distance keeps the pair's requirement rounded up to the voxel packer's dilation (packer_spacing x p, at
# least the requirement + the packer's mesh tolerance): room the packer itself can reach, not room only an exact
# optimiser would find
JOINT_BUDGET = 20.0              # s per family
JOINT_TIGHT_BUDGET = 10.0        # s per family more: when no room is found, the same test at the two level heights in the
                                 # cavities of the other parts (inside their boxes) at the exact gap - the engine's precise
                                 # cavities (P-NEST); room there is named in the WARN, so 'no room' means none at all
JOINT_TRY = 6                    # exact-checked positions per copy, Z spin, anchor order and free map
JOINT_SPINS = 8                  # most distinct Z spins tried per copy
ALIGN_MM = 3.0                   # mm, P-NOARRAY: centres closer than this in x or y share an XY line (HP56 p17)
STAIR_SLACK = 0.01               # ORI-lock: stair-stepping share above the best orientation's that still counts as equal
RELAX_TOL = (0.35, 0.9)          # tolerances of the engine's relaxed searches (copies that fit in no locked orientation)
# a layout edited by hand (summary.manual_edits, knapsack_edit): the checks of what the ENGINE chose (its orientation
# lock and relaxed turns, levels it could have merged, parts it could have dropped, the cross-section pass's result)
# judge the user's moves there - a FAIL of theirs becomes a WARN that says so. The L0 checks (box, gaps, count, cage,
# detangling) stay as they are: the editor never saves a layout that breaks them.
EDIT_SOFT = ("ORI-lock", "ORI-optimal", "U-GROUP", "GROUP", "FLOOR", "P-FLOOR", "JUMPS", "P-JUMPS")


def orient_tol(q):
    """orientation tolerance of the quality filter (DESIGN 2, v4): 0.05 above the rule-book best from quality 0.5 up
    (the orientation lock: the best orientation and its Z spins), growing to 1.55 at quality 0"""
    return 0.05 + 1.5 * max(0.0, 1.0 - 2.0 * float(q)) ** 2


def spread_ref(vol, H_min, sc, s):
    """SPREAD (USER 2026-12-03), the audit's own reading of knapsack_core.spread_ref: (reference area in mm2, height
    allowance in mm) of a roomy build spread towards the target density band settings.spread_density (lo, hi): the
    compact reference vol / H_min blended by 1 - sc with the area per layer of the band's middle (the smaller of the
    two), and the allowance up to the height of density lo; (None, 0) when off"""
    band = tuple(getattr(s, "spread_density", None) or ())
    if len(band) != 2 or vol <= 0:
        return None, 0.0
    bx, by = float(s.box[0]), float(s.box[1])
    A_c = vol / max(H_min, 1.0)
    A_t = 0.5 * (float(band[0]) + float(band[1])) * bx * by
    Hu = max(1.0, float(s.box[2]) - s.wall_z - s.wall_top)
    H_lo = min(Hu, vol / (float(band[0]) * bx * by) - s.wall_z)
    return sc * A_c + (1.0 - sc) * min(A_c, A_t), max(0.0, H_lo - H_min) * (1.0 - sc)


def height_scarcity(vol, H_min, sc, s):
    """(sc_h, compact density), the audit's own reading of knapsack_core.height_scarcity (USER 2026-12-07): with a
    density target the compact density vol / (box floor x (floor clearance + H_min)); below the target's lower end lo
    the height counts more: max(sc, clip((lo - d_c) / (0.5 lo), 0, 1))"""
    band = tuple(getattr(s, "spread_density", None) or ())
    if len(band) != 2 or vol <= 0 or H_min <= 0:
        return float(sc), None
    d_c = float(vol) / (float(s.box[0]) * float(s.box[1]) * (float(H_min) + float(s.wall_z)))
    return max(float(sc), float(np.clip((float(band[0]) - d_c) / (0.5 * float(band[0])), 0.0, 1.0))), d_c


def peak_area(s):
    """mm2 per mm: the density target's middle per layer (knapsack_core: A_pk) - peaks, start and finish are judged
    against the larger of it and the reference area; 0 without a target"""
    band = tuple(getattr(s, "spread_density", None) or ())
    return 0.5 * (float(band[0]) + float(band[1])) * float(s.box[0]) * float(s.box[1]) if len(band) == 2 else 0.0


def packer_spacing(gap, pitch, kind="pack"):
    """the voxel packer's spacing for a gap (voxels of dilation): knapsack_core.packer_spacing, the one definition the
    engine's level quota and placement use (imported here so the audit's counts follow the engine's spacing)"""
    import knapsack_core
    return knapsack_core.packer_spacing(gap, pitch, kind)


def level_need(V, Rs, n, gap, box, wall_xy, pitch):
    """U-GROUP: (copies per level, levels needed) of a grouped family of n copies, the audit's own count: as many copies
    side by side in one plane as the usable floor (box minus wall_xy on each side) holds in a grid of bounding boxes -
    each copy's footprint plus the spacing the voxel packer keeps, (packer_spacing(gap, p) + 1) x p, either way
    round - in the best of the rotations Rs (the family's up axis with every Z spin the orientation lock allows, so a
    45 deg spin with a larger bounding box never lowers the count); the levels filled evenly (HP56 p17: a similar
    number at each level), 7 copies at 3 per level: 3 levels of 3 / 2 / 2. V: the part's vertices (part coordinates).
    The same definition as the engine's level_quota, computed from the mesh and the orientations, not from the
    engine's report."""
    if n <= 1:
        return max(int(n), 1), 1
    p = float(pitch)
    g = (packer_spacing(gap, p) + 1) * p
    W = np.array(box[:2], float) - 2.0 * float(wall_xy) + g
    q = 1
    V = np.asarray(V, float)
    for R in Rs:
        f = np.ptp(V @ np.asarray(R, float).T, axis=0)[:2]
        q = max(q, max(int(W[0] // (a + g)) * int(W[1] // (b + g)) for a, b in ((f[0], f[1]), (f[1], f[0]))))
    if q >= n:
        return int(n), 1
    lv = -(-int(n) // q)
    return -(-int(n) // lv), lv


def engine_constants():
    """the engine's objective constants the audit checks the tiered J against (knapsack_core: SOFT_CAP, L1_UNIT,
    OBJ_W unplaced, TH_CAP, PLACE_GROUP_W level); None for a constant the engine does not define"""
    try:
        import knapsack_core as kc
    except Exception:
        return {}
    return dict(soft_cap=getattr(kc, "SOFT_CAP", None), l1_unit=dict(getattr(kc, "L1_UNIT", None) or {}) or None,
                unplaced=(getattr(kc, "OBJ_W", None) or {}).get("unplaced"), th_cap=getattr(kc, "TH_CAP", None),
                place_level=(getattr(kc, "PLACE_GROUP_W", None) or {}).get("level"))


def tier_bounds(c=None):
    """the bounds of the tiered objective (J = J0 + J1 + Js, knapsack_core.objective): Js < SOFT_CAP < every L1 unit
    < the cost of an unplaced part, so no continuous term pays for an L1 unit and no single L1 unit for a part; the
    placement score's saturated thermal pull below one grouped copy's level step (2 x TH_CAP < 3 x PLACE_GROUP_W
    level). Returns [(label, ok, value text)]; an empty list when the engine has no tiers."""
    c = engine_constants() if c is None else c
    cap, l1, un = c.get("soft_cap"), c.get("l1_unit"), c.get("unplaced")
    if cap is None or not l1 or un is None:
        return []
    js = cap * 1e9 / (cap + 1e9)
    out = [("Js < SOFT_CAP", js < cap, f"Js(r = 1e9) {cap:g} - {cap - js:.1e}"),
           ("SOFT_CAP < min L1 unit", cap < min(l1.values()), f"{cap:g} < {min(l1.values()):g}"),
           ("max L1 unit < unplaced", max(l1.values()) < un, f"{max(l1.values()):g} < {un:g}")]
    th, lvw = c.get("th_cap"), c.get("place_level")
    if th is not None and lvw is not None:
        out.append(("2 TH_CAP < 3 PLACE_GROUP_W level", 2 * th < 3 * lvw, f"{2 * th:g} < {3 * lvw:g}"))
    return out


def rel_floor():
    """floor of the relative jump measure as a share of the reference area: knapsack_core.REL_FLOOR when the engine
    defines it (v4: 1.0, a change is judged against the reference area as on the chart), else the earlier 0.25"""
    try:
        import knapsack_core
        return float(getattr(knapsack_core, "REL_FLOOR", 0.25))
    except Exception:
        return 0.25


def profile_jumps(A, A_ref=None, L1=0.40, L5=0.25, PX=1.5, dz=CS_DZ, floor=None, A_pk=None):
    """P-JUMPS measure of a fused-area profile A (mm2 per dz slice), the definition of the rule book (K24): relative
    change rel_k = |A(z+k) - A(z)| / max(A(z), A(z+k), floor x A_ref) within 1 mm and 5 mm, only windows inside the
    build (from the first to the last fused slice: the empty powder below / above is the taper, judged by the onset /
    finish terms); peaks A / A_ref > PX; onset / finish: the first / last ONSET_MM above ONSET_X x A_ref; gaps: more
    than GAP_MM below 2 % of A_ref. A_ref: the reference area (the parts' volume over the compact height), else the
    mean of the profile. Peaks, onset and finish are ratios to max(A_ref, A_pk) (A_pk: the density target's middle
    per layer, knapsack 6.3 - a sparse build's layers are not big ones). Returns None for an empty profile, else
    dict(max1, max5, peak, onset, finish, viol, gaps, worst, A_ref, A_pk, z0, z1, r1, r5 (window centre z, value),
    ratio)."""
    A = np.asarray(A, float)
    nzr = np.flatnonzero(A > 1e-6)
    if not len(nzr):
        return None
    floor = rel_floor() if floor is None else float(floor)
    k0, k1 = int(nzr[0]), int(nzr[-1]) + 1
    a = A[k0:k1]
    m = float(A_ref) if A_ref else float(a.mean())
    m_pk = max(m, float(A_pk)) if A_pk else m
    out = dict(A_ref=m, A_pk=m_pk, z0=k0 * dz, z1=k1 * dz, viol=[], L1=L1, L5=L5, PX=PX)
    for kind, mm, lim in (("1mm", 1.0, L1), ("5mm", 5.0, L5)):
        k = max(1, int(round(mm / dz)))
        x0, x1 = a[:-k], a[k:]
        r = np.abs(x1 - x0) / np.maximum(np.maximum(x0, x1), floor * m) if len(a) > k else np.zeros(0)
        zc = (k0 + np.arange(len(r)) + 0.5 * k + 0.5) * dz         # centre of the window
        out["r" + kind[0]] = (zc, r)
        out["max" + kind[0]] = float(r.max()) if len(r) else 0.0
        for run in _runs(r > lim + 1e-9):
            j = run[0] + int(np.argmax(r[run]))
            out["viol"].append(dict(z_mm=round(float(zc[j]), 1), kind=kind, value=round(float(r[j]), 3), limit=lim))
    ratio = a / max(m_pk, 1e-9)
    n_on = max(1, int(round(ONSET_MM / dz)))
    out.update(ratio=ratio, peak=float(ratio.max()), onset=float(ratio[:n_on].max()), finish=float(ratio[-n_on:].max()))
    for kind, sel, lim, off in (("peak", ratio > PX + 1e-9, PX, 0), ("onset", ratio[:n_on] > ONSET_X + 1e-9, ONSET_X, 0),
                                ("finish", ratio[-n_on:] > ONSET_X + 1e-9, ONSET_X, len(ratio) - len(ratio[-n_on:]))):
        for run in _runs(sel):
            j = off + run[0] + int(np.argmax(ratio[off + run]))
            out["viol"].append(dict(z_mm=round(float((k0 + j + 0.5) * dz), 1), kind=kind, value=round(float(ratio[j]), 3), limit=lim))
    out["gaps"] = [run for run in _runs(a < 0.02 * m) if len(run) * dz > GAP_MM]
    for run in out["gaps"]:
        out["viol"].append(dict(z_mm=round(float((k0 + run[0] + 0.5 * len(run)) * dz), 1), kind="gap", value=round(len(run) * dz, 1),
                                limit=GAP_MM))
    out["viol"].sort(key=lambda v: v["z_mm"])
    out["worst"] = max([v["value"] - v["limit"] for v in out["viol"] if v["kind"] in ("1mm", "5mm")] or [0.0])
    return out


def _runs(mask):
    """index arrays of the runs of True in a boolean array"""
    idx = np.flatnonzero(np.asarray(mask, bool))
    return np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1) if len(idx) else []


INVARIANTS = {
    "INV-count": ("Every requested copy is placed or reported as unplaced, exactly once", ["PB"]),
    "INV-box": ("Every placed part inside the box clearances, ceiling included (recomputed from the mesh)",
                RULE_BY_ID["C-BOX"]["sources"]),
    "INV-gap": ("Every pair >= max(gap_i, gap_j), never below 3 mm outside the cage (K13): exact FCL distance from "
                "the placements; no part inside another",
                RULE_BY_ID["C-GAP"]["sources"] + RULE_BY_ID["C-DENSEGAP"]["sources"][:1]),
    "INV-spin": ("Spin-invariant orientation terms unchanged by a rotation about Z (all but longy, tiger)", ["PB"]),
    "INV-summary": ("Summary keys consistent with the layout: counts, objective J and its tiers (J = J0 + J1 + Js, Js < "
                    "SOFT_CAP < every L1 unit < an unplaced part), optimizer ((unplaced, J) of the final layout no worse "
                    "than the greedy one's), templates, v4 settings (HP rule book only, no Z-stagger)",
                    ["PB", "DESIGN 3.4-3.8", "knapsack_rules.LEVELS"]),
    "ORI-optimal": ("Final orientation within the quality tolerance of the rule-book optimum (two-stage, O-XSEC incl.; "
                    "relaxed parts within the relaxed search's tolerance, leftover copies in a rejected orientation "
                    "WARN)", ["PB", "DESIGN 2 (orientation_penalties)"]),
    "ORI-lock": ("Orientation lock: every copy within its part's best orientation + the quality tolerance unless the "
                 "part is listed in relaxed_orientation (a copy that fits in no locked orientation at its turn; WARN, "
                 "naming a relaxed copy for which a locked orientation fits the final layout); stair-stepping share of "
                 "the chosen vs. the best orientation",
                 ["HP56 p7", "HP56 p24", "HP56 p11 (keep the orientation constant)", "PB (tolerance)"]),
    "AMB": ("Orientation ties between physically different orientations (AMBIG when a guide conflict spans the rules "
            "pulling apart, INFO for a tie of the rule book's weights); conflicts that applied", ["CONFLICTS K1-K31"]),
    "JUMPS": ("Fused-area profile from the meshes vs. the engine report: limits, reference area, interior jumps, peaks, "
              "start and finish; the cross-section optimizer's guarantee", RULE_BY_ID["P-JUMPS"]["sources"]),
    "GROUP": ("Grouped families: engine report (orientation, levels, copies per level, aligned pairs, levels needed "
              "vs. the audit's own count) vs. the layout; long warpage-prone parts keep Y", RULE_BY_ID["U-GROUP"]["sources"]),
    "FLOOR": ("Scarcity: relaxed builds may be taller; scarce builds leave no droppable (grouped copies: with their "
              "level) or fitting unplaced part",
              RULE_BY_ID["P-FLOOR"]["sources"]),
    "ISSUES": ("Face-level problems of every placed part (knapsack_rules.issue_map) and their consistency with the "
               "penalty terms (hp_penalty)", ["PB", "knapsack_rules.ISSUES"]),
}
CHECK_IDS = [r["id"] for r in RULES] + list(INVARIANTS)
ORIENT_IDS = tuple(r["id"] for r in RULES if r["scope"] == "orientation")

# face-level problems of knapsack_rules.issue_map and the penalty terms that cost the same faces. Coloured faces imply
# a term > 0 (forward); for the problems whose face set is the term's own (ISSUE_REVERSE) a term > 0 also implies
# coloured faces. Other terms weigh more than the coloured faces (smallup: height above the centre; cyl: any tilt;
# faces: any non-down share; bleed / first: whole planar groups up to the stair limit) and are checked forward only.
ISSUE_TERMS = {"stair": ("stair",), "capil": ("top", "first"), "bleed": ("bleed",), "thinwall": ("thinwall",),
               "smallup": ("smallup",), "hole": ("cyl",), "face": ("faces",), "tiger": ("tiger",)}
ISSUE_REVERSE = {"stair": ("stair",), "tiger": ("tiger",), "top": ("capil", "stair"), "thinwall": ("thinwall",)}
ISSUE_TOL = 2e-3                 # area share / term value treated as zero (hp_penalty rounds its terms to 1e-3)


def issue_consistency(t, R, prio, im=None, terms=None):
    """[(problem key or term, why)] where knapsack_rules.issue_map and hp_penalty disagree for part t in orientation R
    (empty = consistent). prio = knapsack_rules.part_weights(t, settings)."""
    im = im if im is not None else pr.issue_map(t, R, prio=prio)
    terms = terms if terms is not None else pr.hp_penalty(t, R, prio)[1]
    share = {d["key"]: float(d["share"]) for d in im["issues"]}
    nf = {d["key"]: int(d["faces"]) for d in im["issues"]}
    out = []
    for key, tk in ISSUE_TERMS.items():
        v = max(float(terms.get(k, 0.0)) for k in tk)
        if share.get(key, 0.0) >= ISSUE_TOL and v <= 0.0:
            out.append((key, f"{100 * share[key]:.1f} % of the surface coloured, {' / '.join(tk)} = 0"))
    for term, keys in ISSUE_REVERSE.items():
        v = float(terms.get(term, 0.0))
        if v >= ISSUE_TOL and not any(nf.get(k, 0) for k in keys):
            out.append((term, f"term {v:.3f} > 0, no face coloured {' / '.join(keys)}"))
    return out


def hand_turned(summary):
    """the copies of a layout edited by hand that the USER turned out of the orientation lock, as a test on the copy
    name (for a copy already known to be out of the lock): summary.manual_edits.spun_out_of_lock (this edit), or -
    when the engine records each relaxed copy's turn (relaxed_search.turns) - a copy it never relaxed (turned in an
    earlier edit). None when the layout was not edited."""
    me = summary.get("manual_edits") if isinstance(summary, dict) else None
    try:
        if not isinstance(me, dict) or int(me.get("n_moves") or 0) <= 0:
            return None
    except (TypeError, ValueError):
        return None
    spun = {str(x) for x in (me.get("spun_out_of_lock") or []) if isinstance(x, str)}
    rs = summary.get("relaxed_search")
    turns = rs.get("turns") if isinstance(rs, dict) and isinstance(rs.get("turns"), dict) else None
    # a copy the engine loosened (summary loosened: no turn record, it never was relaxed) is no hand turn
    lz = summary.get("loosened") if isinstance(summary.get("loosened"), dict) else {}
    loose = {str(c.get("copy")) for c in (lz.get("copies") or []) if isinstance(c, dict)}
    return lambda name: str(name) in spun or (turns is not None and str(name) not in turns and str(name) not in loose)


def face_checks(t, R, material="PA12", stair=(25.0, 15.0)):
    """U-FACE for part t in orientation R: one dict per face-role region (knapsack_rules.face_role_regions) with role,
    faces, area_mm2, normal (part frame), normal_build (R @ normal), target ('down', 'up' for debossed text), tilt_deg
    from the target, up_deg (angle to +Z), wrong (area share facing away), ok and reason (words). stair = (up, down)
    limits of the stepping band (knapsack_rules.stair_limits); PA12W: a down-facing face must be tilted >= the limit
    (K23). The audit's U-FACE rows, the report rows (knapsack_core.report_rows) and the per-part report use it."""
    out = []
    m = t.mesh
    R = np.asarray(R, float)
    material = str(material).upper()
    # the limits compare like hp_penalty's faces term: through the rule book's _above / _below (one angle tolerance)
    above, below = pr._above, pr._below
    for role, f in pr.face_role_regions(t):
        inf = pr.region_info(m, f)
        nb = R @ np.array(inf["normal_exact"], float)
        up = role == "text_debossed"                         # K4: embossed text faces down (HP56 p7-8 Fig 4)
        tilt = _ang(nb, [0, 0, 1] if up else [0, 0, -1])
        th = float(stair[0] if up else stair[1])
        a = m.area_faces[f]
        nz = m.face_normals[f] @ R[2]
        wrong = float((a * ((1 - nz) / 2 if up else (1 + nz) / 2)).sum() / a.sum())
        facing = bool(below(tilt, 60.0))
        band = bool(above(tilt, 0.05) and below(tilt, th))
        ok = facing and not band
        want = "up" if up else "down"
        if not facing:
            how = ("points " + ("down" if up else "up")) if tilt >= 120.0 else "stands sideways"
            reason = f"{how} ({tilt:.0f} deg from {want}): it should face {want}"
        elif band:
            reason = (f"faces {want} but is tilted {tilt:.1f} deg, inside the stepping band (0.05-{th:g} deg): visible "
                      f"layer steps; lay it flat or tilt it >= {th:g} deg")
        else:
            reason = f"faces {want}" + (" (flat)" if tilt < 0.05 else f", tilted {tilt:.1f} deg (outside the stepping band)")
        if material == "PA12W" and not up and below(tilt, th):
            ok, reason = False, f"PA12W: a down-facing face must be tilted >= {th:g} deg (K23), it is {tilt:.1f} deg"
        out.append(dict(role=role, faces=inf["faces"], area_mm2=inf["area_mm2"], normal=inf["normal"],
                        normal_build=[round(float(x), 4) for x in nb], target=want, tilt_deg=round(float(tilt), 2),
                        up_deg=round(_ang(nb, [0, 0, 1]), 2), wrong=round(wrong, 3), ok=bool(ok), band=bool(band),
                        facing=bool(facing), limit_deg=th, reason=reason))
    return out


def sources_of(rule_id):
    r = RULE_BY_ID.get(rule_id)
    if r is not None:
        return list(r["sources"])
    return list(INVARIANTS.get(rule_id, ("", []))[1])


def title_of(rule_id):
    r = RULE_BY_ID.get(rule_id)
    return r["title"] if r is not None else INVARIANTS.get(rule_id, ("", []))[0]


def counts(rows):
    """{rule id: {status: n}} in CHECK_IDS order (other ids appended)"""
    out = {k: {s: 0 for s in STATUSES} for k in CHECK_IDS}
    for r in rows:
        out.setdefault(r["rule"], {s: 0 for s in STATUSES})[r["status"]] += 1
    return out


def audit(summary, placed, unplaced, templates, settings):
    """rule audit of a finished job (see the module docstring); never raises - a failing check gives an ERROR row"""
    a = _Audit(summary, placed, unplaced, templates, settings)
    a.run()
    return a.rows


def family_levels(placed, templates, settings, name):
    """the audit's own U-GROUP measures of the family of part `name` in a finished layout (the testbench's level
    checks): dict(levels = base level heights (mm), per_level = copies per level, quota, needed = levels needed by
    level_need over the family's locked Z spins, spins) or None when fewer than two copies are placed outside the cage"""
    a = _Audit({}, placed, [], templates, settings)
    ks = [k for k in a.parts if a.placed[k].template.name == name and not a.in_cage[k]]
    if len(ks) < 2:
        return None
    lab, lv = a.levels([a.geo[k]["lo"][2] for k in ks], a.fam_band(ks))
    q, need, Rs, _ = a._level_need(a.placed[ks[0]].template, ks)
    return dict(levels=lv, per_level=np.bincount(lab).tolist(), quota=q, needed=need, spins=len(Rs))


# =========================================================================== helpers
def _settings_ns(settings):
    """settings as attributes, from a Settings object, a dict (summary['settings']) or None, with the v4 defaults"""
    try:
        from knapsack_core import Settings
        d = dict(Settings().__dict__)
    except Exception:
        d = {}
    if isinstance(settings, dict):
        d.update({k: v for k, v in settings.items() if v is not None})
        if "group_stagger" not in settings:          # a job packed before the stagger (6.2 of 2026-12-07): one plane
            d["group_stagger"] = 0.0
    elif settings is not None:
        d.update({k: v for k, v in vars(settings).items() if v is not None})
    d.setdefault("box", (380.0, 284.0, 380.0))
    for k, v in dict(wall_xy=10.0, wall_z=10.0, wall_top=10.0, gap=5.0, dense_gap=15.0, quality=0.5, material="PA12",
                     print_profile="balanced", floor_mode="auto", floor_weight=6.0, cs_extra_height=0.0, cage_gap=3.0,
                     cage_volume=1.0, cage_small=True, orient_level="normal", big_part_mm=200.0, grouping="scattered",
                     jump_1mm=0.40, jump_5mm=0.25, peak_x=1.5, relax_orientation=True, run_time="normal",
                     pitch=None).items():
        d.setdefault(k, v)
    d["box"] = tuple(float(x) for x in d["box"])
    return SimpleNamespace(**d)


def _rz(deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def _ang(u, v):
    u = np.asarray(u, float); v = np.asarray(v, float)
    return math.degrees(math.acos(float(np.clip(u @ v / (np.linalg.norm(u) * np.linalg.norm(v) + 1e-12), -1, 1))))


def _from_vertical(v):
    """angle (deg) of an axis to the vertical, 0 = vertical"""
    v = np.asarray(v, float)
    return math.degrees(math.acos(min(1.0, abs(float(v[2])) / (np.linalg.norm(v) + 1e-12))))


def _box_dist(lo1, hi1, lo2, hi2):
    return float(np.linalg.norm(np.maximum(np.maximum(lo1 - hi2, lo2 - hi1), 0.0)))


def _boxes_overlap(lo1, hi1, lo2, hi2, tol=1e-6):
    """the two bounding boxes overlap (P-NEST: only such a pair can be locked into each other)"""
    return bool(np.all(np.minimum(hi1, hi2) - np.maximum(lo1, lo2) > tol))


def _f(x, n=2):
    return f"{x:.{n}f}" if isinstance(x, (float, int, np.floating)) and np.isfinite(x) else str(x)


# three skew ray directions (no axis, no face diagonal: a ray along a mesh edge or through a vertex is unlikely)
RAY_DIRS = np.array([[0.5773, 0.3172, 0.7525], [-0.3341, 0.8125, -0.4777], [0.7071, -0.6033, -0.3687]])
RAY_DIRS = RAY_DIRS / np.linalg.norm(RAY_DIRS, axis=1)[:, None]


def _inside_solid(V, F, p, chunk=200000):
    """point p inside the closed triangle mesh (V, F): ray parity (vectorised Moeller-Trumbore), majority of three
    rays. Dependency-free; trimesh's mesh.contains needs rtree, which knapsack does not require."""
    p = np.asarray(p, float)
    votes = 0
    for d in RAY_DIRS:
        n = 0
        for a in range(0, len(F), chunk):
            T = V[F[a:a + chunk]]
            v0, e1, e2 = T[:, 0], T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]
            h = np.cross(d, e2)
            det = np.einsum("ij,ij->i", e1, h)
            ok = np.abs(det) > 1e-12
            inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
            sv = p - v0
            u = np.einsum("ij,ij->i", sv, h) * inv
            q = np.cross(sv, e1)
            v = (q @ d) * inv
            tt = np.einsum("ij,ij->i", e2, q) * inv
            n += int(np.count_nonzero(ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (tt > 1e-9)))
        votes += n % 2
    return votes >= 2


def _solid_points(mesh, pitch):
    """voxel centres inside a closed mesh (part coordinates). Own voxelisation: the surface samples are clamped to
    the grid (round-off below the origin must not wrap around) and the shell is filled."""
    V = np.asarray(mesh.vertices, float)
    pts = surface_points(V, np.asarray(mesh.faces), pitch / 3)
    o = V.min(0)
    idx = np.maximum(np.floor((pts - o) / pitch).astype(int), 0)
    K = np.zeros(idx.max(0) + 1, bool)
    K[idx[:, 0], idx[:, 1], idx[:, 2]] = True
    return o + (np.argwhere(fill_holes(K)) + 0.5) * pitch


# =========================================================================== the audit
class _Audit:
    def __init__(self, summary, placed, unplaced, templates, settings):
        self.summ = dict(summary or {})
        # no settings: the summary's (a job packed before the stagger then reads as one plane, _settings_ns)
        self.s = s = _settings_ns(settings if settings is not None else (dict(summary or {}).get("settings") or None))
        self.placed = [p for p in (placed or [])]
        self.unplaced = list(unplaced or [])
        self.templates = [t for t in (templates or []) if getattr(t, "source", "") != CAGE_SOURCE]
        self.rows = []
        self.box = np.array(s.box, float)
        self.lim_lo = np.array([s.wall_xy, s.wall_xy, s.wall_z], float)
        self.lim_hi = self.box - np.array([s.wall_xy, s.wall_xy, s.wall_top], float)
        self.H_usable = float(self.box[2] - s.wall_z - s.wall_top)
        self.pitch = float(s.pitch) if s.pitch else float(np.clip(self.box.max() / 150.0, 0.5, 5.0))
        self.material = str(s.material).upper()
        self.profile = str(s.print_profile).lower()
        self._bvh, self._prof, self._pts, self._cand, self._fit = {}, {}, {}, {}, {}
        self._jpts, self._jworld, self._jslab = {}, {}, {}
        self.extra_levels = None         # U-GROUP: base levels beyond the audit's needed count, over every family
        self.ctx_copies = None           # copy names a check is judging (rows get them as 'copies' unless given)
        self.geo = [self._geom(p) for p in self.placed]
        self.is_cage = [p.template.source == CAGE_SOURCE for p in self.placed]
        cages = [g for g, c in zip(self.geo, self.is_cage) if c]
        # cage contents: inside a cage's bounds (measured, not the engine's 'in_cage' flag)
        self.in_cage = [not c and any(np.all(g["lo"] >= cg["lo"] - TOL) and np.all(g["hi"] <= cg["hi"] + TOL) for cg in cages)
                        for g, c in zip(self.geo, self.is_cage)]
        self.parts = [k for k in range(len(self.placed)) if not self.is_cage[k]]     # real parts (no cage)
        self.H_used = max((g["hi"][2] for g in self.geo), default=0.0)
        rel = self.summ.get("relaxed_orientation")
        self.relaxed = set(rel) if isinstance(rel, (list, tuple, set)) else set()
        # LOOSEN (knapsack 6.1): the copies the engine loosened for the build, and the band of each part
        lz = self.summ.get("loosened") if isinstance(self.summ.get("loosened"), dict) else {}
        self.loosened = {str(c.get("copy")): c for c in lz.get("copies") or [] if isinstance(c, dict)}
        self.loose_band = {str(k): float(v) for k, v in (lz.get("band") or {}).items()}
        stg = (self.summ.get("objective") or {}).get("stages") if isinstance(self.summ.get("objective"), dict) else None
        self.stages = [str(x.get("stage", "")) for x in stg if isinstance(x, dict)] if isinstance(stg, list) else []
        me = self.summ.get("manual_edits")
        self.edited = me if isinstance(me, dict) and int(me.get("n_moves") or 0) > 0 else None

    # ---- rows
    def add(self, rule, part, status, value="", expected="", note="", copies=None):
        assert status in STATUSES, status
        if status == "FAIL" and self.edited and rule in EDIT_SOFT:
            status = "WARN"
            note = (f"layout edited by hand ({self.edited.get('n_moves')} moves, summary.manual_edits): judged as the "
                    f"user's choice, not the engine's - " + str(note))
        row = dict(rule=rule, part=str(part), status=status, value=str(value), expected=str(expected),
                   note=str(note), source="; ".join(sources_of(rule)))
        cp = copies if copies is not None else self.ctx_copies
        if cp:
            row["copies"] = [str(x) for x in cp]
        self.rows.append(row)

    def names(self, ks):
        return [self.geo[k]["name"] for k in ks]

    def na(self, rule, reason, part="-"):
        self.add(rule, part, "INFO", "not applicable", "", reason)

    def guarded(self, rids, part, fn, *args):
        """run a check that owns the rule ids rids. When it raises, rids[0] gets an ERROR row with the traceback and
        every other owned rule it had not judged yet an ERROR row too: a crashed check must not read as 'not
        applicable' (run() fills the ids without rows)."""
        n0 = len(self.rows)
        ctx = self.ctx_copies
        try:
            fn(*args)
        except Exception as ex:
            done = {r["rule"] for r in self.rows[n0:]}
            self.add(rids[0], part, "ERROR", f"{fn.__name__}: {type(ex).__name__}: {ex}", "check runs",
                     traceback.format_exc()[-900:])
            for rid in rids[1:]:
                if rid not in done:
                    self.add(rid, part, "ERROR", f"not judged: {fn.__name__} raised", "check runs",
                             f"see the ERROR row of {rids[0]}")
        finally:
            self.ctx_copies = ctx

    def run(self):
        checks = [(("INV-count",), self.c_count), (("INV-box", "C-BOX"), self.c_box),
                  (("INV-gap", "C-GAP", "C-DENSEGAP", "C-PARALLEL"), self.c_gap), (("P-NEST",), self.c_nest),
                  (("ORI-optimal", "AMB", "INV-spin", "ISSUES") + ORIENT_IDS, self.c_orientation),
                  (("ORI-lock",), self.c_lock),
                  (("U-CRIT",), self.c_critical), (("P-CENTER",), self.c_center), (("P-EDGE",), self.c_edge),
                  (("P-LOW",), self.c_low), (("P-HOMOG",), self.c_homog), (("JUMPS", "P-JUMPS"), self.c_jumps),
                  (("GROUP", "U-GROUP", "P-NOARRAY"), self.c_group), (("FLOOR", "P-FLOOR"), self.c_floor),
                  (("B-DENSITY",), self.c_density), (("B-COOLING", "B-PROFILE"), self.c_advice),
                  (("B-CAGE",), self.c_cage), (("INV-summary",), self.c_summary)]
        for rids, fn in checks:
            self.guarded(rids, "-", fn)
        self.add("B-ENV", "-", "INFO", "not measurable from the layout", "20-30 deg C, 50-70 % RH (PA12), powder refresh",
                 "pre-print checklist item (report)")
        seen = {r["rule"] for r in self.rows}
        for rid in CHECK_IDS:                                   # 1:1 coverage of the rule book
            if rid not in seen:
                self.na(rid, "no part of this job falls under the rule")

    # ---- geometry from the placement (not from the engine's lo / hi / obj / gap fields)
    def _geom(self, p):
        t = p.template
        R = np.asarray(p.R, float); tr = np.asarray(p.t, float)
        V = np.asarray(t.mesh.vertices, float) @ R.T + tr
        return dict(R=R, t=tr, lo=V.min(0), hi=V.max(0), name=f"{t.name}_{p.copy}",
                    c=(t.mesh.centroid @ R.T + tr) if len(V) else np.zeros(3))

    def bvh(self, t):
        if id(t) not in self._bvh:
            m = fcl.BVHModel()
            m.beginModel(len(t.mesh.vertices), len(t.mesh.faces))
            m.addSubModel(np.asarray(t.mesh.vertices, np.float64), np.asarray(t.mesh.faces, np.int32))
            m.endModel()
            self._bvh[id(t)] = m
        return self._bvh[id(t)]

    def obj(self, k, R=None, tr=None):
        g, t = self.geo[k], self.placed[k].template
        return fcl.CollisionObject(self.bvh(t), fcl.Transform(g["R"] if R is None else R, g["t"] if tr is None else tr))

    def dist(self, o1, o2):
        return float(fcl.distance(o1, o2, fcl.DistanceRequest(), fcl.DistanceResult()))

    # ---- gap requirements (the audit's own: DESIGN 3.1, C-GAP / C-DENSEGAP / C-PARALLEL)
    def parallel(self, t):
        return bool(t.info.get("plate")) and int(getattr(t, "qty", 1)) >= 4 and pr.part_shares(t, self.s)["mechanical"] >= 0.5

    def base_gap(self, t):
        """C-GAP requirement of a part outside the cage: its own gap or the build gap, never below the K13 floor
        (a part or build gap setting below 3 mm does not lower it). Every material alike: v4 has no TPU gap (K31)."""
        return max(float((t.rules or {}).get("gap") or self.s.gap), GAP_FLOOR)

    def req_gap(self, k):
        t, s = self.placed[k].template, self.s
        if self.in_cage[k] or self.is_cage[k]:
            g = max(float(s.cage_gap), GAP_FLOOR)
        else:
            g = self.base_gap(t)
            if s.dense_gap and (t.info.get("dense") or self.parallel(t)):
                g = max(g, float(s.dense_gap))
        return g

    def pair_need(self, i, j):
        inside = (self.in_cage[i] or self.is_cage[i]) and (self.in_cage[j] or self.is_cage[j])
        if inside:                                                # cage contents among themselves and to the bars
            return max(float(self.s.cage_gap), GAP_FLOOR)
        out = max(float(self.s.gap), GAP_FLOOR)                  # cage contents to the parts outside: the build gap
        return max(self.req_gap(i) if not self.in_cage[i] else out, self.req_gap(j) if not self.in_cage[j] else out)

    # =========================================================================== L0: count, box, gaps
    def c_count(self):
        req = sum(int(t.qty) for t in self.templates)
        seen, dup = {}, []
        for p in self.placed:
            if p.template.source == CAGE_SOURCE:
                continue
            key = (id(p.template), int(p.copy))
            if key in seen:
                dup.append(f"{p.template.name}_{p.copy}")
            seen[key] = "placed"
        for t, c in self.unplaced:
            key = (id(t), int(c))
            if key in seen:
                dup.append(f"{t.name}_{c} ({seen[key]} and unplaced)")
            seen[key] = "unplaced"
        n_pl, n_un = len(self.parts), len(self.unplaced)
        bad = [f"{t.name}: {sum(1 for (i, _), v in seen.items() if i == id(t))}/{t.qty}" for t in self.templates
               if sum(1 for (i, _), v in seen.items() if i == id(t)) != int(t.qty)]
        ok = n_pl + n_un == req and not dup and not bad
        self.add("INV-count", "-", "PASS" if ok else "FAIL", f"{n_pl} placed + {n_un} unplaced", f"{req} requested",
                 "; ".join((["duplicates: " + ", ".join(dup[:5])] if dup else []) + (["per part: " + ", ".join(bad[:5])] if bad else [])))
        if "placed" in self.summ or "requested" in self.summ:
            sp, sr = self.summ.get("placed"), self.summ.get("requested")
            self.add("INV-count", "summary", "PASS" if (sp == n_pl and sr == req) else "FAIL",
                     f"summary placed {sp} / requested {sr}", f"{n_pl} / {req}", "engine report vs. the layout")

    def c_box(self):
        s = self.s
        worst = dict(floor=np.inf, ceiling=np.inf, side=np.inf)
        bad, stale = [], []
        for k, (p, g) in enumerate(zip(self.placed, self.geo)):
            lo, hi = g["lo"], g["hi"]
            worst["floor"] = min(worst["floor"], lo[2] - self.lim_lo[2])
            worst["ceiling"] = min(worst["ceiling"], self.lim_hi[2] - hi[2])
            worst["side"] = min(worst["side"], float(np.min(np.r_[lo[:2] - self.lim_lo[:2], self.lim_hi[:2] - hi[:2]])))
            out = [n for n, v in (("floor", lo[2] < self.lim_lo[2] - TOL), ("ceiling", hi[2] > self.lim_hi[2] + TOL),
                                  ("side", np.any(lo[:2] < self.lim_lo[:2] - TOL) or np.any(hi[:2] > self.lim_hi[:2] + TOL))) if v]
            if out:
                bad.append(f"{g['name']} ({', '.join(out)})")
                self.add("INV-box", g["name"], "FAIL", f"bounds {np.round(lo, 2).tolist()} .. {np.round(hi, 2).tolist()}",
                         f"inside {self.lim_lo.tolist()} .. {self.lim_hi.tolist()}", "violates " + ", ".join(out),
                         copies=[g["name"]])
            R = g["R"]
            if abs(np.linalg.det(R) - 1.0) > 1e-6 or np.abs(R @ R.T - np.eye(3)).max() > 1e-6:
                self.add("INV-box", g["name"], "FAIL", f"det(R) = {np.linalg.det(R):.6f}", "proper rotation", "bug: not a rotation",
                         copies=[g["name"]])
            if getattr(p, "lo", None) is not None and getattr(p, "hi", None) is not None:
                if np.abs(np.asarray(p.lo) - lo).max() > 1e-3 or np.abs(np.asarray(p.hi) - hi).max() > 1e-3:
                    stale.append(g["name"])
        n = len(self.placed)
        self.add("INV-box", "-", "FAIL" if bad else "PASS", f"{len(bad)} of {n} outside" if n else "nothing placed", "0",
                 ", ".join(bad[:6]))
        if stale:
            self.add("INV-box", "-", "FAIL", f"{len(stale)} placements with stale lo / hi", "lo / hi = bounds of R, t",
                     "engine bookkeeping: " + ", ".join(stale[:6]))
        if n:
            fail = any(worst[k] < -TOL for k in worst)
            self.add("C-BOX", "-", "FAIL" if fail else "PASS",
                     f"min clearance: floor +{_f(worst['floor'])}, ceiling +{_f(worst['ceiling'])}, sides +{_f(worst['side'])} mm",
                     f"walls {s.wall_xy:g} / floor {s.wall_z:g} / ceiling {s.wall_top:g} mm", "margins beyond the set clearances")
        low = [f"{n} {v:g} < {m:g}" for n, v, m in (("side walls", s.wall_xy, 10.0), ("floor", s.wall_z, 10.0), ("ceiling", s.wall_top, 10.0))
               if float(v) < m - 1e-9]
        self.add("C-BOX", "settings", "WARN" if low else "PASS", f"wall_xy {s.wall_xy:g}, wall_z {s.wall_z:g}, wall_top {s.wall_top:g} mm",
                 ">= 10 mm side walls (HP56 p39), floor (RM ch. 5: 10-20 mm from the walls) and ceiling (knapsack default)",
                 ("clearances below the defaults, allowed by the settings: " + ", ".join(low) + "; K15") if low else "K15")

    def c_gap(self):
        s, P, G = self.s, self.placed, self.geo
        n = len(P)
        if n < 2:
            self.add("INV-gap", "-", "INFO", "single part" if n else "nothing placed", "", "")
            self.na("C-GAP", "fewer than two parts placed")
            self.na("C-DENSEGAP", "fewer than two parts placed")
            self._parallel_rows({})
            return
        near = np.full(n, np.inf)
        worst, viol, inside, unsure = np.inf, [], [], []
        viol_k, base_k = set(), set()                      # copies in a pair closer than its requirement
        objs = [self.obj(k) for k in range(n)]
        base_worst, base_viol = np.inf, []
        for i in range(n):
            for j in range(i + 1, n):
                need = self.pair_need(i, j)
                bd = _box_dist(G[i]["lo"], G[i]["hi"], G[j]["lo"], G[j]["hi"])
                d = bd if bd >= need + 1.0 else self.dist(objs[i], objs[j])
                if d > 0 and bd <= 0 and not (self.is_cage[i] or self.is_cage[j]):
                    try:                                          # a failure here costs this pair's test only
                        if self._inside(i, j) or self._inside(j, i):
                            inside.append(f"{G[i]['name']}/{G[j]['name']}"); d = -1.0
                    except Exception as ex:
                        unsure.append(f"{G[i]['name']}/{G[j]['name']} ({type(ex).__name__}: {ex})")
                near[i] = min(near[i], d); near[j] = min(near[j], d)
                worst = min(worst, d - need)
                if not ((self.in_cage[i] or self.is_cage[i]) and (self.in_cage[j] or self.is_cage[j])):
                    base_need = max(self.base_gap(P[i].template), self.base_gap(P[j].template))
                    base_worst = min(base_worst, d - base_need)
                    if d < base_need - TOL:
                        base_viol.append(f"{G[i]['name']}/{G[j]['name']} {d:.2f}<{base_need:g}")
                        base_k |= {i, j}
                if d < need - TOL:
                    viol.append(f"{G[i]['name']}/{G[j]['name']} {d:.2f}<{need:g}")
                    viol_k |= {i, j}
        self.add("INV-gap", "-", "FAIL" if viol else "PASS", f"min margin {_f(worst)} mm over {n * (n - 1) // 2} pairs",
                 ">= 0 (pair requirement max(gap_i, gap_j))", ("; ".join(viol[:6])) + (" - parts inside another: " + ", ".join(inside) if inside else ""),
                 copies=self.names(sorted(viol_k)))
        if unsure:
            self.add("INV-gap", "-", "WARN", f"{len(unsure)} pairs not tested for a part inside the other",
                     "point-in-solid test runs", "surface distance only for: " + "; ".join(unsure[:4]))
        # the engine's own gap requirements must not be smaller than the rule's
        low = [f"{G[k]['name']} {P[k].gap_req:g}<{self.req_gap(k):g}" for k in range(n)
               if getattr(P[k], "gap_req", None) is not None and not self.in_cage[k] and not self.is_cage[k]
               and float(P[k].gap_req) < self.req_gap(k) - 1e-9]
        if low:
            self.add("INV-gap", "-", "FAIL", f"{len(low)} parts with a smaller engine gap requirement", "engine gap_req >= rule gap",
                     "engine bookkeeping / DESIGN 3.1 (K13 floor 3 mm, dense gap): " + ", ".join(low[:6]))
        # settings: the build gap and every part's own gap. A setting below 3 mm is clamped to 3 mm by the engine (K13):
        # the layout must keep 3 mm (base_worst measures that), the setting itself is a WARN
        own = {t.name: float(t.rules["gap"]) for t in self.templates if (t.rules or {}).get("gap")}
        gmin = min([float(s.gap)] + list(own.values()))
        small = [f"{n} {g:g}" for n, g in own.items() if g < 5.0 - 1e-9]
        st = "FAIL" if base_worst < -TOL else ("WARN" if gmin < 5.0 - 1e-9 else "PASS")
        note = "K13, K14" + ("; same gap for every material (no TPU gap in v4, K31)" if self.material == "TPU" else "")
        if base_viol:
            note += "; closer than the pair's requirement (never < 3 mm): " + ", ".join(base_viol[:6])
        if gmin < GAP_FLOOR - 1e-9:
            note += "; a gap setting below the 3 mm floor: packed with 3 mm (K13)"
        elif st == "WARN":
            note += "; gap below HP56's 5 mm, allowed by the settings (HPDG allows 3 mm)"
        self.add("C-GAP", "-", st, f"min pair distance margin {_f(base_worst)} mm; build gap {float(s.gap):g} mm"
                 + (f", part gaps {', '.join(small[:4])} mm" if small else ""),
                 ">= 0; gap >= 5 mm (HP56 p5), never < 3 mm (K13)", note, copies=self.names(sorted(base_k)))
        dense = [k for k in self.parts if P[k].template.info.get("dense") and not self.in_cage[k]]
        if not dense:
            self.na("C-DENSEGAP", "no dense part in this job")
        for k in dense:
            if not s.dense_gap:
                self.add("C-DENSEGAP", G[k]["name"], "WARN", f"nearest part {_f(near[k], 1)} mm", ">= 10 mm (HP56 p5)",
                         "dense gap switched off in the settings", copies=[G[k]["name"]])
                continue
            st = "PASS" if near[k] >= float(s.dense_gap) - TOL else "FAIL"
            self.add("C-DENSEGAP", G[k]["name"], st, f"nearest part {_f(near[k], 1)} mm" if np.isfinite(near[k]) else "alone",
                     f">= {float(s.dense_gap):g} mm", "K30 (HP56 p16: 10-15 mm)", copies=[G[k]["name"]])
        self._parallel_rows(near)

    # =========================================================================== L0: nested parts come out (P-NEST)
    def c_nest(self):
        """P-NEST (USER 2026-10-19, L0): every pair of parts whose bounding boxes overlap (measured from R, t) must come
        apart along a straight path that keeps the pair's gap requirement - the exact sampled FCL sweep of the engine
        (knapsack_core.sweep_clear) on the audit's own BVH models, over the 26 lattice directions and the axes of both
        parts, the smaller part moving (the relation is symmetric). A pair that cannot is a FAIL (a part behind a lip, a
        ring around a peg, a closed cavity). The whole layout must also come apart part by part, one straight move each
        keeping the gap to the parts still there (the axes of the part and of the largest part around it): parts that cannot
        are locked together as a set (three rings linked, no two of them) - a FAIL too. The engine's summary 'nesting' is compared with
        the layout: every copy with NEST_SHARE of its surface inside the convex hull of a larger part
        (knapsack_core.nest_share) is listed with its host and a direction that frees it from the host, keeping the
        gap. Cage contents are enclosed by design (B-CAGE) and left out."""
        try:
            from knapsack_core import sweep_clear, extraction_dirs, nest_share, hull_volume, NEST_SHARE
        except Exception as ex:                            # an engine before 5.0: nothing to measure with
            self.add("P-NEST", "-", "INFO", "not judged", "every nested part comes out", f"no detangling test in "
                     f"knapsack_core ({type(ex).__name__}: {ex})")
            return
        G, P = self.geo, self.placed
        idx = [k for k in range(len(P)) if not self.in_cage[k]]
        vol = {k: hull_volume(P[k].template) for k in idx}
        nb = {k: [] for k in idx}
        pairs = []
        for a, i in enumerate(idx):
            for j in idx[a + 1:]:
                if np.all(np.minimum(G[i]["hi"], G[j]["hi"]) - np.maximum(G[i]["lo"], G[j]["lo"]) > 1e-6):
                    nb[i].append(j); nb[j].append(i); pairs.append((i, j))
        objs, cache = {}, {}

        def ob(k):
            if k not in objs:
                objs[k] = self.obj(k)
            return objs[k]

        def free(i, j, d):
            key = (i, j, tuple(np.round(np.asarray(d, float), 6)))
            if key not in cache:
                cache[key] = sweep_clear(self.bvh(P[i].template), G[i]["R"], G[i]["t"], G[i]["lo"], G[i]["hi"],
                                         ob(j), G[j]["lo"], G[j]["hi"], d, self.pair_need(i, j))
            return cache[key]

        def dirs(i, js):
            big = max(js, key=lambda j: vol[j])
            c_o = np.mean([(G[j]["lo"] + G[j]["hi"]) / 2.0 for j in js], axis=0)
            return extraction_dirs((G[i]["lo"] + G[i]["hi"]) / 2.0, c_o, [G[big]["R"], G[i]["R"]])

        # every pair: the smaller part comes out of the larger one (the same path seen from the other part, reversed)
        trapped, way = [], {}
        for i, j in pairs:
            g, h = (i, j) if (vol[i], i) <= (vol[j], j) else (j, i)
            d_ok = next((d for d in dirs(g, [h]) if free(g, h, d)[0]), None)
            if d_ok is None:
                trapped.append((g, h))
            else:
                way[(g, h)] = d_ok
        for g, h in trapped:
            self.add("P-NEST", G[g]["name"], "FAIL", f"cannot be taken out of {G[h]['name']}",
                     f"a straight path keeping {self.pair_need(g, h):g} mm", "no direction of the 26 lattice directions "
                     "or of the two parts' own axes frees it: closed in, behind a lip, or interlocked",
                     copies=[G[g]["name"], G[h]["name"]])
        # the whole layout part by part: a set locked together cannot be taken apart, although each pair of it can
        remaining = {k for k in idx if nb[k]}
        while remaining:
            moved = False
            for i in sorted(remaining, key=lambda k: (vol[k], k)):
                js = [j for j in nb[i] if j in remaining]
                if not js or any(all(free(i, j, d)[0] for j in js) for d in dirs(i, js)):
                    remaining.discard(i); moved = True
            if not moved:
                break
        in_pair = {k for gh in trapped for k in gh}
        if remaining - in_pair:
            self.add("P-NEST", ", ".join(G[k]["name"] for k in sorted(remaining)[:4]), "FAIL",
                     f"{len(remaining)} parts cannot be taken apart part by part", "the layout comes apart part by part, "
                     "one straight move each keeping the gap", "locked together as a set: no part of it comes away from "
                     "the others along a straight path (26 lattice directions, the parts' own axes), although "
                     + ("each pair of them does" if not trapped else "not every one of them is trapped in a pair"),
                     copies=self.names(sorted(remaining)))
        # nested copies: the audit's own list
        share = {}
        for g in idx:
            for h in nb[g]:
                if vol[h] > vol[g]:
                    share[(g, h)] = nest_share(P[g].template, G[g]["R"], G[g]["t"], P[h].template, G[h]["R"], G[h]["t"])
        nested = {}
        for (g, h), sh in share.items():
            if sh >= NEST_SHARE and (g not in nested or (vol[h], h) < (vol[nested[g]], nested[g])):
                nested[g] = h
        if not trapped and not remaining:
            self.add("P-NEST", "-", "PASS", f"{len(pairs)} pairs of overlapping boxes, {len(nested)} nested copies, "
                     f"{len(cache)} sweeps", "every pair comes apart keeping its gap, the layout part by part",
                     "; ".join(f"{G[g]['name']} out of {G[h]['name']} along {np.round(way[(g, h)], 2).tolist()}"
                               for g, h in sorted(nested.items())[:6] if (g, h) in way))
        # the engine's report
        rows = self.summ.get("nesting")
        if rows is None:
            self.add("P-NEST", "summary", "INFO", "no 'nesting' key", "the nested copies", "engine before knapsack 5")
            return
        by_name = {G[k]["name"]: k for k in idx}
        listed, bad = set(), []
        for r in rows if isinstance(rows, list) else []:
            g, h = by_name.get(str(r.get("copy"))), by_name.get(str(r.get("host")))
            if g is None or h is None:
                bad.append(f"{r.get('copy')} in {r.get('host')}: not in the layout")
                continue
            listed.add(g)
            if share.get((g, h), 0.0) < NEST_SHARE - 0.02:
                bad.append(f"{G[g]['name']} listed in {G[h]['name']}, but only {100 * share.get((g, h), 0.0):.0f} % of it "
                           "lies in that part's hull")
            d = r.get("direction")
            if d is None or len(d) != 3 or not free(g, h, np.asarray(d, float))[0]:
                bad.append(f"{G[g]['name']}: direction {d} does not free it from {G[h]['name']}")
            cl, rq = r.get("clearance_mm"), self.pair_need(g, h)
            if cl is not None and float(cl) < rq - 0.01:
                bad.append(f"{G[g]['name']}: clearance {cl} mm < {rq:g} mm")
        missing = [f"{G[g]['name']} in {G[h]['name']}" for g, h in sorted(nested.items())
                   if g not in listed and share[(g, h)] >= NEST_SHARE + 0.02]
        if missing:
            bad.append("nested but not listed: " + ", ".join(missing[:4]))
        self.add("P-NEST", "summary", "FAIL" if bad else "PASS", f"{len(rows) if isinstance(rows, list) else 0} copies listed",
                 f"{len(nested)} nested copies, each with a direction that frees it from its host", "; ".join(bad[:4]))
        on = bool(getattr(self.s, "nest_cavities", True))
        self.add("P-NEST", "settings", "INFO", f"nest_cavities {'on' if on else 'off'}, minimum cavity opening "
                 f"{float(getattr(self.s, 'nest_min_cavity_mm', 0.0) or 0.0):g} mm", "-",
                 "off: everything a part encloses along a straight line is closed for other parts" if not on else
                 "cavities behind narrower openings are closed for other parts")

    def _nest_free(self, t, R, tr, lo, hi, others):
        """P-NEST for a trial pose of the audit's own searches (the joint test of U-GROUP, the drop test of FLOOR): True
        when a copy of t at (R, tr) with the bounds lo / hi comes apart from every part of others [(fcl object, lo, hi,
        R, required gap)] whose bounding box overlaps its own, along one straight path (the engine's sweep_clear over
        extraction_dirs, as c_nest). Room the engine may not use (behind a lip, around a peg) is no room."""
        try:
            from knapsack_core import sweep_clear, extraction_dirs
        except Exception:                                  # an engine before 5.0: no detangling rule to keep
            return True
        lo, hi = np.asarray(lo, float), np.asarray(hi, float)
        for obj, olo, ohi, oR, need in others:
            olo, ohi = np.asarray(olo, float), np.asarray(ohi, float)
            if not _boxes_overlap(lo, hi, olo, ohi):
                continue
            if not any(sweep_clear(self.bvh(t), R, tr, lo, hi, obj, olo, ohi, d, need)[0]
                       for d in extraction_dirs((lo + hi) / 2.0, (olo + ohi) / 2.0, [oR, R])):
                return False
        return True

    def _inside(self, i, j):
        """part i lies completely inside the solid of part j (FCL only measures surfaces)"""
        gi, gj = self.geo[i], self.geo[j]
        if not (np.all(gi["lo"] >= gj["lo"] - TOL) and np.all(gi["hi"] <= gj["hi"] + TOL)):
            return False
        mj = self.placed[j].template.mesh
        if not mj.is_watertight:
            return False
        v = np.asarray(self.placed[i].template.mesh.vertices[0], float) @ gi["R"].T + gi["t"]
        return _inside_solid(np.asarray(mj.vertices, float), np.asarray(mj.faces), (v - gj["t"]) @ gj["R"])

    def _parallel_rows(self, near):
        fam = {}
        for k in self.parts:
            t = self.placed[k].template
            if self.parallel(t):
                fam.setdefault(id(t), []).append(k)
        if not fam:
            self.na("C-PARALLEL", "no flat & thin part with qty >= 4 and a mechanical share >= 50 %")
            return
        for ks in fam.values():
            t = self.placed[ks[0]].template
            d = min((near[k] for k in ks if k in range(len(near))), default=np.inf) if len(near) else np.inf
            st = "PASS" if d >= float(self.s.dense_gap or 0) - TOL else "FAIL"
            self.add("C-PARALLEL", t.name, st, f"{len(ks)} copies, nearest neighbour {_f(d, 1)} mm",
                     f">= dense gap {float(self.s.dense_gap):g} mm", "HP56 p19: treated as dense", copies=self.names(ks))

    # =========================================================================== orientation (per template)
    def candidates(self, t, prio):
        """(Rs, totals, terms) of the rule book's candidates that are allowed and fit the usable box; two-stage
        scoring as DESIGN 2 prescribes (orientation_penalties: O-XSEC for the best 24)"""
        key = id(t)
        if key not in self._cand:
            s = self.s
            Rs = pr.allowed_candidates(t, s.orient_level)
            inner = np.array([self.box[0] - 2 * s.wall_xy, self.box[1] - 2 * s.wall_xy, self.H_usable]) + 1e-3
            hv = t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices
            fit = [R for R in Rs if np.all(np.ptp(hv @ R.T, axis=0) <= inner)]
            Rs = fit or Rs
            tot, terms = pr.orientation_penalties(t, Rs, prio)
            tot, terms = np.array(tot, float), list(terms)
            # like with like: the final orientation is scored with its exact O-XSEC, so the best candidate must be
            # too (orientation_penalties estimates it outside the 24 best); rescore until the minimum is exact
            done = set()
            while float(prio.get("xsec", 0.0)) > 0 and int(np.argmin(tot)) not in done:
                i = int(np.argmin(tot))
                tot[i], terms[i] = self.full_terms(t, Rs[i], prio)
                done.add(i)
            self._cand[key] = (Rs, tot, terms)
        return self._cand[key]

    def full_terms(self, t, R, prio):
        """(total, terms) of an orientation with the exact O-XSEC term"""
        return pr.hp_penalty(t, R, prio, with_xsec=True)

    def leftover(self, k):
        """copy k was placed by the engine's leftover refill (knapsack_core.pack, stage 'leftover'): copies left over
        at the end try the part's best rejected orientations (t.reserve), appended after the others in that order -
        no tolerance bounds them, so ORI-optimal judges such a copy by its listing in relaxed_orientation"""
        if "leftover" not in self.stages and "make room" not in self.stages:
            return False
        t = self.placed[k].template
        li = getattr(t, "leftover_idx", None)
        if li is not None:                                   # knapsack 6.2: the engine records them by index (loosened
            return int(getattr(self.placed[k], "orient_index", -1)) in li   # orientations may follow them)
        res, ors = list(getattr(t, "reserve", None) or []), list(getattr(t, "orients", None) or [])
        n0, oi = len(ors) - len(res), int(getattr(self.placed[k], "orient_index", -1))
        if not res or n0 < 0 or not n0 <= oi < len(ors):
            return False
        return all(np.abs(np.asarray(ors[n0 + j], float) - np.asarray(r[0], float)).max() <= 1e-9 for j, r in enumerate(res))

    def c_orientation(self):
        by_t = {}
        for k in self.parts:
            by_t.setdefault(id(self.placed[k].template), []).append(k)
        if not by_t:
            for rid in ORIENT_IDS + ("ORI-optimal", "AMB", "INV-spin"):
                self.na(rid, "nothing placed")
            return
        for ks in by_t.values():
            t = self.placed[ks[0]].template
            groups = {}
            for k in ks:                                          # copies with the same up direction: one evaluation
                groups.setdefault((tuple(np.round(self.geo[k]["R"][2], 3)), self.leftover(k)), []).append(k)
            for gk in groups.values():
                self.ctx_copies = self.names(gk)                  # every row of the group judges these copies
                self.guarded(("ORI-optimal", "INV-spin", "ISSUES") + ORIENT_IDS, t.name, self._orient_part, t, gk)
            self.ctx_copies = None

    def _orient_part(self, t, ks):
        s, info = self.s, t.info
        R = self.geo[ks[0]]["R"]
        left = self.leftover(ks[0])                               # c_orientation: leftover copies are a group of their own
        label = (t.name if len(ks) == 1 else f"{t.name} ({len(ks)} copies)") + (" leftover" if left else "")
        prio = pr.part_weights(t, s)
        q = pr.part_quality(t, s)
        sh = pr.part_shares(t, s)
        mode = (t.rules or {}).get("orientation", "auto")
        tot, terms = self.full_terms(t, R, prio)
        Rs, ctot, cterms = self.candidates(t, prio)
        ib = int(np.argmin(ctot))
        best, bterms = float(ctot[ib]), cterms[ib]
        # ---- ORI-optimal
        if mode != "auto":
            self.add("ORI-optimal", label, "INFO", f"penalty {tot:.3f} (best candidate {best:.3f})", "-",
                     f"orientation '{mode}': the rule book is not applied to this part by its setting")
        else:
            tol = orient_tol(q)
            regret = tot - best
            st = "PASS" if regret <= tol + 0.03 else "FAIL"
            note = ""
            w_r = float(prio.get("ramp", 0.0))
            if st == "FAIL" and w_r > 0:
                # K32: the lock also holds the best orientation without O-RAMP (a low part, flat start); the build's
                # objective chose between them
                b0 = float(np.min(np.asarray(ctot, float) - w_r * np.array([float((tm or {}).get("ramp", 0.0)) for tm in cterms])))
                r0 = tot - w_r * float(terms.get("ramp", 0.0)) - b0
                if r0 <= tol + 0.03:
                    st, note = "PASS", (f"K32: the best orientation without O-RAMP (regret {r0:.3f}): the build's objective "
                                        "took the lower part over a small start and end")
            if st == "FAIL" and left:
                # the leftover refill: copies still left over at the end take one of the best rejected orientations
                st, note = ("WARN", "leftover copy (stage 'leftover'): it fit in none of the searched orientations, the "
                            "refill placed it in one of the part's best rejected orientations (no tolerance bound); "
                            f"top terms: {self._top(terms, prio)}") if t.name in self.relaxed else \
                           ("FAIL", "engine bookkeeping: a copy in a leftover orientation, but the part is not listed in "
                            "relaxed_orientation")
            elif st == "FAIL" and all(self.geo[k]["name"] in self.loosened for k in ks):
                # LOOSEN: the engine left the lock for the build (summary loosened); its band bounds the regret
                band = self.loose_band.get(t.name, 0.0)
                lk = [self.loosened[self.geo[k]["name"]] for k in ks]
                # from the engine's lock, as ORI-lock measures it: K32 (O-RAMP) can set it above best + tolerance
                pl = getattr(t, "pen_lock", None)
                lock_up = max(tol, float(pl) - best) if pl is not None and np.isfinite(float(pl)) else tol
                if regret <= lock_up + band + 0.03:
                    st, note = "WARN", (f"loosened for the build (summary loosened, setting '{getattr(s, 'loosen', '?')}'): "
                                        f"up to {band:.2f} above the lock, charged in J; risks: "
                                        + (", ".join(sorted({tm.get('risk') for c in lk for tm in c.get('terms') or [] if tm.get('risk')}))
                                           or "none named") + f"; top terms: {self._top(terms, prio)}")
                else:
                    note = f"loosened beyond its band {band:.2f} (engine bookkeeping); top terms: {self._top(terms, prio)}"
            elif st == "FAIL" and t.name in self.relaxed and regret <= max(tol, RELAX_TOL[1]) + 0.03:
                # L0 before O-*: copies that fit in no locked orientation may take a relaxed one (relax_orientation)
                st, note = "WARN", (f"relaxed orientation (summary relaxed_orientation): the copies did not fit in the "
                                    f"orientations within {tol:.2f} of the best; the relaxed search allows up to "
                                    f"{RELAX_TOL[1]:g}; top terms: {self._top(terms, prio)}")
            elif st == "FAIL":
                fast = pr.hp_penalty(t, R, prio)[0]
                fbest = float(np.min([pr.hp_penalty(t, X, prio)[0] for X in Rs]))
                note = ("outside the quality tolerance; without O-XSEC it is inside: the engine does not score the "
                        "cross-section term (DESIGN 2: orientation_penalties)" if fast - fbest <= tol + 0.03 else
                        "outside the quality tolerance (engine quality filter)")
                note += f"; top terms: {self._top(terms, prio)}"
            self.add("ORI-optimal", label, st, f"penalty {tot:.3f} (best {best:.3f}, regret {regret:.3f})",
                     f"<= best + {tol:.2f} (quality {q:.2f})", note)
            if hasattr(t, "penalty") and t.penalty is not None and hasattr(self.placed[ks[0]], "orient_index"):
                oi = int(self.placed[ks[0]].orient_index)
                orients = getattr(t, "orients", None) or []
                if 0 <= oi < len(t.penalty) and oi < len(orients) and np.abs(np.asarray(orients[oi]) - R).max() < 1e-6:
                    # like with like: the engine's penalty = fast penalty + w_xsec x the O-XSEC it used for this index
                    # (exact, or orientation_penalties' estimate for candidates outside the best 24)
                    pe = float(t.penalty[oi]); fast = pr.hp_penalty(t, R, prio)[0]
                    w, x = float(prio.get("xsec", 0.0)), float(terms.get("xsec", 0.0))
                    eterms = (getattr(t, "terms", None) or [])
                    xe = (eterms[oi] or {}).get("xsec") if oi < len(eterms) and isinstance(eterms[oi], dict) else None
                    used = fast + w * float(xe) if xe is not None else None
                    if abs(pe - tot) <= 0.01:
                        pass                                      # exact O-XSEC: the engine ranked R as the rule book does
                    elif (used is not None and abs(pe - used) <= 0.01) or abs(pe - fast) <= 0.01:
                        xu = float(xe) if used is not None and abs(pe - used) <= 0.01 else 0.0
                        self.add("ORI-optimal", label, "INFO", f"engine penalty {pe:.3f} with O-XSEC {xu:.3f}, exact {x:.3f} "
                                 f"(rule book {tot:.3f})", "engine ranks by the exact O-XSEC",
                                 "estimated O-XSEC: orientation_penalties computes it for the 24 best candidates only and the "
                                 "engine did not rescore the orientations it kept (box fit, quality filter)")
                    else:
                        self.add("ORI-optimal", label, "FAIL", f"engine penalty {pe:.3f}, rule book {fast:.3f} + {w:.2f} x O-XSEC "
                                 f"(exact {x:.3f}: {tot:.3f}" + (f"; engine's {float(xe):.3f}: {used:.3f}" if used is not None else "") + ")",
                                 "equal", "engine bookkeeping: penalty of the orientation index does not match R")
            self._amb(t, label, Rs, ctot, cterms, prio, mode)
        # ---- INV-spin
        self._spin(t, R, label, prio, terms)
        # ---- ISSUES: coloured faces of the final orientation; copies spun about Z differ only in tiger stripes
        spins = {}
        for k in ks:
            spins.setdefault(tuple(np.round(self.geo[k]["R"], 3).ravel()), []).append(k)
        group = self.ctx_copies
        for sk in spins.values():
            Rk = self.geo[sk[0]]["R"]
            self.ctx_copies = self.names(sk)
            self._issues(t, Rk, label if len(spins) == 1 else self.geo[sk[0]]["name"] + ("" if len(sk) == 1 else f" (+{len(sk) - 1})"),
                         prio, terms if np.abs(Rk - R).max() < 1e-9 else self.full_terms(t, Rk, prio)[1])
        self.ctx_copies = group
        # ---- rule rows
        ctx = SimpleNamespace(t=t, R=R, ks=ks, label=label, prio=prio, q=q, sh=sh, terms=terms, best=bterms, Rb=Rs[ib],
                              mode=mode, info=info, th_up=prio["_stair"][0], th_dn=prio["_stair"][1])
        for fn in (self.o_stair, self.o_capil, self.o_last, self.o_first, self.o_xsec, self.o_bleed, self.o_height,
                   self.o_warp, self.o_long, self.o_longy, self.o_holes, self.o_small, self.o_thinwall, self.o_ribs,
                   self.o_hollow, self.o_dense, self.o_ramp, self.o_tiger, self.o_matsurf, self.u_face, self.u_holes,
                   self.u_load):
            try:
                fn(ctx)
            except Exception as ex:
                self.add(fn.__name__.replace("o_", "O-").replace("u_", "U-").upper(), label, "ERROR",
                         f"{type(ex).__name__}: {ex}", "check runs", traceback.format_exc()[-900:])

    def _top(self, terms, prio, n=3):
        ex = pr.explain_terms(terms, prio)
        return ", ".join(f"{k} {c:.2f} ({rid})" for k, rid, v, w, c in ex[:n] if c > 1e-3) or "-"

    def _amb(self, t, label, Rs, tot, terms, prio, mode):
        order = np.argsort(tot)
        b = int(order[0]); best = float(tot[b])
        up_b = Rs[b].T @ np.array([0, 0, 1.0])
        tie = max(0.03, 0.02 * best)
        for i in order[1:]:
            i = int(i)
            if tot[i] - best > tie:
                break
            ang = _ang(Rs[i].T @ np.array([0, 0, 1.0]), up_b)
            ang = min(ang, 180.0 - ang) if False else ang
            diff = sorted(((abs(terms[i][k] - terms[b].get(k, 0)) * (L1_WEIGHT if k in ("faces", "load") else prio.get(k, 0.0)), k)
                           for k in terms[i] if not k.startswith("_")), reverse=True)
            dterm = sum(d for d, _ in diff)
            if ang > 25 and dterm > 0.05:
                pull = [k for d, k in diff[:3] if d > 0.01]
                rids = sorted({TERM_RULE.get(k, k) for k in pull})
                # a guide conflict is at stake only when it spans the rules pulling apart (listed by two of them,
                # e.g. K3 by O-FIRST and O-BLEED); a conflict of one rule alone (K24: O-XSEC thresholds) is resolved
                # by the rule priority and says nothing about the tie: that is a tie of the rule book's weights
                span = {}
                for rid in rids:
                    for c in RULE_BY_ID.get(rid, {}).get("conflicts", []):
                        span.setdefault(c, set()).add(rid)
                ks = sorted(c for c, rs in span.items() if len(rs) >= 2)
                val = f"cost {best:.3f} vs {tot[i]:.3f}, up axis {ang:.0f} deg apart"
                why = f"terms pulling apart: {', '.join(pull)} ({', '.join(rids)})"
                if ks:
                    self.add("AMB", label, "AMBIG", val, "one clear optimum", f"{why}; conflicts "
                             + ", ".join(f"{c} ({CONFLICT_BY_ID[c]['title']})" if c in CONFLICT_BY_ID else c for c in ks))
                else:
                    self.add("AMB", label, "INFO", val, "one clear optimum", f"rule-book tie: {why}; no guide conflict "
                             "between these rules, a tie of the rule book's weights (the goal mix or quality decides)")
                return

    def _spin(self, t, R, label, prio, terms):
        info = t.info
        skip = set(SPIN_VARIANT)
        if info.get("plate") and not info.get("big"):
            skip.add("warp")                                      # small plates: 'sideways along Y' target (O-WARP)
        diffs = []
        xs = len(t.mesh.faces) <= 60000 and prio.get("xsec", 0) > 0
        for deg in SPIN_DEG:
            R2 = _rz(deg) @ R
            _, t2 = pr.hp_penalty(t, R2, prio, with_xsec=xs)
            for k, v in t2.items():
                if k in skip or (k == "xsec" and not xs):
                    continue
                if abs(v - terms.get(k, 0.0)) > 2e-3:
                    diffs.append(f"{k} {terms.get(k, 0.0):.3f}->{v:.3f} ({deg:g} deg)")
        why = ""
        if diffs:
            why = "bug in the rule book (hp_penalty)"
            if not t.mesh.is_watertight and all(d.startswith("xsec") for d in diffs):
                why = ("bug in the rule book: knapsack_rules.xsec_term runs area_profile on an open mesh, whose "
                       "slice polygons do not close - the shoelace sum then depends on the position; skip O-XSEC for open meshes")
        self.add("INV-spin", label, "FAIL" if diffs else "PASS", "; ".join(diffs[:4]) or "unchanged",
                 "spin-invariant terms equal after " + " / ".join(f"{d:g}" for d in SPIN_DEG) + " deg about Z",
                 why + ("; warp excluded for small plates (spin-dependent 'sideways along Y' target)" if "warp" in skip else ""))

    def _issues(self, t, R, label, prio, terms):
        im = pr.issue_map(t, R, self.s, prio)
        sh = [(d["key"], d["rule"], d["share"]) for d in im["issues"] if d["faces"]]
        self.add("ISSUES", label, "INFO", ", ".join(f"{k} {100 * v:.1f} % ({rid})" for k, rid, v in sh) or "no coloured faces",
                 "-", "share of the part's surface per problem (a face can carry several)")
        bad = issue_consistency(t, R, prio, im, terms)
        self.add("ISSUES", label, "FAIL" if bad else "PASS", "; ".join(f"{k}: {why}" for k, why in bad) or "consistent",
                 "coloured faces <=> penalty term > 0", "rule book: issue_map and hp_penalty disagree" if bad else "")

    # ---- generic judgement of an orientation rule
    def judge(self, rid, c, ok, value, expected, terms=(), note="", active=None):
        w = max([c.prio.get(k, 0.0) for k in terms] or [0.0])
        act = (w >= 0.5) if active is None else active
        if ok:
            st = "PASS"
        else:
            st = "WARN" if act else "INFO"
            if not act:
                note = (note + "; " if note else "") + f"low weight for this part's goals (w = {w:.2f})"
            elif terms:
                bt = [k for k in terms if c.best.get(k, 0.0) <= c.terms.get(k, 0.0) - 0.02]
                note = (note + "; " if note else "") + (f"traded against: {self._top(c.terms, c.prio)}" if bt else
                                                        "the rule-book best candidate misses it too")
        self.add(rid, c.label, st, value, expected, note)

    def o_stair(self, c):
        v = c.terms["stair"]
        self.judge("O-STAIR", c, v <= 0.05, f"{100 * v:.1f} % of the surface in the stepping band",
                   f"<= 5 % (up < {c.th_up:g} deg, down < {c.th_dn:g} deg x0.3, 0-1 deg x2)", ("stair",),
                   "K1" if c.info.get("plate") else "")

    def o_capil(self, c):
        v = c.terms["top"]
        self.judge("O-CAPIL", c, v <= 0.10, f"{100 * v:.1f} % near-horizontal up-facing area", "<= 10 %", ("top",),
                   "PA12FR x1.4" if self.material == "PA12FR" else "")

    def o_last(self, c):
        v = c.terms["last"]
        self.judge("O-LAST", c, v <= 0.08, f"last area {100 * v:.1f} % of the surface", "<= 8 % (else rotate > 20 deg)", ("last",))

    def o_first(self, c):
        v = c.terms["first"]
        self.judge("O-FIRST", c, v <= 0.08, f"first area {100 * v:.1f} % of the surface", "<= 8 %", ("first",), "K3")
        self._k3(c)

    def _k3(self, c):
        """K3: start small vs. bulk at the bottom - both HP56; the goal weights decide for mushroom shapes"""
        if c.terms["first"] > 0.05 or c.terms["bleed"] > 0.05:
            Rs, tot, terms = self._cand[id(c.t)]
            f = np.array([x["first"] for x in terms]); b = np.array([x["bleed"] for x in terms])
            if (f + b).min() > 0.05 and int(np.argmin(f)) != int(np.argmin(b)):
                self.add("O-FIRST", c.label, "AMBIG", f"first {c.terms['first']:.2f}, bleed {c.terms['bleed']:.2f}",
                         "both small", f"K3: no candidate has a small start and no overhang (min first + bleed {float((f + b).min()):.2f})")

    def o_xsec(self, c):
        v = c.terms["xsec"]
        self.judge("O-XSEC", c, v <= 0.05, f"cross-section term {v:.3f}", "<= 0.05 (thin/thick >= 0.5, <= 25 % / 5 mm)", ("xsec",), "K24")

    def o_bleed(self, c):
        v = c.terms["bleed"]
        self.judge("O-BLEED", c, v <= 0.05, f"overhang area {100 * v:.1f} %", "<= 5 %", ("bleed",), "K3")

    def o_height(self, c):
        Rs, _, terms = self._cand[id(c.t)]
        hmin = min(x["height"] for x in terms)
        v = c.terms["height"]
        self.judge("O-HEIGHT", c, v <= hmin + 0.05, f"height / length {v:.2f}", f"<= {hmin:.2f} + 0.05 (lowest candidate)", ("height",))

    def o_warp(self, c):
        info = c.info
        if not info.get("plate"):
            return self.na("O-WARP", "not flat & thin", c.label)
        phi = _ang(c.R @ np.array(info["_thin_axis"]), [0, 0, 1]); phi = min(phi, 180 - phi)
        la = c.R @ np.array(info["_long_axis"])
        if info.get("length", 0) > float(self.s.big_part_mm):
            ok, exp = phi <= 3.0, "flat (HP56 p14, big part)"
        else:
            side = phi >= 85.0 and abs(la[1]) >= math.cos(math.radians(15)) * np.linalg.norm(la[:2])
            ok, exp = phi <= 3.0 or side, "flat, or sideways with the long axis along Y (HP56 p15 / p17)"
        note = "K1, K17"
        if not ok and phi >= c.th_up and c.sh["look"] >= 0.5:
            # K1 resolved by the goal mix: look & feel tilts flat parts beyond the stair-stepping limits (HP56 p17, p24)
            note = f"K1: tilted beyond the {c.th_up:g} deg stair limit for look & feel (the goal mix decides); K17"
        self.judge("O-WARP", c, ok, f"thin axis {phi:.1f} deg from vertical (0 = lying flat)", exp, ("warp",), note)
        if info.get("plate") and not info.get("big") and info.get("thin_share", 0) >= 0.05:
            self.add("O-WARP", c.label, "AMBIG", f"thin axis {phi:.0f} deg", "sideways (HP56 p15) / not vertical (p30-34)",
                     "K17: small thin part - sideways along Y vs. no vertical thin walls; the goal weights decide")

    def o_long(self, c):
        info = c.info
        if not info.get("long_thin"):
            return self.na("O-LONG", "not thin & long", c.label)
        a = _from_vertical(c.R @ np.array(info["_long_axis"]))
        big_mm = float(c.prio.get("_big_mm", self.s.big_part_mm))
        big = info.get("length", 0) > big_mm
        # K2 as the rule book resolves it: the long axis horizontal (HP56 p14 along Y, p18 'minimize Z', 'vertical
        # (sideways)' = on its side, p15 / p17); a strip (middle >= 1.5 x thin dimension) stands on its edge when small
        # and lies flat when big (big_part_mm: HP56 defines no size, HP17 used 200 mm)
        d = info.get("dims") or [1.0, 1.0, 1.0]
        strip = d[1] >= 1.5 * d[2]
        value = f"long axis {a:.0f} deg from vertical, length {info.get('length', 0):.0f} mm"
        e = None
        if strip:
            e = _from_vertical(c.R @ np.array(info["_thin_axis" if big else "_mid_axis"]))
            value += f", {'thin' if big else 'middle'} axis {e:.0f} deg from vertical"
        edge = "flat (thin axis vertical)" if big else "on its edge (middle axis vertical)"
        ok = a >= 80.0 and (e is None or e <= 10.0)
        self.judge("O-LONG", c, ok, value, "long axis horizontal (>= 80 deg)" + (f", the strip {edge} (big_part_mm "
                                                                               f"{big_mm:g} mm)" if strip else ""),
                   ("long",), "K2, K20")
        if info.get("cylindrical") and (c.t.rules or {}).get("load_axis") is None:
            self.add("O-LONG", c.label, "INFO", f"long axis {a:.0f} deg from vertical", "-",
                     "K20: shaft-like part - the long rule decides over 'cylinders vertical'")

    def o_longy(self, c):
        info = c.info
        if not (info.get("long_thin") or (info.get("plate") and info.get("big"))):
            return self.na("O-LONGY", "not thin & long or a big flat part", c.label)
        worst = 0.0
        for k in c.ks:                                            # spin-dependent: every copy
            la = self.geo[k]["R"] @ np.array(info["_long_axis"])
            hxy = math.hypot(la[0], la[1])
            if hxy > 0.5:                                         # only when (nearly) horizontal
                worst = max(worst, abs(la[0]) / hxy)
        self.judge("O-LONGY", c, worst <= math.sin(math.radians(15)), f"long axis share along X {worst:.2f} (worst copy)",
                   "<= 0.26 (within 15 deg of Y)", ("longy",))

    def o_holes(self, c):
        cyl = c.info.get("_cyl") or []
        if not cyl:
            return self.na("O-HOLES", "no cylinders or holes detected", c.label)
        if c.info.get("long_thin"):
            return self.add("O-HOLES", c.label, "INFO", "thin & long part", "-", "O-LONG decides the axis (K20)")
        for cl in cyl[:pr.HOLE_CLUSTERS]:
            a = _from_vertical(c.R @ np.array(cl["ax"]))
            what = f"{cl['holes']} hole(s)" if cl["holes"] else "cylinder"
            self.judge("O-HOLES", c, a <= 10.0, f"{what} axis {a:.0f} deg from vertical (weight {cl['w']:.2f})", "<= 10 deg",
                       ("cyl",), "K18")

    def o_small(self, c):
        tfi = c.info.get("_thin_faces")
        if tfi is None or not len(tfi):
            return self.na("O-SMALL", "no thin regions (<= thin_wall_mm) detected", c.label)
        m = c.t.mesh; a = m.area_faces
        z = m.triangles_center @ c.R[2]
        zcom = float((z * a).sum() / a.sum()); H = float(np.ptp(m.vertices @ c.R[2])) or 1.0
        s_ = float((a[tfi] * np.clip((z[tfi] - zcom) / (H / 2), -1, 1)).sum() / a[tfi].sum())
        self.judge("O-SMALL", c, s_ <= 0.0, f"thin regions at {s_:+.2f} of the half height from the centre (+1 = top)",
                   "<= 0 (pointing down)", ("smallup",), f"thin share {c.info.get('thin_share', 0):.3f}")

    def o_thinwall(self, c):
        tfi = c.info.get("_thin_faces")
        if tfi is None or not len(tfi) or c.info.get("thin_share", 0) < 0.05:
            return self.na("O-THINWALL", "thin-wall share below 5 %", c.label)
        m = c.t.mesh; a = m.area_faces[tfi]
        nz = np.abs(m.face_normals[tfi] @ c.R[2])
        vert = float(a[nz < math.sin(math.radians(15))].sum() / a.sum())
        value = f"{100 * vert:.0f} % of the thin walls within 15 deg of vertical"
        self.judge("O-THINWALL", c, vert <= 0.25, value, "<= 25 % within 15 deg of vertical (HP56 p32 / p34)", ("thinwall",),
                   f"K17; thinwall term {c.terms.get('thinwall', 0.0):.3f}")

    def o_ribs(self, c):
        ru = c.info.get("_rib_up")
        if ru is None:
            return self.na("O-RIBS", "not a ribbed flat part", c.label)
        z = float((c.R @ np.array(ru))[2])
        self.judge("O-RIBS", c, z >= math.cos(math.radians(30)), f"big flat face normal z = {z:+.2f}", ">= 0.87 (face up, ribs down)",
                   ("ribs",))

    def o_hollow(self, c):
        if not c.info.get("hollow"):
            return self.na("O-HOLLOW", "no enclosed cavity", c.label)
        v = c.terms["hollow"]
        self.judge("O-HOLLOW", c, v <= 0.05, f"{100 * v:.1f} % horizontal area", "<= 5 %", ("hollow",),
                   f"{c.info.get('cavities')} cavity(ies)")

    def o_dense(self, c):
        if not c.info.get("dense") or not c.info.get("_obb_axes"):
            return self.na("O-DENSE", "not dense", c.label)
        ax = np.array(c.info["_obb_axes"]) @ c.R[2]
        a = float(np.degrees(np.arccos(np.clip(np.abs(ax).max(), 0, 1))))
        self.judge("O-DENSE", c, a >= 20.0, f"closest box axis {a:.0f} deg from vertical", ">= 20 deg (at an angle)", ("dense",),
                   "HP56 p15: at an angle, not along clear array patterns; 20 deg is the audit's threshold")

    def o_ramp(self, c):
        """O-RAMP (rule book 6.1): the fused area in the part's first and last band against its size. A soft rule the
        build's objective may trade (K32: the lock holds the best orientation without it too), so not met is INFO"""
        if not c.t.mesh.is_watertight:
            return self.na("O-RAMP", "open mesh: no fused area per layer to measure", c.label)
        if c.prio.get("ramp", 0.0) <= 0:
            return self.na("O-RAMP", "no weight for this part's goals", c.label)
        v, vb = float(c.terms.get("ramp", 0.0)), float(c.best.get("ramp", 0.0))
        val = f"start / end area {v:.2f} of the part's size (0 = an edge or a corner, 1 = a full face)"
        if v <= 0.5:
            return self.add("O-RAMP", c.label, "PASS", val, "<= 0.50", f"ramp term {v:.3f}")
        note = ("K32: the rule-book best starts small (ramp {:.2f}); the build's objective took a low orientation".format(vb)
                if vb <= 0.5 else "no orientation within the part's lock starts small")
        self.add("O-RAMP", c.label, "INFO", val, "<= 0.50", note)

    def o_tiger(self, c):
        if self.material not in ("PA12S", "PA12W"):
            return self.na("O-TIGER", f"material {self.material} (PA12S / PA12W only)", c.label)
        worst = 0.0
        m = c.t.mesh; a = m.area_faces
        for k in c.ks:
            R = self.geo[k]["R"]
            ny = np.abs(m.face_normals @ R[1]); nz = np.abs(m.face_normals @ R[2])
            worst = max(worst, float(a[(ny > 0.9) & (nz < 0.5)].sum() / a.sum()))
        self.judge("O-TIGER", c, worst <= 0.05, f"{100 * worst:.1f} % of the surface facing +-Y (worst copy)", "<= 5 %", ("tiger",))

    def o_matsurf(self, c):
        if self.material == "PA12W":
            v = c.terms["matsurf"]
            self.judge("O-MATSURF", c, v <= 0.02, f"{100 * v:.1f} % horizontal down-facing area", "<= 2 % (PA12W)", ("matsurf",), "K23")
        elif self.material == "PA12FR":
            v = c.terms["top"]
            self.judge("O-MATSURF", c, v <= 0.10, f"{100 * v:.1f} % horizontal top area", "<= 10 % (PA12FR)", ("top",))
        elif self.material == "TPU":
            v = c.terms["matsurf"]
            self.judge("O-MATSURF", c, v <= 0.10, f"{100 * v:.1f} % horizontal area (up and down, < 5 deg)",
                       "<= 10 % (TPU: no large horizontal cross-sections, FAM-TPU)", ("matsurf",),
                       "K31: TPU is not covered by HP56; the horizontal-area term counts, no TPU gap or density")
        else:
            self.na("O-MATSURF", f"material {self.material} (PA12W / PA12FR / TPU only)", c.label)

    def u_face(self, c):
        regs = pr.face_role_regions(c.t)
        gone = sorted({str(r.get("role")) for r in ((c.t.rules or {}).get("faces") or []) if isinstance(r, dict)
                       and r.get("role", "cosmetic") not in pr.FACE_ROLES})
        if gone:                                                  # e.g. a v3 'groove' role: not in rule book 4
            self.add("U-FACE", c.label, "INFO", f"face role(s) {', '.join(gone)} ignored", "roles of knapsack_rules.FACE_ROLES",
                     f"rule book {pr.RULEBOOK_VERSION} has no such role; the region is not judged")
        if not regs:
            return self.na("U-FACE", "no face roles set", c.label)
        for fc in face_checks(c.t, c.R, self.material, (c.th_up, c.th_dn)):     # the shared U-FACE judgement
            role, up, th, tilt = fc["role"], fc["target"] == "up", fc["limit_deg"], fc["tilt_deg"]
            note = ("in the stepping band (tilt 0.05-%g deg)" % th) if fc["facing"] and fc["band"] else (
                "" if fc["facing"] else "not facing %s" % ("up" if up else "down"))
            if self.material == "PA12W" and not up and tilt < th:
                note = "K23: PA12W - a down-facing face must be tilted >= 10-15 deg"
            self.add("U-FACE", c.label, "PASS" if fc["ok"] else "WARN",
                     f"{role} region ({fc['faces']} faces, {fc['area_mm2']:.0f} mm2): {tilt:.1f} deg from {'up' if up else 'down'}, "
                     f"wrong-facing share {fc['wrong']:.2f}", f"facing {'up' if up else 'down'}, flat or tilted >= {th:g} deg",
                     (note + "; " if note else "") + ("K8" if role in ("cosmetic", "datum") else ""))
            if role == "text_embossed":
                self.add("U-FACE", c.label, "INFO", f"embossed text {tilt:.0f} deg from down", "HP56 p7-8 Fig 4 down (p11: up)",
                         "K4 resolved: face down - HP56 p7 and Fig 4 agree, p11 says the opposite (probably a typo)")

    def u_holes(self, c):
        if not (c.t.rules or {}).get("holes_critical"):
            return self.na("U-HOLES", "'holes critical' not set", c.label)
        cyl = [x for x in (c.info.get("_cyl") or []) if x.get("holes")]
        if not cyl:
            return self.add("U-HOLES", c.label, "INFO", "no holes detected", "-",
                            "'holes critical' is set but the analysis found no hole: mark the faces or the load axis")
        for cl in cyl[:pr.HOLE_CLUSTERS]:
            a = _from_vertical(c.R @ np.array(cl["ax"]))
            self.add("U-HOLES", c.label, "PASS" if a <= 10.0 else "WARN", f"{cl['holes']} hole(s): axis {a:.0f} deg from vertical",
                     "<= 10 deg", "x3 hole term (L1)" + ("; K18" if a > 10 else ""))

    def u_load(self, c):
        lax = (c.t.rules or {}).get("load_axis")
        if not lax:
            return self.na("U-LOAD", "no load axis set", c.label)
        v = c.R @ (np.asarray(lax, float) / (np.linalg.norm(lax) + 1e-12))
        a = 90.0 - _from_vertical(v)
        self.add("U-LOAD", c.label, "PASS" if a <= 10.0 else "WARN", f"load axis {a:.0f} deg out of the XY plane", "<= 10 deg",
                 "K20" if c.info.get("long_thin") else "")

    # =========================================================================== orientation lock (ORI-lock)
    def c_lock(self):
        """the orientation lock of v4: every copy keeps its part's rule-book best orientation within the quality
        filter's tolerance (orient_tol: 0.05 from quality 0.5 up) and its Z spins, unless the engine lists the part in
        summary relaxed_orientation (copies that fit in no locked orientation at their turn, L0 before O-*: the strict
        reading of D5, a fallback per copy and not a count - more copies may relax than the locked search left over,
        the relaxed search places in its own order). The turn of a relaxed copy (summary relaxed_search turns, engines
        that record it): FAIL when the copy has no record of a locked search, when its search did not try every
        locked candidate, or when a locked orientation fits the final layout while the copy and every copy placed
        before it are still where they were at its turn (the room was there then). Otherwise a relaxed copy for
        which a locked orientation fits the final layout is named in the WARN (room that opened after its turn).
        A copy the user turned out of the lock in the layout editor (hand_turned) is not the engine's choice: its
        own WARN says so, and the relaxed-orientation checks judge the engine's copies. Engine bookkeeping:
        every copy's penalty <= t.pen_lock, pen_lock >= the best penalty + orient_tol(q). Then the owner's question
        'did you really avoid stair-stepping?': the O-STAIR share of the chosen orientation vs. the best one, per part
        and over the build (rule-book terms recomputed on the final R)."""
        by_t = {}
        for k in self.parts:
            by_t.setdefault(id(self.placed[k].template), []).append(k)
        if not by_t:
            return self.na("ORI-lock", "nothing placed")
        relax_on = bool(getattr(self.s, "relax_orientation", True))
        # summary relaxed_search: the copies the locked search (every copy within its lock) left over per part; a relaxed
        # orientation is the fallback of a copy that fits in no locked one, so only that many copies may change
        rs = self.summ.get("relaxed_search")
        left_n = rs.get("locked_unplaced") if isinstance(rs, dict) and isinstance(rs.get("locked_unplaced"), dict) else None
        # ... and per relaxed copy its turn (None: an engine that does not record it)
        turns = rs.get("turns") if isinstance(rs, dict) and isinstance(rs.get("turns"), dict) else None
        by_hand = hand_turned(self.summ)
        n_all = a_chosen = a_best = 0.0
        for ks in by_t.values():
            t = self.placed[ks[0]].template
            self.ctx_copies = self.names(ks)
            mode = (t.rules or {}).get("orientation", "auto")
            if mode != "auto":
                self.add("ORI-lock", t.name, "INFO", f"orientation '{mode}'", "-", "the part's setting: the rule book does not choose")
                continue
            if all(self.in_cage[k] for k in ks):
                self.add("ORI-lock", t.name, "INFO", f"{len(ks)} copies in the small-parts cage", "-", "oriented by the cage packing")
                continue
            ks = [k for k in ks if not self.in_cage[k]]
            self.ctx_copies = self.names(ks)
            label = t.name + (f" ({len(ks)} copies)" if len(ks) > 1 else "")
            q = pr.part_quality(t, self.s)
            tol = orient_tol(q)
            prio = pr.part_weights(t, self.s)
            relaxed = t.name in self.relaxed
            pen, orients = getattr(t, "penalty", None), list(getattr(t, "orients", None) or [])
            lock = float(getattr(t, "pen_lock", float("inf")))
            Rbest, above, above_k, hand = None, [], [], []
            if pen is None or not len(pen) or len(orients) != len(pen):
                self.add("ORI-lock", label, "INFO", "no orientation list", "-", "the engine keeps no penalties for this part")
            else:
                pen = np.asarray(pen, float)
                Rbest = np.asarray(orients[int(np.argmin(pen))], float)
                foreign = []                 # a row about some of the copies names just those (copies=)
                for k in ks:
                    oi = int(getattr(self.placed[k], "orient_index", -1))
                    if not 0 <= oi < len(pen) or np.abs(np.asarray(orients[oi], float) - self.geo[k]["R"]).max() > 1e-6:
                        foreign.append(self.geo[k]["name"])
                    elif float(pen[oi]) > lock + 1e-6:
                        above.append((self.geo[k]["name"], float(pen[oi]) - lock))
                        above_k.append(k)
                if foreign:
                    self.add("ORI-lock", label, "FAIL", f"{len(foreign)} copies whose R is not orients[orient_index]",
                             "R = the engine's orientation of the copy", "engine bookkeeping: " + ", ".join(foreign[:4]),
                             copies=foreign)
                if not np.isfinite(lock):
                    self.add("ORI-lock", label, "FAIL", "pen_lock not set", f"best + {tol:.2f}",
                             "engine bookkeeping: an auto-oriented part without the quality filter's limit")
                else:
                    if lock - float(pen.min()) < tol - 1e-6:
                        self.add("ORI-lock", label, "FAIL", f"pen_lock {lock:.3f}, best kept penalty {pen.min():.3f}",
                                 f"pen_lock >= best + {tol:.2f} (quality {q:.2f})",
                                 "engine bookkeeping: the lock is tighter than the quality filter (best orientation missing)")
                    val = f"{len(ks) - len(above)} of {len(ks)} copies within the lock {lock:.3f} (best {pen.min():.3f} + {tol:.2f})"
                    # turned out of the lock by hand in the layout editor: the user's choice, said as such
                    if by_hand is not None:
                        hand = [(nm, d, k) for (nm, d), k in zip(above, above_k) if by_hand(nm)]
                    if hand:
                        val += f"; {len(hand)} turned out of it by hand"
                        self.add("ORI-lock", label, "WARN", val, "every copy <= pen_lock",
                                 "layout edited by hand (summary.manual_edits): the user turned "
                                 + ", ".join(f"{nm} (penalty {lock + d:.2f}, +{d:.2f} over the lock)" for nm, d, _ in hand[:4])
                                 + " out of the orientation lock - not the engine's choice; each counts as a relaxed copy, "
                                   "an L1 unit of J", copies=self.names([k for _, _, k in hand]))
                        hk = {k for _, _, k in hand}
                        above = [a for a, k in zip(above, above_k) if k not in hk]
                        above_k = [k for k in above_k if k not in hk]
                    # a grouped family's copy in a Z spin of a locked orientation (U-GROUP: the same orientation up to
                    # a rotation about Z, HP56 p9): the engine counts it by its candidate (in_lock: spin_base) and J
                    # charges the spin's small excess - its own penalty can be higher (spin-dependent terms: long parts
                    # along Y, tiger stripes). Said as such, not a broken lock (a copy turned to stay on its level)
                    sb_ = getattr(t, "spin_base", None) or {}
                    spun = [(nm, d, k) for (nm, d), k in zip(above, above_k)
                            if pr.part_grouping(t, self.s) == "grouped"
                            and sb_.get(int(self.placed[k].orient_index), int(self.placed[k].orient_index)) != int(self.placed[k].orient_index)
                            and float(pen[sb_[int(self.placed[k].orient_index)]]) <= lock + 1e-6]
                    if spun:
                        self.add("ORI-lock", label, "WARN", val + f"; {len(spun)} in a Z spin of a locked orientation, up to "
                                 f"+{max(d for _, d, _ in spun):.2f}", "every copy <= pen_lock, or a Z spin of a locked one",
                                 "U-GROUP (HP56 p9: rotation about Z): the copy's orientation is a Z spin of a locked "
                                 "candidate; the spin's own penalty is higher (spin-dependent rule terms) and J charges the "
                                 "excess: " + ", ".join(nm for nm, _, _ in spun[:4]), copies=self.names([k for _, _, k in spun]))
                        sk = {k for _, _, k in spun}
                        above = [a for a, k in zip(above, above_k) if k not in sk]
                        above_k = [k for k in above_k if k not in sk]
                    # LOOSEN: copies the engine loosened for the build (summary loosened), within the part's band
                    lz = [(nm, d, k) for (nm, d), k in zip(above, above_k) if nm in self.loosened]
                    if lz:
                        band = self.loose_band.get(t.name, 0.0)
                        over = [(nm, d) for nm, d, _ in lz if d > band + 1e-3]
                        risks = sorted({tm.get("risk") for nm, _, _ in lz for tm in self.loosened[nm].get("terms") or []
                                        if tm.get("risk")})
                        price = sum(float(self.loosened[nm].get("price") or 0.0) for nm, _, _ in lz)
                        self.add("ORI-lock", label, "FAIL" if over else "WARN",
                                 val + f"; {len(lz)} loosened for the build, up to +{max(d for _, d, _ in lz):.2f}",
                                 f"a loosened copy within its part's band ({band:.2f} above the lock)",
                                 (f"engine bookkeeping: loosened beyond the band: {', '.join(nm for nm, _ in over[:4])}" if over else
                                  f"LOOSEN ('{getattr(self.s, 'loosen', '?')}'): left the lock where the build gained more than "
                                  f"the price J charges ({price:.2f} in all): " + ", ".join(nm for nm, _, _ in lz[:4])
                                  + f"; risks: {', '.join(risks) or 'none named'}"),
                                 copies=self.names([k for _, _, k in lz]))
                        lk = {k for _, _, k in lz}
                        above = [a for a, k in zip(above, above_k) if k not in lk]
                        above_k = [k for k in above_k if k not in lk]
                    if not above:
                        if not hand and not lz and not spun:     # else every copy out of the lock is named above
                            self.add("ORI-lock", label, "PASS", val, "every copy <= pen_lock",
                                     "listed in relaxed_orientation, but no copy needed a relaxed orientation" if relaxed else
                                     ("orientation lock (quality >= 0.5): the best orientation and its Z spins" if q >= 0.5
                                      else f"quality {q:.2f} < 0.5: the filter allows worse orientations for the packing"))
                    elif relaxed and relax_on:
                        # strict D5 (knapsack's reading of the orientation lock): a copy takes a relaxed
                        # orientation only as the fallback of its own turn, when it fits in no locked orientation then. Not a count: a relaxed search places in its own
                        # order, so more copies may relax than the locked search left over. What the final layout can
                        # tell: whether a locked orientation of a relaxed copy fits it now (bounding box in free space)
                        room = self._locked_room(t, above_k, orients, pen, lock)
                        nl = int(left_n.get(t.name) or 0) if left_n is not None else None
                        exp = "every copy <= pen_lock, unless it fits in no locked orientation at its turn (relaxed part)"
                        val = val + f"; {len(above)} relaxed, up to +{max(d for _, d in above):.2f}" \
                            + (f"; the locked search left {nl} over" if nl is not None else "")
                        # the engine's record of each relaxed copy's turn: a violation of strict D5 is a FAIL
                        bad = []
                        for nm, _ in (above if turns is not None else []):
                            tr = turns.get(nm)
                            if not isinstance(tr, dict):
                                bad.append(f"{nm}: no record of a locked search at its turn")
                            elif int(tr.get("locked_tried") or 0) < int(tr.get("locked_n") or 0):
                                bad.append(f"{nm}: its search ({tr.get('stage')}) tried {tr.get('locked_tried')} of the "
                                           f"{tr.get('locked_n')} locked candidates")
                        for nm, z in room:
                            tr = (turns or {}).get(nm)
                            if isinstance(tr, dict) and tr.get("unmoved"):
                                bad.append(f"{nm}: a locked orientation fits the final layout at z {z:.0f} mm, and neither "
                                           "the copy nor any copy placed before it moved since its turn")
                        if bad:
                            self.add("ORI-lock", label, "FAIL", val, exp, "strict D5: a relaxed orientation only for a copy "
                                     "that fits in no locked one at its turn - " + "; ".join(bad[:4]), copies=self.names(above_k))
                        else:
                            self.add("ORI-lock", label, "WARN", val, exp,
                                     "relaxed_orientation: copies that fit in no locked orientation at their turn (L0 before "
                                     "O-*), each an L1 unit of J: " + ", ".join(n for n, _ in above[:4])
                                     + ("; every one tried all locked candidates at its turn" if turns is not None else "")
                                     + (f"; a locked orientation fits the final layout for "
                                        f"{', '.join(f'{nm} (at z {z:.0f} mm)' for nm, z in room)}: room that opened "
                                        "after the copy's turn (compaction, level merge, cross-section)" if room else
                                        "; no locked orientation of these copies fits the final layout")
                                     + (f"; more relaxed copies than the {nl} the locked search left over (the relaxed "
                                        "search places in its own order)" if nl is not None and len(above) > nl else ""),
                                     copies=self.names(above_k))
                    else:
                        self.add("ORI-lock", label, "FAIL", val + f"; {len(above)} above, up to +{max(d for _, d in above):.2f}",
                                 "every copy <= pen_lock unless the part is relaxed",
                                 ("relax_orientation is off" if relaxed else "the part is not listed in relaxed_orientation")
                                 + ": the orientation lock is broken (" + ", ".join(n for n, _ in above[:4]) + ")",
                                 copies=self.names(above_k))
            # ---- stair-stepping of the chosen vs. the best orientation (spin-invariant: one value per Z direction)
            Rs, _, cterms = self.candidates(t, prio)
            if Rbest is None:
                Rbest = Rs[int(np.argmin(self._cand[id(t)][1]))]
            sb = float(pr.hp_penalty(t, Rbest, prio)[1]["stair"])
            smin = min(float(x["stair"]) for x in cterms)
            cache, sc = {}, []
            for k in ks:
                key = tuple(np.round(self.geo[k]["R"][2], 4))
                if key not in cache:
                    cache[key] = float(pr.hp_penalty(t, self.geo[k]["R"], prio)[1]["stair"])
                sc.append(cache[key])
            area = float(t.mesh.area)
            n_all += area * len(sc); a_chosen += area * sum(sc); a_best += area * sb * len(sc)
            ok = max(sc) <= sb + STAIR_SLACK
            note = (f"least stair-stepping of any candidate {100 * smin:.1f} %: the best orientation trades it against other "
                    f"rules" if smin < sb - STAIR_SLACK else "")
            if not ok:
                why = ("relaxed orientation" if relaxed and above else "turned out of the lock by hand" if hand else
                       f"within the quality tolerance {tol:.2f} (quality {q:.2f})")
                note = why + ("; " + note if note else "")
            self.add("ORI-lock", label + ": stair", "PASS" if ok else "WARN",
                     f"stair-stepping {100 * float(np.mean(sc)):.1f} % of the surface (worst copy {100 * max(sc):.1f} %)",
                     f"<= the best orientation's {100 * sb:.1f} % (+{100 * STAIR_SLACK:g} % slack)", note)
        self.ctx_copies = None
        if n_all > 0:
            ch, be = a_chosen / n_all, a_best / n_all
            self.add("ORI-lock", "build: stair", "PASS" if ch <= be + STAIR_SLACK else "WARN",
                     f"stair-stepping {100 * ch:.2f} % of the placed surface", f"<= the best orientations' {100 * be:.2f} % "
                     f"(+{100 * STAIR_SLACK:g} % slack)", "O-STAIR term (shallow up x1, down x0.3, 0-1 deg x2), area-weighted over every copy")

    def _locked_room(self, t, ks, orients, pen, lock, n=4):
        """(name, bottom z) of the relaxed copies ks (at most n tried) for which a locked orientation (penalty <=
        pen_lock) fits the final layout: its bounding box in free space with every gap requirement (_aabb_free), the
        copy itself left out"""
        sizes = []
        hv = t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices
        for j, R in enumerate(orients):
            if float(pen[j]) <= lock + 1e-6:
                sz = np.ptp(np.asarray(hv, float) @ np.asarray(R, float).T, axis=0)
                if not any(np.abs(sz - x).max() < 0.5 for x in sizes):
                    sizes.append(sz)
        out = []
        for k in ks[:n]:
            others = [j for j in range(len(self.placed)) if j != k]
            need = [self.pair_need(k, j) for j in others]
            box = [(self.geo[j]["lo"], self.geo[j]["hi"]) for j in others]
            for sz in sizes[:6]:
                p = self._aabb_free(sz, need, box)
                if p is not None:
                    out.append((self.geo[k]["name"], float(p[2])))
                    break
        return out

    # =========================================================================== placement
    def _dxy(self, k):
        """XY distance of the part centre from the box centre, 1 = a corner of the usable floor"""
        c = self.geo[k]["c"][:2]
        cen = self.box[:2] / 2
        half = (self.lim_hi[:2] - self.lim_lo[:2]) / 2
        return float(np.linalg.norm((c - cen) / np.maximum(half, 1e-6)) / math.sqrt(2))

    def _zfrac(self, k):
        H = max(self.H_used - self.lim_lo[2], 1e-6)
        return float((self.geo[k]["lo"][2] - self.lim_lo[2]) / H)

    def c_critical(self):
        crit = [k for k in self.parts if (self.placed[k].template.rules or {}).get("critical")]
        if not crit:
            return self.na("U-CRIT", "no part marked critical")
        others = [k for k in self.parts if k not in crit]
        # no other part to compare with (all parts critical, or a single one): the absolute thresholds alone
        mo = float(np.mean([self._dxy(k) for k in others])) if others else None
        zo = float(np.mean([self._zfrac(k) for k in others])) if others else None
        for k in crit:
            d, z = self._dxy(k), self._zfrac(k)
            centred = d <= 0.35 or (mo is not None and d <= mo)
            low = z <= 0.25 or self.geo[k]["lo"][2] <= self.lim_lo[2] + 5.0 or (zo is not None and z <= zo)
            self.add("U-CRIT", self.geo[k]["name"], "PASS" if centred and low else "WARN",
                     f"centre distance {d:.2f}" + (f" (others {mo:.2f})" if mo is not None else "")
                     + f", bottom at {100 * z:.0f} % of the build" + (f" (others {100 * zo:.0f} %)" if zo is not None else ""),
                     "centred and low (<= 0.35 or better than the others; lowest quarter, within 5 mm of the floor "
                     "clearance or lower than the others)", "" if others else "no other part to compare with: absolute limits",
                     copies=[self.geo[k]["name"]])

    def _wants_center(self, k):
        t = self.placed[k].template
        g = self.geo[k]
        why = []
        if (t.rules or {}).get("critical"):
            why.append("critical")
        if t.info.get("warp_prone"):
            why.append("warpage-prone")
        if t.info.get("dense") and self.material != "PA12FR":
            why.append("dense")
        if t.info.get("thin_share", 0) >= 0.05:
            why.append("thin walls")
        h = g["hi"][2] - g["lo"][2]
        if self.profile == "balanced" and h > 100.0 and h > max(g["hi"][:2] - g["lo"][:2]):
            why.append("tall in Z (Balanced)")
        return why

    def c_center(self):
        if not self.parts:
            return self.na("P-CENTER", "nothing placed")
        want = {k: self._wants_center(k) for k in self.parts if not self.in_cage[k]}
        cen = [k for k, w in want.items() if w]
        if not cen:
            self.na("P-CENTER", "no critical, warpage-prone, dense, thin-walled or tall (Balanced) part")
        others = [k for k in want if k not in cen]
        mo = float(np.mean([self._dxy(k) for k in others])) if others else None
        for k in cen:
            d = self._dxy(k)
            ok = d <= 0.35 or (mo is not None and d <= mo + 0.05)
            self.add("P-CENTER", self.geo[k]["name"], "PASS" if ok else ("WARN" if self.s.quality > 0 else "INFO"),
                     f"centre distance {d:.2f}" + (f" (others {mo:.2f})" if mo is not None else ""),
                     "<= 0.35 or not further out than the other parts", ", ".join(want[k]) + ("; K16" if len(cen) > 3 else ""),
                     copies=[self.geo[k]["name"]])
        fr = [k for k in self.parts if self.placed[k].template.info.get("dense") and self.material == "PA12FR"]
        if fr:
            self.add("P-CENTER", ", ".join(self.geo[k]["name"] for k in fr[:4]), "INFO",
                     f"{len(fr)} dense part(s), PA12FR", "no centre pull", "K11: HP56 p31 (PA12FR) - no massive parts in the centre", copies=self.names(fr))

    def c_edge(self):
        if not self.parts:
            return self.na("P-EDGE", "nothing placed")
        band = 15.0
        inb = []
        for k in self.parts:
            g = self.geo[k]
            d = float(min(g["lo"][0], g["lo"][1], self.box[0] - g["hi"][0], self.box[1] - g["hi"][1]))
            if d < band - TOL:
                inb.append((k, d))
        sens = [(k, d) for k, d in inb if (self.placed[k].template.rules or {}).get("critical") or self.placed[k].template.info.get("dense")]
        names = ", ".join(f"{self.geo[k]['name']} {d:.1f}" for k, d in inb[:6])
        self.ctx_copies = self.names([k for k, _ in inb])
        if not inb:
            self.add("P-EDGE", "-", "PASS", f"no part within {band:g} mm of a side wall", f">= {band:g} mm (soft band, K15)", "")
        elif sens or self.material == "PA12S":
            # the WARN judges the critical / dense copies (PA12S: every copy in the band); the INFO every copy in it
            pa12s = self.material == "PA12S"
            self.add("P-EDGE", "-", "WARN", f"{len(inb)} part(s) in the {self.s.wall_xy:g}-{band:g} mm band: {names}",
                     f">= {band:g} mm for " + ("PA12S (HP56 p39 lava)" if pa12s else "critical / dense parts"),
                     "K15" + ("" if pa12s else ": critical / dense " + ", ".join(self.names([k for k, _ in sens[:6]]))),
                     copies=self.names([k for k, _ in (inb if pa12s else sens)]))
        else:
            self.add("P-EDGE", "-", "INFO", f"{len(inb)} part(s) in the {self.s.wall_xy:g}-{band:g} mm band: {names}",
                     f">= {band:g} mm (soft cost)", "K15: 10 mm hard, the band to 15 mm is a soft cost")
        self.ctx_copies = None

    def c_low(self):
        low = []
        for k in self.parts:
            t = self.placed[k].template
            why = [w for w, v in (("warpage-prone", t.info.get("warp_prone")), ("critical", (t.rules or {}).get("critical")),
                                  ("accuracy", pr.part_shares(t, self.s)["accuracy"] >= 0.5)) if v]
            if why and not self.in_cage[k]:
                low.append((k, why))
        if not low:
            self.na("P-LOW", "no warpage-prone, critical or accuracy part")
        others = [k for k in self.parts if k not in dict(low) and not self.in_cage[k]]
        zo = float(np.mean([self._zfrac(k) for k in others])) if others else None
        for k, why in low:
            z = self._zfrac(k)
            t = self.placed[k].template
            target = 0.25 if t.info.get("plate") else 0.5
            ok = z <= target or self.geo[k]["lo"][2] <= self.lim_lo[2] + 5.0 or (zo is not None and z <= zo - 0.05)
            self.add("P-LOW", self.geo[k]["name"], "PASS" if ok else "WARN", f"bottom at {100 * z:.0f} % of the build height"
                     + (f" (others {100 * zo:.0f} %)" if zo is not None else ""),
                     f"lowest {'quarter' if target == 0.25 else 'half'} or lower than the others", ", ".join(why),
                     copies=[self.geo[k]["name"]])
        dn = [k for k in self.parts if self.placed[k].template.info.get("dense") and k not in dict(low)]
        if dn:
            self.add("P-LOW", ", ".join(self.geo[k]["name"] for k in dn[:4]), "INFO",
                     f"{len(dn)} dense part(s) at " + ", ".join(f"{100 * self._zfrac(k):.0f} %" for k in dn[:4]),
                     "no height preference", "K10: HP56 p33 top quarter (sinks) vs. p11 / p14 low; resolved: no preference",
                     copies=self.names(dn))

    def solid_pts(self, t):
        if id(t) not in self._pts:
            p = float(np.clip(np.max(t.mesh.extents) / 40.0, 1.0, 4.0))
            try:
                P = _solid_points(t.mesh, p) if t.mesh.is_watertight else np.asarray(t.mesh.vertices, float)
            except Exception:
                P = np.asarray(t.mesh.vertices, float)
            vol = abs(float(t.mesh.volume)) if t.mesh.is_watertight else float(t.mesh.convex_hull.volume)
            self._pts[id(t)] = (P, vol / max(len(P), 1))
        return self._pts[id(t)]

    def c_homog(self):
        if len(self.parts) < 2:
            return self.na("P-HOMOG", "fewer than two parts placed")
        nx, ny = 4, 3
        V = np.zeros((nx, ny))
        lo, hi = self.lim_lo[:2], self.lim_hi[:2]
        for k in range(len(self.placed)):
            if self.in_cage[k]:
                continue
            P, w = self.solid_pts(self.placed[k].template)
            g = self.geo[k]
            xy = (P @ g["R"].T + g["t"])[:, :2]
            ij = np.clip(np.floor((xy - lo) / (hi - lo) * [nx, ny]).astype(int), 0, [nx - 1, ny - 1])
            np.add.at(V, (ij[:, 0], ij[:, 1]), w)
        cv = lambda a: float(np.std(a) / (np.mean(a) + 1e-12))
        cx, cy, cc = cv(V.sum(1)), cv(V.sum(0)), cv(V.ravel())
        hom = (cx + 1.5 * cy) / 2.5
        st = "WARN" if hom > 0.75 and len(self.parts) >= 6 else "INFO"
        ob = ((self.summ.get("objective") or {}).get("terms") or {}).get("homog")
        self.add("P-HOMOG", "-", st, f"CV of the fused volume: X columns {cx:.2f}, Y rows {cy:.2f}, 4x3 cells {cc:.2f}; "
                 f"axis measure {hom:.2f}", "<= 0.75 (Y weighted 1.5, HP56 p5)",
                 (f"engine homog term {ob:.3f}" if ob is not None else "engine does not report objective.terms.homog")
                 + ("; concentrated in few cells" if st == "WARN" else ""))

    # =========================================================================== fused-area profile (P-JUMPS)
    def build_profile(self):
        """fused area (mm2) of the whole box at the centre of every CS_DZ slice (the layer there, as the rule book's
        profile defines it: a slice mean would turn the part bottoms and tops inside the first / last slice into
        jumps), from every placed mesh: its own per-part profile (CS_FINE) at the placement's bottom height"""
        nz = int(math.ceil(self.box[2] / CS_DZ))
        zc = (np.arange(nz) + 0.5) * CS_DZ
        A = np.zeros(nz)
        for k, p in enumerate(self.placed):
            t, g = p.template, self.geo[k]
            key = (id(t), tuple(np.round(g["R"][2], 6)))
            if key not in self._prof:
                self._prof[key] = area_profile(t.mesh, g["R"], CS_FINE)
            Ar = self._prof[key]
            j = np.floor((zc - g["lo"][2]) / CS_FINE).astype(int)
            ok = (j >= 0) & (j < len(Ar))
            A[ok] += Ar[j[ok]]
        return A

    @staticmethod
    def _resample(A, dz):
        """an engine profile (dz mm per sample) on the audit's CS_DZ grid"""
        A = np.asarray(A, float)
        dz = float(dz or CS_DZ)
        if abs(dz - CS_DZ) < 1e-9 or len(A) < 2:
            return A
        z = (np.arange(int(math.ceil(len(A) * dz / CS_DZ))) + 0.5) * CS_DZ
        return np.interp(z, (np.arange(len(A)) + 0.5) * dz, A, left=0.0, right=0.0)

    def settings_limits(self):
        """the P-JUMPS limits of the settings (K24, knapsack defaults - HP gives no number): jump_1mm (+0.10 in the
        Fast profile), jump_5mm, peak_x"""
        s = self.s
        return float(s.jump_1mm) + (0.10 if self.profile == "fast" else 0.0), float(s.jump_5mm), float(s.peak_x)

    def jump_limits(self):
        """the limits P-JUMPS judges with: the summary's (limit_1mm, limit_5mm, limit_peak) when the engine reports
        them, else the settings'. JUMPS checks the summary's against the settings."""
        jr = self.summ.get("jumps") if isinstance(self.summ.get("jumps"), dict) else {}
        own = self.settings_limits()
        return tuple(float(jr[k]) if isinstance(jr.get(k), (int, float)) else d
                     for k, d in zip(("limit_1mm", "limit_5mm", "limit_peak"), own))

    def _oversize(self):
        """the names of the parts the engine found too large for the empty box (scarcity 'oversize')"""
        sc = self.summ.get("scarcity") if isinstance(self.summ.get("scarcity"), dict) else {}
        return set(sc.get("oversize") or ())

    def _req_volume(self):
        """mm3 of every requested copy that can be placed (the engine's scarcity volume: oversize parts excluded)"""
        vol = 0.0
        big = self._oversize()
        for t in self.templates:
            if t.name in big:
                continue
            v = (t.info or {}).get("volume_cm3")
            vol += int(t.qty) * (1000.0 * float(v) if v else abs(float(t.mesh.volume)) if t.mesh.is_watertight
                                 else float(t.mesh.convex_hull.volume))
        return vol

    def area_ref(self):
        """(A_ref in mm2 or None, source): the engine's reference area (the parts' volume over the compact height of
        its pre-pack, summary jumps / scarcity area_ref_cm2); None = the mean of the profile (jump_terms' fallback)"""
        for key in ("jumps", "scarcity"):
            v = (self.summ.get(key) or {}).get("area_ref_cm2") if isinstance(self.summ.get(key), dict) else None
            if v:
                return 100.0 * float(v), f"{key}.area_ref_cm2"
        return None, "mean of the profile (the engine reports no reference area)"

    def area_peak(self):
        """mm2: the peaks' reference floor, the audit's own (peak_area of the settings) - only for a job the engine
        packed with one (summary jumps / scarcity area_peak_cm2: knapsack 6.2 of 2026-12-07); a job packed before was
        judged against the reference area alone"""
        reported = any(isinstance(self.summ.get(k), dict) and self.summ[k].get("area_peak_cm2") is not None
                       for k in ("jumps", "scarcity"))
        return peak_area(self.s) if reported else 0.0

    def jump_metrics(self, A):
        L1, L5, PX = self.jump_limits()
        return profile_jumps(A, self.area_ref()[0], L1, L5, PX, A_pk=self.area_peak() or None)

    def c_jumps(self):
        if not self.placed:
            self.na("P-JUMPS", "nothing placed"); self.na("JUMPS", "nothing placed")
            return
        A = self.build_profile()
        self._A = A
        m = self.jump_metrics(A)
        if m is None:
            return self.add("JUMPS", "-", "ERROR", "empty fused-area profile", "area > 0", "meshes not closed?")
        L1, L5, PX = self.jump_limits()
        aref, asrc = self.area_ref()
        kinds = {}
        for v in m["viol"]:
            kinds.setdefault(v["kind"], []).append(v)
        at = lambda k: (" at " + ", ".join(f"{v['z_mm']:g}" for v in kinds[k][:4]) + " mm") if kinds.get(k) else ""
        ref = f"reference area {m['A_ref'] / 100:.1f} cm2 ({asrc})"
        ref_pk = ref if m["A_pk"] <= m["A_ref"] + 1e-6 else (
            f"peak reference {m['A_pk'] / 100:.1f} cm2: the area per layer at your density target's middle - larger than the "
            f"reference area {m['A_ref'] / 100:.1f} cm2 of this sparse build (USER 2026-12-07: continuity, not the lowest area)")
        nj = len(kinds.get("1mm", [])) + len(kinds.get("5mm", []))
        self.add("P-JUMPS", "interior", "PASS" if not nj else "WARN",
                 f"max rel. change {m['max1']:.2f} / 1 mm, {m['max5']:.2f} / 5 mm inside the build; {nj} run(s) over a limit"
                 + (f" (worst {max(v['value'] - v['limit'] for k in ('1mm', '5mm') for v in kinds.get(k, [])):+.2f} over)" if nj else ""),
                 f"<= {L1:.2f} / 1 mm, <= {L5:.2f} / 5 mm (knapsack defaults, HP gives no number)",
                 f"K24; change relative to max(A(z), A(z+k), {rel_floor():g} x reference area); {ref}")
        self.add("P-JUMPS", "peaks", "PASS" if not kinds.get("peak") else "WARN",
                 f"largest layer {m['peak']:.2f} x the peak reference{at('peak')}", f"<= {PX:g} x (peak_x, knapsack default)",
                 "HP56 p6 Fig 2: no layers with many big cross-sections at once; " + ref_pk)
        for kind, key, txt in (("onset", "onset", "start small"), ("finish", "finish", "finish small")):
            self.add("P-JUMPS", kind, "PASS" if not kinds.get(kind) else "WARN",
                     f"{'first' if kind == 'onset' else 'last'} {ONSET_MM:g} mm of the build: up to {m[key]:.2f} x the peak reference",
                     f"<= {ONSET_X:g} x ({txt}: HP56 p6, HP17; knapsack default)", "K25; " + ref_pk)
        self.add("P-JUMPS", "gaps", "PASS" if not m["gaps"] else "WARN", f"{len(m['gaps'])} near-zero gap(s){at('gap')}",
                 f"none (> {GAP_MM:g} mm below 2 % of the reference area)", "")
        self._jumps_engine(m, L1, L5, PX, aref)
        cs = self.summ.get("cross_section") or {}
        if cs.get("before") and cs.get("after"):
            # engine profiles in cm2 per dz; the pass's own result: 'after' also holds the later settle moves (floor
            # mode 'always' may raise a jump on purpose - the floor wins there)
            mb = self.jump_metrics(100.0 * self._resample(cs["before"], cs.get("dz_mm")))
            ma = self.jump_metrics(100.0 * self._resample(cs.get("after_pass") or cs["after"], cs.get("dz_mm")))
            if mb and ma:
                up = [f"{lab} {b:.3f} -> {a:.3f}" for lab, b, a in (("largest interior violation", mb["worst"], ma["worst"]),
                                                                   ("peak", mb["peak"], ma["peak"])) if a > b + 1e-3]
                self.add("JUMPS", "optimizer", "FAIL" if up else "PASS",
                         f"largest interior violation {mb['worst']:.3f} -> {ma['worst']:.3f}, peak {mb['peak']:.2f} -> "
                         f"{ma['peak']:.2f} x (engine profiles)", "never raised (DESIGN 3.6)",
                         f"{sum((cs.get('moves') or {}).values())} moves" + ("; reverted by the engine" if cs.get("reverted") else "")
                         + ("; engine: the cross-section optimizer accepted moves that raise " + ", ".join(up) if up else ""))
        elif cs and not cs.get("enabled", True):
            self.add("JUMPS", "optimizer", "INFO", "cross-section optimizer off", "-", "")

    def _jumps_engine(self, m, L1, L5, PX, aref):
        """JUMPS: the engine's summary 'jumps' and its reference area against the audit's measurement"""
        jr = self.summ.get("jumps")
        if not isinstance(jr, dict) or not jr:
            return self.add("JUMPS", "-", "INFO", f"audit: max {m['max1']:.2f} / 1 mm, {m['max5']:.2f} / 5 mm, peak "
                            f"{m['peak']:.2f}", "-", "engine does not report jumps")
        # limits: the settings' (K24 knapsack defaults) and the fixed start / finish limit
        s1, s5, sp = self.settings_limits()
        exp = dict(limit_1mm=s1, limit_5mm=s5, limit_peak=sp, limit_onset=ONSET_X, limit_finish=ONSET_X)
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
        bad = [f"{k} {jr.get(k)} != {v:g}" for k, v in exp.items() if not num(jr.get(k)) or abs(float(jr[k]) - v) > 1e-6]
        self.add("JUMPS", "limits", "FAIL" if bad else "PASS", ", ".join(f"{k} {jr.get(k)}" for k in exp),
                 f"settings: jump_1mm {float(self.s.jump_1mm):g}{' + 0.10 (Fast)' if self.profile == 'fast' else ''}, "
                 f"jump_5mm {s5:g}, peak_x {sp:g}; start / finish {ONSET_X:g}",
                 ("engine report: " + "; ".join(bad)) if bad else "K24 (knapsack defaults, adjustable)")
        # the reference area: the same in jumps and scarcity, = requested volume / compact height of the pre-pack
        sc = self.summ.get("scarcity") if isinstance(self.summ.get("scarcity"), dict) else {}
        ej, es, Hmin = jr.get("area_ref_cm2"), sc.get("area_ref_cm2"), sc.get("H_min_mm")
        ex = sc.get("exact") if isinstance(sc.get("exact"), dict) else {}
        if isinstance(ex.get("H_min"), (int, float)):            # unrounded: H_min_mm is rounded to 0.1 mm, which is
            Hmin = float(ex["H_min"])                            # more than 1 % of a pre-pack a few mm high
        vol = self._req_volume()
        own = vol / max(float(Hmin), 1.0) / 100.0 if Hmin is not None else None
        sp = sc.get("spread") if isinstance(sc.get("spread"), dict) else None
        if own is not None and sp and sp.get("applied"):         # SPREAD: the target density's area, blended by 1 - sc
            ref = spread_ref(vol, float(Hmin), float(ex.get("sc", sc.get("sc", 1.0))), self.s)[0]
            own = ref / 100.0 if ref is not None else own
        bad = []
        if ej is not None and es is not None and abs(float(ej) - float(es)) > 0.011:
            bad.append(f"jumps {ej} != scarcity {es} cm2")
        caged = any(self.is_cage)
        if own is not None and ej is not None and not caged and abs(float(ej) - own) > 0.011 + 0.01 * own:
            bad.append(f"{ej} cm2 != requested volume {vol / 1000:.1f} cm3 / H_min {float(Hmin):g} mm = {own:.2f} cm2")
        self.add("JUMPS", "reference", "FAIL" if bad else ("PASS" if ej is not None else "INFO"),
                 f"area_ref {ej} cm2 (scarcity {es}), audit {own:.2f} cm2" if own is not None else f"area_ref {ej} cm2",
                 "parts' volume / compact height of the pre-pack (the same for every layout of the job); a roomy build "
                 "with SPREAD: blended with the area per layer of the target density",
                 "; ".join(bad) or ("the cage replaces its contents in the pre-pack: volume not compared" if caged else ""))
        # the figures: interior maxima, peak, start, finish (engine: slice centres of its per-part profiles; audit: slice
        # means of its own - small differences are expected)
        pairs = (("max_rel_1mm_interior", m["max1"], 0.15), ("max_rel_5mm_interior", m["max5"], 0.15),
                 ("peak_max", m["peak"], 0.1 + 0.1 * m["peak"]), ("onset_max", m["onset"], 0.1 + 0.1 * m["onset"]),
                 ("finish_max", m["finish"], 0.1 + 0.1 * m["finish"]))
        off = [f"{k} {jr.get(k)} vs {v:.3f}" for k, v, tol in pairs if jr.get(k) is not None and abs(float(jr[k]) - v) > tol]
        ev = [v for v in (jr.get("violations") or []) if isinstance(v, dict)]
        known = {"1mm", "5mm", "taper", "gap", "peak", "onset", "finish"}
        unk = sorted({str(v.get("kind")) for v in ev} - known)
        eok = jr.get("ok")
        self_bad = eok is not None and bool(eok) != (not any(v.get("kind") != "taper" for v in ev))
        audit_bad = (m["worst"] > 0.10 or m["peak"] > PX + 0.15 or m["onset"] > ONSET_X + 0.15
                     or m["finish"] > ONSET_X + 0.15 or bool(m["gaps"]))
        contra = eok is True and audit_bad
        st = "FAIL" if contra or self_bad or unk else ("INFO" if off else "PASS")
        ekinds = {}
        for v in ev:
            ekinds[v.get("kind")] = ekinds.get(v.get("kind"), 0) + 1
        self.add("JUMPS", "-", st, f"engine: ok={eok}, " + (", ".join(f"{k} {n}" for k, n in sorted(ekinds.items())) or "no runs")
                 + f"; audit: {len([v for v in m['viol'] if v['kind'] != 'gap'])} runs over a limit",
                 "engine report = the final layout",
                 "; ".join(x for x in ("engine reports ok, the meshes show a violation" if contra else "",
                                       "engine ok disagrees with its own violations" if self_bad else "",
                                       ("unknown violation kinds " + ", ".join(unk)) if unk else "",
                                       ("values differ: " + "; ".join(off)) if off else "") if x))

    # =========================================================================== grouping (U-GROUP, P-NOARRAY)
    def _neigh(self, i, j):
        """XY footprints closer than their own size (UNDEFINED_TERMS 'neighbour')"""
        gi, gj = self.geo[i], self.geo[j]
        d = _box_dist(gi["lo"][:2], gi["hi"][:2], gj["lo"][:2], gj["hi"][:2])
        size = min(float(np.max(gi["hi"][:2] - gi["lo"][:2])), float(np.max(gj["hi"][:2] - gj["lo"][:2])))
        return d < size

    def c_group(self):
        fam = {}
        for k in self.parts:
            if not self.in_cage[k]:
                fam.setdefault(id(self.placed[k].template), []).append(k)
        fam = {i: ks for i, ks in fam.items() if len(ks) >= 2}
        if not fam:
            for rid in ("U-GROUP", "P-NOARRAY", "GROUP"):
                self.na(rid, "no part with two or more placed copies")
            return
        rep = {g.get("template"): g for g in (self.summ.get("groups") or []) if isinstance(g, dict)}
        any_grouped = False
        for ks in fam.values():
            t = self.placed[ks[0]].template
            self.ctx_copies = self.names(ks)
            mode = pr.part_grouping(t, self.s)
            G = [self.geo[k] for k in ks]
            n = len(ks)
            mid = [(g["lo"] + g["hi"]) / 2.0 for g in G]                  # bounding-box centres: the XY lines of HP56 p17
            pairs = [(a, b) for a in range(n) for b in range(a + 1, n)]
            nb = [(a, b) for a, b in pairs if self._neigh(ks[a], ks[b])]
            aligned = [(a, b) for a, b in pairs if min(abs(mid[a][0] - mid[b][0]), abs(mid[a][1] - mid[b][1])) < ALIGN_MM]
            # straight above: footprints overlap, Z ranges apart, centres closer than 5 mm or 10 % of the footprint
            stacked = [(a, b) for a, b in pairs if _box_dist(G[a]["lo"][:2], G[a]["hi"][:2], G[b]["lo"][:2], G[b]["hi"][:2]) == 0
                       and (G[a]["lo"][2] >= G[b]["hi"][2] - 1e-6 or G[b]["lo"][2] >= G[a]["hi"][2] - 1e-6)]
            fpm = min(float(np.min(g["hi"][:2] - g["lo"][:2])) for g in G)
            stack_bad = [(a, b) for a, b in stacked if np.linalg.norm(mid[a][:2] - mid[b][:2]) < max(5.0, 0.1 * fpm)]
            if mode != "grouped":
                spread = float(np.mean([np.linalg.norm(g["c"][:2] - np.mean([x["c"][:2] for x in G], 0)) for g in G]))
                self.add("U-GROUP", t.name, "INFO", f"scattered: {n} copies, mean distance to their centroid {spread:.0f} mm",
                         "copies fill gaps anywhere", "per-part setting" if (t.rules or {}).get("grouping") else "build setting")
                arr = self._array_rows(G)
                st = "WARN" if t.info.get("dense") and arr >= 3 else "INFO"
                self.add("P-NOARRAY", t.name, st, f"{len(aligned)} aligned pair(s), largest row of {arr} copies on one X / Y line",
                         "no array pattern for dense parts (HP56 p15)", "dense" if t.info.get("dense") else "")
                continue
            any_grouped = True
            r = rep.get(t.name) or rep.get(getattr(t, "uid", None) or t.name)
            # one orientation up to a rotation about Z (K19)
            ups = [g["R"][2] for g in G]
            dev = max(_ang(u, ups[0]) for u in ups)
            same = dev <= 2.0
            note = "K19"
            if not same:
                note = ("relaxed orientation: copies that fit in no locked orientation; K19" if t.name in self.relaxed else
                        "another orientation is allowed only when none of the family's fits; K19")
            self.add("U-GROUP", f"{t.name}: orientation", "PASS" if same else "WARN",
                     f"up direction spread {dev:.1f} deg over {n} copies", "<= 2 deg (same up to a Z rotation, HP56 p11)", note)
            if r is not None and r.get("orientation_same") is True and dev > 5.0:
                self.add("GROUP", t.name, "FAIL", f"engine orientation_same True, layout spread {dev:.1f} deg", "equal",
                         "engine bookkeeping: one orientation reported, the layout has several")
            if t.info.get("warp_prone") and (t.info.get("long_thin") or t.info.get("big")):
                worst = 0.0
                for g in G:
                    la = g["R"] @ np.array(t.info["_long_axis"]); h = math.hypot(la[0], la[1])
                    if h > 0.5:
                        worst = max(worst, abs(la[0]) / h)
                self.add("GROUP", t.name, "PASS" if worst <= math.sin(math.radians(15)) else "WARN",
                         f"long axis share along X {worst:.2f} (worst copy)", "<= 0.26: long warpage-prone parts keep Y", "K19, HP56 p14")
            # one neighbourhood: the neighbour graph is connected
            comp = self._components(n, nb)
            self.add("U-GROUP", f"{t.name}: neighbourhood", "PASS" if comp == 1 else "WARN",
                     f"{comp} cluster(s) of neighbouring copies", "1 (side by side in one neighbourhood)",
                     "neighbour = XY footprints closer than their own size (UNDEFINED_TERMS)")
            # one base plane (LEVEL_TOL) or band (group_stagger); a further level only when the levels below are full,
            # similar counts (HP56 p17)
            bot = np.array([g["lo"][2] for g in G])
            band = self.fam_band(ks)
            lab, lv = self.levels(bot, band)
            cnt = np.bincount(lab).tolist()
            span = max(float(np.ptp(bot[lab == j])) for j in range(len(lv)))
            plane = band <= LEVEL_TOL + 1e-9
            within = (f"one plane: bottoms within {LEVEL_TOL:g} mm" if plane else
                      f"one band: bottoms within {band:g} mm (stagger, USER 2026-12-07)")
            quota, need, Rs, gap = self._level_need(t, ks)
            val = (f"{len(lv)} level(s) at {', '.join(f'{z:.1f}' for z in lv)} mm, copies per level {cnt}, "
                   f"bottoms within a level {span:.2f} mm")
            if len(lv) == 1:
                st = "PASS" if span <= band + 1e-6 else "WARN"
                self.add("U-GROUP", f"{t.name}: level", st, val, within,
                         ("K6 (USER 2026-10-17, HP56 p17)" if plane else "K6 (USER 2026-10-17 / 2026-12-07, HP56 p17)")
                         + ("" if st == "PASS" else "; the bottoms drift along a chain"))
            else:
                # 'similar' alone accepts [2, 2, 1, 1]: the count of levels is judged against the audit's needed count
                diff = max(cnt) - min(cnt)
                similar = diff <= max(1, round(0.25 * max(cnt)))
                st = "PASS" if len(lv) <= need and similar and span <= band + 1e-6 else "WARN"
                why = []
                if len(lv) > need:
                    why.append(f"{len(lv)} levels where {need} are needed ({quota} per level; see 'levels vs needed')")
                if not similar:
                    why.append(f"copies per level {cnt}: not a similar number")
                if span > band + 1e-6:
                    why.append(f"bottoms within a level span {span:.2f} mm ({within})")
                self.add("U-GROUP", f"{t.name}: level", st, val, "a further level only when the levels below are full, a "
                         "similar number per level", ("; ".join(why) or f"further levels needed: {quota} per level side by "
                                                      f"side") + "; K6 (HP56 p17)")
            self._levels_row(t, ks, lab, lv, cnt, quota, need, Rs, gap, r)
            # the engine's report of the family
            if r is not None:
                bad = []
                elv = [float(z) for z in (r.get("levels_mm") or [])]
                if len(elv) != len(lv) or any(abs(a - b) > 0.2 for a, b in zip(elv, lv)):
                    bad.append(f"levels_mm {[round(z, 1) for z in elv]} vs {[round(z, 1) for z in lv]}")
                if r.get("per_level") is not None and list(r["per_level"]) != cnt:
                    bad.append(f"per_level {r['per_level']} vs {cnt}")
                al = int(sum(1 for a, b in pairs for ax in (0, 1) if abs(mid[a][ax] - mid[b][ax]) < ALIGN_MM))
                # the engine's needed levels (J1 charges the levels beyond them) against the audit's own count: more
                # needed levels than the grid over the locked Z spins gives is the quota loophole (a spun bounding box)
                en = r.get("levels_needed")
                if en is not None and int(en) > need:
                    bad.append(f"levels_needed {en} > the audit's {need} ({quota} per level in the best locked Z spin): "
                               f"J1 charges {int(en) - need} level(s) too few")
                note = "; ".join(bad) or "engine 'groups' report"
                if en is not None and int(en) < need:
                    note += f"; levels_needed {en} < the audit's {need} (the engine counts more room per level)"
                if r.get("aligned") is not None and int(r["aligned"]) != al:
                    note += f"; aligned {r['aligned']} vs {al} (pair x axis)"
                quota = (f", levels needed {r['levels_needed']} ({r.get('per_level_quota')} per level)"
                         if r.get("levels_needed") is not None else "")
                self.add("GROUP", t.name, "FAIL" if bad else "PASS", f"engine levels {r.get('levels_mm')}, per level "
                         f"{r.get('per_level')}{quota}, aligned {r.get('aligned')}, spread {r.get('spread')}",
                         "= the layout (levels, copies per level)", ("engine bookkeeping: " + note) if bad else note)
            elif self.summ.get("groups") is None:
                self.add("GROUP", t.name, "INFO", "-", "-", "engine does not report groups")
            # shuffled XY: no common x / y lines, no copy straight above another
            self.add("P-NOARRAY", t.name, "PASS" if not aligned and not stack_bad else "WARN",
                     f"{len(aligned)} pair(s) with centres within {ALIGN_MM:g} mm in X or Y, {len(stack_bad)} copy pair(s) "
                     f"straight above each other", "0 (shuffled XY, HP56 p17; Z spins allowed, p9)",
                     "K6; a soft cost of J (group term)" if aligned or stack_bad else "K6")
        self.ctx_copies = None
        if not any_grouped:
            self.add("GROUP", "-", "INFO", "not applicable", "", "no grouped family (all scattered)")

    @property
    def band(self):
        """mm: what one level of a grouped family spans - the audit's own reading of the setting group_stagger (USER
        2026-12-07: side by side in one orientation, bottoms a few mm apart; 0 = one plane within LEVEL_TOL, USER
        2026-10-17)"""
        return max(LEVEL_TOL, float(getattr(self.s, "group_stagger", 0.0) or 0.0))

    def fam_band(self, ks):
        """the band of a family (placements ks): at most its lowest copy height - a copy never sits above another copy
        of its own level (knapsack_core.family_band)"""
        if not ks:
            return self.band
        ups = [np.asarray(self.geo[k]["R"], float)[2] for k in ks]          # the family's up axis: the one most share
        z0 = max(ups, key=lambda u: sum(1 for v in ups if np.abs(v - u).max() <= 1e-3))
        hs = [float(self.geo[k]["hi"][2] - self.geo[k]["lo"][2]) for k, u in zip(ks, ups) if np.abs(u - z0).max() <= 1e-3]
        return max(LEVEL_TOL, min(self.band, min(hs)))

    def levels(self, bot, tol=None):
        """base levels of a family. One plane (tol up to LEVEL_TOL, UNDEFINED_TERMS 'level': bottoms within 1 mm): the
        copies' bottoms sorted and split where two neighbours differ by more than tol, heights the medians. A stagger
        band (tol wider, the setting group_stagger): a level starts at its lowest bottom and holds every bottom up to
        tol above it, heights the lowest bottoms. (level of every copy, height of each level)"""
        tol = self.band if tol is None else float(tol)
        bot = np.asarray(bot, float)
        o = np.argsort(bot)
        lab = np.zeros(len(bot), int)
        if tol <= LEVEL_TOL + 1e-9:
            lab[o] = np.r_[0, np.cumsum(np.diff(bot[o]) > tol)]
            return lab, [float(np.median(bot[lab == j])) for j in range(int(lab.max()) + 1)]
        k, base = -1, None
        for j in o:
            if base is None or bot[j] > base + tol + 1e-6:
                k, base = k + 1, float(bot[j])
            lab[j] = k
        return lab, [float(bot[lab == j].min()) for j in range(k + 1)]

    # ---- U-GROUP: levels vs needed (the audit's own count and the joint exact test)
    def _family_spins(self, t, ks):
        """(index into ks of the reference copy, rotations): the family's up axis is the one most copies share (the
        z row of R, tolerance 1e-3; the first such copy is the reference); its rotations are the placed copies' own
        with that axis and every orientation of the part's list (t.orients) with that axis within the orientation
        lock (penalty <= pen_lock; every one without a lock) - the best orientation and its Z spins (D5) - and the
        reference copy's own Z spins (t.spins) whatever their penalty (a relaxed family)"""
        ups = [self.geo[k]["R"][2] for k in ks]
        cnt = [sum(1 for v in ups if np.abs(v - u).max() <= 1e-3) for u in ups]
        ref = int(np.argmax(cnt))
        z0 = ups[ref]
        Rs = [self.geo[k]["R"] for k, u in zip(ks, ups) if np.abs(u - z0).max() <= 1e-3]
        ors, pen = list(getattr(t, "orients", None) or []), getattr(t, "penalty", None)
        lock = float(getattr(t, "pen_lock", float("inf")))
        # the reference copy's own Z spins (the engine's spins of its candidate) count even when they are above the
        # lock: a relaxed family uses them as well
        oi = int(getattr(self.placed[ks[ref]], "orient_index", -1))
        sb = getattr(t, "spin_base", None) or {}
        own = set((getattr(t, "spins", None) or {}).get(sb.get(oi, oi), [])) | {oi}
        for j, R in enumerate(ors):
            R = np.asarray(R, float)
            if np.abs(R[2] - z0).max() > 1e-3:
                continue
            if j not in own and np.isfinite(lock) and pen is not None and j < len(pen) and float(pen[j]) > lock + 1e-6:
                continue
            Rs.append(R)
        out = []
        for R in Rs:                                     # distinct rotations, the placed copies' first
            if not any(np.abs(R - S).max() <= 1e-6 for S in out):
                out.append(R)
        return ref, out

    def _level_need(self, t, ks):
        """(copies per level, levels needed, the family's rotations, gap) of a grouped family by the audit's own
        bounding-box grid (level_need) over the family's locked Z spins - not the engine's levels_needed"""
        _, Rs = self._family_spins(t, ks)
        gap = max(self.req_gap(k) for k in ks)
        hv = t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices
        q, lv = level_need(hv, Rs, len(ks), gap, self.box, self.s.wall_xy, self.pitch)
        return q, lv, Rs, gap

    def _levels_row(self, t, ks, lab, lv, cnt, quota, need, Rs, gap, r):
        """U-GROUP '<part>: levels vs needed': PASS when the family has no more base levels than the audit's needed
        count; otherwise the joint test - take the copies of two under-filled levels (together within one level's
        quota) out and re-place them side by side at one bottom height (the two level heights and the layers
        between) with the exact distances: FAIL when it finds room (a level the layout did not need), WARN when not"""
        self.extra_levels = (self.extra_levels or 0) + max(0, len(lv) - need)
        en = r.get("levels_needed") if r is not None else None
        p = self.pitch
        sp = (packer_spacing(gap, p) + 1) * p
        val = (f"{len(lv)} level(s), copies per level {cnt}; {need} needed: {quota} per level side by side in the best "
               f"of {len(Rs)} locked Z spin(s) (bounding-box grid, {sp:.1f} mm spacing)"
               + (f"; engine levels_needed {en}" if en is not None else ""))
        exp = "levels <= needed (a further level only when one is full, HP56 p17)"
        if len(lv) <= need:
            return self.add("U-GROUP", f"{t.name}: levels vs needed", "PASS", val, exp, "K6 (USER 2026-10-17, HP56 p17)")
        found, info = self._joint_test(t, ks, lab, lv, cnt, quota, Rs)
        if found is not None:
            (a, b), z, put, mg = found
            names = ", ".join(f"{self.geo[k]['name']} at ({tr[0]:.0f}, {tr[1]:.0f})" for k, R, tr in put)
            return self.add("U-GROUP", f"{t.name}: levels vs needed", "FAIL", val, exp,
                            f"joint test: the {len(put)} copies of the levels at {lv[a]:.1f} and {lv[b]:.1f} mm fit side by "
                            f"side at bottom {z:.1f} mm, every exact distance at least {mg:.2f} mm above the packer's "
                            f"spacing ({names}): a level the layout did not need; {info}")
        self.add("U-GROUP", f"{t.name}: levels vs needed", "WARN", val, exp,
                 f"more levels than needed; joint test: {info}; K6 (HP56 p17)")

    def _joint_test(self, t, ks, lab, lv, cnt, quota, Rs):
        """the joint exact test of _levels_row: ((a, b), z, [(k, R, t)], min margin) of the first pair of levels whose
        copies fit together at one bottom height, or None; and a text of what was tried. Pairs: every two levels
        whose copies fit one level's quota, the most copies first, then the nearest. Heights: the two levels', then
        the layers between, nearest first, one audit pitch apart - never above the higher level, so a plate or a long
        thin part stays within the plate limit (P-LOW: not higher than the higher of the two levels). Bounded by
        JOINT_BUDGET."""
        t0 = time.time()
        pairs = sorted(((a, b) for a in range(len(lv)) for b in range(a + 1, len(lv)) if cnt[a] + cnt[b] <= quota),
                       key=lambda ab: (-(cnt[ab[0]] + cnt[ab[1]]), abs(lv[ab[0]] - lv[ab[1]])))
        if not pairs:
            return None, f"no two levels whose copies ({cnt}) fit one level's quota of {quota}"
        plate = bool(t.info.get("plate") or t.info.get("long_thin"))
        n_l, done = 0, 0
        for a, b in pairs:
            if time.time() - t0 > JOINT_BUDGET:
                break
            za, zb = sorted((lv[a], lv[b]))
            # the layers between on one grid from the family's lowest level (the pairs share their heights' maps)
            k0, k1 = math.floor((za - lv[0]) / self.pitch) + 1, math.ceil((zb - lv[0]) / self.pitch) - 1
            zs = [za, zb] + sorted((lv[0] + k * self.pitch for k in range(k0, k1 + 1)
                                    if za + 0.5 * self.pitch < lv[0] + k * self.pitch < zb - 0.5 * self.pitch),
                                   key=lambda z: min(z - za, zb - z))
            mov = [k for k, l in zip(ks, lab) if l in (a, b)]
            res = self._joint_place(mov, Rs, zs, t0)
            n_l += res[1]
            if res[0] is not None:
                z, put, mg = res[0]
                return ((a, b), z, put, mg), f"{done + 1} of {len(pairs)} level pair(s) tried"
            done += 1
        info = (f"{done} of {len(pairs)} level pair(s) whose copies fit one level, {n_l} height(s) "
                f"{'within the plate limit (not above the higher level, P-LOW)' if plate else 'between the two levels'}: "
                f"no room for them side by side at the packer's spacing")
        if done < len(pairs):
            info += f" (budget {JOINT_BUDGET:g} s ended)"
        # P-NEST precise cavities (the engine's tight search and level merge): in the cavity of a placed part the
        # copies may stand closer, down to the exact gap - room there is reported, so 'no room' means none at all
        if bool(getattr(self.s, "nest_cavities", True)):
            t1 = time.time()
            for a, b in pairs:
                if time.time() - t1 > JOINT_TIGHT_BUDGET:
                    info += f"; the cavities at the tight spacing: budget {JOINT_TIGHT_BUDGET:g} s ended"
                    break
                za, zb = sorted((lv[a], lv[b]))
                zs = [za, zb]
                mov = [k for k, l in zip(ks, lab) if l in (a, b)]
                res = self._joint_place(mov, Rs, zs, t1, tight=True, budget=JOINT_TIGHT_BUDGET)
                if res[0] is not None:
                    z, put, mg = res[0]
                    host = sorted({self.geo[j]["name"] for k, R, tr in put for j in self._hosts_of(k, R, tr)})
                    return None, (info + f"; in the cavity of {', '.join(host[:2])} at the tight spacing (P-NEST precise "
                                  f"cavities, every exact distance at least the gap) they fit side by side at bottom "
                                  f"{z:.1f} mm")
            else:
                info += "; nor in a cavity at the tight spacing"
        return None, info

    def _hosts_of(self, k, R, tr):
        """the placements (not k) whose bounding box holds copy k at the pose (R, tr): its hosts (P-NEST cavities)"""
        V = np.asarray(self.placed[k].template.mesh.convex_hull.vertices, float) @ np.asarray(R, float).T + tr
        lo, hi = V.min(0), V.max(0)
        return [j for j in range(len(self.placed)) if j != k and np.all(lo >= self.geo[j]["lo"] - TOL)
                and np.all(hi <= self.geo[j]["hi"] + TOL)]

    def _jpoints(self, t):
        """points of the part's solid for the joint test's free maps (part coordinates): the vertices, surface samples
        half a pitch apart and, for a closed mesh, the filled voxel centres one pitch apart (the interior), thinned to
        the centres of the half-pitch cubes they occupy"""
        if id(t) not in self._jpts:
            V, F = np.asarray(t.mesh.vertices, float), np.asarray(t.mesh.faces)
            P = [V, surface_points(V, F, 0.5 * self.pitch)]
            if t.mesh.is_watertight:
                try:
                    P.append(_solid_points(t.mesh, self.pitch))
                except Exception:
                    pass
            h = 0.5 * self.pitch                         # one point per half-pitch cube (its centre)
            q = np.unique(np.floor(np.concatenate(P, 0) / h).astype(np.int64), axis=0)
            self._jpts[id(t)] = (q + 0.5) * h
        return self._jpts[id(t)]

    def _jcells(self, P, z0, z1, d, shape):
        """flat indices into the (nx, ny) grid over the usable floor (audit pitch) of the cells of the points P with z
        in [z0 - d, z1 + d]; P sorted by z (_world_pts, _jpoints of a re-placed copy sorted as well)"""
        sel = P[np.searchsorted(P[:, 2], z0 - d, "left"):np.searchsorted(P[:, 2], z1 + d, "right")]
        if not len(sel):
            return np.zeros(0, np.int64)
        ij = np.floor((sel[:, :2] - self.lim_lo[:2]) / self.pitch).astype(np.int64)
        ok = (ij[:, 0] >= 0) & (ij[:, 1] >= 0) & (ij[:, 0] < shape[0]) & (ij[:, 1] < shape[1])
        return np.unique(ij[ok, 0] * shape[1] + ij[ok, 1])

    def _slab(self, k, z0, z1, d, shape):
        """_jcells of placement k (cached: the level pairs of a family share most of their heights)"""
        key = (k, round(z0, 3), round(z1, 3), round(d, 3))
        if key not in self._jslab:
            g = self.geo[k]
            self._jslab[key] = (self._jcells(self._world_pts(k), z0, z1, d, shape)
                                if g["hi"][2] >= z0 - d and g["lo"][2] <= z1 + d else np.zeros(0, np.int64))
        return self._jslab[key]

    def _world_pts(self, k):
        """_jpoints of placement k in world coordinates, sorted by z"""
        if k not in self._jworld:
            g = self.geo[k]
            W = self._jpoints(self.placed[k].template) @ g["R"].T + g["t"]
            self._jworld[k] = W[np.argsort(W[:, 2], kind="stable")]
        return self._jworld[k]

    def _joint_place(self, mov, Rs, zs, t0, tight=False, budget=JOINT_BUDGET):
        """re-place the copies mov (placement indices) together with their bottoms at one height, trying the heights
        zs in order: ((z, [(k, R, t)], min margin) or None, heights tried). Each copy in turn: its own rotation, then
        the family's other locked Z spins (at most JOINT_SPINS distinct footprints); positions from a free map of the
        floor (the other parts' points in the copy's height band, dilated by the required distance; a stricter map one
        cell wider first), in five anchor orders (near the copy's own place, the four corners), the first JOINT_TRY
        of each exact-checked: inside the clearances, FCL distance to every other part and to the copies already
        re-placed >= the pair's requirement rounded up to the packer's dilation, no part inside another. tight: the
        engine's precise cavities instead - every copy inside the bounding box of another part (in its cavity), the
        exact requirement + the packer's 0.1 mm mesh tolerance instead of the dilation. budget: s from t0."""
        c = self.pitch
        shape = tuple(int(x) for x in np.floor((self.lim_hi[:2] - self.lim_lo[:2]) / c + 1e-9))
        if min(shape) < 1:
            return None, 0
        mset = set(mov)
        fixed = [j for j in range(len(self.placed)) if j not in mset]
        fset = set(fixed)
        # the packer's dilation (mm): its spacing (packer_spacing), at least the requirement + its 0.1 mm mesh tolerance
        reach = (lambda nd: nd + 0.1) if tight else (lambda nd: max(nd + 0.1, packer_spacing(nd, c) * c))
        req = {(m, j): reach(self.pair_need(m, j)) for m in mov for j in list(fixed) + mov if j != m}
        d = max(req.values()) if req else reach(self.s.gap)
        # (tight: two cells less than the distance - the map only proposes positions, the exact check decides; at the
        # exact gap a map that rounds every cell up closes the room the cavity holds)
        r0 = max(1, int(math.floor(d / c)) - 2) if tight else int(math.ceil(d / c))
        disk = lambda r: (lambda a: a[:, None] ** 2 + a[None, :] ** 2 <= r * r)(np.arange(-r, r + 1))
        S_loose, S_strict = disk(r0), disk(r0 + 1)
        t = self.placed[mov[0]].template
        hv = np.asarray(t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices, float)
        P0 = self._jpoints(t)
        objs = {}

        def spin_data(R):
            P = P0 @ R.T
            pmin = P.min(0)
            ij = np.floor((P[:, :2] - pmin[:2]) / c).astype(int)
            F = np.zeros(ij.max(0) + 1, bool)
            F[ij[:, 0], ij[:, 1]] = True
            V = hv @ R.T
            return dict(R=R, P=P[np.argsort(P[:, 2], kind="stable")], pmin=pmin, F=F, vlo=V.min(0), vhi=V.max(0))
        spins = {}

        def spins_of(k):
            own = self.geo[k]["R"]
            out, seen = [], []
            for R in [own] + [S for S in Rs if np.abs(S - own).max() > 1e-6]:
                key = tuple(np.round(R, 6).ravel())
                if key not in spins:
                    spins[key] = spin_data(np.asarray(R, float))
                sd = spins[key]
                fk = (sd["F"].shape, sd["F"].tobytes(), round(float(sd["vhi"][2] - sd["vlo"][2]), 3))
                if fk in seen:
                    continue
                seen.append(fk)
                out.append(sd)
                if len(out) >= JOINT_SPINS:
                    break
            return out

        def exact_ok(m, sd, tr, put):
            """(fcl object, min margin in mm over the pairs) if copy m at (R of sd, tr) passes, else None"""
            lo, hi = sd["vlo"] + tr, sd["vhi"] + tr
            if np.any(lo < self.lim_lo - TOL) or np.any(hi > self.lim_hi + TOL):
                return None
            if tight and not any(np.all(lo >= self.geo[j]["lo"] - TOL) and np.all(hi <= self.geo[j]["hi"] + TOL)
                                 for j in fixed):
                return None                              # precise cavities: only inside another part's box
            o = fcl.CollisionObject(self.bvh(t), fcl.Transform(sd["R"], tr))
            mg = np.inf
            others = ([(j, self.geo[j]["lo"], self.geo[j]["hi"], None) for j in fixed]
                      + [(k, plo, phi, po) for k, _, _, plo, phi, po, _, _ in put])
            for j, olo, ohi, po in others:
                nd = req[(m, j)]
                bd = _box_dist(lo, hi, olo, ohi)
                if bd >= nd:
                    mg = min(mg, bd - nd)
                    continue
                if po is None:
                    if j not in objs:
                        objs[j] = self.obj(j)
                    po = objs[j]
                dd = self.dist(o, po)
                if dd < nd:
                    return None
                if bd <= 0 and j in fixed:                   # a part inside the other's solid (FCL: surfaces only)
                    tj = self.placed[j].template
                    if np.all(lo >= olo - TOL) and np.all(hi <= ohi + TOL) and tj.mesh.is_watertight:
                        v = np.asarray(t.mesh.vertices[0], float) @ sd["R"].T + tr
                        gj = self.geo[j]
                        if _inside_solid(np.asarray(tj.mesh.vertices, float), np.asarray(tj.mesh.faces), (v - gj["t"]) @ gj["R"]):
                            return None
                mg = min(mg, dd - nd)
            # P-NEST (L0): room the engine may use only where the copy can be taken out of every part around it
            # (the free map is a projection of a height band: it shows the inside of a part below a lip as free)
            near = []
            for j, olo, ohi, po in others:
                if not _boxes_overlap(lo, hi, olo, ohi):
                    continue
                if po is None:
                    if j not in objs:
                        objs[j] = self.obj(j)
                    po = objs[j]
                Rj = self.geo[j]["R"] if j in fset else next(x[1] for x in put if x[0] == j)
                near.append((po, olo, ohi, Rj, self.pair_need(m, j)))
            if near and not self._nest_free(t, sd["R"], tr, lo, hi, near):
                return None
            return o, mg

        base, fmaps = {}, {}

        def free_map(sd, z, put, strict):
            """the free anchors (cells) of spin sd with its bottom at z, the copies put already re-placed, in the
            strict (one cell wider) or the loose map; cached while no copy is put"""
            key = (round(z, 4), id(sd), strict)
            if not put and key in fmaps:
                return fmaps[key]
            F = sd["F"]
            if F.shape[0] > shape[0] or F.shape[1] > shape[1]:
                return np.zeros((0, 2), int)
            h = float(sd["vhi"][2] - sd["vlo"][2])
            bkey = (round(z, 4), round(h, 4), strict)
            if put:
                G = np.zeros(shape, bool)
                for j in fixed:
                    G.flat[self._slab(j, z, z + h, d, shape)] = True
                for _, _, tr, _, _, _, _, P in put:          # a re-placed copy: its spin's points, sorted by z
                    G.flat[self._jcells(P + tr, z, z + h, d, shape)] = True
                Od = binary_dilation(G, structure=S_strict if strict else S_loose).astype(np.float32)
            else:                                    # the dilated base map: the same for every spin of that height
                if bkey not in base:
                    G = np.zeros(shape, bool)
                    for j in fixed:
                        G.flat[self._slab(j, z, z + h, d, shape)] = True
                    base[bkey] = binary_dilation(G, structure=S_strict if strict else S_loose).astype(np.float32)
                Od = base[bkey]
            out = np.argwhere(scipy.signal.fftconvolve(Od, F[::-1, ::-1].astype(np.float32), mode="valid") < 0.5)
            if not put:
                fmaps[key] = out
            return out

        n_z = 0
        for z in zs:
            if time.time() - t0 > budget:
                break
            n_z += 1
            # every copy needs room on its own first: a height where one of them has none is skipped at once
            if any(not any(len(free_map(sd, z, [], False)) for sd in spins_of(m)) for m in mov):
                continue
            for anc in (None, (-1, -1), (1, -1), (-1, 1), (1, 1)):
                if time.time() - t0 > budget:
                    break
                put, ok_all = [], True                       # (k, R, tr, lo, hi, fcl object, margin, points)
                for m in mov:
                    ok = None
                    own = (self.geo[m]["lo"][:2] - self.lim_lo[:2]) / c
                    for sd in spins_of(m):
                        tz = z - sd["vlo"][2]
                        for strict in (True, False):
                            cand = free_map(sd, z, put, strict)
                            if not len(cand):
                                continue
                            if anc is None:
                                key = np.hypot(cand[:, 0] - own[0], cand[:, 1] - own[1])
                            else:
                                key = anc[0] * cand[:, 0] + anc[1] * cand[:, 1] + 1e-3 * anc[1] * cand[:, 0]
                            for ab in cand[np.argsort(key, kind="stable")[:JOINT_TRY]]:
                                tr = np.r_[self.lim_lo[:2] + ab * c - sd["pmin"][:2], tz]
                                res = exact_ok(m, sd, tr, put)
                                if res is not None:
                                    ok = (sd, tr) + res
                                    break
                            if ok is not None:
                                break
                        if ok is not None:
                            break
                    if ok is None:
                        ok_all = False
                        break
                    sd, tr, po, mg = ok
                    put.append((m, sd["R"], tr, sd["vlo"] + tr, sd["vhi"] + tr, po, mg, sd["P"]))
                if ok_all:
                    return (z, [(k, R, tr) for k, R, tr, *_ in put], float(min(x[6] for x in put))), n_z
        return None, n_z

    def _array_rows(self, G):
        best = 1
        for ax in (0, 1):
            v = np.sort([g["c"][ax] for g in G])
            run = 1
            for a, b in zip(v[:-1], v[1:]):
                run = run + 1 if b - a < 3.0 else 1
                best = max(best, run)
        return best

    @staticmethod
    def _components(n, edges):
        par = list(range(n))

        def f(x):
            while par[x] != x:
                par[x] = par[par[x]]; x = par[x]
            return x
        for a, b in edges:
            par[f(a)] = f(b)
        return len({f(x) for x in range(n)})

    # =========================================================================== scarcity and the floor rule
    def c_floor(self):
        s, sc_rep = self.s, self.summ.get("scarcity")
        fm = str(s.floor_mode).lower()
        fm = "always" if fm == "on" else fm
        sc = None
        if not sc_rep:
            est = self.H_used - self.lim_lo[2]
            self.add("P-FLOOR", "-", "INFO", f"used height {est:.0f} of {self.H_usable:.0f} mm usable "
                     f"(upper bound of s = {est / max(self.H_usable, 1e-6):.2f})", "-", "engine does not report scarcity")
        else:
            s_, sc, Hmin = sc_rep.get("s"), sc_rep.get("sc"), sc_rep.get("H_min_mm")
            bad = []
            if sc_rep.get("H_usable_mm") is not None and abs(float(sc_rep["H_usable_mm"]) - self.H_usable) > 0.05:
                bad.append(f"H_usable {sc_rep['H_usable_mm']} != {self.H_usable:.1f}")
            if s_ is not None and Hmin is not None and self.H_usable > 0:
                exp_s = float(Hmin) / self.H_usable
                if abs(float(s_) - exp_s) > 0.01 and abs(float(s_) - 1.0) > 1e-6:
                    bad.append(f"s {s_} != H_min / H_usable {exp_s:.3f}")
            if s_ is not None and sc is not None and abs(float(np.clip((float(s_) - 0.4) / 0.4, 0, 1)) - float(sc)) > 0.01:
                bad.append(f"sc {sc} != clip((s - 0.4) / 0.4)")
            ex_h = sc_rep.get("exact") if isinstance(sc_rep.get("exact"), dict) else {}
            sch = None
            if sc is not None and Hmin is not None:
                # USER 2026-12-07: a build below the density target at its compact height counts its height as scarce;
                # the engine's volume when it reports it (a cage counts as packed), else the audit's own
                v_h = ex_h.get("vol")
                v_h = float(v_h) if isinstance(v_h, (int, float)) else (None if any(self.is_cage) else self._req_volume())
                sch = height_scarcity(v_h, float(ex_h.get("H_min", Hmin)), float(sc), s)[0] if v_h is not None else None
                if sch is not None and sc_rep.get("sc_height") is not None and abs(float(sc_rep["sc_height"]) - sch) > 0.01:
                    bad.append(f"height scarcity {sc_rep['sc_height']} != {sch:.3f}")
                if sch is None and sc_rep.get("sc_height") is not None:
                    sch = float(sc_rep["sc_height"])                   # a cage without the engine's volume: its own
            sc_e = float(sch if sch is not None else sc) if sc is not None else None
            if sc is not None and sc_rep.get("floor_weight") is not None:
                fw = float(s.floor_weight)
                exp = {"always": fw, "off": 0.0}.get(fm, fw * max(float(sc_e), 0.05))
                if abs(float(sc_rep["floor_weight"]) - exp) > 0.01 * max(1.0, exp):
                    bad.append(f"floor weight {sc_rep['floor_weight']} != {exp:.3f} ({fm})")
            if sc is not None and Hmin is not None and sc_rep.get("allowance_mm") is not None:
                Hm, scf = float(Hmin), float(sc)
                ex_ = sc_rep.get("exact") if isinstance(sc_rep.get("exact"), dict) else {}
                Hm = float(ex_.get("H_min", Hm))
                # floor mode 'always' = floor first whatever the scarcity: no allowance (as J counts it scarce); the
                # room allowance with the height's scarcity
                she = float(sc_e)
                exp = 0.0 if (she >= 1.0 or fm == "always") else min(self.H_usable - Hm, max(10.0, 0.25 * Hm)) * (1 - she)
                exp += float(s.cs_extra_height or 0.0)
                sp = sc_rep.get("spread") if isinstance(sc_rep.get("spread"), dict) else None
                if sp and sp.get("applied") and scf < 1.0 and fm != "always":     # SPREAD: up to the target's lower end
                    # the engine's volume when it reports it (a cage counts as packed: bars and contents); else the
                    # audit's own, and none with a cage (its block is not the contents)
                    v_e = ex_.get("vol")
                    v_sp = float(v_e) if isinstance(v_e, (int, float)) else None if any(self.is_cage) else self._req_volume()
                    if v_sp is not None:
                        _, sp_allow = spread_ref(v_sp, Hm, scf, s)
                        exp = max(exp, sp_allow + float(s.cs_extra_height or 0.0))
                    else:
                        exp = max(exp, float(sc_rep["allowance_mm"]))     # not checkable: the cage's volume unknown
                if abs(float(sc_rep["allowance_mm"]) - exp) > 0.05 + 0.01 * exp:
                    bad.append(f"allowance {sc_rep['allowance_mm']} != {exp:.2f} mm")
            self.add("P-FLOOR", "-", "FAIL" if bad else "PASS",
                     f"s {s_}, sc {sc}, mode {sc_rep.get('mode', fm)}, H_min {Hmin} mm, floor weight {sc_rep.get('floor_weight')}, "
                     f"allowance {sc_rep.get('allowance_mm')} mm", "DESIGN 3.3 formulas", "; ".join(bad) or "K7 (USER 2026-10-17)")
            if Hmin is not None:
                extra = self.H_used - self.lim_lo[2] - float(Hmin)
                self.add("FLOOR", "height", "INFO", f"build {self.H_used - self.lim_lo[2]:.0f} mm vs compact {float(Hmin):.0f} mm "
                         f"({extra:+.0f} mm), allowance {sc_rep.get('allowance_mm')} mm", "relaxed builds may be taller", "")
        # unplaced parts that fit no empty box (oversize) say nothing about the volume left for the others
        short = [t for t, _ in self.unplaced if self._fits_empty(t)]
        scarce = (sc is not None and float(sc) >= 0.999) or bool(short) or fm == "always"
        why = "unplaced parts" if short else ("floor mode 'always'" if fm == "always" else
                                              (f"sc = {sc}" if sc is not None else "relaxed (no unplaced part that fits the box)"))
        self._drop_test(scarce, why)
        self._unplaced_test()

    def _aabb_free(self, size, need, others, z_below=None, step=None, z_at=None):
        """lowest box position (x, y, z) where an AABB of `size` keeps `need[j] + margin` from every other AABB and
        stays inside the clearances, on a grid; None if there is none (below z_below if given; only at bottom height
        z_at if given)"""
        step = step or max(self.pitch, 4.0)
        margin = 2.0 * self.pitch                     # beyond the voxel conservativeness of the engine
        hi = self.lim_hi - size
        if np.any(hi < self.lim_lo):
            return None
        axes = [np.arange(self.lim_lo[j], hi[j] + 1e-9, step) for j in range(3)]
        if z_below is not None:
            axes[2] = axes[2][axes[2] < z_below]
        if z_at is not None:
            z = max(float(z_at), float(self.lim_lo[2]))
            axes[2] = np.array([z]) if z <= hi[2] + 1e-9 else np.zeros(0)
        if not len(axes[2]):
            return None
        X, Y = np.meshgrid(axes[0], axes[1], indexing="ij")
        XY = np.stack([X.ravel(), Y.ravel()], 1)
        for z in axes[2]:                                      # lowest first
            lo = np.c_[XY, np.full(len(XY), z)]
            ok = np.ones(len(XY), bool)
            for (olo, ohi), nd in zip(others, need):
                d = np.linalg.norm(np.maximum(np.maximum(olo - (lo + size), lo - ohi), 0.0), axis=1)
                ok &= d >= nd + margin
                if not ok.any():
                    break
            if ok.any():
                return lo[np.argmax(ok)]
        return None

    def _fits_empty(self, t):
        """the part fits the empty usable box in at least one of its orientations (the engine's, when the template has
        them) or of the allowed candidates of the job's level - the set the engine's scarcity tests"""
        if id(t) not in self._fit:
            inner = np.array([self.box[0] - 2 * self.s.wall_xy, self.box[1] - 2 * self.s.wall_xy, self.H_usable]) + 1e-3
            hv = t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices
            Rs = [np.asarray(R, float) for R in (getattr(t, "orients", None) or [])] + \
                list(pr.allowed_candidates(t, getattr(self.s, "orient_level", "normal")))
            self._fit[id(t)] = any(np.all(np.ptp(hv @ R.T, axis=0) <= inner) for R in Rs)
        return self._fit[id(t)]

    def _drop_test(self, scarce, why):
        cand = [k for k in range(len(self.placed)) if not self.in_cage[k]]
        if len(cand) < 1:
            return self.add("FLOOR", "-", "INFO", "nothing placed", "", "")
        tops = sorted(cand, key=lambda k: -self.geo[k]["hi"][2])[:3]
        found, seen = [], set()
        dmin = max(2.0, 2 * self.pitch)
        for k in tops:
            g = self.geo[k]
            lvl = self._family_level(k)
            if lvl is not None:
                # a copy of a grouped family keeps its bottom in its level's plane (U-GROUP, L1, before P-FLOOR): the
                # whole level drops as one rigid move at the same XY, or the copy stays (as the engine's level snap)
                if frozenset(lvl) in seen:
                    continue
                seen.add(frozenset(lvl))
                d = self._vertical_drop(lvl, [j for j in range(len(self.placed)) if j not in lvl])
                if d is not None and d >= dmin:
                    found.append((k, "level", d, f"its family level ({len(lvl)} copies) {d:.1f} mm lower at the same XY "
                                                 f"passes the exact gap check"))
                    continue
                d = self._vertical_drop([k], [j for j in range(len(self.placed)) if j != k]) if len(lvl) > 1 else None
                if d is not None and d >= dmin:
                    found.append((k, "alone", d, f"same XY, {d:.1f} mm lower alone; its family level ({len(lvl)} "
                                                 f"copies) cannot drop as a whole"))
                continue
            others = [j for j in range(len(self.placed)) if j != k]
            need = [self.pair_need(k, j) for j in others]
            # 1) anywhere: an empty region the size of the part's box, clearly lower
            p = self._aabb_free(g["hi"] - g["lo"], need, [(self.geo[j]["lo"], self.geo[j]["hi"]) for j in others],
                                z_below=g["lo"][2] - 10.0)
            if p is not None:
                found.append((k, "definite", g["lo"][2] - p[2], f"its bounding box fits at z {p[2]:.0f} mm"))
                continue
            # 2) straight down at the same XY: exact gap check with FCL
            d = self._vertical_drop([k], others)
            if d is not None and d >= dmin:
                found.append((k, "exact", d, f"same XY, {d:.1f} mm lower passes the exact gap check"))
        if not found:
            self.add("FLOOR", ", ".join(self.geo[k]["name"] for k in tops), "PASS", "top parts cannot drop",
                     "no part can sit >= 2 voxels lower", why)
            return
        for k, kind, d, how in found:
            if kind == "alone":
                self.add("FLOOR", self.geo[k]["name"], "INFO", f"could drop {d:.1f} mm ({how})", "no droppable part when scarce",
                         "grouped copy: dropping it alone would break its level's plane (U-GROUP, L1, outranks P-FLOOR)")
                continue
            if not scarce:
                st = "INFO"
            else:
                st = "FAIL" if kind == "definite" else "WARN"
            name = (f"{self.placed[k].template.name}: level at {self.geo[k]['lo'][2]:.1f} mm" if kind == "level" else
                    self.geo[k]["name"])
            # floor mode 'always': the engine's settle pass kept this copy up on purpose - lowering it would have
            # raised the start, the finish or a peak of the fused area above its limit (P-JUMPS, L4, before P-FLOOR)
            st_ = self.summ.get("settle") if isinstance(self.summ.get("settle"), dict) else {}
            kept = {str(x.get("copy")): x for x in (st_.get("kept_up") or []) if isinstance(x, dict)}
            note = ""
            if st == "FAIL" and self.geo[k]["name"] in kept:
                st = "WARN"
                note = (f"; kept up by the settle pass: lowering it raised the {kept[self.geo[k]['name']].get('why')} of "
                        "the fused area above its limit (P-JUMPS, L4, outranks P-FLOOR)")
            self.add("FLOOR", name, st, f"could drop {d:.1f} mm ({how})", "no droppable part when scarce",
                     f"{'scarce' if scarce else 'relaxed: allowed'} ({why})" + ("; the packer missed free space" if st == "FAIL" else "")
                     + note + ("; U-GROUP: a level moves as a whole" if kind == "level" else ""))

    def _family_level(self, k):
        """the placements on placement k's level of its grouped family (bottoms within the band, levels), or None if
        k is no copy of a grouped family with two or more placed copies outside the cage"""
        t = self.placed[k].template
        if self.in_cage[k] or pr.part_grouping(t, self.s) != "grouped":
            return None
        ks = [j for j in self.parts if self.placed[j].template is t and not self.in_cage[j]]
        if len(ks) < 2:
            return None
        lab, _ = self.levels([self.geo[j]["lo"][2] for j in ks], self.fam_band(ks))
        return [j for j, l in zip(ks, lab) if l == lab[ks.index(k)]]

    def _vertical_drop(self, ks, others):
        """largest drop (mm, in 2 mm steps) of the placements ks as one rigid move straight down at the same XY that
        keeps every gap requirement to the others (exact FCL distances) and P-NEST (the copies can still be taken out
        of the parts around them: a drop through a lip is no drop), None if there is none"""
        G = {k: self.geo[k] for k in ks}
        z0 = min(float(g["lo"][2]) for g in G.values())
        need = {(k, j): self.pair_need(k, j) for k in ks for j in others}
        objs = {}
        for z in np.arange(self.lim_lo[2], z0 - 2.0, 2.0):
            dz = z0 - z
            ok = True
            for k, g in G.items():
                lo, hi = g["lo"] - [0, 0, dz], g["hi"] - [0, 0, dz]
                o = None
                for j in others:
                    nd = need[(k, j)]
                    if _box_dist(lo, hi, self.geo[j]["lo"], self.geo[j]["hi"]) >= nd + 0.01:
                        continue
                    if o is None:
                        o = self.obj(k, tr=g["t"] - [0, 0, dz])
                    if j not in objs:
                        objs[j] = self.obj(j)
                    if self.dist(o, objs[j]) < nd + 0.01:
                        ok = False
                        break
                if not ok:
                    break
            if ok:
                for k, g in G.items():
                    lo, hi = g["lo"] - [0, 0, dz], g["hi"] - [0, 0, dz]
                    near = [(objs[j] if j in objs else objs.setdefault(j, self.obj(j)), self.geo[j]["lo"],
                             self.geo[j]["hi"], self.geo[j]["R"], need[(k, j)])
                            for j in others if _boxes_overlap(lo, hi, self.geo[j]["lo"], self.geo[j]["hi"])]
                    if near and not self._nest_free(self.placed[k].template, g["R"], g["t"] - [0, 0, dz], lo, hi, near):
                        ok = False
                        break
            if ok:
                return float(dz)
        return None

    def relax_tol(self, t):
        """the widest orientation tolerance a relaxed search of the engine used for part t: the steps of summary
        relaxed_search (with the parts each step searched), else the stages 'previous best (relaxed d)' (older
        engines: 'greedy (relaxed d)') / 'optimizer (relaxed d)' of objective.stages; None when no relaxed search ran
        (relax_orientation off, the run-time target used up, or no part had a rejected orientation). A step given up
        (stopped_by: its decode did not end by the run-time target, its layout was dropped) searched nothing to the
        end: it does not count"""
        rs = self.summ.get("relaxed_search")
        steps = rs.get("steps") if isinstance(rs, dict) else None
        if isinstance(steps, list):
            d = [float(x["delta"]) for x in steps if isinstance(x, dict) and x.get("delta") is not None
                 and not x.get("stopped_by") and t.name in (x.get("parts") or [])]
            return max(d) if d else None
        d = []
        for st in self.stages:
            m = re.search(r"\(relaxed ([0-9.]+)\)", st)
            if m:
                d.append(float(m.group(1)))
        return max(d) if d else None

    def _unplaced_test(self):
        if not self.unplaced:
            return
        if self.s.relax_orientation and not any("relaxed" in st for st in self.stages):
            rs = self.summ.get("relaxed_search")
            gave = [x for x in (rs.get("steps") if isinstance(rs, dict) and isinstance(rs.get("steps"), list) else [])
                    if isinstance(x, dict) and x.get("stopped_by")]       # given up: its decode did not end in time
            self.add("FLOOR", "relaxed searches", "INFO", "no relaxed search ran" + (
                     f" to its end (tolerance {gave[0].get('delta')} given up: {gave[0].get('stopped_by')})" if gave else ""), "-",
                     "the engine skips them when the run-time target is used up or no part has a rejected orientation; "
                     "unplaced copies are judged with the orientations the engine searched (the locked ones)")
        seen = set()
        for t, c in self.unplaced:
            if id(t) in seen:
                continue
            seen.add(id(t))
            prio = pr.part_weights(t, self.s)
            try:
                Rs, tot, _ = self.candidates(t, prio)
            except Exception:
                Rs, tot = [np.eye(3)], np.zeros(1)
            mode = (t.rules or {}).get("orientation", "auto")
            # allowed: the locked orientations, and every one a relaxed search that ran for the part could take
            q = pr.part_quality(t, self.s)
            rt = self.relax_tol(t) if self.s.relax_orientation else None
            tol = max(orient_tol(q), rt) if rt is not None else orient_tol(q)
            how = ("relaxed searches included" if rt is not None else
                   "relax_orientation off" if not self.s.relax_orientation else "no relaxed search ran for it")
            keep = [R for R, v in sorted(zip(Rs, tot), key=lambda x: x[1]) if mode != "auto" or v <= tot.min() + tol]
            req = self.base_gap(t)
            if t.info.get("dense") and self.s.dense_gap:
                req = max(req, float(self.s.dense_gap))
            others = [(g["lo"], g["hi"]) for g in self.geo]
            need = [max(req, self.req_gap(j)) for j in range(len(self.placed))]
            hit = None
            for R in keep[:24]:
                V = np.asarray(t.mesh.vertices, float) @ R.T
                p = self._aabb_free(np.ptp(V, axis=0), need, others)
                if p is not None:
                    hit = (R, p); break
            n = sum(1 for tt, _ in self.unplaced if tt is t)
            if hit is None:
                self.add("FLOOR", f"{t.name} (x{n} unplaced)", "PASS", "no free region for its box in any allowed orientation",
                         "unplaced parts do not fit", f"orientations within {tol:.2f} of the best ({how})")
            else:
                self.add("FLOOR", f"{t.name} (x{n} unplaced)", "FAIL", f"its bounding box fits at {np.round(hit[1], 0).tolist()} mm",
                         "unplaced parts do not fit", f"the packer left out a part that fits into free space (an orientation "
                         f"within {tol:.2f} of the best; {how})")

    # =========================================================================== process
    def c_density(self):
        if not self.placed:
            return self.na("B-DENSITY", "nothing placed")
        # as SmartStream measures it (HPSS, K5): the occupied share of the build volume up to the highest part - the
        # volume of every printed solid (the cage included) over the platform area times the top of the highest part
        vol = sum(abs(float(p.template.mesh.volume)) for p in self.placed)
        X, Y = self.box[:2]
        dens = vol / (X * Y * self.H_used) if self.H_used > 0 else 0.0
        used = [p.template for k, p in enumerate(self.placed) if not self.is_cage[k]]
        dense = any(t.info.get("dense") for t in used)
        mech = any(pr.part_shares(t, self.s)["mechanical"] >= 0.5 for t in used)
        lo, hi = (0.08, 0.10) if (dense or mech) else (0.08, 0.12)
        st = "WARN" if dens > 0.20 else ("PASS" if lo <= dens <= hi else "INFO")
        self.add("B-DENSITY", "-", st, f"{100 * dens:.1f} % of the build volume up to the highest part ({self.H_used:.1f} mm; "
                 f"{100 * vol / float(np.prod(self.box)):.1f} % of the box)",
                 f"{100 * lo:.0f}-{100 * hi:.0f} % (HP56 p5" + (", p16 / p19: dense or mechanical" if dense or mech else "")
                 + "), > 20 % strongly discouraged (HP56 p16)",
                 "K5 (HPSS definition)" + ("; above 20 %" if st == "WARN" else "; outside the band: advice only (L5)" if st == "INFO" else ""))
        dn = (self.summ.get("density") or {}).get("used")
        if dn is not None and dens > 0:
            rel = abs(float(dn) - dens) / dens
            self.add("B-DENSITY", "summary", "FAIL" if rel > 0.05 else "PASS", f"engine {100 * float(dn):.2f} %, audit {100 * dens:.2f} %",
                     "equal (+-5 %)", "engine bookkeeping: density.used is not the SmartStream measure" if rel > 0.05 else "")
        A = getattr(self, "_A", None)
        if A is not None:
            nzr = np.flatnonzero(A > 1e-6)
            if len(nzr) > 5:
                k0, k1 = nzr[0], nzr[-1]
                mid = A[int(k0 + 0.2 * (k1 - k0)):int(k0 + 0.8 * (k1 - k0)) + 1] / (X * Y)
                self.add("B-DENSITY", "layers", "INFO", f"fused area per layer in the middle 60 %: {100 * mid.min():.1f}-{100 * mid.max():.1f} %",
                         "as even as possible (HP56 Fig 2d); HP gives no band", "K25")

    def c_advice(self):
        adv = self.summ.get("advice")
        used = list({id(self.placed[k].template): self.placed[k].template for k in self.parts}.values())
        if adv is None or not used:
            self.na("B-COOLING", "no advice in the summary" if adv is None else "nothing placed")
            self.na("B-PROFILE", "no advice in the summary" if adv is None else "nothing placed")
            return
        text = " ".join(adv)
        sh = {id(t): pr.part_shares(t, self.s) for t in used}
        mech = [t.name for t in used if sh[id(t)]["mechanical"] >= 0.5]
        warp = [t.name for t in used if t.info.get("warp_prone") or t.info.get("long_thin") or t.info.get("plate")]
        acc = [t.name for t in used if sh[id(t)]["accuracy"] >= 0.5 or (t.rules or {}).get("critical") or (t.rules or {}).get("holes_critical")]
        if mech and warp:
            ok = "CONFLICT cooling" in text
            self.add("B-COOLING", "-", "PASS" if ok else "FAIL", "mechanical + warpage-prone parts",
                     "CONFLICT advice: no fast cooling for warpage-prone parts", "K27; HP56 p15, p19")
        elif warp:
            self.add("B-COOLING", "-", "PASS" if "natural cooling +50" in text else "WARN", "warpage-prone parts",
                     "natural cooling +50 % (HP56 p15)", "")
        elif mech:
            self.add("B-COOLING", "-", "PASS" if "fast cooling" in text else "WARN", "mechanical parts", "fast cooling (HP56 p19-20)", "")
        else:
            self.add("B-COOLING", "-", "PASS" if "natural cooling" in text else "WARN", "look / accuracy parts", "natural cooling (HP56 p9)", "")
        self.add("B-COOLING", "extract", "PASS" if "Extract" in text else "WARN", "cooling profile advice", "'Extract' (HP56 p43)", "")
        dense = [t.name for t in used if t.info.get("dense")]
        if dense and self.material == "PA12" and not acc:
            self.add("B-PROFILE", "-", "PASS" if "Fast helps dense" in text else "WARN", "dense PA12 parts, no accuracy part",
                     "Fast profile advice (HP56 p16)", "")
        tall = [self.geo[k]["name"] for k in self.parts if "tall in Z (Balanced)" in self._wants_center(k)]
        if tall:
            ok = "Balanced profile" in text
            self.add("B-PROFILE", ", ".join(tall[:3]), "PASS" if ok else "WARN", f"{len(tall)} part(s) taller than 100 mm in Z (Balanced)",
                     "Balanced: tall parts centred (HP56 p14-15)",
                     "" if ok else "rule book advises on length > 150 mm instead of the Z height > 100 mm (UNDEFINED_TERMS)")
        thin = [t.name for t in used if t.info.get("thin_share", 0) >= 0.05]
        if thin and self.material in ("PA12", "PA12W"):
            self.add("B-PROFILE", "-", "PASS" if "Porosity on thin walls" in text else "WARN", "thin-walled parts",
                     "porosity advice (HP56 p33-34)", "")
        if mech and acc:
            self.add("B-PROFILE", "-", "PASS" if "share one profile" in text else "WARN", "mechanical + accurate parts",
                     "one profile / cooling per job (HP56 p6)", "K27")
        if not any(r["rule"] == "B-PROFILE" for r in self.rows):
            self.add("B-PROFILE", "-", "INFO", f"profile {self.profile}", "-", "no profile-specific advice expected for these parts")

    def c_cage(self):
        s = self.s
        small = [t for t in self.templates if t.info.get("volume_cm3") is not None and float(t.info["volume_cm3"]) < float(s.cage_volume)]
        cages = [k for k in range(len(self.placed)) if self.is_cage[k]]
        if not small:
            self.na("B-CAGE", f"no part below {float(s.cage_volume):g} cm3")
        for t in small:
            ks = [k for k in self.parts if self.placed[k].template is t]
            caged = sum(1 for k in ks if self.in_cage[k])
            if not s.cage_small:
                self.add("B-CAGE", t.name, "WARN", f"{len(ks)} small copies loose in the powder", "in a protection cage", "cage switched off")
            else:
                self.add("B-CAGE", t.name, "PASS" if caged == len(ks) else "FAIL", f"{caged} of {len(ks)} placed copies inside a cage",
                         "all", "" if caged == len(ks) else "a small part outside the cage")
        for k in cages:
            g = self.geo[k]
            inside = sum(1 for j in self.parts if self.in_cage[j])
            self.add("B-CAGE", g["name"], "INFO", f"cage {np.round(g['hi'] - g['lo'], 1).tolist()} mm with {inside} parts", "-", "")
        fragile = [t.name for t in self.templates if t.info.get("dims") and min(t.info["dims"]) < 3.0 and t not in small]
        if fragile:
            self.add("B-CAGE", ", ".join(fragile[:4]), "INFO", f"{len(fragile)} part(s) thinner than 3 mm, not caged (volume)", "-",
                     "HP56 p37: fragile below 3 mm")

    # =========================================================================== summary keys of the engine
    def c_summary(self):
        S = self.summ
        ob = S.get("objective")
        if not ob:
            self.add("INV-summary", "objective", "INFO", "-", "-", "engine does not report objective")
        else:
            J, terms = ob.get("J"), ob.get("terms") or {}
            neg = [k for k, v in terms.items() if v is not None and float(v) < -1e-9]
            tot = sum(float(v) for v in terms.values() if v is not None)
            bad = []
            # the engine reports J rounded to J_ROUND and every term to TERM_ROUND: half a unit of each may add up
            tol = 0.5 * J_ROUND + 0.5 * TERM_ROUND * len(terms) + 1e-9 * max(1.0, abs(tot))
            if J is not None and abs(float(J) - tot) > tol:
                bad.append(f"J {J} != sum of terms {tot:.4f} (rounding allows {tol:.4f})")
            if neg:
                bad.append("negative terms " + ", ".join(neg))
            u = terms.get("unplaced")
            if u is not None and (float(u) > 1e-9) != bool(self.unplaced):
                bad.append(f"unplaced term {u} with {len(self.unplaced)} unplaced parts")
            self.add("INV-summary", "objective", "FAIL" if bad else "PASS", f"J {J}, terms " + ", ".join(f"{k} {float(v):.3g}" for k, v in terms.items()),
                     "J = sum of terms, all >= 0", "; ".join(bad))
            self._summary_tiers(ob)
            if "quality" in terms:
                qs = 0.0
                for k in self.parts:
                    t = self.placed[k].template
                    qs += pr.part_quality(t, self.s) * pr.hp_penalty(t, self.geo[k]["R"], pr.part_weights(t, self.s))[0]
                # tiered J: terms are contributions to J (compressed by the soft cap); terms_raw holds the term as it
                # enters r, plus the J1 units of relaxed copies (J1_terms quality)
                raw, tiers = ob.get("terms_raw"), ob.get("tiers") if isinstance(ob.get("tiers"), dict) else {}
                if isinstance(raw, dict) and raw.get("quality") is not None:
                    hq = float((tiers.get("J1_terms") or {}).get("quality") or 0.0)
                    eq, how = float(raw["quality"]) - hq, "terms_raw quality without its J1 units"
                else:
                    eq, how = float(terms["quality"]), "terms quality"
                self.add("INV-summary", "objective.quality", "INFO", f"engine {eq:.3f} ({how}), audit {qs:.3f}",
                         "sum(q x hp_penalty) (fast penalties)", "")
        op = S.get("optimizer")
        if not op:
            self.add("INV-summary", "optimizer", "INFO", "-", "-", "engine does not report optimizer")
        else:
            bad = []
            Jg, Jf = op.get("J_greedy"), op.get("J_final")
            # floor mode 'always': the settle pass after the optimizers lowers every free part on purpose (the floor
            # wins, DESIGN 3.3) and may raise J; the guarantee holds up to the stage before it
            stages = [x for x in ((ob or {}).get("stages") or []) if isinstance(x, dict) and x.get("J") is not None]
            J_obj = (ob or {}).get("J")
            if self.edited:                  # edited by hand: the optimizer's guarantee is about the packed layout
                J0 = (self.edited.get("original") or {}).get("J")
                stages = [x for x in stages if x.get("stage") != "edited by hand"]
                self.add("INV-summary", "manual edits", "INFO", f"{self.edited.get('n_moves')} moves, J {J0} (packed) -> "
                         f"{J_obj} (edited)", "-", "the layout was edited by hand after packing (summary.manual_edits); "
                         "the optimizer rows judge the packed layout")
                J_obj = J0
            Jc = Jf
            if stages and stages[-1].get("stage") == "settle" and len(stages) > 1:
                Jc = stages[-2]["J"]
                if Jf is not None and float(Jf) > float(Jc) + 1e-6:
                    self.add("INV-summary", "settle", "INFO", f"J {Jc} -> {Jf} by the settle pass "
                             f"({(S.get('settle') or {}).get('moves', '?')} moves, {(S.get('settle') or {}).get('lowered_mm', '?')} mm)",
                             "floor mode 'always': the floor wins", "the settle pass ignores the thermal terms of J (P-JUMPS)")
            # fitting first (L0): every selection compares (copies unplaced, J). The final layout is at least as good
            # as the greedy one by that key - more copies placed may cost a higher J (an L1 unit), never fewer; the
            # trace entries [t, J, height, copies placed] never get worse by it. The greedy layout's copies come
            # from the trace's first entry (older engines without the count: J alone)
            tr = [x for x in (op.get("trace") or []) if isinstance(x, (list, tuple)) and len(x) > 1 and x[1] is not None]
            n_of = lambda x: int(x[3]) if len(x) > 3 and x[3] is not None else None
            n_g = n_of(tr[0]) if tr else None
            n_f = len(self.placed) - sum(1 for c in self.is_cage if c)              # copies placed (cage contents)
            when = " (before the settle pass)" if Jc != Jf else ""
            if n_g is not None and n_f < n_g:
                bad.append(f"{n_f} copies placed in the final layout, {n_g} in the greedy one")
            elif Jg is not None and Jc is not None and float(Jc) > float(Jg) + 1e-6 and (n_g is None or n_f == n_g):
                bad.append(f"J_final {Jc} > J_greedy {Jg}{when} with the same {n_f} copies placed" if n_g is not None
                           else f"J_final {Jc} > J_greedy {Jg}{when}")
            key = [((-n_of(x) if n_of(x) is not None else 0), float(x[1])) for x in tr]
            if any(b[0] > a[0] or (b[0] == a[0] and b[1] > a[1] + 1e-6) for a, b in zip(key[:-1], key[1:])):
                bad.append("the best (unplaced, J) rises in the trace")
            if J_obj is not None and Jf is not None and abs(float(J_obj) - float(Jf)) > 1e-3 * max(1.0, abs(float(Jf))):
                bad.append(f"J_final {Jf} != objective J {J_obj}" + (" of the packed layout" if self.edited else ""))
            more = (n_g is not None and n_f > n_g)
            self.add("INV-summary", "optimizer", "FAIL" if bad else "PASS",
                     f"{op.get('method')} {op.get('chains')} chains, {op.get('evaluations')} evaluations, {op.get('runtime_s')} s, "
                     f"J {Jg} -> {Jf}" + (f", copies placed {n_g} -> {n_f}" if n_g is not None else ""),
                     "(unplaced, J) of the final layout <= the greedy one's (fitting first), the trace monotone by it",
                     "; ".join(bad) or (f"{n_f - n_g} more cop{'y' if n_f - n_g == 1 else 'ies'} placed than greedy: a "
                                        f"higher J is allowed" if more and Jg is not None and Jc is not None
                                        and float(Jc) > float(Jg) + 1e-6 else ""))
        tl = S.get("templates")
        if tl is None:
            self.add("INV-summary", "templates", "INFO", "-", "-", "engine does not report templates")
        else:
            keys = {d.get("key") for d in tl if isinstance(d, dict)} | {d.get("name") for d in tl if isinstance(d, dict)}
            miss = sorted({p.template.name for p in self.placed if (getattr(p.template, "uid", "") or p.template.name) not in keys
                           and p.template.name not in keys})
            self.add("INV-summary", "templates", "FAIL" if miss else "PASS", f"{len(tl)} templates reported",
                     "every placed template (cage included)", ("missing: " + ", ".join(miss[:5])) if miss else "")
        self._summary_v4()
        ca = S.get("conflicts_applied")
        if ca is None:
            self.add("AMB", "conflicts", "INFO", "-", "-", "engine does not report conflicts_applied")
        else:
            # rule book 4: resolution {"hp": ...} only; the ids of conflicts retired with rule book 3 are unknown
            unk = [c.get("id") for c in ca if isinstance(c, dict) and c.get("id") not in CONFLICT_BY_ID]
            off = [c.get("id") for c in ca if isinstance(c, dict) and c.get("id") in CONFLICT_BY_ID
                   and (c.get("mode", "hp") != "hp" or (c.get("resolution") is not None
                                                        and c["resolution"] != CONFLICT_BY_ID[c["id"]]["resolution"].get("hp")))]
            ids = ", ".join(str(c.get("id")) for c in ca if isinstance(c, dict))
            note = "; ".join(x for x in (("unknown or retired ids: " + ", ".join(map(str, unk))) if unk else "",
                                         ("mode / resolution not the rule book's: " + ", ".join(map(str, off))) if off else "") if x)
            self.add("AMB", "conflicts", "FAIL" if unk or off else "INFO", ids or "none",
                     "ids and resolutions of knapsack_rules.CONFLICTS", note or "conflicts the engine applied")

    def _summary_tiers(self, ob):
        """INV-summary 'objective.tiers': the tiered objective (knapsack_core.objective, rule hierarchy L0 > L1 > the
        rest) J = J0 + J1 + Js - J0 = the unplaced cost per part that did not fit, J1 = the L1 units (J1_terms quality
        + group), Js = SOFT_CAP r / (SOFT_CAP + r) of the continuous terms r, below SOFT_CAP - and the bounds that make
        it a hierarchy, Js < SOFT_CAP < min L1 unit <= max L1 unit < unplaced (the engine's constants). J1's group
        units cover at least the base levels the audit counts beyond the needed ones (U-GROUP 'levels vs needed')."""
        tiers = ob.get("tiers")
        if not isinstance(tiers, dict):
            return self.add("INV-summary", "objective.tiers", "INFO", "-", "J = J0 + J1 + Js",
                            "engine reports no objective.tiers (an objective before the tiered J)")
        f = lambda k: float(tiers[k]) if tiers.get(k) is not None else None
        J = float(ob["J"]) if ob.get("J") is not None else None
        J0, J1, Js, r, cap = f("J0"), f("J1"), f("Js"), f("r"), f("soft_cap")
        c = engine_constants()
        bad, tol = [], 2.0 * J_ROUND + 1e-9
        if None in (J, J0, J1, Js):
            bad.append("tiers incomplete: " + ", ".join(k for k in ("J0", "J1", "Js") if tiers.get(k) is None))
        else:
            if abs(J - (J0 + J1 + Js)) > tol + 1e-9 * abs(J):
                bad.append(f"J {J:g} != J0 + J1 + Js = {J0 + J1 + Js:.3f}")
            if min(J0, J1, Js) < -1e-9:
                bad.append("a negative tier")
        if cap is None:
            bad.append("soft_cap missing")
        else:
            if c.get("soft_cap") is not None and abs(cap - float(c["soft_cap"])) > 1e-9:
                bad.append(f"soft_cap {cap:g} != knapsack_core.SOFT_CAP {c['soft_cap']:g}")
            if Js is not None and Js >= cap - 1e-9:
                bad.append(f"Js {Js:g} >= SOFT_CAP {cap:g}")
            if Js is not None and r is not None and r >= 0 and abs(Js - cap * r / (cap + r)) > tol:
                bad.append(f"Js {Js:g} != SOFT_CAP r / (SOFT_CAP + r) = {cap * r / (cap + r):.3f} (r {r:g})")
            sl = f("slope")
            if sl is not None and r is not None and r >= 0 and abs(sl - (cap / (cap + r)) ** 2) > 1e-5:
                bad.append(f"slope {sl:g} != (SOFT_CAP / (SOFT_CAP + r))^2")
        jt = tiers.get("J1_terms") if isinstance(tiers.get("J1_terms"), dict) else None
        if jt is not None and J1 is not None and abs(sum(float(v) for v in jt.values()) - J1) > tol * max(1, len(jt)):
            bad.append(f"J1 {J1:g} != the sum of J1_terms {sum(float(v) for v in jt.values()):.3f}")
        terms = ob.get("terms") or {}
        if J0 is not None and terms.get("unplaced") is not None and abs(float(terms["unplaced"]) - J0) > tol:
            bad.append(f"terms unplaced {terms['unplaced']} != J0 {J0:g}")
        if J0 is not None and c.get("unplaced") is not None and abs(J0 - float(c["unplaced"]) * len(self.unplaced)) > tol:
            bad.append(f"J0 {J0:g} != {float(c['unplaced']):g} x {len(self.unplaced)} unplaced parts")
        lv_unit = (c.get("l1_unit") or {}).get("level")
        if jt is not None and jt.get("group") is not None and lv_unit and self.extra_levels:
            if float(jt["group"]) < lv_unit * self.extra_levels - tol:
                bad.append(f"J1 group {float(jt['group']):g} < {lv_unit:g} x the {self.extra_levels} base level(s) beyond "
                           f"the needed ones (the audit's count): the engine charges too few levels")
        bounds = tier_bounds(c)
        off = [f"{lab} ({val})" for lab, ok, val in bounds if not ok]
        if off:
            bad.append("bounds broken: " + "; ".join(off))
        self.add("INV-summary", "objective.tiers", "FAIL" if bad else "PASS",
                 f"J {J} = J0 {J0} + J1 {J1} + Js {Js} (r {r}, soft cap {cap})"
                 + (f"; J1 {', '.join(f'{k} {float(v):g}' for k, v in jt.items())}" if jt else ""),
                 "J = J0 + J1 + Js; Js < SOFT_CAP < min L1 unit < unplaced; J1 covers the extra levels",
                 "; ".join(bad) or ("; ".join(val for _, _, val in bounds) if bounds else ""))

    def _summary_v4(self):
        """INV-summary 'v4': the HP-only rule book (no shop priority, no Z-stagger) and the relaxed-orientation list"""
        S, bad = self.summ, []
        st = S.get("settings") if isinstance(S.get("settings"), dict) else {}
        if str(st.get("rule_priority", "hp")).lower() != "hp":
            bad.append(f"rule_priority {st.get('rule_priority')} (v4: HP documents only)")
        if float(st.get("zstagger_mm") or 0.0) != 0.0:
            bad.append(f"zstagger_mm {st.get('zstagger_mm')} (v4: no Z-stagger)")
        if S.get("stagger") is not None:
            bad.append("summary stagger is set (v4 has no Z-stagger pass)")
        rel = S.get("relaxed_orientation")
        names = {t.name for t in self.templates} | {p.template.name for p in self.placed}
        if rel is not None:
            if not isinstance(rel, (list, tuple)):
                bad.append(f"relaxed_orientation {type(rel).__name__}, not a list")
            else:
                unk = [n for n in rel if n not in names]
                if unk:
                    bad.append("relaxed_orientation names unknown parts: " + ", ".join(map(str, unk[:4])))
                if rel and not self.s.relax_orientation:
                    bad.append("relaxed_orientation is not empty with relax_orientation off")
        self.add("INV-summary", "v4", "FAIL" if bad else "PASS",
                 f"rule_priority {st.get('rule_priority', '-')}, zstagger_mm {st.get('zstagger_mm', '-')}, stagger "
                 f"{S.get('stagger')}, relaxed_orientation {rel if rel is not None else '-'}, run_time {st.get('run_time', '-')}",
                 "hp, 0, None; relaxed parts are parts of the job", "; ".join(bad) or ("relaxed: " + ", ".join(rel) if rel else ""))
