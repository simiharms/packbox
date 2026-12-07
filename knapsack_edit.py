"""
knapsack_edit - manual moves after packing: the layout editor of the Result step and the training box of the
Learning view (knapsack 5, the owner's feature 4: "after packing / slicing and before exporting, I would like to be
able to move parts within the box by x-, y-, z-arrows (also for the training box to optimize manually)").

A layout is edited as a list of moves from the packed layout (never from an earlier edit), so undo / redo / reset are
the client's list operations and every request is self-contained:

    {"op": "move",   "part": "<copy name>", "d": [dx, dy, dz]}      translation in mm
    {"op": "rotate", "part": "<copy name>", "deg": 90}               a turn about Z (90, 180, 270 or -90) about the
                                                                    centre of the part's bounding box (its bottom stays)
    {"op": "rotate", "part": "<copy name>", "axis": "x", "deg": 90}  a turn about X, Y or Z (knapsack 6)
    {"op": "orient", "part": "<copy name>", "R": [[..], [..], [..]]} the part's rotation set to R (part -> box
                                                                    coordinates; orthonormal, det +1, rounded to 1e-6)
A turn about X / Y and an orient pivot on the centre of the part's bounding box; then the part is shifted so its box
keeps its XY centre and its bottom (a Z turn keeps both by itself).

The small-parts cage and its contents move as one part (any of their names selects the cage); the cage only turns
about Z.

validate_layout(job, moves) (EditLayout.validate) applies the moves and checks the result with the checks of the
final check, exactly:
  * box clearances: every part inside the side walls, the floor and the ceiling clearance (+ the tessellation
    tolerance TESS_TOL the packer keeps, Packer.lim_lo / lim_hi);
  * gaps: every pair at least max(gap_i, gap_j) + 2 TESS_TOL apart (the packer's own check, Packer.check): exact FCL
    distance of the meshes for every pair whose bounding boxes are closer than that (knapsack_core.dist on the parts'
    BVH models), a part inside another's solid (ray parity, the audit's test) is a collision too;
  * nesting extraction (P-NEST, knapsack 5): every pair whose bounding boxes overlap must come apart along a straight
    path that keeps the pair's gap - knapsack_core.detangle_ok, the exact test of the engine's final check - and every
    set of three or more such parts must come apart one part at a time (knapsack_core.take_apart: rings linked as a
    set). Guarded: an engine without it (knapsack 4) reports 'not checked' and never blocks.
A part that breaks one of them is invalid (the client shows it red with the reasons); export and save stay blocked
while any part is invalid. A Z turn that leaves the part's orientation lock (penalty above pen_lock) is allowed but
marked; it counts as a relaxed copy in J (an L1 unit), as in the packer.

The summary figures of the result panel are recomputed after every move with the engine's own functions and the
job's context (scarcity, reference area, learned multipliers): build height, density, the fused-area profile and its
jumps, J with its tiers J0 / J1 / Js and terms, grouped families and levels, nearest parts, process advice, conflicts.
The unedited layout gives the engine's numbers again (the cage is judged as the block the engine packed).

save (EditLayout.placements + summary(final=True)) gives Placement objects for the existing writers (GLB, CSV, JSON,
STEP, 3MF, PNG, PDF) and the summary of the edited layout with summary.manual_edits (the moves, per part the shift and
turn, the copies turned out of the lock, the packed layout's figures). training_layout(store, job_id) builds the same
editor from a logged learning job (the training box).
"""
from __future__ import annotations

import math
import threading
import time
import warnings
from collections import OrderedDict
from dataclasses import asdict

import numpy as np
import fcl
from scipy.spatial.transform import Rotation as Rot

import knapsack_core as pc
import knapsack_rules as pr

MAX_MOVES = 5000                    # moves per request
MAX_SHIFT_MM = 5000.0               # largest translation of one move
NEAR_MM = 25.0                      # nearest-part distances measured exactly up to this (knapsack_core.final_check)
CACHE_N = 50000                     # exact distances / extraction tests kept per layout (by pose)
HULL_MARGIN = 1.0                   # mm: convex hulls this much beyond the gap apart - the engine's sweep (steps of at
                                    # least this, NEST_SAMPLES of them) surely finds a way out, no sweep needed
HULL_STEP = 0.2                     # mm: the set test's hull shortcut - hulls that do not come closer over this step of
                                    # a move never come closer than HULL_STEP / 2 along it (convexity)
TOL = 1e-6
ROT_Z = {90: np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]),
         180: np.array([[-1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, 1.0]]),
         270: np.array([[0.0, 1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])}
ROT_AX = {ax: {d: np.round(Rot.from_euler(ax, d, degrees=True).as_matrix()) for d in (90, 180, 270)} for ax in "xy"}
ROT_AX["z"] = ROT_Z
ORIENT_TOP = 6                      # explain rows per side in validate's orientation rows ...
ORIENT_MIN = 0.004                  # ... that cost at least this (as the part popup's bars)
EDIT_ORIENTS = 32                   # orientations the editor adds to a template beyond the engine's list: the least
#                                     recently used one is reused (its index stays, its caches go) - free turns and
#                                     drags do not grow the job's lists without bound
# the kernel caches of an orientation index (knapsack_core: kernel, column map, line maps, area, dilated, coarse,
# pair, room) - dropped when the editor reuses the index for another rotation
_KERNEL_KEYS = ("col", "lm", "area", "d", "c", "pair")


def _inside_fn():
    """the audit's point-in-solid test (ray parity, majority of three rays), else a local copy of it"""
    try:
        from knapsack_audit import _inside_solid
        return _inside_solid
    except Exception:                                     # pragma: no cover - the audit is part of knapsack
        return None


_INSIDE = _inside_fn()


def nesting_available():
    """the engine's exact extraction test (knapsack 5 engine: knapsack_core.detangle_ok), or None"""
    return getattr(pc, "detangle_ok", None)


def _detangle(inner_world, host_world, clearance, frames):
    f = nesting_available()
    if f is None:
        return "na"
    try:
        return f(inner_world, host_world, clearance, frames=frames)
    except TypeError:                                     # the contract's three-argument form
        return f(inner_world, host_world, clearance)


def dir_text(d):
    """an extraction direction as text: +Z, -X+Y, or the unit vector when it is not a lattice direction (as the PDF
    report writes it)"""
    try:
        v = [float(x) for x in d]
    except Exception:
        return "-"
    n = max(abs(x) for x in v) or 1.0
    u = [x / n for x in v]
    if all(abs(abs(x) - round(abs(x))) < 1e-3 for x in u):
        return "".join(("+" if x > 0 else "-") + a for a, x in zip("XYZ", u) if abs(x) > 0.5) or "-"
    return "(" + ", ".join(f"{x:.2f}" for x in v) + ")"


def _rot_deg(v):
    try:
        d = int(round(float(v))) % 360
    except (TypeError, ValueError):
        raise ValueError("rotate: deg must be 90, 180, 270 or -90")
    if d not in ROT_Z:
        raise ValueError("rotate: deg must be 90, 180, 270 or -90")
    return d


def _orient_R(v, k):
    """the R of an orient move: a finite 3x3 rotation (|R R^T - I| <= ORTHO_TOL, det > 0), rounded to 1e-6"""
    rows3 = isinstance(v, (list, tuple)) and len(v) == 3
    if not (rows3 and all(isinstance(r, (list, tuple)) and len(r) == 3 for r in v)):
        raise ValueError(f"move {k + 1}: orient needs R = [[r11, r12, r13], [r21, r22, r23], [r31, r32, r33]]")
    try:
        M = np.array([[float(x) for x in r] for r in v])
    except (TypeError, ValueError):
        raise ValueError(f"move {k + 1}: orient: R must hold 9 numbers")
    if not np.isfinite(M).all():
        raise ValueError(f"move {k + 1}: orient: R must be finite")
    if not pr.is_rotation(M):
        raise ValueError(f"move {k + 1}: orient: R must be a rotation (orthonormal, det +1)")
    return np.round(M, 6).tolist()


def _about_z(Rr, tol=1e-6):
    """a rotation about the vertical only (the z row stays)"""
    return abs(float(Rr[2][2]) - 1.0) < tol


def clean_moves(moves):
    """the moves of a request, checked: [{op: move, part, d: [dx, dy, dz]} | {op: rotate, part, deg, axis x|y|z} |
    {op: orient, part, R}] (ValueError). A Z turn is given without its axis, as before knapsack 6."""
    if moves is None:
        return []
    if not isinstance(moves, (list, tuple)):
        raise ValueError("moves: a list expected")
    if len(moves) > MAX_MOVES:
        raise ValueError(f"moves: at most {MAX_MOVES}")
    out = []
    for k, m in enumerate(moves):
        if not isinstance(m, dict) or not isinstance(m.get("part"), str) or not m["part"]:
            raise ValueError(f"move {k + 1}: {{op, part, ...}} expected")
        op = m.get("op") or ("rotate" if "deg" in m else "orient" if "R" in m else "move")
        if op == "move":
            try:
                d = [float(x) for x in m.get("d")]
            except (TypeError, ValueError):
                raise ValueError(f"move {k + 1}: d = [dx, dy, dz] in mm expected")
            if len(d) != 3 or not all(math.isfinite(x) and abs(x) <= MAX_SHIFT_MM for x in d):
                raise ValueError(f"move {k + 1}: d = [dx, dy, dz], each finite and at most {MAX_SHIFT_MM:g} mm")
            out.append(dict(op="move", part=m["part"][:300], d=[round(x, 4) for x in d]))
        elif op == "rotate":
            ax = str(m.get("axis") or "z").lower()
            if ax not in ROT_AX:
                raise ValueError(f"move {k + 1}: rotate: axis must be x, y or z")
            d = _rot_deg(m.get("deg", 90))
            out.append(dict(op="rotate", part=m["part"][:300], deg=d) if ax == "z" else
                       dict(op="rotate", part=m["part"][:300], axis=ax, deg=d))
        elif op == "orient":
            out.append(dict(op="orient", part=m["part"][:300], R=_orient_R(m.get("R"), k)))
        else:
            raise ValueError(f"move {k + 1}: op must be 'move', 'rotate' or 'orient'")
    return out


def euler_row(name, template, R, t):
    """a part of a layout-edit label (knapsack_learn.label_layout_edit): name, template, xyz Euler degrees, translation"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        e = Rot.from_matrix(np.asarray(R, float)).as_euler("xyz", degrees=True)
    return dict(name=name, template=template, rx_deg=round(float(e[0]), 4), ry_deg=round(float(e[1]), 4),
                rz_deg=round(float(e[2]), 4), tx=round(float(t[0]), 4), ty=round(float(t[1]), 4), tz=round(float(t[2]), 4))


def _pose_key(R, t):
    return tuple(np.round(np.asarray(R, float), 6).ravel().tolist()) + tuple(np.round(np.asarray(t, float), 4).tolist())


def _box_dist(lo1, hi1, lo2, hi2):
    return float(np.linalg.norm(np.maximum(np.maximum(lo1 - hi2, lo2 - hi1), 0.0)))


def _box_overlap(lo1, hi1, lo2, hi2, tol=1e-6):
    return bool(np.all(np.minimum(hi1, hi2) - np.maximum(lo1, lo2) > tol))


def context_of(settings, scarcity=None):
    """the JobContext of a packed job from its summary.scarcity (the unrounded values in scarcity.exact, else the
    rounded ones) - the context every J of the job was computed with"""
    s = settings
    sc = scarcity if isinstance(scarcity, dict) else {}
    ex = sc.get("exact") if isinstance(sc.get("exact"), dict) else {}
    g = lambda k, k2, d: float(ex[k]) if ex.get(k) is not None else (float(sc[k2]) if sc.get(k2) is not None else d)
    if not sc:
        return pc.JobContext.default(s)
    return pc.JobContext(s, sc=g("sc", "sc", 1.0), s=g("s", "s", 1.0), H_min=g("H_min", "H_min_mm", 0.0),
                         pre_unplaced=int(ex.get("pre_unplaced", sc.get("pre_unplaced", 0)) or 0),
                         floor_weight=g("floor_weight", "floor_weight", float(s.floor_weight)),
                         allowance=g("allowance", "allowance_mm", 0.0),
                         A_ref=g("A_ref", "area_ref_cm2", 0.0) * (1.0 if ex.get("A_ref") is not None else 100.0),
                         # 6.2 (2026-12-07): the height's scarcity and the peaks' reference; a job packed before has
                         # neither (None / 0: as it was packed)
                         sc_h=float(ex["sc_h"]) if ex.get("sc_h") is not None else (
                             float(sc["sc_height"]) if sc.get("sc_height") is not None else None),
                         A_pk=float(ex.get("A_pk") or 0.0))


class EditLayout:
    """an editable layout: the packed placements (knapsack_core.Placement, the cage expanded as pack() returns them),
    the unplaced copies, the job's templates, settings and context. Thread-safe; caches the exact distances and
    extraction tests by pose, so a validation after a move measures only the pairs of the moved part."""

    def __init__(self, placed, unplaced, templates, settings, ctx=None, summary=None, name="build", kind="result"):
        self.s = settings
        self.summary0 = summary or {}
        self.ctx = ctx or context_of(settings, self.summary0.get("scarcity"))
        self.name, self.kind = name, kind
        self.templates = list(templates)
        self.unplaced = list(unplaced)
        self.lock = threading.RLock()
        self.pk = None                                   # a Packer for kernels of new orientations (lazy)
        self.dcache, self.ncache, self.scache = OrderedDict(), OrderedDict(), OrderedDict()
        self.rcache = OrderedDict()                      # (template, rotation) -> its rating (orientation rows)
        self._ext_cache = {}
        self.nest_on = nesting_available() is not None
        b = []
        for p in placed:
            b.append(dict(p=p, name=p.name, t=p.template, copy=p.copy, R=np.asarray(p.R, float).copy(),
                          tr=np.asarray(p.t, float).copy(), oi=int(p.orient_index),
                          gap_req=float(p.gap_req or pc.part_gap(p.template, settings))))
        self.base = b
        self.index = {e["name"]: k for k, e in enumerate(b)}
        # units: a part, or the small-parts cage with its contents (moved as one; judged as the block the engine packed)
        cage = [k for k, e in enumerate(b) if e["t"].source == pc.CAGE_SRC]
        inside = [k for k, e in enumerate(b) if (e["t"].info or {}).get("in_cage") and e["t"].source != pc.CAGE_SRC]
        self.units, self.unit_of = [], {}
        for k, e in enumerate(b):
            if k in inside and cage:
                continue
            members = [k] + (inside if k in cage else [])
            u = dict(name=e["name"], members=members, cage=k in cage, block=None)
            if k in cage:
                blk = getattr(e["t"], "block", None)
                if blk is not None:
                    u["block"] = (blk, int(getattr(e["t"], "block_index", 0)))
            for m in members:
                self.unit_of[b[m]["name"]] = len(self.units)
            self.units.append(u)
        for k in inside:                                 # contents without a cage (should not happen): own units
            if b[k]["name"] not in self.unit_of:
                self.unit_of[b[k]["name"]] = len(self.units)
                self.units.append(dict(name=b[k]["name"], members=[k], cage=False, block=None))
        # gap requirement of a unit towards the others: its part gap; the cage: the build gap (the block's part gap)
        for u in self.units:
            if u["cage"]:
                u["req"] = max(float(settings.gap), pc.GAP_MIN)
            else:
                u["req"] = b[u["members"][0]]["gap_req"]
        self.vol = {}
        self._intra = None                               # nearest distances inside the cage (rigid, measured once)
        self._last = None
        self._plan0 = None                               # the set test's plan of the packed layout (_plan)
        # the packed layout of an engine with the detangling check (it reports summary.nesting) passed its final check:
        # a pair in its packed relative pose needs no new extraction test
        self.trust_base = kind == "result" and self.nest_on and isinstance(self.summary0.get("nesting"), list)

    # ------------------------------------------------------------------ poses
    def _orient_index(self, t, R, oi0, keep=()):
        """the index of rotation R in t.orients (the packed copy's own first); a new one (a turn the packer did not
        list) gets its penalty and terms - O-XSEC only depends on the z row, so a Z turn keeps the packed
        orientation's (as Packer._add_spins), a turn about X / Y or an orient computes its own. The engine's lists keep
        their indices; the editor's own (beyond them) are at most EDIT_ORIENTS per template: past that the least
        recently used one that no pose in use holds (keep: the indices of t this pose took already; the last
        validation's; a saved layout's: _pin) takes the new rotation (_reuse)"""
        if t.orients is not None and oi0 < len(t.orients) and np.abs(np.asarray(t.orients[oi0]) - R).max() < 1e-6:
            return oi0
        slots = getattr(t, "_edit_slots", None)
        if slots is None:                                # first sight: the engine's list ends here
            slots = t._edit_slots = OrderedDict()
            t._edit_n0, t._edit_pins = len(t.orients or []), set()
        if t.orients:
            d = np.abs(np.asarray(t.orients, float) - R).max(axis=(1, 2))
            j = int(np.argmin(d))
            if d[j] < 1e-6:
                if j in slots:
                    slots.move_to_end(j)
                return j
        mode = (t.rules or {}).get("orientation", "auto")
        base_terms = (t.terms[oi0] if t.terms and oi0 < len(t.terms) else None) or {}
        if mode == "auto" and t.source != pc.CAGE_SRC and t.penalty is not None:
            prio = pc.part_weights(t, self.s)
            R0 = np.asarray(t.orients[oi0], float) if t.orients and oi0 < len(t.orients) else None
            if R0 is not None and float(np.abs(R0[2] - np.asarray(R, float)[2]).max()) < 1e-6:
                p, tm = pc.hp_penalty(t, R, prio)
                xs = float(base_terms.get("xsec", 0.0))
                pen, tm = p + float(prio.get("xsec", 0.0)) * xs, dict(tm, xsec=xs)
            else:                                        # the z row changed: its own cross-section term
                pen, tm = pc.hp_penalty(t, R, prio, with_xsec=True)
        elif t.source == pc.CAGE_SRC and getattr(t, "cage_members", None) and t.penalty is not None \
                and oi0 < len(t.penalty):
            # the cage block (a turn about Z): within its lock while its contents stay in theirs, else above it by
            # their excess, as Packer._cage_turns rates the engine's turns (J1 counts it as a relaxed copy)
            c = pc.cage_turn_cost(t, R, self.s)[0]
            p0 = float(t.penalty[oi0])
            pen, tm = (max(p0, t.pen_lock) + c if c > 1e-9 and math.isfinite(t.pen_lock) else p0), base_terms or None
        else:
            pen, tm = 0.0, None
        if len(slots) >= EDIT_ORIENTS:
            last = zip(self.base, self._last[3]) if self._last is not None else ()
            busy = set(keep) | t._edit_pins | {int(i) for b, i in last if b["t"] is t}
            j = next((i for i in slots if i not in busy), None)
            if j is not None:
                del slots[j]
                self._reuse(t, j, R, pen, tm)
                slots[j] = None
                return j
        if t.orients is None:
            t.orients, t.penalty, t.terms = [], np.zeros(0), []
        t.orients.append(np.asarray(R, float).copy())
        t.penalty = np.r_[np.asarray(t.penalty if t.penalty is not None else [], float), pen]
        if t.terms is None:
            t.terms = [None] * (len(t.orients) - 1)
        t.terms.append(tm)
        slots[len(t.orients) - 1] = None
        return len(t.orients) - 1

    @staticmethod
    def _reuse(t, j, R, pen, tm):
        """editor orientation j of t to rotation R: its penalty and terms, and none of its caches of the old one
        (extents, profile, kernels; a profile keyed by the z row stays - it is the row's)"""
        t.orients[j] = np.asarray(R, float).copy()
        t.penalty[j] = pen
        t.terms[j] = tm
        t.ext.pop(j, None)
        t.profiles.pop(j, None)
        for k in list(t.kernels):
            if (not isinstance(k, tuple) and k == j) or (isinstance(k, tuple) and len(k) > 1 and (
                    (k[0] in _KERNEL_KEYS and k[1] == j) or (k[0] == "room" and k[-1] == j))):
                del t.kernels[k]

    def _pin(self, placed):
        """the orientations of saved placements (the job's result, its exports) are never reused"""
        for p in placed:
            t = p.template
            if getattr(t, "_edit_slots", None) is not None and p.orient_index >= t._edit_n0:
                t._edit_pins.add(int(p.orient_index))

    def _ext(self, t, oi):
        return pc.orient_ext(t, oi)

    def _ensure_kernel(self, t, oi):
        """the XY column map of a new orientation (P-HOMOG of J), at the packer's pitch, when the part has its samples"""
        if ("col", oi) in t.kernels or t.pts is None:
            return
        try:
            if self.pk is None:
                self.pk = pc.Packer(self.s, log=None)
            self.pk.kernel(t, oi)
        except Exception:
            pass

    def rating(self, t, R):
        """knapsack_rules.rate_orientation of template t in rotation R with the layout's settings (O-XSEC included, no
        face map), cached by rotation - a move does not change it"""
        key = (id(t), tuple(np.round(np.asarray(R, float), 9).ravel().tolist()))
        hit = self.rcache.get(key)
        if hit is None:
            hit = pr.rate_orientation(t, R, self.s, pc.part_weights(t, self.s), with_xsec=True, mask=False,
                                      issues=False)
            self.rcache[key] = hit
            while len(self.rcache) > 4096:
                self.rcache.popitem(last=False)
        return hit

    def _orient_row(self, u, R, OI):
        """the orientation of a unit for the editor's issue bar: the rating now and as packed (rate_orientation, the
        same numbers as the app's rate endpoints), the lock and whether the part's orientation rule allows it; None
        for the small-parts cage"""
        if u["cage"]:
            return None
        j = u["members"][0]
        e = self.base[j]
        t = e["t"]
        now, packed = self.rating(t, R[j]), self.rating(t, e["R"])
        top = lambda r: [{k: x[k] for k in ("term", "rule", "title", "value", "weight", "contribution")}
                         for x in r["explain"] if x["contribution"] > ORIENT_MIN][:ORIENT_TOP]
        lock = float(t.pen_lock) if t.pen_lock is not None and math.isfinite(t.pen_lock) else None
        return dict(pen=round(now["penalty"], 4), pen_packed=round(packed["penalty"], 4),
                    in_lock=bool(pc.in_lock(t, OI[j])), lock=lock,
                    loosened=bool(OI[j] in (getattr(t, "loose_idx", None) or ())),
                    allowed=bool(pc.allowed_orientation(R[j], t.rules or {})),
                    R=np.round(R[j], 6).tolist(), R_packed=np.round(e["R"], 6).tolist(),
                    explain_now=top(now), explain_packed=top(packed))

    def reoriented(self, moves):
        """[(unit name, template, copy, packed R, R now)] of the parts the moves turned beyond a Z spin (their z row
        changed) - the orientation labels of a saved edit (knapsack_learn.label_orient_edit); not the cage"""
        moves = clean_moves(moves)
        with self.lock:
            R = self.poses(moves)[0]
            out = []
            for u in self.units:
                j = u["members"][0]
                e = self.base[j]
                if u["cage"] or float(np.abs(R[j][2] - e["R"][2]).max()) <= 1e-6:
                    continue
                out.append((u["name"], e["t"], int(e["copy"]), e["R"].copy(), np.asarray(R[j], float).copy()))
            return out

    def turn_between(self, before, after, part):
        """the turn of one adjustment step (knapsack_learn.adjustment_turn): dict(name, key (the template's uid or
        name: the learning record's part key), copy, R_from, R_to, seen = the terms the editor rated both with - the
        layout's own template, cached by the validations) when the unit of `part` has another z row after the moves
        `after` than after `before` (a turn beyond a Z spin); None otherwise, for the cage or an unknown part"""
        before, after = clean_moves(before), clean_moves(after)
        with self.lock:
            ui = self.unit_of.get(part)
            if ui is None or self.units[ui]["cage"]:
                return None
            j = self.units[ui]["members"][0]
            R0, R1 = self.poses(before)[0][j], self.poses(after)[0][j]
            if float(np.abs(R1[2] - R0[2]).max()) <= 1e-6:
                return None
            e = self.base[j]
            t = e["t"]
            return dict(name=self.units[ui]["name"], key=t.uid or t.name, copy=int(e["copy"]), R_from=R0.copy(),
                        R_to=R1.copy(), seen=[self.rating(t, R)["terms"] for R in (R0, R1)])

    def poses(self, moves):
        """the layout after the moves: per base placement (R, t, orientation index) and per unit (shift, turn)"""
        R = [e["R"].copy() for e in self.base]
        T = [e["tr"].copy() for e in self.base]
        shift = [np.zeros(3) for _ in self.units]
        turn = [0 for _ in self.units]
        for k, m in enumerate(moves):
            ui = self.unit_of.get(m["part"])
            if ui is None:
                raise ValueError(f"move {k + 1}: unknown part {m['part']!r}")
            u = self.units[ui]
            if m["op"] == "move":
                d = np.asarray(m["d"], float)
                for j in u["members"]:
                    T[j] = T[j] + d
                shift[ui] = shift[ui] + d
            elif m["op"] == "rotate" and m.get("axis", "z") == "z":
                Rz = ROT_Z[m["deg"]]
                lo, hi = self._unit_box(u, R, T)
                c = np.array([(lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, 0.0])
                for j in u["members"]:
                    R[j] = Rz @ R[j]
                    T[j] = Rz @ (T[j] - c) + c
                turn[ui] = (turn[ui] + m["deg"]) % 360
            else:                                        # a turn about X / Y, or an absolute orientation
                if m["op"] == "rotate":
                    Rr = ROT_AX[m["axis"]][m["deg"]]
                else:
                    j0 = u["members"][0]
                    Rr = pr.nearest_rotation(m["R"]) @ R[j0].T
                if u["cage"] and not _about_z(Rr):
                    raise ValueError(f"move {k + 1}: the small-parts cage only turns about Z")
                lo, hi = self._unit_box(u, R, T)
                c = (lo + hi) / 2.0
                for j in u["members"]:
                    R[j] = Rr @ R[j]
                    T[j] = Rr @ (T[j] - c) + c
                lo2, hi2 = self._unit_box(u, R, T)
                d = np.array([c[0] - (lo2[0] + hi2[0]) / 2.0, c[1] - (lo2[1] + hi2[1]) / 2.0, lo[2] - lo2[2]])
                for j in u["members"]:                   # the box keeps its XY centre and its bottom
                    T[j] = T[j] + d
        OI = []
        for j, e in enumerate(self.base):
            # unchanged, or a member of the cage (its orientation index is the cage packing's, not of its world R:
            # J judges the cage as its block, placements() turns that)
            if np.abs(R[j] - e["R"]).max() < 1e-9 or self.units[self.unit_of[e["name"]]]["cage"]:
                OI.append(e["oi"])
            else:
                keep = [OI[i] for i in range(j) if self.base[i]["t"] is e["t"]]   # its copies' indices so far
                oi = self._orient_index(e["t"], R[j], e["oi"], keep=keep)
                self._ensure_kernel(e["t"], oi)
                OI.append(oi)
        return R, T, OI, shift, turn

    def _member_box(self, j, R, T, OI=None):
        """bounds of a placement from its rotation (the extremes of the hull's vertices, as orient_ext) - not from its
        orientation index: the engine indexes the cage and its contents by the cage packing"""
        t = self.base[j]["t"]
        key = (id(t), _pose_key(R[j], np.zeros(3)))
        hit = self._ext_cache.get(key)
        if hit is None:
            V = self._hull(t) @ np.asarray(R[j], float).T
            hit = self._ext_cache[key] = (V.min(0), V.max(0))
            if len(self._ext_cache) > 4096:
                self._ext_cache.pop(next(iter(self._ext_cache)))
        return hit[0] + T[j], hit[1] + T[j]

    def _hull(self, t):
        h = getattr(t, "_edit_hull", None)
        if h is None:
            h = np.asarray(t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices, float)
            t._edit_hull = h
        return h

    def _unit_box(self, u, R, T, OI=None):
        los, his = zip(*(self._member_box(j, R, T, OI) for j in u["members"]))
        return np.min(los, axis=0), np.max(his, axis=0)

    def _bodies(self, u, R, T, OI):
        """the meshes a unit is judged by: its template; the cage: the block the engine packed (one body), else the
        cage and its contents"""
        if u["block"] is not None:                       # the block's pose is the cage's (expand_cage)
            j = u["members"][0]
            return [(u["block"][0], R[j], T[j])]
        return [(self.base[j]["t"], R[j], T[j]) for j in u["members"]]

    # ------------------------------------------------------------------ exact measures (cached by pose)
    def _bvh(self, t):
        if t.bvh is None:
            t.bvh = pc.make_bvh(t.mesh)
        return t.bvh

    def _cache_put(self, c, key, v):
        c[key] = v
        while len(c) > CACHE_N:
            c.popitem(last=False)

    def _pair_dist(self, bi, bj):
        """exact distance of two bodies (template, R, t): FCL on the BVH models (0 or less: they touch or overlap)"""
        (ti, Ri, Ti), (tj, Rj, Tj) = bi, bj
        key = (id(ti), _pose_key(Ri, Ti), id(tj), _pose_key(Rj, Tj))
        hit = self.dcache.get(key)
        if hit is None:
            key2 = (id(tj), _pose_key(Rj, Tj), id(ti), _pose_key(Ri, Ti))
            hit = self.dcache.get(key2)
        if hit is None:
            oa = fcl.CollisionObject(self._bvh(ti), fcl.Transform(np.asarray(Ri, float), np.asarray(Ti, float)))
            ob = fcl.CollisionObject(self._bvh(tj), fcl.Transform(np.asarray(Rj, float), np.asarray(Tj, float)))
            hit = float(pc.dist(oa, ob))
            self._cache_put(self.dcache, key, hit)
        return hit

    def _inside(self, bi, bj):
        """body bi lies inside the solid of body bj (FCL measures surfaces only)"""
        if _INSIDE is None:
            return False
        (ti, Ri, Ti), (tj, Rj, Tj) = bi, bj
        if not tj.mesh.is_watertight:
            return False
        v = np.asarray(ti.mesh.vertices[0], float) @ np.asarray(Ri).T + Ti
        return bool(_INSIDE(np.asarray(tj.mesh.vertices, float), np.asarray(tj.mesh.faces), (v - Tj) @ np.asarray(Rj)))

    def _world(self, bodies):
        import trimesh
        ms = []
        for t, R, T in bodies:
            m = t.mesh.copy()
            M = np.eye(4); M[:3, :3] = R; M[:3, 3] = T
            m.apply_transform(M)
            ms.append(m)
        return ms[0] if len(ms) == 1 else trimesh.util.concatenate(ms)

    def _unit_volume(self, u):
        key = u["name"]
        if key not in self.vol:
            if u["block"] is not None:
                self.vol[key] = float(pc.hull_volume(u["block"][0])) if hasattr(pc, "hull_volume") else \
                    float(u["block"][0].mesh.convex_hull.volume)
            else:
                self.vol[key] = sum(float(self.base[j]["t"].mesh.convex_hull.volume) for j in u["members"])
        return self.vol[key]

    def _cvx(self, t):
        """the convex hull of a template as an FCL convex solid (GJK distance: <= 0 when the hulls overlap or nest)"""
        c = getattr(t, "_edit_cvx", None)
        if c is None:
            h = t.mesh.convex_hull
            F = np.asarray(h.faces, np.int64)
            c = t._edit_cvx = fcl.Convex(np.asarray(h.vertices, float), len(F), np.hstack([np.full((len(F), 1), 3), F]).ravel())
        return c

    def _hull_dist(self, bi, bj):
        (ti, Ri, Ti), (tj, Rj, Tj) = bi, bj
        oa = fcl.CollisionObject(self._cvx(ti), fcl.Transform(np.asarray(Ri, float), np.asarray(Ti, float)))
        ob = fcl.CollisionObject(self._cvx(tj), fcl.Transform(np.asarray(Rj, float), np.asarray(Tj, float)))
        return float(pc.dist(oa, ob))

    def _extract(self, ui, uj, bodies, boxes, need, R, T):
        """P-NEST: the pair comes apart along a straight path keeping the gap - the test of the engine's final check
        (knapsack_core.nesting_check: the smaller part moves, the 26 lattice directions and the parts' own axes, an
        exact sampled FCL sweep). Returns (ok, direction or None, the inner unit's index); ok None without the engine's
        test. Shortcuts that never decide differently from it:
          * a pair whose relative pose is the packed one passed the engine's final check (app jobs of an engine that
            reports summary.nesting);
          * convex hulls at least need + HULL_MARGIN apart: every lattice direction pointing away from their separating
            plane keeps the parts that far apart along its whole path (the parts lie in their hulls, and the plane
            separates them more the further they move), so the engine's sweep finds a way out - no sweep needed;
        the rest is swept with the engine's pair_way on the parts' own BVH models (what detangle_ok runs on world
        meshes), else detangle_ok itself. The 4th item: (lower bound of the distance along the path, path length) when
        a sweep measured them, else None."""
        g, h, rel, packed = self._pair_pose(ui, uj, R, T)
        if packed:
            return True, None, g, None
        key = (g, h) + rel + (round(need, 4),)
        hit = self.ncache.get(key)
        if hit is None:
            single = len(bodies[g]) == 1 and len(bodies[h]) == 1
            if single and self._hull_dist(bodies[g][0], bodies[h][0]) >= need + HULL_MARGIN:
                hit = (True, None, g, None)
            elif single and hasattr(pc, "pair_way"):
                (tg, Rg, Tg), (th, Rh, Th) = bodies[g][0], bodies[h][0]
                obj_h = fcl.CollisionObject(self._bvh(th), fcl.Transform(np.asarray(Rh, float), np.asarray(Th, float)))
                w = pc.pair_way(self._bvh(tg), np.asarray(Rg, float), np.asarray(Tg, float), boxes[g][0], boxes[g][1], obj_h,
                                boxes[h][0], boxes[h][1], float(need), [np.asarray(Rh, float), np.asarray(Rg, float)])
                hit = (w is not None, None if w is None else [float(x) for x in w[0]], g,
                       None if w is None else (float(w[1]), float(w[2])))
            else:
                frames = [np.asarray(bodies[h][0][1], float), np.asarray(bodies[g][0][1], float)]
                d = _detangle(self._world(bodies[g]), self._world(bodies[h]), float(need), frames)
                hit = (None, None, g, None) if isinstance(d, str) else ((d is not None), d, g, None)
            self._cache_put(self.ncache, key, hit)
        return hit

    def _pair_pose(self, ui, uj, R, T):
        """(the smaller unit, the larger, their relative pose key, whether it is the packed one and the engine's final
        check passed it - an app job of an engine that reports summary.nesting)"""
        vi, vj = self._unit_volume(self.units[ui]), self._unit_volume(self.units[uj])
        g, h = (ui, uj) if (vi, ui) <= (vj, uj) else (uj, ui)
        jg, jh = self.units[g]["members"][0], self.units[h]["members"][0]
        rel = _pose_key(R[jg], T[jg] - T[jh]) + _pose_key(R[jh], np.zeros(3))
        packed = False
        if self.trust_base:
            bg, bh = self.base[jg], self.base[jh]
            packed = rel == _pose_key(bg["R"], bg["tr"] - bh["tr"]) + _pose_key(bh["R"], np.zeros(3))
        return g, h, rel, packed

    def _share(self, g, h, R, T, box_h):
        """the engine's nest_share of unit g in unit h (the share of g's surface in h's convex hull), cached by the
        pair's relative pose; first a cheap upper bound - the share of g's surface whose sample points lie in h's
        bounding box (the hull lies in it): below NEST_SHARE the hull test is not needed"""
        ug, uh = self.units[g], self.units[h]
        tg = ug["block"][0] if ug["block"] is not None else self.base[ug["members"][0]]["t"]
        th = uh["block"][0] if uh["block"] is not None else self.base[uh["members"][0]]["t"]
        jg, jh = ug["members"][0], uh["members"][0]
        key = (g, h) + _pose_key(R[jg], T[jg] - T[jh]) + _pose_key(R[jh], np.zeros(3))
        hit = self.scache.get(key)
        if hit is None:
            hit = None
            geo = getattr(pc, "_nest_geom", None)
            if geo is not None:
                C, W = geo(tg)[3:5]
                P = C @ np.asarray(R[jg], float).T + np.asarray(T[jg], float)
                inb = np.all((P >= np.asarray(box_h[0]) - 0.5) & (P <= np.asarray(box_h[1]) + 0.5), axis=1)
                if float(W[inb].sum()) < float(getattr(pc, "NEST_SHARE", 0.5)):
                    hit = float(W[inb].sum())                 # an upper bound below the limit: not nested
            if hit is None:
                hit = float(pc.nest_share(tg, R[jg], T[jg], th, R[jh], T[jh]))
            self._cache_put(self.scache, key, hit)
        return hit

    def _nested_rows(self, cand, R, T, boxes):
        """summary.nesting of the layout after the moves, as the engine's final check lists it (nesting_check): a unit
        is nested when at least NEST_SHARE of its surface lies in the convex hull of a larger unit whose box overlaps
        its own (nest_share), with the smallest such host, the direction it comes out, the distance kept on the way
        and the requirement. cand: [(inner unit, host unit, direction, (lower bound, path) or None, need)] of the pairs
        that come apart. A pair still in its packed relative pose keeps the engine's own row (direction, distance)."""
        if getattr(pc, "nest_share", None) is None or not cand:
            return []
        lim = float(getattr(pc, "NEST_SHARE", 0.5))
        packed = {(r.get("copy"), r.get("host")): r for r in (self.summary0.get("nesting") or []) if isinstance(r, dict)}
        hosts = {}
        for g, h, dirn, meas, need in cand:
            ug, uh = self.units[g], self.units[h]
            if self._unit_volume(uh) <= self._unit_volume(ug):
                continue
            if ug["block"] is None and len(ug["members"]) != 1 or uh["block"] is None and len(uh["members"]) != 1:
                continue                                  # a cage without its block: judged by its parts' gaps only
            if self._share(g, h, R, T, boxes[h]) >= lim:
                hosts.setdefault(g, []).append((self._unit_volume(uh), h, dirn, meas, need))
        rows = []
        for g in sorted(hosts):
            _, h, dirn, meas, need = min(hosts[g], key=lambda x: (x[0], x[1]))
            cn, hn = self.units[g]["name"], self.units[h]["name"]
            row = dict(copy=cn, host=hn, direction=dirn, clearance_mm=None, required_mm=round(float(need), 2), path_mm=None)
            if meas is not None:
                lb, s = meas
                row.update(clearance_mm=round(lb, 2) if math.isfinite(lb) else None, path_mm=round(s, 1))
            old = packed.get((cn, hn))
            if dirn is None and old is not None:              # unmoved against each other: the engine's own row
                row.update(direction=old.get("direction"), clearance_mm=old.get("clearance_mm"),
                           path_mm=old.get("path_mm"), required_mm=old.get("required_mm", row["required_mm"]))
            rows.append(row)
        return rows

    def _entangled(self, todo, reasons, bodies):
        """the pairs of the set test: (neighbours, gap needs) of the units whose boxes overlap (todo: (i, j, need)) and
        that pass the box, gap and pair tests - two parts whose convex hulls stay need + HULL_MARGIN apart are not
        entangled and never block each other in a lock of several parts here (a jam of convex parts is left to the
        save's final check, which takes every pair into account)"""
        nb, need = {}, {}
        for i, j, nd in todo:
            if reasons is not None and (reasons[i] or reasons[j]):
                continue
            if len(bodies[i]) == 1 and len(bodies[j]) == 1 and \
                    self._hull_dist(bodies[i][0], bodies[j][0]) >= float(nd) + HULL_MARGIN:
                continue
            nb.setdefault(i, []).append(j)
            nb.setdefault(j, []).append(i)
            need[(i, j)] = need[(j, i)] = float(nd)
        return nb, need

    def _free_fn(self, bodies, boxes, R, T, need, cnt):
        """free(i, j, d) of take_apart for the units after the moves: unit i moved along d comes away from unit j keeping
        their gap - the engine's exact sweep (sweep_clear), cached by the pair's relative pose; first the hull shortcut
        (hulls need + HULL_MARGIN apart that do not come closer on the first HULL_STEP of the move never come closer
        than HULL_STEP / 2 along it: their distance along a straight move is convex in the path length)"""
        sb, objs, hulls = {}, {}, {}

        def body(k):                                     # (BVH, R, t) of a unit: its one body, else its world mesh
            if k not in sb:
                b = bodies[k]
                if len(b) == 1:
                    sb[k] = (self._bvh(b[0][0]), np.asarray(b[0][1], float), np.asarray(b[0][2], float))
                else:
                    sb[k] = (pc.make_bvh(self._world(b)), np.eye(3), np.zeros(3))
                objs[k] = fcl.CollisionObject(sb[k][0], fcl.Transform(sb[k][1], sb[k][2]))
            return sb[k]

        def hull_free(i, j, d):
            if len(bodies[i]) != 1 or len(bodies[j]) != 1:
                return False
            if (i, j) not in hulls:
                hulls[(i, j)] = self._hull_dist(bodies[i][0], bodies[j][0])
            h0 = hulls[(i, j)]
            if h0 < need[(i, j)] + HULL_MARGIN:
                return False
            ti, Ri, Ti = bodies[i][0]
            return self._hull_dist((ti, Ri, np.asarray(Ti, float) + HULL_STEP * np.asarray(d, float)), bodies[j][0]) \
                >= h0 - 1e-6

        def free(i, j, d):
            ji, jj = self.units[i]["members"][0], self.units[j]["members"][0]
            key = ("set", i, j) + _pose_key(R[ji], T[ji] - T[jj]) + _pose_key(R[jj], np.zeros(3)) \
                + tuple(np.round(np.asarray(d, float), 6).tolist()) + (round(need[(i, j)], 4),)
            hit = self.ncache.get(key)
            if hit is None:
                if hull_free(i, j, d):
                    hit = True
                else:
                    bi, Ri, Ti = body(i)
                    body(j)
                    hit = bool(pc.sweep_clear(bi, Ri, Ti, boxes[i][0], boxes[i][1], objs[j], boxes[j][0], boxes[j][1],
                                              d, need[(i, j)])[0])
                    cnt[0] += 1
                self._cache_put(self.ncache, key, hit)
            return hit
        return free

    @staticmethod
    def _groups(nb):
        """the connected groups of the neighbour graph"""
        seen, groups = set(), []
        for k0 in sorted(nb):
            if k0 in seen:
                continue
            grp, stack = [], [k0]
            seen.add(k0)
            while stack:
                k = stack.pop()
                grp.append(k)
                for x in nb[k]:
                    if x not in seen:
                        seen.add(x)
                        stack.append(x)
            groups.append(sorted(grp))
        return groups

    def _plan(self):
        """(plan, stuck) of the packed layout for the set test: [(unit, direction)] in the order its units came apart
        and the units that did not - the engine's final check (summary nest_check.order / stuck of an app job), else
        taken apart here once (the training box, a job of an older engine)"""
        if self._plan0 is None:
            nc0 = self.summary0.get("nest_check") if isinstance(self.summary0.get("nest_check"), dict) else {}
            name_of = {}
            for k, u in enumerate(self.units):
                name_of[u["name"]] = k
                for m in u["members"]:
                    name_of.setdefault(self.base[m]["name"], k)
            if self.trust_base and isinstance(nc0.get("order"), list):
                plan = [(name_of[str(r[0])], r[1]) for r in nc0["order"]
                        if isinstance(r, (list, tuple)) and len(r) == 2 and str(r[0]) in name_of]
                stuck = {name_of[str(x)] for x in nc0.get("stuck") or [] if str(x) in name_of}
            else:
                R0 = [e["R"] for e in self.base]
                T0 = [e["tr"] for e in self.base]
                boxes = [self._unit_box(u, R0, T0) for u in self.units]
                bodies = [self._bodies(u, R0, T0, None) for u in self.units]
                todo = [(i, j, max(self.units[i]["req"], self.units[j]["req"])) for i in range(len(self.units))
                        for j in range(i + 1, len(self.units)) if _box_overlap(*boxes[i], *boxes[j])]
                nb, need = self._entangled(todo, None, bodies)
                free = self._free_fn(bodies, boxes, R0, T0, need, [0])
                plan, stuck = [], set()
                for grp in self._groups(nb):
                    stuck |= set(pc.take_apart(grp, {k: nb[k] for k in grp},
                                               {k: self._unit_volume(self.units[k]) for k in grp},
                                               {k: boxes[k][0] for k in grp}, {k: boxes[k][1] for k in grp},
                                               {k: np.asarray(bodies[k][0][1], float) for k in grp}, free, seq=plan))
            self._plan0 = (plan, stuck)
        return self._plan0

    def _sets(self, todo, reasons, bodies, boxes, R, T):
        """P-NEST for sets of parts, the engine's final check (knapsack_core.take_apart): the units that pass the box,
        gap and pair tests and are entangled (_entangled), grouped; a group of three or more is taken apart one unit at a
        time, each with one straight move that keeps the gap to the units still there (exact sampled FCL sweeps, cached
        by the pair's relative pose). The units not moved go first, in the order and along the directions they came
        apart in the packed layout (_plan: known to clear the unmoved units that came out after them, so only the moved
        ones around them are swept); a group of unmoved units that came apart there still does. A group of two is
        decided by the pair test. Returns ([groups of units that cannot be taken apart], sweeps)."""
        take = getattr(pc, "take_apart", None)
        if take is None or not todo:
            return [], 0
        nb, need = self._entangled(todo, reasons, bodies)
        groups = [g for g in self._groups(nb) if len(g) >= 3]
        if not groups:
            return [], 0
        cnt = [0]
        free = self._free_fn(bodies, boxes, R, T, need, cnt)

        def unmoved(k):
            j = self.units[k]["members"][0]
            return float(np.abs(R[j] - self.base[j]["R"]).max()) < 1e-9 and float(np.abs(T[j] - self.base[j]["tr"]).max()) < 1e-9

        nc0 = self.summary0.get("nest_check") if isinstance(self.summary0.get("nest_check"), dict) else {}
        out = []
        for grp in groups:
            still = {k for k in grp if unmoved(k)}
            if len(still) == len(grp):
                if self.trust_base:                      # the engine's verdict on the packed layout
                    names = {self.base[m]["name"] for k in grp for m in self.units[k]["members"]} | \
                        {self.units[k]["name"] for k in grp}
                    if not names & {str(x) for x in nc0.get("stuck") or []}:
                        continue                         # as packed: it came apart
                elif not still & self._plan()[1]:
                    continue
            left = take(grp, {k: nb[k] for k in grp}, {k: self._unit_volume(self.units[k]) for k in grp},
                        {k: boxes[k][0] for k in grp}, {k: boxes[k][1] for k in grp},
                        {k: np.asarray(bodies[k][0][1], float) for k in grp}, free,
                        plan=[(k, d) for k, d in self._plan()[0] if k in still])
            if left:
                out.append(list(left))
        return out, cnt[0]

    # ------------------------------------------------------------------ validation
    def validate(self, moves, summary=True):
        """the checks of the final check on the layout after the moves: {ok, parts: [{name, ok, min_gap_mm, reasons,
        notes, moved, shift_mm, turn_deg, out_of_lock, members, poses}], invalid, summary, checks, timing}"""
        moves = clean_moves(moves)
        with self.lock:
            t0 = time.time()
            R, T, OI, shift, turn = self.poses(moves)
            s = self.s
            lim_lo = np.array([s.wall_xy, s.wall_xy, s.wall_z], float) + pc.TESS_TOL
            lim_hi = np.asarray(s.box, float) - np.array([s.wall_xy, s.wall_xy, s.wall_top], float) - pc.TESS_TOL
            n = len(self.units)
            boxes = [self._unit_box(u, R, T, OI) for u in self.units]
            bodies = [self._bodies(u, R, T, OI) for u in self.units]
            reasons = [[] for _ in range(n)]
            notes = [[] for _ in range(n)]
            near = [float("inf")] * n
            nearest = [None] * n
            # box clearances (Packer.lim_lo / lim_hi: the walls + the tessellation tolerance)
            for i, (lo, hi) in enumerate(boxes):
                for ax, nm in ((0, "x"), (1, "y")):
                    if lo[ax] < lim_lo[ax] - TOL:
                        reasons[i].append(f"side wall clearance {lo[ax]:.2f} mm at {nm} = 0, needs {s.wall_xy:g} mm")
                    if hi[ax] > lim_hi[ax] + TOL:
                        reasons[i].append(f"side wall clearance {s.box[ax] - hi[ax]:.2f} mm at {nm} = {s.box[ax]:g}, "
                                          f"needs {s.wall_xy:g} mm")
                if lo[2] < lim_lo[2] - TOL:
                    reasons[i].append(f"floor clearance {lo[2]:.2f} mm, needs {s.wall_z:g} mm")
                if hi[2] > lim_hi[2] + TOL:
                    reasons[i].append(f"ceiling clearance {s.box[2] - hi[2]:.2f} mm, needs {s.wall_top:g} mm")
            # gaps (Packer.check: max(gap_i, gap_j) + 2 TESS_TOL), nearest parts (final_check: exact up to NEAR_MM)
            near_mm = max(NEAR_MM, max((u["req"] for u in self.units), default=0.0) + 5.0)
            n_exact = n_nest = 0
            nest_rows, nest_todo = [], []
            for i in range(n):
                for j in range(i + 1, n):
                    need = max(self.units[i]["req"], self.units[j]["req"])
                    req = need + 2 * pc.TESS_TOL
                    bd = _box_dist(boxes[i][0], boxes[i][1], boxes[j][0], boxes[j][1])
                    if bd >= max(near_mm, req):
                        d = bd
                    else:
                        d = min(self._pair_dist(a, b) for a in bodies[i] for b in bodies[j])
                        n_exact += 1
                        if d > 0 and bd <= 0:                     # one inside the other's solid?
                            for (x, y) in ((i, j), (j, i)):
                                bx, by_ = boxes[x], boxes[y]
                                if np.all(bx[0] >= by_[0] - 1e-6) and np.all(bx[1] <= by_[1] + 1e-6) and any(
                                        self._inside(a, b) for a in bodies[x][:1] for b in bodies[y]):
                                    d = -1.0
                                    reasons[x].append(f"inside {self.units[y]['name']}")
                                    reasons[y].append(f"{self.units[x]['name']} lies inside it")
                    for a, b in ((i, j), (j, i)):
                        if d < near[a]:
                            near[a], nearest[a] = d, self.units[b]["name"]
                    if d < req - 1e-9:
                        if d <= 0:
                            txt = "touches or overlaps"
                        else:
                            txt = f"gap {d:.2f} mm to"
                        tail = f" (needs {need:g} mm" + (" + 0.1 mm mesh tolerance)" if d >= need - 1e-9 else ")")
                        if d > -0.5:                               # 'inside' is already said
                            reasons[i].append(f"{txt} {self.units[j]['name']}{tail if d > 0 else ''}")
                            reasons[j].append(f"{txt} {self.units[i]['name']}{tail if d > 0 else ''}")
                    elif self.nest_on and _box_overlap(boxes[i][0], boxes[i][1], boxes[j][0], boxes[j][1]):
                        nest_todo.append((i, j, need))
            # nesting extraction (P-NEST) of the pairs whose boxes overlap - only between parts that pass box and gaps:
            # a part that breaks either is invalid whatever its way out, and a sweep is the slow part of a validation
            trapped = []
            for i, j, need in nest_todo:
                if reasons[i] or reasons[j]:
                    g, h, _, packed = self._pair_pose(i, j, R, T)
                    if packed:                            # unmoved against each other: still nested as packed
                        nest_rows.append((g, h, None, None, need))
                    continue
                ok, dirn, g, meas = self._extract(i, j, bodies, boxes, need, R, T)
                n_nest += 1
                h = j if g == i else i
                if ok is False:
                    trapped.append((g, h))
                    reasons[g].append(f"cannot be taken out of {self.units[h]['name']}: no straight way out "
                                      f"keeping {need:g} mm (P-NEST)")
                    reasons[h].append(f"traps {self.units[g]['name']} (P-NEST)")
                elif ok:
                    nest_rows.append((g, h, None if dirn is None else [round(float(x), 4) for x in dirn], meas, need))
            # the parts taken apart one by one (P-NEST, the engine's take_apart): a set of three or more parts whose boxes
            # overlap can be locked together although every pair of it comes apart (rings linked as a set)
            stuck, n_set = self._sets(nest_todo, reasons, bodies, boxes, R, T)
            for grp in stuck:
                for i in grp:
                    others = [self.units[k]["name"] for k in grp if k != i]
                    reasons[i].append("locked together with " + ", ".join(others[:3]) + (" ..." if len(others) > 3 else "")
                                      + ": no straight move takes one of them out of the others keeping the gap (P-NEST)")
            trapped = [[self.units[g]["name"], self.units[h]["name"]] for g, h in trapped]
            # the nested parts (summary.nesting): the engine's definition, among the pairs that come apart
            nest_rows = self._nested_rows(nest_rows, R, T, boxes)
            nested_in = {r["copy"]: dict(host=r["host"], direction=r["direction"], way=dir_text(r["direction"])
                                         if r.get("direction") is not None else None) for r in nest_rows}
            holds = {}
            for r in nest_rows:                           # the selected part's panel says where it lies / what it holds
                holds.setdefault(r["host"], []).append(r["copy"])
            # orientation: a turn out of the lock (about any axis) is allowed but marked
            out_lock = [False] * n
            turned = [any(float(np.abs(R[j] - self.base[j]["R"]).max()) > 1e-9 for j in u["members"])
                      for u in self.units]
            tilted = [any(float(np.abs(R[j][2] - self.base[j]["R"][2]).max()) > 1e-6 for j in u["members"])
                      for u in self.units]
            for i, u in enumerate(self.units):
                if not turned[i]:
                    continue
                if u["block"] is not None:          # the cage: its contents turn with it (the engine's cage_turn_cost)
                    blk, bi = u["block"]
                    j0 = u["members"][0]
                    Rb = (R[j0] @ self.base[j0]["R"].T) @ np.asarray(blk.orients[bi], float)
                    c, names = pc.cage_turn_cost(blk, Rb, self.s)
                    if c > 1e-9 and pc.in_lock(blk, bi):
                        out_lock[i] = True
                        notes[i].append(f"turned out of the orientation lock of its contents ({', '.join(names)}: HP "
                                        f"penalty +{c:.2f}): counts as a relaxed copy")
                for j in u["members"]:
                    e = self.base[j]
                    t = e["t"]
                    if t.source == pc.CAGE_SRC or (t.info or {}).get("in_cage"):
                        continue
                    lz = getattr(t, "loose_idx", None) or ()
                    if (pc.in_lock(t, e["oi"]) or e["oi"] in lz) and not pc.in_lock(t, OI[j]) and OI[j] not in lz:
                        out_lock[i] = True
                        dp = float(t.penalty[OI[j]]) - float(t.penalty[e["oi"]])
                        notes[i].append(f"turned out of the orientation lock (HP penalty {float(t.penalty[e['oi']]):.2f}"
                                        f" -> {float(t.penalty[OI[j]]):.2f}, +{dp:.2f}): counts as a relaxed copy")
                    mode = (t.rules or {}).get("orientation", "auto")
                    if mode == "fixed" or not pc.allowed_orientation(R[j], t.rules or {}):
                        notes[i].append(f"turned although the part's orientation is '{mode}'")
            parts = []
            for i, u in enumerate(self.units):
                members = [self.base[j]["name"] for j in u["members"]]
                poses = {}
                for j in u["members"]:
                    M = np.eye(4); M[:3, :3] = R[j]; M[:3, 3] = T[j]
                    poses[self.base[j]["name"]] = [round(float(x), 6) for x in M.ravel()]
                parts.append(dict(name=u["name"], ok=not reasons[i], reasons=reasons[i], notes=notes[i],
                                  min_gap_mm=round(near[i], 3) if math.isfinite(near[i]) and near[i] < 1e5 else None,
                                  nearest=nearest[i] if math.isfinite(near[i]) else None,
                                  moved=bool(np.abs(shift[i]).max() > 1e-9 or turn[i] or turned[i]),
                                  shift_mm=[round(float(x), 4) for x in shift[i]], turn_deg=int(turn[i]),
                                  turned=turned[i], tilted=tilted[i],
                                  out_of_lock=out_lock[i], cage=u["cage"], members=members, poses=poses,
                                  nested_in=nested_in.get(u["name"]), holds=holds.get(u["name"], []),
                                  lo=[round(float(x), 3) for x in boxes[i][0]], hi=[round(float(x), 3) for x in boxes[i][1]],
                                  orient=self._orient_row(u, R, OI)))
            invalid = [p["name"] for p in parts if not p["ok"]]
            res = dict(ok=not invalid, invalid=invalid, parts=parts, moves=moves, n_moves=len(moves),
                       checks=dict(box=True, gaps=True, nesting=self.nest_on,
                                   nesting_note=None if self.nest_on else
                                   "nesting extraction not checked: this engine has no knapsack_core.detangle_ok"),
                       nested=nest_rows, trapped=trapped, stuck=[self.units[i]["name"] for grp in stuck for i in grp],
                       timing=dict(checks_ms=round(1000 * (time.time() - t0), 1), exact_pairs=n_exact, extraction_pairs=n_nest,
                                   set_sweeps=n_set))
            self._last = (moves, R, T, OI, shift, turn, near, nearest, res)
            if summary:
                t1 = time.time()
                res["summary"] = self.summary(moves, _state=self._last)
                res["timing"]["summary_ms"] = round(1000 * (time.time() - t1), 1)
            res["timing"]["total_ms"] = round(1000 * (time.time() - t0), 1)
            return res

    # ------------------------------------------------------------------ placements and summary
    def placements(self, moves, _state=None):
        """(expanded placements as pack() returns them, the packing view: the cage as the block the engine packed)
        after the moves - knapsack_core.Placement objects for the writers, the audit and the report"""
        moves = clean_moves(moves) if _state is None else _state[0]
        with self.lock:
            if _state is None:
                R, T, OI, *_ = self.poses(moves)
                near = None
            else:
                _, R, T, OI, _, _, near, _, _ = _state
            out = []
            for j, e in enumerate(self.base):
                t = e["t"]
                lo, hi = self._member_box(j, R, T, OI)
                obj = fcl.CollisionObject(self._bvh(t), fcl.Transform(np.asarray(R[j], float), np.asarray(T[j], float)))
                p = pc.Placement(t, e["copy"], np.asarray(R[j], float), np.asarray(T[j], float), float("inf"), obj, OI[j],
                                 lo, hi, e["gap_req"])
                p.turn = getattr(e["p"], "turn", None)
                out.append(p)
            view = []
            for u in self.units:
                if u["block"] is None:
                    view += [out[j] for j in u["members"]]
                    continue
                blk, bi = u["block"]
                j = u["members"][0]
                dR = R[j] @ self.base[j]["R"].T                 # the cage's turn since packing
                Rb = dR @ np.asarray(blk.orients[bi], float)
                oi = self._orient_index(blk, Rb, bi)
                self._ensure_kernel(blk, oi)
                elo, ehi = pc.orient_ext(blk, oi)
                pb = pc.Placement(blk, 1, Rb, np.asarray(T[j], float), float("inf"), None, oi, elo + T[j], ehi + T[j],
                                  u["req"])
                view.append(pb)
            return out, view

    def _intra_cage(self):
        """nearest distances inside the cage (contents and bars; rigid, so measured once): {name: (d, other)}"""
        if self._intra is None:
            self._intra = {}
            for u in self.units:
                if not u["cage"] or len(u["members"]) < 2:
                    continue
                ps = []
                for j in u["members"]:
                    e = self.base[j]
                    ps.append(e)
                for a in range(len(ps)):
                    for b in range(a + 1, len(ps)):
                        ea, eb = ps[a], ps[b]
                        la, ha = self._member_box(self.index[ea["name"]], [x["R"] for x in self.base],
                                                  [x["tr"] for x in self.base])
                        lb, hb = self._member_box(self.index[eb["name"]], [x["R"] for x in self.base],
                                                  [x["tr"] for x in self.base])
                        bd = _box_dist(la, ha, lb, hb)
                        d = bd if bd >= NEAR_MM else self._pair_dist((ea["t"], ea["R"], ea["tr"]), (eb["t"], eb["R"], eb["tr"]))
                        for x, y in ((ea["name"], eb["name"]), (eb["name"], ea["name"])):
                            if d < self._intra.get(x, (float("inf"), None))[0]:
                                self._intra[x] = (d, y)
        return self._intra

    def summary(self, moves, final=False, _state=None):
        """the summary of the edited layout: the packed summary with every figure of the result panel recomputed
        (knapsack_core's own functions, the job's context) and manual_edits; final=True (save): also the exact
        nesting list of the engine's final check (knapsack_core.nesting_check, when it exists)"""
        return self.build(moves, final, _state)[0]

    def build(self, moves, final=False, _state=None):
        """(summary, placements, packing view) of the layout after the moves - the placements carry their nearest-part
        distance (p.gap) as final_check sets it, for the report rows of the writers"""
        with self.lock:
            if _state is None or _state[0] != clean_moves(moves):
                self.validate(moves, summary=False)
                _state = self._last
            mv, R, T, OI, shift, turn, near, nearest, vres = _state
            placed, view = self.placements(mv, _state=_state)
            s, ctx, S0 = self.s, self.ctx, self.summary0
            unplaced = self.unplaced
            # nearest parts: between units (validate), inside the cage (rigid)
            intra = self._intra_cage()
            dmin, pair = float("inf"), None
            for i, u in enumerate(self.units):
                for j in u["members"]:
                    p = placed[j]
                    d, other = near[i], nearest[i]
                    if p.name in intra and intra[p.name][0] < d:
                        d, other = intra[p.name]
                    p.gap = d
                    if d < dmin:
                        dmin, pair = d, (p.name, other)
            lo = np.min([p.lo for p in placed], axis=0) if placed else None
            hi = np.max([p.hi for p in placed], axis=0) if placed else None
            is_cage = lambda p: p.template.source == pc.CAGE_SRC
            vol = sum(abs(p.template.mesh.volume) for p in placed)
            used_h = float(hi[2]) if placed else 0.0
            bx, by, bz = s.box
            density = dict(used=vol / (bx * by * used_h) if used_h > 0 else 0.0, box=vol / (bx * by * bz))
            A = pc.build_profile(view, ctx.nz) if view else np.zeros(ctx.nz)
            cs0 = S0.get("cross_section") or {}
            cs = dict(cs0)
            if view:
                cs.update(after=[round(float(x) / 100, 3) for x in A[:ctx.nz]], metrics_after=pc.cs_metrics(A, used_h),
                          dz_mm=pc.CS_DZ)
                # the chart compares the packed layout (dashed) with the edited one
                cs.update(before=cs0.get("after"), metrics_before=cs0.get("metrics_after"), before_label="packed",
                          after_label="edited", edited=True)
                Aw = A * pc.CS_DZ
                zz = (np.arange(len(Aw)) + 0.5) * pc.CS_DZ
                tot = Aw.sum() + 1e-9
                thirds = [float(Aw[(zz >= k * bz / 3) & (zz < (k + 1) * bz / 3)].sum()) for k in range(3)]
                density.update(thirds_share=[x / tot for x in thirds], thirds_density=[x / (bx * by * bz / 3) for x in thirds])
            J, J_terms, J_det = pc.objective(view, unplaced, ctx, detail=True)
            J_tiers = dict(J0=round(J_det["U"], 3), J1=round(J_det["J1"], 3), Js=round(J_det["Js"], 3), r=round(J_det["r"], 3),
                           soft_cap=pc.SOFT_CAP, slope=round(J_det["slope"], 6),
                           J1_terms={k: round(v, 3) for k, v in J_det["J1_terms"].items()})
            J_raw = dict(J_det["raw"])
            if s.learned_weights:                                 # rule-book terms and J1, as pack() reports them
                d_rb = pc.objective(view, unplaced, ctx, learned=False, detail=True)[2]
                J_raw, J_tiers["J1_raw"] = d_rb["raw"], round(d_rb["J1"], 3)
            ob0 = S0.get("objective") or {}
            stages = [x for x in (ob0.get("stages") or []) if x.get("stage") != "edited by hand"]
            if mv:
                stages = stages + [dict(stage="edited by hand", J=round(J, 3))]
            relaxed = sorted({p.template.name for p in view if p.template.source != pc.CAGE_SRC
                              and not pc.in_lock(p.template, p.orient_index) and not pc.is_loose(p)})
            templates_user = [t for t in self.templates if t.source != pc.CAGE_SRC]
            advice = pc.process_advice(templates_user, placed, s, density.get("used"))
            rows = pc.report_rows(placed, unplaced, s)
            out = dict(S0)
            out.update(placed=sum(1 for p in placed if not is_cage(p)), unplaced=[f"{t.name}_{c}" for t, c in unplaced],
                       min_gap_mm=float(dmin) if math.isfinite(dmin) else float("inf"), closest_pair=pair,
                       envelope_mm=[lo.tolist(), hi.tolist()] if placed else None, used_height_mm=used_h,
                       part_volume_cm3=vol / 1000, fill_ratio=vol / float(np.prod(s.box)), density=density,
                       relaxed_orientation=relaxed,
                       mean_hp_penalty=float(np.mean([p.template.penalty[p.orient_index] for p in placed])) if placed else None,
                       advice=advice, cross_section=cs if view else S0.get("cross_section"),
                       groups=pc.groups_summary(view, ctx),
                       objective=dict(ob0, J=round(J, 3), terms=J_terms, terms_raw=J_raw, tiers=J_tiers, stages=stages),
                       jumps=pc.jumps_summary(A, ctx.L1, **ctx.jt_kw) if view else None,
                       conflicts_applied=pc.conflicts_applied(placed, s, advice), parts=rows)
            # LOOSEN: the edited layout's loosened copies (a loosened copy turned by hand into its lock or into a relaxed
            # orientation is no longer one; the packed moves only of the copies still loosened)
            if S0.get("loosened") is not None:
                lz0 = S0.get("loosened") or {}
                led = type("Ledger", (), {})()
                led.loose_log, led.timing = list(lz0.get("moves") or []), {}
                out["loosened"] = pc.loosened_summary(view, ctx, led, density.get("used"), self.templates)
            # the relaxed copies' turns (strict D5, the audit's ORI-lock): unmoved only while the copy and every copy
            # placed before it still stand where they stood at its turn
            rs = S0.get("relaxed_search")
            if isinstance(rs, dict) and isinstance(rs.get("turns"), dict):
                lo_now = {p.name: np.asarray(p.lo, float) for p in placed}
                same = lambda nm, l: nm in lo_now and float(np.abs(lo_now[nm] - np.asarray(l, float)).max()) < 1e-6
                turns = {}
                for nm, tr in rs["turns"].items():
                    j = self.index.get(nm)
                    pt = getattr(self.base[j]["p"], "turn", None) if j is not None else None
                    if isinstance(tr, dict) and isinstance(pt, dict) and pt.get("lo") is not None:
                        tr = dict(tr, unmoved=bool(same(nm, pt["lo"]) and all(same(n_, l_) for n_, l_ in pt.get("before") or [])))
                    turns[nm] = tr
                out["relaxed_search"] = dict(rs, turns=turns)
            nc0 = S0.get("nest_check") if isinstance(S0.get("nest_check"), dict) else None
            if vres.get("nested") is not None and self.nest_on:
                out["nesting"] = vres["nested"]
                if nc0 is not None:                           # the draft: the editor's own checks of the edited layout
                    stuck = list(vres.get("stuck") or [])
                    out["nest_check"] = dict(nc0, nested=len(vres["nested"]), trapped=list(vres.get("trapped") or []),
                                             order_ok=not stuck, stuck=stuck, edited=bool(mv),
                                             pairs=int(vres["timing"].get("extraction_pairs", 0)),
                                             method="layout editor: the engine's per-pair test (pair_way) on the pairs "
                                                    "whose boxes overlap, and its take_apart on every set of three or "
                                                    "more; saving runs the engine's final check")
            if final and hasattr(pc, "nesting_check") and view:
                try:
                    nest = pc.nesting_check(view)
                    out["nesting"] = list(nest["nested"])
                    tr = [list(x) for x in nest.get("trapped") or []]
                    inn = {a for a, _ in tr}            # a set locked together: each of its parts with the others
                    tr += [[a, ", ".join(b for b in nest.get("stuck") or [] if b != a)] for a in nest.get("stuck") or []
                           if a not in inn and not any(a == h for _, h in tr)]
                    out["_trapped"] = tr
                    if nc0 is not None:                       # the saved layout: the engine's final check
                        out["nest_check"] = dict(nc0, pairs=nest["pairs"], nested=len(nest["nested"]), edited=bool(mv),
                                                 trapped=[list(x) for x in nest["trapped"]], order_ok=bool(nest["order_ok"]),
                                                 stuck=list(nest["stuck"]), sweeps=nest["sweeps"],
                                                 runtime_s=nest["runtime_s"], method=nc0.get("method"))
                except Exception as ex:                       # never break a save; the validation above judged it
                    out["nesting_error"] = f"{type(ex).__name__}: {ex}"
            out["manual_edits"] = self.edits_record(mv, shift, turn, vres)
            if final:                                         # the job's result from now on: its orientations stay
                self._pin(placed + view)
            return out, placed, view

    def edits_record(self, moves, shift, turn, vres):
        """summary.manual_edits: the moves from the packed layout, per moved part its shift and turn, the copies
        turned out of the orientation lock and the packed layout's figures"""
        S0 = self.summary0
        o0 = S0.get("objective") or {}
        prev = S0.get("manual_edits") if isinstance(S0.get("manual_edits"), dict) else None
        orig = (prev or {}).get("original") or dict(
            J=o0.get("J"), tiers=o0.get("tiers"), used_height_mm=S0.get("used_height_mm"),
            density_used=(S0.get("density") or {}).get("used"), min_gap_mm=S0.get("min_gap_mm"))
        parts = []
        vp = vres.get("parts") or []
        for i, u in enumerate(self.units):
            pi = vp[i] if i < len(vp) else {}
            if np.abs(shift[i]).max() > 1e-9 or turn[i] or pi.get("turned"):
                e = self.base[u["members"][0]]
                row = dict(name=u["name"], members=[self.base[j]["name"] for j in u["members"]],
                           shift_mm=[round(float(x), 4) for x in shift[i]], turn_deg=int(turn[i]),
                           from_t=[round(float(x), 4) for x in e["tr"]])
                if pi.get("tilted"):                     # turned about X / Y: the new rotation of the part
                    row.update(tilted=True, R=(pi.get("orient") or {}).get("R"))
                parts.append(row)
        return dict(moves=list(moves), n_moves=len(moves), parts=parts,
                    spun_out_of_lock=[p["name"] for p in vres["parts"] if p.get("out_of_lock")],
                    original=orig, source=self.kind, time=time.strftime("%Y-%m-%dT%H:%M:%S"))

    def label_layout(self, moves, summary=None):
        """{parts: [{name, template, rx_deg ... tz}], objective} of the layout after the moves (the copies, the cage
        contents included) - original / edited of knapsack_learn.label_layout_edit"""
        placed, _ = self.placements(moves)
        if summary is None:
            summary = self.summary(moves)
        rows = []
        for p in placed:
            r = euler_row(p.name, p.template.name, p.R, p.t)
            r["copy"] = int(p.copy)
            rows.append(r)
        return dict(parts=rows, objective=summary.get("objective"))


# =========================================================================== the app's jobs
def validate_layout(job, moves):
    """the contract of knapsack 5: the validation of a packed app job (its EditLayout, made on first use) after the
    moves -> {"parts": [{name, ok, min_gap_mm, reasons[]}, ...], "summary": {...}, ...}"""
    return layout_of(job).validate(moves)


def layout_of(job):
    """the EditLayout of an app job (knapsack_app: placed, unplaced, templates, settings, summary); the base is the
    packed layout even after edits were saved (job['edit_base'])"""
    lay = job.get("edit_layout")
    if lay is None:
        if "placed" not in job:
            raise LookupError("this result is no longer in memory (restored from disk or an older job) - pack again to edit")
        base = job.get("edit_base")
        if base is None:
            base = job["edit_base"] = dict(placed=list(job["placed"]), unplaced=list(job["unplaced"]),
                                           summary=job["summary"])
        lay = job["edit_layout"] = EditLayout(base["placed"], base["unplaced"], job["templates"], job["settings"],
                                              summary=base["summary"], name=job.get("name", "build"), kind="result")
    return lay


# =========================================================================== the training box (Learning view)
_TRAIN_INFO = {}


def _info_of(t, settings, key):
    """the analysis of a stored part mesh (knapsack_rules.analyze, once per mesh in this process)"""
    hit = _TRAIN_INFO.get(key)
    if hit is None:
        pc.analyze(t)
        hit = _TRAIN_INFO[key] = dict(t.info)
        while len(_TRAIN_INFO) > 64:
            _TRAIN_INFO.pop(next(iter(_TRAIN_INFO)))
    t.info = dict(hit)
    pc.reclassify(t, settings)
    return t


RESERVE_I = 1000                    # candidate index of an orientation the quality filter rejected (knapsack_learn)


def record_settings(rec):
    """the Settings of a logged job (knapsack_learn record): its settings, no learning (the rule book's weights - the
    record's weights and penalties are the rule book's too)"""
    sd = dict((rec or {}).get("settings") or {})
    sd.setdefault("group_stagger", 0.0)            # a record from before the stagger (6.2 of 2026-12-07): one plane
    s = pc.Settings.from_dict({k: v for k, v in sd.items() if v is not None})
    s.learn_log, s.use_learned, s.learned_weights = False, "off", None
    return s


def record_part(rec, name):
    """(part, copy number or None) of a logged job by the part key, else by a copy name '<part name>_<copy>' (the
    training box's names); (None, None) when it has neither"""
    parts = [p for p in (rec or {}).get("parts") or [] if isinstance(p, dict)]
    for p in parts:
        if p.get("key") == name:
            return p, None
    for p in parts:
        for c in p.get("copies") or []:
            if f"{p.get('name')}_{c.get('copy')}" == name:
                return p, int(c["copy"])
    return None, None


def record_rules(rules, n_faces):
    """the rules of a logged part as its Template takes them: the record's (schema 4: with the face roles), a face
    role kept only when it is one of the rule book's with a finite point and normal, its region limits clipped as the
    app clips them and its face ids inside the mesh - a record merged from elsewhere cannot break a rating"""
    rules = rules if isinstance(rules, dict) else {}
    r = {k: v for k, v in rules.items() if k != "faces"}
    faces = []
    for f in rules["faces"] if isinstance(rules.get("faces"), list) else []:
        if not isinstance(f, dict) or f.get("role") not in pr.FACE_ROLES:
            continue
        try:
            pt = np.asarray(f.get("point"), float).ravel()
            nv = np.asarray(f.get("normal") if f.get("normal") is not None else [0.0, 0.0, -1.0], float).ravel()
            cr = float(np.clip(float(f.get("crease_deg") or 25.0), 1.0, 89.0))
            dr = float(np.clip(float(f.get("drift_deg") or 70.0), 5.0, 180.0))
        except (TypeError, ValueError):
            continue
        if pt.shape != (3,) or nv.shape != (3,) or not (np.isfinite(pt).all() and np.isfinite(nv).all()):
            continue
        e = dict(role=f["role"], point=pt.tolist(), normal=nv.tolist(), crease_deg=cr, drift_deg=dr)
        ids = f.get("face_ids")
        if isinstance(ids, list) and ids:
            ids = [i for i in ids[:n_faces] if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < n_faces]
            if ids:
                e["face_ids"] = ids
        faces.append(e)
        if len(faces) >= 12:                              # as many as the part popup gives
            break
    if faces:
        r["faces"] = faces
    return r


def record_template(store, part, settings, k=0):
    """the Template of a logged part, the one shared by the training box, /api/learn/rate and the orientation labels
    (knapsack_learn.label_orient_edit): the stored mesh (its face order is the one of /api/learn/part.glb and of the
    issue mask, and of the face ids of the face roles), the record's rules (record_rules; schema 4 keeps the face
    roles, older records lost them - knapsack_learn.faces_lost), the analysis (once per mesh in this process), the
    candidates as its orientation list - rescored here with the rule book (O-XSEC included): the logged penalties are
    the packer's on the original file (a STEP part's holes come from its B-rep, a stored mesh's from its facets), so
    a rating of the stored mesh never mixes with them - and the lock (the best candidate the quality filter kept +
    its tolerance). LookupError when the mesh is not stored."""
    import trimesh
    f = store.mesh_path(part.get("mesh"))
    if f is None:
        raise LookupError(f"the mesh of {part.get('name')} is not stored")
    mesh = trimesh.load(str(f), file_type="stl", force="mesh")
    cands = [c for c in part.get("candidates") or [] if isinstance(c, dict) and c.get("R") is not None]
    t = pc.Template(name=str(part.get("name") or f"part{k}"), source=str(part.get("name") or ""), mesh=mesh,
                    qty=int(part.get("qty") or len(part.get("copies") or []) or 1),
                    rules=record_rules(part.get("rules"), len(mesh.faces)),
                    uid=str(part.get("key") or part.get("name")))
    _info_of(t, settings, part.get("mesh"))
    t.info["color"] = pc.PALETTE[k % len(pc.PALETTE)]
    t.orients = [pr.nearest_rotation(c["R"]) for c in cands]
    mode = (t.rules or {}).get("orientation", "auto")
    if mode == "auto":
        prio = pc.part_weights(t, settings)
        scored = [pc.hp_penalty(t, R, prio, with_xsec=True) for R in t.orients]
        t.penalty = np.asarray([p for p, _ in scored], float)
        t.terms = [tm for _, tm in scored]
    else:                                                # upright / fixed: no orientation cost (as the packer)
        t.penalty = np.zeros(len(cands))
        t.terms = [dict(c.get("terms") or {}) for c in cands]
    locked = [float(p) for p, c in zip(t.penalty, cands) if int(c.get("i", 0)) < RESERVE_I]
    q = float(part.get("quality") if part.get("quality") is not None else pc.part_quality(t, settings))
    t.pen_lock = (min(locked) + pc.orient_delta(q)) if (locked and mode == "auto") else float("inf")
    t.n_free = len(cands)
    t.cand_i = [int(c.get("i", n)) for n, c in enumerate(cands)]   # orientation index -> the record's candidate
    return t


_REC_T = OrderedDict()              # (learning folder, job, part key) -> (template, settings) of record_template
_REC_NAMES = OrderedDict()          # (learning folder, job, part key or copy name) -> (record, part, copy)
_REC_LOCK = threading.Lock()


def record_template_cached(store, job_id, name):
    """(template, settings, record, part, copy) of a logged part by its key or a copy name (record_part), the template
    kept for the last 8 (rating requests while a part is turned: a record is written once, so a hit reads no file);
    LookupError for an unknown job or part, or a mesh that is not stored. The template is only read - the training
    box builds its own."""
    nkey = (str(store.root), str(job_id), str(name))
    with _REC_LOCK:
        hitn = _REC_NAMES.get(nkey)
    if hitn is None:
        rec = store.job(job_id)
        if rec is None:
            raise LookupError("unknown job")
        part, cp = record_part(rec, name)
        if part is None:
            raise LookupError("unknown part")
        hitn = (rec, part, cp)
        with _REC_LOCK:
            _REC_NAMES[nkey] = hitn
            while len(_REC_NAMES) > 64:
                _REC_NAMES.popitem(last=False)
    rec, part, cp = hitn
    key = (str(store.root), str(rec["id"]), str(part.get("key")))
    with _REC_LOCK:
        hit = _REC_T.get(key)
        if hit is not None:
            _REC_T.move_to_end(key)
        else:
            s = record_settings(rec)
            k = next((n for n, p in enumerate(rec.get("parts") or []) if p is part), 0)
            hit = _REC_T[key] = (record_template(store, part, s, k), s)
            while len(_REC_T) > 8:
                _REC_T.popitem(last=False)
    return hit[0], hit[1], rec, part, cp


def training_layout(store, job_id):
    """an EditLayout of a logged learning job (knapsack_learn.Store record) for the training box: the stored part
    meshes in the logged orientations and positions (schema 3: R and t of every copy; older records: the candidate's
    R and the bounding box's corner), the job's settings (schema 4 keeps the clearances; older records: the defaults;
    either lowered to what the logged layout keeps), the candidates rescored with the rule book on the stored mesh and
    the lock (best + the quality filter's tolerance; record_template), and a context from the record (reference area
    of its fused-area figures, scarcity from its height term). Parts in the small-parts cage are not logged, so the
    box shows the other parts."""
    rec = store.job(job_id)
    if rec is None:
        raise LookupError("unknown job")
    s = record_settings(rec)
    templates, placed, unplaced = [], [], []
    for k, part in enumerate(rec.get("parts") or []):
        cands = [c for c in part.get("candidates") or [] if isinstance(c, dict) and c.get("R") is not None]
        if not cands or not part.get("copies"):
            continue
        t = record_template(store, part, s, k)
        mesh = t.mesh
        t.bvh = pc.make_bvh(mesh)
        by_i = {int(c["i"]): n for n, c in enumerate(cands)}
        V = np.asarray(mesh.vertices, float)
        done = set()
        for c in part["copies"]:
            i = by_i.get(int(c.get("i", -1)))
            R = pr.nearest_rotation(c["R"]) if c.get("R") is not None else (t.orients[i] if i is not None else None)
            if R is None:
                continue
            if c.get("t") is not None:
                tr = np.asarray(c["t"], float)
            else:                                         # schema 2: the bounding box's corner (0.01 mm)
                tr = np.asarray(c["lo"], float) - (V @ R.T).min(0)
            if i is None or np.abs(t.orients[i] - R).max() > 1e-5:
                d = np.abs(np.asarray(t.orients) - R).max(axis=(1, 2))
                i = int(np.argmin(d)) if d.min() < 1e-5 else None
            if i is None:
                prio = pc.part_weights(t, s)
                pen, tm = pc.hp_penalty(t, R, prio, with_xsec=True)
                t.orients.append(R); t.penalty = np.r_[t.penalty, float(pen)]; t.terms.append(tm)
                i = len(t.orients) - 1
            elo, ehi = pc.orient_ext(t, i)
            g = pc.part_gap(t, s)
            if c.get("loose") and not pc.in_lock(t, i):   # LOOSEN: a copy the packer loosened for the build
                t.loose_idx = set(getattr(t, "loose_idx", None) or ()) | {i}
                if c.get("loose_mult"):                   # its price factor (a flat part tilted 30 / 60 deg)
                    t.loose_mult = dict(getattr(t, "loose_mult", None) or {})
                    t.loose_mult[i] = float(c["loose_mult"])
            placed.append(pc.Placement(t, int(c["copy"]), R, tr, float("inf"), None, i, elo + tr, ehi + tr, g))
            done.add(int(c["copy"]))
        for cp in range(1, t.qty + 1):
            if cp not in done:
                unplaced.append((t, cp))
        templates.append(t)
    if not placed:
        raise LookupError("this job has no placed copies to arrange (a parts-only record)")
    # the clearances (schema 4: the job's; older records: the defaults), lowered to what the logged layout keeps
    lo = np.min([p.lo for p in placed], axis=0); hi = np.max([p.hi for p in placed], axis=0)
    box = np.asarray(s.box, float)
    s.wall_xy = float(max(0.0, min(s.wall_xy, lo[0] - pc.TESS_TOL, lo[1] - pc.TESS_TOL, box[0] - hi[0] - pc.TESS_TOL,
                                   box[1] - hi[1] - pc.TESS_TOL)))
    s.wall_z = float(max(0.0, min(s.wall_z, lo[2] - pc.TESS_TOL)))
    s.wall_top = float(max(0.0, min(s.wall_top, box[2] - hi[2] - pc.TESS_TOL)))
    s.wall_xy, s.wall_z, s.wall_top = (math.floor(x * 100) / 100 for x in (s.wall_xy, s.wall_z, s.wall_top))
    # the context: reference area from the logged fused-area figures, scarcity from the logged height term
    b = rec.get("build") or {}
    jm = b.get("jumps") or {}
    Hu = max(1.0, float(box[2]) - s.wall_z - s.wall_top)
    H = float(hi[2]) - s.wall_z
    h_term = (b.get("terms") or {}).get("height")
    sc = 1.0
    if h_term is not None and H > 0:
        sc = float(np.clip((float(h_term) * Hu / (pc.OBJ_W["height"] * H) - 0.2) / 0.8, 0.0, 1.0))
    vol = sum(t.qty * abs(float(t.mesh.volume)) for t in templates)
    A_ref = float(jm["area_ref_cm2"]) * 100.0 if jm.get("area_ref_cm2") else vol / max(H, 1.0)
    fw = {"auto": float(s.floor_weight) * max(sc, 0.05), "always": float(s.floor_weight), "off": 0.0}[s.floor_mode]
    A_pk = float(jm["area_peak_cm2"]) * 100.0 if jm.get("area_peak_cm2") else 0.0   # 6.2: the peaks' reference
    ctx = pc.JobContext(s, sc=sc, s=1.0, H_min=0.0, floor_weight=fw, allowance=0.0, A_ref=A_ref, A_pk=A_pk)
    summary0 = dict(settings=asdict(s), requested=int(b.get("requested") or sum(t.qty for t in templates)),
                    objective=dict(stages=[]), scarcity=None, cross_section=None, learning_job=rec["id"])
    lay = EditLayout(placed, unplaced, templates, s, ctx=ctx, summary=summary0, name=rec.get("name") or "build",
                     kind="training")
    base = lay.summary([])                                # the logged layout's figures, as this box computes them
    base.pop("manual_edits", None)
    lay.summary0 = dict(base, cross_section=base.get("cross_section"))
    lay.record = rec
    return lay


def layout_glb(lay, moves=()):
    """the layout as a viewer file (knapsack_core.placed_scene: one node per copy, named as the copy)"""
    placed, _ = lay.placements(list(moves))
    scene, _ = pc.placed_scene(placed, lay.templates)
    return scene.export(file_type="glb")
