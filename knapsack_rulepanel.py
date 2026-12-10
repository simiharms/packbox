"""
knapsack_rulepanel - the rule-book side panel of the part dialog (knapsack 7, spec 3.4) and the expected surface
quality per side of a part (spec 6.5). The operator sets a part's tilt with the rings; the panel says, live, which
orientation rules of the rule book that tilt meets, where each rule comes from (HP, an HP partner, the owner or a
knapsack default), what to change, and which faces each rule concerns. Nothing here packs: the panel reads the part's
analysis (t.info), hp_penalty, issue_map and the packer's turns about Z (v7_turns, v7_order).

  panel(t, R, settings, full)       the JSON of GET /api/part/<uid>/rulebook (knapsack_app._part_rulebook)
  CHECKS                            one entry per rule: applies, measure, green, red, spin, needs_full, highlight
  context(t, R, settings, full)     the per-request data the checks share (built once, parts of it on demand)
  fits_any(t, R, settings)          does the part fit the build box in any of its turns about Z at this tilt
  rule_faces(t, R, rule_id, ctx)    the faces a rule concerns: the panel's highlight, the reports' marks
  face_grades, surface_sides        the expected surface quality per face and per CAD side (the reports)

Status of a rule (spec 3.4), in this order: green when the value meets the audit's PASS limit (knapsack_audit, the
same numbers, so the panel and the audit never disagree on green); red when the value is beyond the red limit and the
rule weighs at least 0.5 for this part (the audit's weight gate); yellow otherwise. The red limits are knapsack
defaults (PB), not HP numbers. One exception to "the audit's PASS": O-HEIGHT. The panel compares the height with the
lowest the part can lie (the rule book's candidate orientations, spec 3.4), so it tells the operator when a tilt
stands the part taller than needed; the audit of knapsack 7 compares a placed copy with the part's own turns about Z,
which all have one height, and so passes every tilt. Rules that change with a turn about Z (O-LONGY, O-TIGER and, for
a small plate, the "on its side along Y" half of O-WARP) are judged at the packer's first turn - the first pose of
v7_order that fits the box - and carry spin "turn": the packer may still choose another turn, and the reports show
the final one.

R is the operator's rotation (rules 'R', part (CAD) frame -> build frame). Tilts are reported with knapsack_v7.tilt_of.
Face selections and masks are in the face order of the part's mesh (= /api/part/<uid>/mesh.glb). With full=False (sent
while the rings are dragged) the slow parts are left out: O-XSEC and, above RAMP_FULL_FACES faces, O-RAMP (both then
"pending"), the issue mask and every face selection (the client keeps those of the last full answer).
"""
from __future__ import annotations

import base64, copy, math, re, time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Callable

import numpy as np

import knapsack_core as pc
import knapsack_rules as rb
import knapsack_v7 as v7

RAMP_FULL_FACES = 50_000          # full=False leaves O-RAMP out above this many faces (its slices cost 30-300 ms)
RED_WEIGHT = 0.5                  # a rule turns red only when it weighs this much for the part (audit judge)
HEIGHT_SLACK = 0.05               # O-HEIGHT is green up to this much (of the part's length) above the lowest it can lie
HEADLINE_SHARE = 0.10             # surface_sides: the worst grade covering this share of a side is its headline
STATUS_RANK = {"red": 0, "yellow": 1, "green": 2, None: 3}
TURN_NOTE = "the packer may choose another turn about Z; the reports show the final one"
RED_SOURCE = "knapsack default (PB): HP gives no number for the red limit"
PENDING_TEXT = "…"
NO_FACES = "no faces to show at this tilt"            # a condition rule whose measure is 0 (it is then green)
NO_FACES_FOUND = "the faces of this rule could not be found on the mesh"


# ============================================================================ small helpers
def _pct(v, d=1):
    return f"{100.0 * float(v):.{d}f} %"


def _from_vertical(v):
    """angle (deg) of an axis to the vertical, 0 = vertical (knapsack_audit._from_vertical)"""
    v = np.asarray(v, float)
    return math.degrees(math.acos(min(1.0, abs(float(v[2])) / (float(np.linalg.norm(v)) + 1e-12))))


def bits_b64(sel):
    """a per-face selection as base64 of np.packbits(bitorder 'little'): face i is bit i % 8 of byte i // 8"""
    return base64.b64encode(np.packbits(np.asarray(sel, bool), bitorder="little").tobytes()).decode("ascii")


def bits_decode(text, n):
    """the per-face selection of bits_b64 (n faces)"""
    raw = np.frombuffer(base64.b64decode(text), np.uint8)
    return np.unpackbits(raw, bitorder="little", count=int(n)).astype(bool)


def mask_b64(mask):
    """the issue mask (uint16 per face, bit i = knapsack_rules.ISSUES[i]) as base64 of little-endian uint16, as
    knapsack_app.mask_b64"""
    return base64.b64encode(np.ascontiguousarray(mask, dtype="<u2").tobytes()).decode("ascii")


# ---- sources: the kind chip and the short form of the panel rows
_HP_DOCS = ("HP56", "HP17", "HPDG", "HPSS", "HP1200")
_PARTNER_DOCS = ("RM", "FAM-TPU")


def source_kind(src):
    """'HP', 'HP partner', 'owner' (USER ...) or 'knapsack default' (PB ...), from the prefix of a rule source"""
    head = str(src).split(" ")[0].rstrip(":,;")
    if head in _HP_DOCS:
        return "HP"
    if head in _PARTNER_DOCS:
        return "HP partner"
    if head == "USER":
        return "owner"
    if head == "PB":
        return "knapsack default"
    return "HP" if head.startswith("HP") else "other"


_SHORT_RE = re.compile(r"^(\S+)(?:\s+(p\d+(?:[-/]\d+)?|ch\. ?\d+|\d{4}-\d{2}-\d{2}))?")


def source_short(src):
    """a rule source shortened to the document and the page: 'HP56 p14 (...)' -> 'HP56 p14', 'PB (...)' -> 'PB'"""
    m = _SHORT_RE.match(str(src).strip())
    if not m:
        return str(src)
    return m.group(1).rstrip(":,;") + (f" {m.group(2)}" if m.group(2) else "")


def _rule(rid):
    return rb.RULE_BY_ID.get(rid, {})


def _unit(v):
    """a direction for the JSON: 6 decimals, no negative zero"""
    return [round(float(x), 6) + 0.0 for x in v]


# ============================================================================ settings and the request context
def settings_of(settings=None):
    """the build settings the panel judges with: knapsack_core.Settings from a Settings object, a dict (the app's
    gatherSettings) or None (the defaults), with knapsack 7's pinned values (knapsack_v7.pin_settings) set on a copy -
    the packer runs with them on every path"""
    if isinstance(settings, dict):
        s = pc.Settings.from_dict(settings)
    elif settings is None:
        s = pc.Settings()
    else:
        s = copy.copy(settings)
    return v7.pin_settings(s)


def room_mm(s):
    """the usable box (x, y, z) of the packer's fit test (Packer._fits)"""
    box = [float(x) for x in s.box]
    return np.array([box[0] - 2 * float(s.wall_xy), box[1] - 2 * float(s.wall_xy),
                     box[2] - float(s.wall_z) - float(s.wall_top)])


class Ctx(SimpleNamespace):
    """the data of one panel request (spec 3.4: t, R, info, prio, terms, material, th_up / th_dn, mesh arrays). Parts
    that cost something are made on first use (_LAZY): the terms (hp_penalty), the issue map, the turns about Z and
    the face heights."""

    def __getattr__(self, name):
        fn = _LAZY.get(name)
        if fn is None:
            raise AttributeError(name)
        value = fn(self)
        setattr(self, name, value)
        return value


def _rotation(R):
    """R projected to the nearest rotation; None is the part as imported (the identity); ValueError for anything that
    is not a finite 3 x 3 matrix, a mirror image or a degenerate matrix"""
    return np.eye(3) if R is None else rb.nearest_rotation(R)


def context(t, R, settings=None, full=True):
    """the context of a request for part t in the operator's rotation R (projected to the nearest rotation; None = as
    imported; ValueError for a mirror image or a non-finite matrix). settings: as settings_of. full=False: no O-XSEC
    and, above RAMP_FULL_FACES faces, no O-RAMP in the terms. t's analysis (t.info) is used as it is: the app rates a
    clone reclassified for the request's thresholds (knapsack_app.rate_part); analyze runs only when t has none."""
    s = settings_of(settings)
    R = _rotation(R)
    if not getattr(t, "info", None):
        rb.analyze(t, s)
    prio = rb.part_weights(t, s)
    m = t.mesh
    nf = int(len(m.faces))
    a = np.asarray(m.area_faces, float)
    n = np.asarray(m.face_normals, float)
    nz = n @ R[2]
    ang = np.degrees(np.arccos(np.clip(np.abs(nz), 0.0, 1.0)))       # the surface's angle to the XY plane
    z = np.asarray(m.vertices, float) @ R[2]
    zmin, zmax = float(z.min()), float(z.max())
    H = max(zmax - zmin, 1e-9)
    th_up, th_dn = prio["_stair"]
    return Ctx(t=t, R=R, s=s, full=bool(full), info=t.info, prio=prio, material=prio["_material"], th_up=th_up,
               th_dn=th_dn, level=str(getattr(s, "orient_level", "normal") or "normal"), nf=nf, a=a, A=float(a.sum()) or 1.0,
               n=n, nz=nz, ang=ang, up=nz > 1e-9, down=nz < -1e-9, z=z, zmin=zmin, zmax=zmax, H=H, band=rb.end_band(H),
               ramp_on=bool(full or nf <= RAMP_FULL_FACES), t0=time.perf_counter())


def _lazy_terms(ctx):
    prio = ctx.prio if ctx.ramp_on else dict(ctx.prio, ramp=0.0)
    pen, terms = rb.hp_penalty(ctx.t, ctx.R, prio, with_xsec=ctx.full)
    ctx.penalty = float(pen)
    return terms


def _lazy_penalty(ctx):
    _ = ctx.terms
    return ctx.penalty


def _lazy_im(ctx):
    return rb.issue_map(ctx.t, ctx.R, ctx.s, ctx.prio)


def _lazy_mask(ctx):
    return ctx.im["mask"]


def _lazy_zf(ctx):
    """(lowest, highest) z of every face at R"""
    zf = ctx.z[ctx.t.mesh.faces]
    return zf.min(1), zf.max(1)


def _lazy_groups(ctx):
    """(lowest, highest) z of every face's planar group at R (as issue_map and hp_penalty: a flat face counts whole)"""
    order, starts, grp = rb._planar_groups(ctx.t)
    lo, hi = ctx.zf
    return np.minimum.reduceat(lo[order], starts)[grp], np.maximum.reduceat(hi[order], starts)[grp]


_LAZY = dict(terms=_lazy_terms, penalty=_lazy_penalty, im=_lazy_im, mask=_lazy_mask, zf=_lazy_zf,
             groups=_lazy_groups)


# ============================================================================ turns about Z and the box
def _spin_weights(ctx):
    """the weights v7_order gives O-LONGY and O-TIGER for this part (0 when the term does not count)"""
    info, prio = ctx.info, ctx.prio
    w_long = float(prio.get("longy", 0.0)) if (info.get("long_thin") or (info.get("plate") and info.get("big"))) else 0.0
    w_tiger = float(prio.get("tiger", 0.0)) if prio.get("_material") in ("PA12S", "PA12W") else 0.0
    return w_long, w_tiger


def spin_terms(ctx, P):
    """the hp_penalty terms that change with a turn about Z, at pose P (a turn of R about Z): longy, tiger and warp,
    computed as hp_penalty computes them (rounded to 3 decimals) without its other terms. The panel's fast turn
    order (full=False) and the turn rules use them; test_rulepanel checks them against hp_penalty."""
    info, prio = ctx.info, ctx.prio
    P = np.asarray(P, float)
    out = dict(longy=0.0, tiger=0.0, warp=0.0)
    if info.get("plate"):
        phi = rb._tilt_from((P @ np.array(info["_thin_axis"]))[2])
        flat_pen = math.sin(math.radians(phi))
        if info.get("length", 0) > prio.get("_big_mm", 200.0):
            out["warp"] = flat_pen
        else:
            la = P @ np.array(info["_long_axis"])
            out["warp"] = min(flat_pen, math.cos(math.radians(phi)) + (1.0 - abs(la[1])) * 0.5 + abs(la[2]) * 0.5)
    if info.get("long_thin") or (info.get("plate") and info.get("big")):
        lv = P @ np.array(info["_long_axis"])
        if math.hypot(lv[0], lv[1]) > 1e-6:
            out["longy"] = float(abs(lv[0]))
    if ctx.material in ("PA12S", "PA12W"):
        ny = np.abs(ctx.n @ P[1])
        out["tiger"] = float(ctx.a[(ny > 0.9) & rb._above(ctx.ang, 60.0)].sum() / ctx.A)
    return {k: round(float(v), 3) for k, v in out.items()}


def _turn_raw(P, R):
    """the turn about Z (deg) that takes the operator's heading R to pose P, exactly as knapsack_rules.v7_order
    computes it: the operator's own heading can come out as 360.0 instead of 0.0 when rounding noise puts the angle a
    hair below 0. _fast_order must sort as v7_order does, noise included; change the two together."""
    S = np.asarray(P, float) @ np.asarray(R, float).T
    return math.degrees(math.atan2(S[1, 0], S[0, 0])) % 360.0


def _turn_deg(P, R):
    """the turn about Z (deg, 0 <= a < 360) that takes the operator's heading R to pose P, for display: the
    operator's own heading is 0, never 360"""
    a = _turn_raw(P, R)
    return 0.0 if a > 360.0 - 1e-6 else a


def _fast_order(ctx, poses, ext):
    """v7_order's order (footprint to 2 decimals, the spin terms to 2 decimals, the operator's quarter turns first,
    the angle) from the closed-form spin terms: no hp_penalty per pose. Used while dragging (full=False); full=True
    calls knapsack_rules.v7_order itself, and test_rulepanel checks that both put the same pose first."""
    w_long, w_tiger = _spin_weights(ctx)
    foot = [float(e[0] * e[1]) for e in ext]
    f0 = max(min(foot), 1e-12)
    ang = [_turn_raw(P, ctx.R) for P in poses]
    quarter = [min(abs((x - q + 180.0) % 360.0 - 180.0) for q in rb.V7_QUARTERS) < 1e-6 for x in ang]
    spin = [0.0] * len(poses)
    if w_long > 0 or w_tiger > 0:
        for i, P in enumerate(poses):
            tm = spin_terms(ctx, P)
            spin[i] = w_long * tm["longy"] + w_tiger * tm["tiger"]
    return sorted(range(len(poses)), key=lambda i: (round(foot[i] / f0, 2), round(spin[i], 2), not quarter[i],
                                                     round(ang[i], 6)))


class _Points:
    """a stand-in for a template's mesh in v7_turns: its vertices and its convex hull are the given points"""

    def __init__(self, pts):
        self.vertices = pts
        self.convex_hull = self


def _outline(ctx):
    """(the points of the part's hull whose view from above (at the tilt R) lies on the 2-D hull, the height of the
    tilted part): every box and footprint of a turn about Z is decided by these points"""
    hv = rb._hull_points(ctx.t)
    Q = hv @ ctx.R.T
    try:
        from scipy.spatial import ConvexHull
        idx = ConvexHull(Q[:, :2]).vertices
    except Exception:                                    # a flat or degenerate view: every point
        idx = np.arange(len(hv))
    return hv[idx], float(np.ptp(Q[:, 2]))


def turns_of(ctx):
    """v7_turns at the operator's tilt. full=True: v7_turns itself on the template (the packer's exact set). While
    dragging (full=False): v7_turns of the points of _outline only - the 2-D hull decides the smallest-footprint
    heading and every footprint, so the set is the same (test_rulepanel checks it) at a fraction of the cost on a
    smooth mesh whose every vertex lies on its hull"""
    if ctx.full:
        return rb.v7_turns(ctx.t, ctx.R, ctx.level)
    pts, _ = ctx.outline
    return rb.v7_turns(SimpleNamespace(mesh=_Points(pts)), ctx.R, ctx.level)


def _lazy_turns(ctx):
    """the packer's turns about Z at the operator's tilt R: v7_turns (the set), its order (v7_order; the closed-form
    order while dragging), each pose's box and whether it fits the usable box (the Packer._fits test), and P0, the
    first pose in that order that fits (the first one when none fits): the pose the turn rules are judged at"""
    t, R = ctx.t, ctx.R
    poses = turns_of(ctx)
    pts, zext = ctx.outline
    Q = pts @ R.T                                        # the tilted part's outline; a pose turns it about Z
    ext = []
    for P in poses:
        S = P @ R.T
        x = S[0, 0] * Q[:, 0] + S[0, 1] * Q[:, 1]
        y = S[1, 0] * Q[:, 0] + S[1, 1] * Q[:, 1]
        ext.append(np.array([np.ptp(x), np.ptp(y), zext]))
    if ctx.full:
        ordered = rb.v7_order(t, poses, ctx.prio, B=R)
        idx = []
        for X in ordered:
            idx.append(int(np.argmin([np.abs(X - P).max() for P in poses])))
    else:
        idx = _fast_order(ctx, poses, ext)
    room = room_mm(ctx.s)
    fit = [bool(np.all(e <= room + 1e-3)) for e in ext]
    first = next((i for i in idx if fit[i]), None)
    k0 = idx[0] if first is None else first
    return SimpleNamespace(poses=poses, order=idx, ext=ext, fit=fit, room=room, any_fit=first is not None, k0=k0,
                           P0=poses[k0], spin0=spin_terms(ctx, poses[k0]))


_LAZY.update(turns=_lazy_turns, outline=_outline)


def _same(ctx, R):
    return ctx is not None and float(np.abs(np.asarray(ctx.R) - _rotation(R)).max()) <= 1e-9


def _grid_fits(ext, s):
    """can a part of size ext (x, y, z mm) be placed on the packer's voxel grid (Packer.__init__, Packer.kernel)? The
    grid has floor(box / pitch) cells per axis, each wall takes ceil(wall / pitch) of them, and the part takes
    floor(size / pitch) + 1. So the packer needs up to about a grid step more room than the millimetre test of
    Packer._fits, per wall and for the part."""
    p = pc.grid_pitch(s)
    box = np.array([float(x) for x in s.box])
    walls = np.array([2 * math.ceil(float(s.wall_xy) / p), 2 * math.ceil(float(s.wall_xy) / p),
                      math.ceil(float(s.wall_z) / p) + math.ceil(float(s.wall_top) / p)])
    cells = np.floor(box / p) - walls
    return bool(np.all(np.floor(np.asarray(ext, float) / p) + 1 <= cells))


def fits_any(t, R, settings=None, ctx=None):
    """does part t at the operator's tilt R fit the usable box (box minus the walls, as Packer._fits) in any of its
    turns about Z (v7_turns at the settings' orient_level)? {any_turn, tight, best_turn_deg (the turn about Z of the
    packer's first pose that fits, else of the pose that misses least; 0 <= a < 360), need_mm (that pose's x, y, z
    size), room_mm, text}. any_turn is the packer's own millimetre test, which decides the poses it tries. tight: the
    part passes that test, but in no turn the packer's voxel grid (_grid_fits), which needs up to a few millimetres
    more; such a part may stay unplaced, and text says so. text is empty when the part fits with room to spare.
    ctx: a context of the same R to reuse."""
    if not _same(ctx, R):
        ctx = context(t, R, settings if settings is not None else (ctx.s if ctx is not None else None), full=False)
    tr = ctx.turns
    if tr.any_fit:
        k = tr.k0
    else:                                                # the pose that misses the box by the least
        k = min(range(len(tr.poses)), key=lambda i: (float(np.max(tr.ext[i] - tr.room)), tr.order.index(i)))
    e = tr.ext[k]
    text = ""
    if not tr.any_fit:
        d = int(np.argmax(e - tr.room))
        text = f"does not fit the box in any turn about Z ({e[d]:.0f} > {tr.room[d]:.0f} mm)"
    tight = bool(tr.any_fit) and not any(_grid_fits(tr.ext[i], ctx.s) for i in range(len(tr.poses)) if tr.fit[i])
    if tight:
        text = (f"fits the box only just in every turn about Z: the packer works on a {pc.grid_pitch(ctx.s):.1f} mm "
                "grid and may leave it unplaced")
    turn = round(_turn_deg(tr.poses[k], ctx.R), 1)
    return dict(any_turn=bool(tr.any_fit), tight=tight, best_turn_deg=0.0 if turn >= 360.0 else turn,
                need_mm=[round(float(x), 1) for x in e], room_mm=[round(float(x), 1) for x in tr.room], text=text)


# ============================================================================ face selections (rule_faces)
def _cache(t):
    """the part-frame face selections of a template (they depend on the mesh and the axes of its analysis only)"""
    info = t.info or {}
    axes = tuple(np.round(np.asarray(info.get(k) if info.get(k) is not None else 0.0, float).ravel(), 9).tolist()
                 for k in ("_obb_axes", "_long_axis", "_mid_axis", "_thin_axis", "_rib_up"))
    key = (id(t.mesh), len(t.mesh.faces), len(t.mesh.vertices), axes, info.get("length"))
    c = getattr(t, "_rp_faces", None)
    if c is None or c.get("_key") != key:
        c = {"_key": key}
        t._rp_faces = c
    return c


def _mask_bit(ctx, key):
    return ((ctx.mask >> np.uint16(rb.ISSUE_BIT[key])) & 1).astype(bool)


def _counted(ctx):
    """the near-horizontal faces hp_penalty's top / first / last / bleed terms count: weight 1 below 2 deg, fading to
    0 at the up-facing stair limit. Below the limit by more than the engine's angle tolerance, as the issue map's
    stair bit: a face tilted exactly to the limit counts nothing, and the rounding of R must not select it (a PA12FR
    top tilted 25 deg would otherwise be a material face, and get the material grade, by noise)."""
    return rb._below(ctx.ang, ctx.th_up)


def _plate_faces(ctx):
    """the two big faces of a plate: the planar facets (>= 3 % of the area, as analyze's _planes) whose normal lies
    within 10 deg of +-the thin axis; without such a facet the faces themselves within 10 deg"""
    c = _cache(ctx.t)
    if "plate" not in c:
        m, th = ctx.t.mesh, np.asarray(ctx.info["_thin_axis"], float)
        sel = np.zeros(ctx.nf, bool)
        cos10 = math.cos(math.radians(10.0))
        try:
            for f, fn, fa in zip(m.facets, m.facets_normal, m.facets_area):
                if fa >= 0.03 * ctx.A and abs(float(np.asarray(fn) @ th)) > cos10:
                    sel[np.asarray(f, int)] = True
        except Exception:
            pass
        if not sel.any():
            sel = np.abs(ctx.n @ th) > cos10
        c["plate"] = sel
    return c["plate"]


def _components(mesh, sel):
    """connected groups (face adjacency) of the selected faces, as arrays of face ids"""
    import trimesh
    idx = np.flatnonzero(sel)
    if not len(idx):
        return []
    adj = np.asarray(mesh.face_adjacency)
    adj = adj[sel[adj[:, 0]] & sel[adj[:, 1]]] if len(adj) else adj.reshape(0, 2)
    return [np.asarray(g, int) for g in trimesh.graph.connected_components(adj, nodes=idx, min_len=1)]


def _long_sides(ctx):
    """the long sides of a thin & long part: faces parallel to the long axis (|n . long| < sin 10 deg), split by the
    side they face (+-middle axis, +-thin axis) and, per side, the largest connected group by area"""
    c = _cache(ctx.t)
    if "long" not in c:
        info, m = ctx.info, ctx.t.mesh
        la = np.asarray(info["_long_axis"], float)
        lat = np.abs(ctx.n @ la) < math.sin(math.radians(10.0))
        dirs = np.array([info["_mid_axis"], -np.asarray(info["_mid_axis"]), info["_thin_axis"],
                         -np.asarray(info["_thin_axis"])], float)
        side = np.argmax(ctx.n @ dirs.T, axis=1)
        sel = np.zeros(ctx.nf, bool)
        for k in range(4):
            groups = _components(m, lat & (side == k))
            if groups:
                g = max(groups, key=lambda f: float(ctx.a[f].sum()))
                sel[g] = True
        if not sel.any():
            sel = lat
        c["long"] = sel
    return c["long"]


def _rib_face(ctx):
    c = _cache(ctx.t)
    if "ribs" not in c:
        c["ribs"] = ctx.n @ np.asarray(ctx.info["_rib_up"], float) > math.cos(math.radians(5.0))
    return c["ribs"]


def _inner_shells(ctx):
    """the faces of the closed inner shells (enclosed cavities): connected bodies that are closed and have a negative
    signed volume, as knapsack_rules._enclosed_cavities counts them"""
    c = _cache(ctx.t)
    if "hollow" not in c:
        m = ctx.t.mesh
        sel = np.zeros(ctx.nf, bool)
        groups = _components(m, np.ones(ctx.nf, bool))
        if len(groups) > 1:
            T = np.asarray(m.triangles, float)
            vol6 = np.einsum("ij,ij->i", T[:, 0], np.cross(T[:, 1], T[:, 2]))
            es = np.asarray(m.edges_sorted).reshape(-1, 3, 2)
            for g in groups:
                if vol6[g].sum() / 6.0 >= -1e-6:
                    continue
                _, cnt = np.unique(es[g].reshape(-1, 2), axis=0, return_counts=True)
                if np.all(cnt == 2):                      # closed
                    sel[g] = True
        c["hollow"] = sel
    return c["hollow"]


def _dense_axis(ctx):
    """the part's box axis closest to the vertical at R (index, the axis turned to point up at R)"""
    axes = np.asarray(ctx.info["_obb_axes"], float)
    cz = axes @ ctx.R[2]
    k = int(np.argmax(np.abs(cz)))
    return k, axes[k] * (1.0 if cz[k] >= 0 else -1.0)


def _dense_faces(ctx):
    k, ax = _dense_axis(ctx)
    c = _cache(ctx.t)
    if ("dense", k) not in c:
        c[("dense", k)] = np.abs(ctx.n @ ax) > math.cos(math.radians(10.0))
    return c[("dense", k)]


def _xsec_slab(ctx):
    """(faces crossing the 2 mm slab around the part's largest fused area, the slab's heights above its lowest point):
    the area profile as knapsack_rules.xsec_term slices it"""
    from knapsack_geom import area_profile
    lo, hi = ctx.zf
    step = max(1.0, ctx.H / 100.0)
    try:
        A = area_profile(ctx.t.mesh, ctx.R, step, rb.XSEC_OFFSET)
        k = int(np.argmax(A)) if len(A) else 0
    except Exception:
        k = 0
    zpk = (k + 0.5) * step + rb.XSEC_OFFSET
    z0, z1 = zpk - 1.0, zpk + 1.0
    return (lo - ctx.zmin <= z1) & (hi - ctx.zmin >= z0), [round(max(z0, 0.0), 2), round(min(z1, ctx.H), 2)]


_LAZY["slab"] = _xsec_slab


def _sel_xsec(ctx):
    return ctx.slab[0]


def _sel_ends(ctx, band):
    """the faces at the part's two ends at R: at each end the faces that lie wholly within band mm of it (a cup
    standing upright: its bottom disc and its rim, not the wall whose triangles span the whole height); an end without
    such a face (the part starts or ends on an edge or a corner) gets the faces that reach into its band instead"""
    lo, hi = ctx.zf
    bottom = hi <= ctx.zmin + band
    if not bottom.any():
        bottom = lo <= ctx.zmin + band
    top = lo >= ctx.zmax - band
    if not top.any():
        top = hi >= ctx.zmax - band
    return bottom | top


def _sel_height(ctx):
    return _sel_ends(ctx, 1.0)


def _sel_ramp(ctx):
    return _sel_ends(ctx, ctx.band)


def _sel_first(ctx):
    """the faces of the first term: near-horizontal, facing down, their planar face reaching into the first band"""
    gmin, _ = ctx.groups
    return ctx.down & _counted(ctx) & (gmin <= ctx.zmin + ctx.band)


def _sel_last(ctx):
    gmax = ctx.groups[1]
    return ctx.up & _counted(ctx) & (gmax >= ctx.zmax - ctx.band)


def _sel_bleed(ctx):
    """the faces of the bleed term: near-horizontal, facing down, their planar face wholly above the first band"""
    gmin, _ = ctx.groups
    return ctx.down & _counted(ctx) & (gmin > ctx.zmin + ctx.band)


def _sel_tiger(ctx, P=None):
    """faces facing the front or the rear (+-Y) in pose P (default R), as the audit's O-TIGER measures them; the panel
    asks at the packer's first turn"""
    P = ctx.R if P is None else P
    return (np.abs(ctx.n @ np.asarray(P, float)[1]) > 0.9) & (np.abs(ctx.nz) < 0.5)


def matsurf_faces(ctx):
    """the faces of the material's surface rule O-MATSURF at R (spec 3.4 / 6.5), the faces its measure counts: PA12W
    down & flat and TPU every horizontal face (within 5 deg of horizontal, hp_penalty's matsurf term); PA12FR the
    up-facing faces flatter than the stair limit (its measure is hp_penalty's top term, so a flat top tilted 12 deg
    still counts and still shows); none for other materials"""
    flat5 = rb._below(ctx.ang, 5.0)
    if ctx.material == "PA12W":
        return ctx.down & flat5
    if ctx.material == "PA12FR":
        return ctx.up & _counted(ctx)
    if ctx.material == "TPU":
        return flat5
    return np.zeros(ctx.nf, bool)


def _thin_regions(ctx):
    """the faces of the part's thin regions (analyze's _thin_faces: fine details and thin walls), the faces O-SMALL
    weighs by their height. Not cached: they change with the thin-wall setting, not with the mesh."""
    sel = np.zeros(ctx.nf, bool)
    tf = ctx.info.get("_thin_faces")
    if tf is not None and len(tf):
        sel[np.asarray(tf, int)] = True
    return sel


def _sel_thinwall(ctx):
    """the faces O-THINWALL's measure counts: thin regions standing within 15 deg of vertical. The issue map's
    thinwall bit leaves out a plate's own big faces; the measure (the audit's) does not, so a thin plate on its edge is
    red and these are the faces that make it so."""
    return _thin_regions(ctx) & (np.abs(ctx.nz) < math.sin(math.radians(15.0)))


def _hole_faces(ctx):
    """the faces of the part's holes and cylinders (knapsack_rules.cylinder_patches, the patches behind the issue
    map's hole bit) at any tilt: O-HOLES judges their axes. Empty when the mesh shows no cylindrical patch (the axes
    of a STEP part come from its CAD faces)."""
    c = _cache(ctx.t)
    if "holes" not in c:
        sel = np.zeros(ctx.nf, bool)
        for _, f, _ in rb.cylinder_patches(ctx.t):
            sel[np.asarray(f, int)] = True
        c["holes"] = sel
    return c["holes"]


FACE_SELECT = {
    "O-STAIR": lambda c: _mask_bit(c, "stair"),
    "O-CAPIL": lambda c: c.up & _counted(c),             # the top term's faces (the capil bit: below 2 deg only)
    "O-FIRST": _sel_first,
    "O-LAST": _sel_last,
    "O-BLEED": _sel_bleed,
    "O-XSEC": _sel_xsec,
    "O-HEIGHT": _sel_height,
    "O-RAMP": _sel_ramp,
    "O-WARP": _plate_faces,
    "O-LONG": _long_sides,
    "O-LONGY": _long_sides,
    "O-HOLES": _hole_faces,                              # the issue map's hole bit: only above 15 deg (the rule is
    "O-SMALL": _thin_regions,                            #   yellow from 10); its smallup bit: only faces facing up
    "O-THINWALL": _sel_thinwall,
    "O-RIBS": _rib_face,
    "O-HOLLOW": _inner_shells,
    "O-DENSE": _dense_faces,
    "O-TIGER": _sel_tiger,
    "O-MATSURF": matsurf_faces,
}
# selections that depend only on the mesh and its analysis (part frame): the same at any R (O-DENSE: per box axis)
PART_FRAME = ("O-WARP", "O-LONG", "O-LONGY", "O-HOLES", "O-SMALL", "O-RIBS", "O-HOLLOW", "O-DENSE")
# the panel shows a turn rule's faces where it judges the rule: at the packer's first turn (rule_faces: at R itself)
PANEL_SELECT = dict(FACE_SELECT, **{"O-TIGER": lambda c: _sel_tiger(c, c.turns.P0)})


def rule_faces(t, R, rule_id, ctx=None, settings=None):
    """the faces rule rule_id concerns for part t in rotation R, as a bool per face (the order of the part's mesh):
    the faces behind the panel's highlight and the reports' marks, judged in R itself (for a placed copy: its pose;
    the panel shows O-TIGER at the packer's first turn instead, PANEL_SELECT). Selections by a condition (stair band,
    flat top, first / last area, overhang, thin vertical walls, tiger stripes, material surface) are the faces the
    rule's measure counts, so they are empty only when the measure is 0; selections by a feature (plate faces, long
    sides, holes and cylinders, thin regions, rib face, inner shells, box-axis faces, first / last band, lowest /
    highest faces, the largest-area slab) show the feature at any tilt. ctx: a context(t, R, settings) to reuse
    (another R builds a new one); KeyError for a rule without a selection."""
    fn = FACE_SELECT[rule_id]
    if not _same(ctx, R):
        ctx = context(t, R, settings if settings is not None else (ctx.s if ctx is not None else None), full=True)
    return np.asarray(fn(ctx), bool)


# ============================================================================ the checks
@dataclass(frozen=True)
class Check:
    """one rule of the panel (spec 3.4). applies(t, s) -> (bool, reason); measure(ctx) -> (value, value_text);
    green(value, ctx) / red(value, ctx) -> bool; spin 'invariant' or 'turn' (or a function of ctx); needs_full: only
    measured with full=True (a bool or a function of ctx); highlight(ctx) -> dict (the face bits are added by panel).
    terms: the hp_penalty terms whose weight decides the red gate and the contribution (a tuple or a function of ctx).
    green_text / red_text: the limits as shown (str or function of ctx); doc: the RULES.md row (gen_rules_md)."""
    id: str
    terms: object
    applies: Callable
    measure: Callable
    green: Callable
    red: Callable
    green_text: object
    red_text: object
    highlight: Callable
    spin: object = "invariant"
    needs_full: object = False
    change: object = ""
    doc: dict = None


def _always(t, s):
    return True, ""


def _info(key, reason):
    return lambda t, s: (bool((t.info or {}).get(key)), "" if (t.info or {}).get(key) else reason)


def _share_check(rid, term, green_lim, red_lim, text, highlight, doc_measure, doc_highlight, applies=_always,
                 doc_applies="always", change="", needs_full=False):
    """a rule measured by one hp_penalty term that is an area share: green <= green_lim, red > red_lim"""
    return Check(
        id=rid, terms=(term,), applies=applies,
        measure=lambda c, term=term, text=text: (float(c.terms[term]), f"{_pct(c.terms[term])} {text}"),
        green=lambda v, c, g=green_lim: v <= g, red=lambda v, c, r=red_lim: v > r,
        green_text=f"≤ {100 * green_lim:g} %", red_text=f"> {100 * red_lim:g} %", highlight=highlight,
        needs_full=needs_full, change=change,
        doc=dict(applies=doc_applies, measure=doc_measure, green=f"≤ {100 * green_lim:g} %",
                 red=f"> {100 * red_lim:g} %", highlight=doc_highlight))


def _mask_hl(key):
    return lambda c, key=key: {"kind": "mask", "key": key}


def _faces_hl(c):
    return {"kind": "faces"}


def _xray_hl(c):
    """faces inside the part (O-HOLLOW's inner shells): the client switches to its X-ray mode while they are shown"""
    return {"kind": "faces", "xray": True}


def _axis_hl(axis_key, label):
    def hl(c):
        ax = np.asarray(c.info[axis_key], float)
        if (c.R @ ax)[2] < 0:                            # the arrow points up (or along) in the build
            ax = -ax
        return {"kind": "axis", "axis": _unit(ax), "label": label}
    return hl


# ---- measures that are not a share
def _m_height(c):
    lowest = lowest_height(c.t)
    v = float(c.terms["height"])
    length = float(c.info.get("length") or 1.0)
    return v, f"height {v * length:.0f} mm, {v:.2f} of its length (lowest possible {lowest * length:.0f} mm)"


def lowest_height(t):
    """the part's lowest height / length over the rule book's candidate orientations (candidate_orientations 'fast'),
    the reference of O-HEIGHT; cached per template"""
    c = _cache(t)
    if "lowest" not in c:
        hv = rb._hull_points(t)
        length = max(float((t.info or {}).get("length") or np.ptp(t.mesh.vertices, axis=0).max()), 1e-9)
        try:
            cands = rb.candidate_orientations(t, "fast")
        except Exception:
            cands = [np.eye(3)]
        c["lowest"] = min(float(np.ptp(hv @ np.asarray(Rc, float)[2])) for Rc in cands) / length
    return c["lowest"]


def _warp_big(c):
    return c.info.get("length", 0) > float(c.s.big_part_mm)


def _m_warp(c):
    th = np.asarray(c.info["_thin_axis"], float)
    phi = math.degrees(math.acos(float(np.clip(abs((c.R @ th)[2]), 0.0, 1.0))))   # 0 = lying flat
    txt = f"thin axis {phi:.1f}° from vertical (0 = lying flat)"
    if not _warp_big(c):
        la = c.turns.P0 @ np.asarray(c.info["_long_axis"], float)
        hxy = float(np.linalg.norm(la[:2]))
        if hxy > 1e-9:
            txt += f", long axis {math.degrees(math.acos(min(1.0, abs(la[1]) / hxy))):.0f}° from Y"
    return phi, txt


def _g_warp(phi, c):
    if phi <= 3.0:
        return True
    if _warp_big(c):
        return False
    la = c.turns.P0 @ np.asarray(c.info["_long_axis"], float)
    return phi >= 85.0 and abs(la[1]) >= math.cos(math.radians(15.0)) * float(np.linalg.norm(la[:2]))


def _strip(c):
    d = c.info.get("dims") or [1.0, 1.0, 1.0]
    return d[1] >= 1.5 * d[2]


def _long_big(c):
    return c.info.get("length", 0) > float(c.prio.get("_big_mm", c.s.big_part_mm))


def _long_edge(c):
    """a strip's edge axis from vertical (the thin axis of a big one, the middle axis of a small one), else None"""
    if not _strip(c):
        return None
    return _from_vertical(c.R @ np.asarray(c.info["_thin_axis" if _long_big(c) else "_mid_axis"], float))


def _m_long(c):
    a = _from_vertical(c.R @ np.asarray(c.info["_long_axis"], float))
    txt = f"long axis {a:.0f}° from vertical"
    e = _long_edge(c)
    if e is not None:
        txt += f", {'thin' if _long_big(c) else 'middle'} axis {e:.0f}° from vertical"
    return a, txt


def _m_longy(c):
    la = c.turns.P0 @ np.asarray(c.info["_long_axis"], float)
    hxy = math.hypot(la[0], la[1])
    v = abs(la[0]) / hxy if hxy > 0.5 else 0.0          # only when (nearly) horizontal, as the audit
    return v, f"long axis share along X {v:.2f} at the packer's first turn (0 = along Y)"


def _m_holes(c):
    worst, what = 0.0, ""
    for cl in (c.info.get("_cyl") or [])[:rb.HOLE_CLUSTERS]:
        a = _from_vertical(c.R @ np.asarray(cl["ax"], float))
        if a >= worst:
            worst, what = a, (f"{cl['holes']} hole(s)" if cl.get("holes") else "cylinder")
    return worst, f"{what} axis {worst:.0f}° from vertical (the worst of the hole and cylinder axes)"


def _m_small(c):
    tfi = np.asarray(c.info["_thin_faces"], int)
    m, a = c.t.mesh, c.a
    zc = m.triangles_center @ c.R[2]
    zcom = float((zc * a).sum() / a.sum())
    H = float(np.ptp(c.z)) or 1.0
    s_ = float((a[tfi] * np.clip((zc[tfi] - zcom) / (H / 2), -1, 1)).sum() / a[tfi].sum())
    return s_, f"thin regions at {s_:+.2f} of the half height from the centre (+1 = top)"


def _m_thinwall(c):
    tfi = np.asarray(c.info["_thin_faces"], int)
    at = c.a[tfi]
    vert = float(at[np.abs(c.nz[tfi]) < math.sin(math.radians(15.0))].sum() / at.sum())
    return vert, f"{_pct(vert, 0)} of the thin walls within 15° of vertical"


def _m_ribs(c):
    z = float((c.R @ np.asarray(c.info["_rib_up"], float))[2])
    return z, f"big flat face normal z = {z:+.2f} (+1 = face up, ribs down)"


def _m_dense(c):
    ax = np.asarray(c.info["_obb_axes"], float) @ c.R[2]
    a = math.degrees(math.acos(float(np.clip(np.abs(ax).max(), 0.0, 1.0))))
    return a, f"closest box axis {a:.0f}° from vertical"


def _m_tiger(c):
    sel = _sel_tiger(c, c.turns.P0)
    v = float(c.a[sel].sum() / c.A)
    return v, f"{_pct(v)} of the surface facing front or rear (±Y) at the packer's first turn"


_MATSURF = {"PA12W": ("matsurf", 0.02, 0.06, "horizontal down-facing area"),
            "PA12FR": ("top", 0.10, 0.25, "near-horizontal up-facing area"),
            "TPU": ("matsurf", 0.10, 0.25, "horizontal area (up and down, < 5°)")}


def _m_matsurf(c):
    term, _, _, what = _MATSURF[c.material]
    v = float(c.terms[term])
    return v, f"{_pct(v)} {what} ({c.material})"


def _m_ramp(c):
    v = float(c.terms["ramp"])
    return v, f"start / end area {v:.2f} of the part's size (0 = an edge or a corner, 1 = a full face)"


def _m_xsec(c):
    v = float(c.terms["xsec"])
    return v, f"cross-section term {v:.3f} (0 = gradual)"


def _hl_height(c):
    return {"kind": "faces", "dimension": {"height_mm": round(c.H, 1),
                                           "lowest_mm": round(lowest_height(c.t) * float(c.info.get("length") or 1.0), 1)}}


def _hl_xsec(c):
    out = {"kind": "part"}
    if c.full:
        out["slab_mm"] = c.slab[1]
    return out


def _hl_dense(c):
    _, ax = _dense_axis(c)
    return {"kind": "axis", "axis": _unit(ax), "label": "box axis closest to vertical"}


def _ramp_applies(t, s):
    if not t.mesh.is_watertight:
        return False, "open mesh: no fused area per layer to measure"
    if rb.part_weights(t, s).get("ramp", 0.0) <= 0:
        return False, "no weight for this part's goals"
    return True, ""


def _holes_applies(t, s):
    info = t.info or {}
    if not info.get("_cyl"):
        return False, "no cylinders or holes detected"
    if info.get("long_thin"):
        return False, "thin & long part: O-LONG decides the axis (K20)"
    return True, ""


def _longy_applies(t, s):
    info = t.info or {}
    ok = bool(info.get("long_thin") or (info.get("plate") and info.get("big")))
    return ok, "" if ok else "not thin & long or a big flat part"


def _thin_faces_of(t):
    tf = (t.info or {}).get("_thin_faces")
    return tf is not None and len(tf) > 0


def _material(s):
    return str(getattr(s, "material", "PA12") or "PA12").upper()


CHECKS = [
    _share_check("O-STAIR", "stair", 0.05, 0.15, "of the surface in the stepping band", _mask_hl("stair"),
                 "stair term: area share of shallow faces (up below the stair limit x1, down x0.3, 0-1° x2)",
                 "mask stair", change="tilt the shallow faces above the stair limit, or make them exactly flat"),
    _share_check("O-CAPIL", "top", 0.10, 0.25, "near-horizontal up-facing area", _faces_hl,
                 "top term: near-horizontal up-facing area share",
                 "faces the term counts: facing up, flatter than the stair limit",
                 change="tilt the flat top a few degrees beyond the stair limit, or turn it down"),
    _share_check("O-FIRST", "first", 0.08, 0.20, "first area (flat, facing down, in the lowest 3 mm)", _faces_hl,
                 "first term: flat down-facing area in the part's first band",
                 "faces the term counts: facing down, flatter than the stair limit, in the first band",
                 change="start with a small area: tilt the part so an edge or a corner is lowest"),
    _share_check("O-LAST", "last", 0.08, 0.20, "last area (flat, facing up, in the top 3 mm)", _faces_hl,
                 "last term: flat up-facing area in the part's last band",
                 "faces the term counts: facing up, flatter than the stair limit, in the last band",
                 change="finish with a small area: tilt the part more than 20° so its top is an edge or a corner"),
    _share_check("O-BLEED", "bleed", 0.05, 0.15, "flat down-facing area above the base (overhang)", _faces_hl,
                 "bleed term: flat down-facing area above the part's first band",
                 "faces the term counts: facing down, flatter than the stair limit, above the first band",
                 change="turn the bulk of the part to the bottom, or tilt the overhang"),
    Check(id="O-XSEC", terms=("xsec",), applies=_always, measure=_m_xsec, green=lambda v, c: v <= 0.05,
          red=lambda v, c: v > 0.15, green_text="≤ 0.05", red_text="> 0.15", highlight=_hl_xsec, needs_full=True,
          change="tilt the part so its cross-section grows and shrinks gradually, without sudden changes",
          doc=dict(applies="always", measure="xsec term (full=1 only)", green="≤ 0.05", red="> 0.15",
                   highlight="faces crossing the 2 mm slab of the largest fused area, plus the part outline")),
    Check(id="O-HEIGHT", terms=("height",), applies=_always, measure=_m_height,
          green=lambda v, c: v <= lowest_height(c.t) + HEIGHT_SLACK, red=lambda v, c: False,
          green_text=lambda c: f"≤ {lowest_height(c.t) + HEIGHT_SLACK:.2f} of its length (the lowest the part can "
                               f"lie + {HEIGHT_SLACK:.2f})",
          red_text="never red (productivity, L5)", highlight=_hl_height,
          change="lay the part lower: its smallest dimension upright",
          doc=dict(applies="always", measure="part height in Z / length against the lowest over "
                   "candidate_orientations(t, 'fast')",
                   green="≤ lowest + 0.05. Not the audit's PASS in knapsack 7: the audit compares a copy with the "
                         "part's own turns about Z, which all have one height, so it passes every tilt",
                   red="never (productivity, L5)",
                   highlight="faces lying within 1 mm of the lowest and the highest point (an end on an edge or a "
                             "corner: the faces reaching into that 1 mm), plus a dimension line")),
    Check(id="O-RAMP", terms=("ramp",), applies=_ramp_applies, measure=_m_ramp, green=lambda v, c: v <= 0.50,
          red=lambda v, c: False, green_text="≤ 0.50", red_text="never red (a soft rule; the audit says INFO)",
          highlight=_faces_hl, needs_full=lambda c: c.nf > RAMP_FULL_FACES,
          change="tilt the part so it starts and ends on an edge or a corner, beyond the stair limit",
          doc=dict(applies="watertight and a weight > 0", measure=f"ramp term (full=1 only above {RAMP_FULL_FACES} faces)",
                   green="≤ 0.50", red="never (soft rule, audit INFO)",
                   highlight="faces lying within the first and the last band (an end on an edge or a corner: the "
                             "faces reaching into its band)")),
    Check(id="O-WARP", terms=("warp",), applies=_info("plate", "not flat & thin"), measure=_m_warp, green=_g_warp,
          red=lambda v, c: 10.0 < v < 80.0,
          green_text=lambda c: ("flat (thin axis ≤ 3° from vertical)" if _warp_big(c) else
                                "flat (≤ 3°), or on its side (≥ 85°) with the long axis within 15° of Y"),
          red_text="thin axis between 10° and 80° from vertical",
          highlight=_axis_hl("_thin_axis", "thin axis (plate normal)"),
          spin=lambda c: "invariant" if _warp_big(c) else "turn",
          change=lambda c: "lay the plate flat" if _warp_big(c) else "lay the plate flat, or stand it on its long edge",
          doc=dict(applies="info.plate", measure="thin-axis angle φ from vertical; long axis at the packer's first turn",
                   green="φ ≤ 3°; a small plate also φ ≥ 85° with the long axis within 15° of Y",
                   red="10° < φ < 80°", spin="turn for a small plate (on its side along Y), else invariant",
                   highlight="axis _thin_axis and the two big plate faces")),
    Check(id="O-LONG", terms=("long",), applies=_info("long_thin", "not thin & long"), measure=_m_long,
          green=lambda v, c: v >= 80.0 and (_long_edge(c) is None or _long_edge(c) <= 10.0), red=lambda v, c: v < 60.0,
          green_text=lambda c: "long axis ≥ 80° from vertical" + (
              (", the strip flat (thin axis ≤ 10° from vertical)" if _long_big(c) else
               ", the strip on its edge (middle axis ≤ 10° from vertical)") if _strip(c) else ""),
          red_text="long axis < 60° from vertical", highlight=_axis_hl("_long_axis", "long axis"),
          change="lay the long axis horizontal",
          doc=dict(applies="info.long_thin", measure="long axis from vertical a (+ strip edge e)",
                   green="a ≥ 80° (and e ≤ 10°)", red="a < 60°", highlight="axis _long_axis and the long sides")),
    Check(id="O-LONGY", terms=("longy",),
          applies=_longy_applies,
          measure=_m_longy, green=lambda v, c: v <= math.sin(math.radians(15.0)),
          red=lambda v, c: v > math.sin(math.radians(45.0)), green_text="≤ 0.26 (within 15° of Y)",
          red_text="> 0.71 (more than 45° off Y)", highlight=_axis_hl("_long_axis", "long axis"), spin="turn",
          change="the packer chooses the turn about Z and prefers Y among turns of the same footprint; lay the long "
                 "axis horizontal",
          doc=dict(applies="long_thin, or plate & big", measure="X share of the horizontal long axis at the first turn",
                   green="≤ 0.26", red="> 0.71 (more than 45° off Y)", spin="turn",
                   highlight="axis _long_axis and the long sides")),
    Check(id="O-HOLES", terms=("cyl",), applies=_holes_applies, measure=_m_holes, green=lambda v, c: v <= 10.0,
          red=lambda v, c: v > 15.0, green_text="≤ 10°", red_text="> 15° (where the issue map flags hole faces)",
          highlight=_faces_hl, change="stand the hole axes upright",
          doc=dict(applies="info._cyl and not long_thin", measure="worst hole / cylinder axis from vertical",
                   green="≤ 10°", red="> 15°",
                   highlight="faces of the holes and cylinders (cylinder_patches), at any tilt")),
    Check(id="O-SMALL", terms=("smallup",),
          applies=lambda t, s: (_thin_faces_of(t), "" if _thin_faces_of(t) else
                                "no thin regions (<= thin_wall_mm) detected"),
          measure=_m_small, green=lambda v, c: v <= 0.0, red=lambda v, c: v > 0.30, green_text="≤ 0 (pointing down)",
          red_text="> 0.30", highlight=_faces_hl, change="turn the fine details face down",
          doc=dict(applies="_thin_faces non-empty", measure="thin-region height score s", green="≤ 0", red="> 0.30",
                   highlight="faces of the thin regions (_thin_faces), at any tilt")),
    Check(id="O-THINWALL", terms=("thinwall",),
          applies=lambda t, s: ((_thin_faces_of(t) and (t.info or {}).get("thin_share", 0) >= 0.05),
                                "" if (_thin_faces_of(t) and (t.info or {}).get("thin_share", 0) >= 0.05)
                                else "thin-wall share below 5 %"),
          measure=_m_thinwall, green=lambda v, c: v <= 0.25, red=lambda v, c: v > 0.50,
          green_text="≤ 25 % within 15° of vertical", red_text="> 50 %", highlight=_faces_hl,
          change="tilt the thin walls more than 15° from vertical",
          doc=dict(applies="thin_share ≥ 5 %", measure="share of thin walls within 15° of vertical", green="≤ 25 %",
                   red="> 50 %", highlight="faces the measure counts: thin regions within 15° of vertical")),
    Check(id="O-RIBS", terms=("ribs",),
          applies=lambda t, s: ((t.info or {}).get("_rib_up") is not None,
                                "" if (t.info or {}).get("_rib_up") is not None else "not a ribbed flat part"),
          measure=_m_ribs, green=lambda v, c: v >= math.cos(math.radians(30.0)), red=lambda v, c: v < 0.50,
          green_text="≥ 0.87 (face up, ribs down)", red_text="< 0.50",
          highlight=_axis_hl("_rib_up", "big flat face normal"), change="turn the ribs down (the big flat face up)",
          doc=dict(applies="_rib_up", measure="z of the big flat face normal", green="≥ 0.87", red="< 0.50",
                   highlight="axis _rib_up and the big flat face")),
    _share_check("O-HOLLOW", "hollow", 0.05, 0.15, "horizontal area (enclosed cavity: hot spots)", _xray_hl,
                 "hollow term: horizontal area share",
                 "faces of the inner shells (xray: true, the client draws them through the X-ray mode)",
                 applies=_info("hollow", "no enclosed cavity"), doc_applies="info.hollow",
                 change="tilt the part so the large faces of the cavity are not horizontal"),
    Check(id="O-DENSE", terms=("dense",),
          applies=lambda t, s: ((bool((t.info or {}).get("dense") and (t.info or {}).get("_obb_axes"))),
                                "" if ((t.info or {}).get("dense") and (t.info or {}).get("_obb_axes")) else "not dense"),
          measure=_m_dense, green=lambda v, c: v >= 20.0, red=lambda v, c: v < 10.0, green_text="≥ 20° (at an angle)",
          red_text="< 10°", highlight=_hl_dense, change="tilt the part at least 20° so no box axis stands vertical",
          doc=dict(applies="dense and _obb_axes", measure="closest box axis from vertical", green="≥ 20°", red="< 10°",
                   highlight="axis (closest box axis) and the two face sets normal to it")),
    Check(id="O-TIGER", terms=("tiger",),
          applies=lambda t, s: (_material(s) in ("PA12S", "PA12W"),
                                "" if _material(s) in ("PA12S", "PA12W") else f"material {_material(s)} (PA12S / PA12W only)"),
          measure=_m_tiger, green=lambda v, c: v <= 0.05, red=lambda v, c: v > 0.15, green_text="≤ 5 %",
          red_text="> 15 %", highlight=_faces_hl, spin="turn",
          change="the packer chooses the turn about Z; tilt large planes away from vertical to keep them off ±Y",
          doc=dict(applies="material PA12S / PA12W", measure="share facing ±Y at the first turn", green="≤ 5 %",
                   red="> 15 %", spin="turn", highlight="faces facing ±Y at the packer's first turn")),
    Check(id="O-MATSURF", terms=lambda c: (_MATSURF[c.material][0],),
          applies=lambda t, s: (_material(s) in _MATSURF,
                                "" if _material(s) in _MATSURF else f"material {_material(s)} (PA12W / PA12FR / TPU only)"),
          measure=_m_matsurf, green=lambda v, c: v <= _MATSURF[c.material][1],
          red=lambda v, c: v > _MATSURF[c.material][2],
          green_text=lambda c: f"≤ {100 * _MATSURF[c.material][1]:g} % ({c.material})",
          red_text=lambda c: f"> {100 * _MATSURF[c.material][2]:g} % ({c.material})", highlight=_faces_hl,
          change=lambda c: {"PA12W": "tilt large down-facing flat areas by more than 5°",
                            "PA12FR": "tilt the flat top by more than 5°",
                            "TPU": "tilt large flat areas by more than 5°: no large horizontal cross-sections"}[c.material],
          doc=dict(applies="material PA12W / PA12FR / TPU", measure="PA12W matsurf; PA12FR top; TPU matsurf",
                   green="≤ 2 % / 10 % / 10 %", red="> 6 % / 25 % / 25 %",
                   highlight="faces the measure counts: PA12W down, within 5° of horizontal; PA12FR up, flatter "
                             "than the stair limit; TPU up and down, within 5° of horizontal")),
]
CHECK_BY_ID = {c.id: c for c in CHECKS}


def _resolve(x, ctx):
    return x(ctx) if callable(x) else x


def _sources(rid, ctx):
    src = list(_rule(rid).get("sources") or [])
    if rid == "O-MATSURF" and ctx.material == "TPU":    # TPU is not in HP56: the Forward AM overview comes first
        src.sort(key=lambda x: 0 if x.startswith("FAM-TPU") else 1)
    return src


def _fix(rid, ctx, chk):
    keys = [d for d in rb.ISSUES if d["rule"] == rid]
    if keys and rid != "O-TIGER":                        # O-TIGER: the turn about Z is the packer's, not the operator's
        return keys[0]["fix"]
    return _resolve(chk.change, ctx)


def _row(chk, ctx, pending):
    """one panel row (spec 3.4) without its status"""
    rid = chk.id
    r = _rule(rid)
    src = _sources(rid, ctx)
    terms = _resolve(chk.terms, ctx)
    w = max([float(ctx.prio.get(k, 0.0)) for k in terms] or [0.0])
    spin = _resolve(chk.spin, ctx)
    row = dict(id=rid, title=r.get("title", rid), level=r.get("level"), status=None, value=None,
               value_text=PENDING_TEXT, green=_resolve(chk.green_text, ctx), red=_resolve(chk.red_text, ctx),
               red_source=RED_SOURCE, weight=round(w, 3), contribution=None, spin=spin, pending=bool(pending),
               sources=src, source=source_short(src[0]) if src else "", source_kind=source_kind(src[0]) if src else "",
               what=r.get("rule", ""), fix=_fix(rid, ctx, chk), impl=r.get("impl", ""))
    if spin == "turn":
        row["turn_note"] = TURN_NOTE
    return row, terms, w


def judge(chk, ctx):
    """the panel row of an applicable check: the value, its text, the status (green, red or yellow; None while it
    waits for a full request) and the contribution (weight x term, at the packer's first turn for a turn rule)"""
    pending = (not ctx.full) and bool(_resolve(chk.needs_full, ctx))
    row, terms, w = _row(chk, ctx, pending)
    if pending:
        return row
    value, text = chk.measure(ctx)
    if chk.green(value, ctx):
        status = "green"
    elif chk.red(value, ctx) and w >= RED_WEIGHT:
        status = "red"
    else:
        status = "yellow"
    src_terms = ctx.turns.spin0 if row["spin"] == "turn" else ctx.terms
    contrib = sum(float(ctx.prio.get(k, 0.0)) * float(src_terms.get(k, ctx.terms.get(k, 0.0))) for k in terms)
    row.update(status=status, value=round(float(value), 4), value_text=text, contribution=round(contrib, 4))
    return row


def _highlight(chk, ctx, status="green"):
    """the highlight of a row: the check's kind (and axis, label, ...) plus, with full=True, the faces as bits and
    their number n. n is 0 only for a rule about a condition that no face meets (its measure is then 0 and the row
    green, note NO_FACES) and for a feature the mesh does not show (O-HOLES of a part whose cylinders are known from
    its CAD faces only, note NO_FACES_FOUND)"""
    hl = dict(chk.highlight(ctx))
    if ctx.full:
        sel = np.asarray(PANEL_SELECT[chk.id](ctx), bool)
        hl["bits"] = bits_b64(sel)
        hl["n"] = int(sel.sum())
        if not hl["n"]:
            hl["note"] = NO_FACES if status == "green" and chk.id not in PART_FRAME else NO_FACES_FOUND
    return hl


# ============================================================================ the panel
def panel(t, R, settings=None, full=True):
    """the rule-book panel of part t in the operator's rotation R (spec 3.4): the JSON of GET
    /api/part/<uid>/rulebook. settings: the Build step's settings (a Settings object or a dict; knapsack 7's pinned
    values are applied). full=False (while dragging): no O-XSEC, no O-RAMP above RAMP_FULL_FACES faces (both 'pending'
    with status None), no mask, no issue list and no face bits. ValueError for an R that is no rotation."""
    full = bool(full) and str(full) not in ("0", "false", "False")
    ctx = context(t, R, settings, full)
    s = ctx.s
    rows, na = [], []
    for chk in CHECKS:
        ok, reason = chk.applies(t, s)
        if not ok:
            na.append(dict(id=chk.id, title=_rule(chk.id).get("title", chk.id), reason=reason))
            continue
        row = judge(chk, ctx)
        row["highlight"] = _highlight(chk, ctx, row["status"])
        rows.append(row)
    pos = {c.id: i for i, c in enumerate(CHECKS)}
    rows.sort(key=lambda r: (STATUS_RANK.get(r["status"], 3), -(r["contribution"] or 0.0), pos[r["id"]]))
    counts = dict(red=0, yellow=0, green=0, na=len(na), pending=0)
    for r in rows:
        counts[r["status"] or "pending"] += 1
    out = dict(uid=getattr(t, "uid", "") or "", R=np.round(ctx.R, 9).tolist(), full=full, ms=None,
               tilt=v7.tilt_of(ctx.R), fits=fits_any(t, ctx.R, s, ctx), counts=counts, rules=rows, na=na, faces=ctx.nf)
    if full:
        out["mask"] = mask_b64(ctx.mask)
        out["issues"] = [dict(key=d["key"], label=d["label"], rule=d["rule"], share=d["share"], faces=d["faces"])
                         for d in ctx.im["issues"]]
    out["ms"] = round(1000.0 * (time.perf_counter() - ctx.t0), 1)
    return out


# ============================================================================ expected surface quality (spec 6.5)
# grades in precedence order (the first that applies to a face is its grade; a side's headline is the first grade
# that covers HEADLINE_SHARE of it). The material grade sits above the flat-top / flat-start grades: on TPU, PA12W and
# PA12FR the material rule is the more specific statement about the same flat faces.
GRADES = [
    dict(key="rough", icon="✕", severity="bad", words="rough: flat overhang (thermal bleed)", rule="O-BLEED",
         color="#e34948", cond="issue map bit bleed"),
    dict(key="porosity", icon="✕", severity="bad", words="thin vertical wall: porosity risk", rule="O-THINWALL",
         color="#e34948", cond="issue map bit thinwall"),
    dict(key="steps", icon="▲", severity="warn", words="visible layer steps", rule="O-STAIR", color="#eda100",
         cond="issue map bit stair"),
    dict(key="material", icon="▲", severity="warn", words="material surface", rule="O-MATSURF", color="#eda100",
         cond="the build's material only (the O-MATSURF faces): TPU within 5° of horizontal, up and down; PA12W "
              "within 5° of horizontal, facing down; PA12FR facing up, flatter than the stair limit (in practice its "
              "exactly flat tops: a tilted one is graded steps first)"),
    dict(key="flat_top", icon="▲", severity="warn", words="possible sinks / marks on the flat top", rule="O-CAPIL",
         color="#eda100", cond="issue map bit capil, facing up"),
    dict(key="flat_start", icon="▲", severity="warn", words="flat first layers: may warp slightly", rule="O-FIRST",
         color="#eda100", cond="issue map bit capil, facing down"),
    dict(key="tiger", icon="▲", severity="warn", words="possible tiger stripes", rule="O-TIGER", color="#eda100",
         cond="issue map bit tiger"),
    dict(key="fine_up", icon="▲", severity="warn", words="fine detail facing up: may be less crisp", rule="O-SMALL",
         color="#eda100", cond="issue map bit smallup"),
    dict(key="smooth", icon="✓", severity="ok", words="smooth (down-facing)", rule=None, color="#1baf7a",
         cond="facing down more than 15° (nz < -sin 15°), none of the above"),
    dict(key="good", icon="✓", severity="ok", words="good", rule=None, color="#d9d9d6", cond="every other face"),
]
GRADE_INDEX = {g["key"]: i for i, g in enumerate(GRADES)}
MATERIAL_WORDS = {"TPU": "large horizontal area: porous, weaker surface (TPU)",
                  "PA12W": "down-facing flat area: rougher, darker (PA12W)",
                  "PA12FR": "flat top: capillarity marks (PA12FR)"}
SMOOTH_SOURCE = "HP56 p24"                               # FACE_ROLES 'datum': down-facing surfaces are the smoothest


def grade_words(key, material="PA12"):
    """the words of a grade; the material grade names the build's material"""
    if key == "material":
        return MATERIAL_WORDS.get(str(material).upper(), GRADES[GRADE_INDEX["material"]]["words"])
    return GRADES[GRADE_INDEX[key]]["words"]


def grade_sources(key, material="PA12"):
    """the short sources of a grade: 'O-STAIR · HP56 p7'; the smooth grade HP56 p24; none for 'good'"""
    g = GRADES[GRADE_INDEX[key]]
    if g["rule"] is None:
        return [SMOOTH_SOURCE] if key == "smooth" else []
    src = list(_rule(g["rule"]).get("sources") or [])
    if key == "material" and str(material).upper() == "TPU":
        src.sort(key=lambda x: 0 if x.startswith("FAM-TPU") else 1)
    return [f"{g['rule']} · {source_short(src[0])}"] if src else [g["rule"]]


def face_grades(t, R, settings=None, ctx=None):
    """the expected surface grade of every face of part t in rotation R (index into GRADES, int8 per face), from the
    issue map's bits, the material rule's faces (matsurf_faces, the panel's O-MATSURF highlight) and the face normals
    turned by R. ctx: a context of the same R to reuse."""
    if not _same(ctx, R):
        ctx = context(t, R, settings if settings is not None else (ctx.s if ctx is not None else None), full=False)
    m = ctx.mask
    bit = lambda key: ((m >> np.uint16(rb.ISSUE_BIT[key])) & 1).astype(bool)
    capil = bit("capil")
    conds = dict(rough=bit("bleed"), porosity=bit("thinwall"), steps=bit("stair"), material=matsurf_faces(ctx),
                 flat_top=capil & (ctx.nz > 0), flat_start=capil & (ctx.nz < 0), tiger=bit("tiger"),
                 fine_up=bit("smallup"), smooth=ctx.nz < -math.sin(math.radians(15.0)))
    g = np.full(ctx.nf, GRADE_INDEX["good"], np.int8)
    done = np.zeros(ctx.nf, bool)
    for i, gr in enumerate(GRADES[:-1]):
        sel = conds[gr["key"]] & ~done
        g[sel] = i
        done |= sel
    return g


SIDES = (("+Z", 2, 1), ("−Z", 2, -1), ("+X", 0, 1), ("−X", 0, -1), ("+Y", 1, 1), ("−Y", 1, -1))


def surface_sides(t, R, settings=None, ctx=None):
    """the expected surface quality per CAD side of part t in rotation R (spec 6.5). A face belongs to the side
    (±X, ±Y, ±Z of the part's own frame; minus as U+2212) of the dominant component of its normal. Per side with any
    area, in the order +Z, −Z, +X, −X, +Y, −Y:
      side, area_share (of the part), facing ('up' / 'down' / 'vertical': the area-weighted mean normal turned by R,
      z > 0.5 / < -0.5), angle_deg (that side's surface angle from horizontal), grades {grade key: share of the side},
      headline (the first grade in GRADES order covering >= 10 % of the side), icon, severity, text, sources.
    ctx: a context of the same R to reuse (face_grades' issue map)."""
    if not _same(ctx, R):
        ctx = context(t, R, settings if settings is not None else (ctx.s if ctx is not None else None), full=False)
    g = face_grades(t, ctx.R, ctx.s, ctx)
    n, a = ctx.n, ctx.a
    dom = np.argmax(np.abs(n), axis=1)
    sgn = np.sign(n[np.arange(ctx.nf), dom])
    out = []
    for name, k, sg in SIDES:
        sel = (dom == k) & (sgn == sg)
        area = float(a[sel].sum())
        if area <= 0:
            continue
        mean = (n[sel] * a[sel, None]).sum(0)
        mz = float((ctx.R @ mean)[2] / (np.linalg.norm(mean) + 1e-12))
        facing = "up" if mz > 0.5 else "down" if mz < -0.5 else "vertical"
        shares = np.bincount(g[sel], weights=a[sel], minlength=len(GRADES)) / area
        grades = {GRADES[i]["key"]: round(float(v), 4) for i, v in enumerate(shares) if v > 0}
        head = next(i for i, v in enumerate(shares) if v >= HEADLINE_SHARE - 1e-12)
        gr = GRADES[head]
        words = grade_words(gr["key"], ctx.material)
        text = f"{gr['icon']} {words}" + (f" on {100 * shares[head]:.0f} %" if gr["severity"] != "ok" else "")
        out.append(dict(side=name, area_share=round(area / ctx.A, 4), facing=facing,
                        angle_deg=round(math.degrees(math.acos(min(1.0, abs(mz)))), 1), grades=grades,
                        headline=gr["key"], icon=gr["icon"], severity=gr["severity"], text=text,
                        sources=grade_sources(gr["key"], ctx.material)))
    return out
