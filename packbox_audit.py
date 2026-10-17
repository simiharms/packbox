"""
packbox_audit - rule audit of a finished packing job.

    rows = packbox_audit.audit(summary, placed, unplaced, templates, settings)
    # [dict(rule, part, status, value, expected, note, source)]

One or more rows for every rule id of the rule book (packbox_rules.RULES; an INFO 'not applicable' row with the reason
when no part of the job falls under it), plus the invariants INV-count, INV-box, INV-gap, INV-spin, INV-summary,
ORI-optimal, AMB, JUMPS, GROUP, FLOOR and ISSUES (face-level problems of packbox_rules.issue_map per placed part and
their consistency with hp_penalty). Every row carries the sources of its rule.

The audit measures the finished layout itself and does not trust the engine's bookkeeping: bounds, gaps (FCL on its
own BVH models), the fused-area profile and the XY volume distribution are recomputed from the template meshes and
each placement's R and t; orientation terms are recomputed with packbox_rules on the final R. Summary keys that the
engine reports (jumps, groups, scarcity, objective, optimizer, conflicts_applied, templates) are compared with the
measurement; a key the engine does not report gives an INFO row.

Statuses: FAIL = a hard rule (L0) is broken or a bug (engine bookkeeping, rule book, an optimizer guarantee);
WARN = a rule is not met, but the settings allow it (goal mix, quality, rule disabled); AMBIG = the guides do not
decide (the conflict id K* is cited); PASS; INFO = measurement or not applicable; ERROR = the check itself raised.
"""
from __future__ import annotations

import math, traceback
from types import SimpleNamespace

import numpy as np
import fcl

import packbox_rules as pr
from packbox_rules import RULES, RULE_BY_ID, CONFLICT_BY_ID, TERM_RULE, L1_WEIGHT
from packbox_geom import area_profile, surface_points, fill_holes

STATUSES = ("FAIL", "ERROR", "WARN", "AMBIG", "PASS", "INFO")
TOL = 1e-3                       # mm, geometric tolerance of the box and gap checks
GAP_FLOOR, TPU_GAP = 3.0, 6.0    # mm, K13: never below 3 mm between parts, whatever the gap settings; TPU >= 6 mm
CAGE_SOURCE = "(generated cage)"
CS_DZ, CS_FINE = 1.0, 0.25       # mm, build profile resolution (DESIGN 3.4) and the per-part sampling below it
J_ROUND, TERM_ROUND = 1e-3, 1e-4  # reporting precision of summary objective J and of its terms (packbox_core.objective)
SPIN_DEG = (37.0, 113.0)         # INV-spin test rotations about Z
SPIN_VARIANT = ("longy", "tiger")  # DESIGN 6: spin-dependent by definition (O-LONGY along Y, O-TIGER planes facing +-Y)


def quality_tol(q):
    """orientation tolerance of the quality slider (packbox_core.Packer.prepare): q = 1 keeps only orientations
    within 0.08 of the best penalty, q = 0 within 3.08"""
    return 3.0 * (1.0 - q) ** 2 + 0.08


INVARIANTS = {
    "INV-count": ("Every requested copy is placed or reported as unplaced, exactly once", ["PB"]),
    "INV-box": ("Every placed part inside the box clearances, ceiling included (recomputed from the mesh)",
                RULE_BY_ID["C-BOX"]["sources"]),
    "INV-gap": ("Every pair >= max(gap_i, gap_j), never below 3 mm outside the cage (K13): exact FCL distance from "
                "the placements; no part inside another",
                RULE_BY_ID["C-GAP"]["sources"] + RULE_BY_ID["C-DENSEGAP"]["sources"][:1]),
    "INV-spin": ("Spin-invariant orientation terms unchanged by a rotation about Z (all but longy, tiger)", ["PB"]),
    "INV-summary": ("Summary keys consistent with the layout: counts, objective J, optimizer, templates",
                    ["PB", "DESIGN 3.4-3.8"]),
    "ORI-optimal": ("Final orientation within the quality tolerance of the rule-book optimum (two-stage, O-XSEC incl.)",
                    ["PB", "DESIGN 2 (orientation_penalties)"]),
    "AMB": ("Orientation ties between physically different orientations (AMBIG when a guide conflict spans the rules "
            "pulling apart, INFO for a tie of the rule book's weights); conflicts that applied", ["CONFLICTS K1-K30"]),
    "JUMPS": ("Fused-area profile from the meshes vs. the SH limits; engine report and optimizer guarantee",
              RULE_BY_ID["P-JUMPS"]["sources"]),
    "GROUP": ("Grouped families: one orientation up to Z, one neighbourhood, one level, Z-stagger, shuffled XY",
              RULE_BY_ID["U-GROUP"]["sources"] + RULE_BY_ID["P-ZSTAGGER"]["sources"][:1]),
    "FLOOR": ("Scarcity: relaxed builds may be taller; scarce builds leave no droppable or fitting unplaced part",
              RULE_BY_ID["P-FLOOR"]["sources"]),
    "ISSUES": ("Face-level problems of every placed part (packbox_rules.issue_map) and their consistency with the "
               "penalty terms (hp_penalty)", ["PB", "packbox_rules.ISSUES"]),
}
CHECK_IDS = [r["id"] for r in RULES] + list(INVARIANTS)
ORIENT_IDS = tuple(r["id"] for r in RULES if r["scope"] == "orientation")

# face-level problems of packbox_rules.issue_map and the penalty terms that cost the same faces. Coloured faces imply
# a term > 0 (forward); for the problems whose face set is the term's own (ISSUE_REVERSE) a term > 0 also implies
# coloured faces. Other terms weigh more than the coloured faces (smallup: height above the centre; cyl: any tilt;
# faces: any non-down share; bleed / first: whole planar groups up to the stair limit) and are checked forward only.
ISSUE_TERMS = {"stair": ("stair",), "capil": ("top", "first"), "bleed": ("bleed",), "thinwall": ("thinwall",),
               "smallup": ("smallup",), "hole": ("cyl",), "face": ("faces",), "tiger": ("tiger",)}
ISSUE_REVERSE = {"stair": ("stair",), "tiger": ("tiger",), "top": ("capil", "stair")}
ISSUE_TOL = 2e-3                 # area share / term value treated as zero (hp_penalty rounds its terms to 1e-3)


def issue_consistency(t, R, prio, im=None, terms=None):
    """[(problem key or term, why)] where packbox_rules.issue_map and hp_penalty disagree for part t in orientation R
    (empty = consistent). prio = packbox_rules.part_weights(t, settings)."""
    im = im if im is not None else pr.issue_map(t, R, prio=prio)
    terms = terms if terms is not None else pr.hp_penalty(t, R, prio)[1]
    share = {d["key"]: float(d["share"]) for d in im["issues"]}
    nf = {d["key"]: int(d["faces"]) for d in im["issues"]}
    out = []
    for key, tk in ISSUE_TERMS.items():
        v = max(float(terms.get(k, 0.0)) for k in tk)
        if share.get(key, 0.0) >= ISSUE_TOL and v <= 0.0:
            out.append((key, f"{100 * share[key]:.1f} % of the surface coloured, {' / '.join(tk)} = 0"))
    rev = dict(ISSUE_REVERSE)
    if prio.get("_mode", "hp") == "hp":
        rev["thinwall"] = ("thinwall",)                       # shop first: 1 - |nz| of every thin face, no face set
    for term, keys in rev.items():
        v = float(terms.get(term, 0.0))
        if v >= ISSUE_TOL and not any(nf.get(k, 0) for k in keys):
            out.append((term, f"term {v:.3f} > 0, no face coloured {' / '.join(keys)}"))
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


# =========================================================================== helpers
def _settings_ns(settings):
    """settings as attributes, from a Settings object, a dict (summary['settings']) or None, with the v3 defaults"""
    try:
        from packbox_core import Settings
        d = dict(Settings().__dict__)
    except Exception:
        d = {}
    if isinstance(settings, dict):
        d.update({k: v for k, v in settings.items() if v is not None})
    elif settings is not None:
        d.update({k: v for k, v in vars(settings).items() if v is not None})
    d.setdefault("box", (380.0, 284.0, 380.0))
    for k, v in dict(wall_xy=10.0, wall_z=5.0, wall_top=10.0, gap=5.0, dense_gap=10.0, quality=0.5, material="PA12",
                     print_profile="balanced", rule_priority="hp", zstagger_mm=5.0, floor_mode="auto", floor_weight=6.0,
                     cs_extra_height=0.0, cage_gap=3.0, cage_volume=1.0, cage_small=True, orient_level="normal",
                     big_part_mm=200.0, diag_finish=True, grouping="scattered", pitch=None).items():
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


def _f(x, n=2):
    return f"{x:.{n}f}" if isinstance(x, (float, int, np.floating)) and np.isfinite(x) else str(x)


# three skew ray directions (no axis, no face diagonal: a ray along a mesh edge or through a vertex is unlikely)
RAY_DIRS = np.array([[0.5773, 0.3172, 0.7525], [-0.3341, 0.8125, -0.4777], [0.7071, -0.6033, -0.3687]])
RAY_DIRS = RAY_DIRS / np.linalg.norm(RAY_DIRS, axis=1)[:, None]


def _inside_solid(V, F, p, chunk=200000):
    """point p inside the closed triangle mesh (V, F): ray parity (vectorised Moeller-Trumbore), majority of three
    rays. Dependency-free; trimesh's mesh.contains needs rtree, which packbox does not require."""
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
        self.s = s = _settings_ns(settings)
        self.placed = [p for p in (placed or [])]
        self.unplaced = list(unplaced or [])
        self.templates = [t for t in (templates or []) if getattr(t, "source", "") != CAGE_SOURCE]
        self.rows = []
        self.box = np.array(s.box, float)
        self.lim_lo = np.array([s.wall_xy, s.wall_xy, s.wall_z], float)
        self.lim_hi = self.box - np.array([s.wall_xy, s.wall_xy, s.wall_top], float)
        self.H_usable = float(self.box[2] - s.wall_z - s.wall_top)
        self.pitch = float(s.pitch) if s.pitch else float(np.clip(self.box.max() / 150.0, 0.5, 5.0))
        self.mode = "shop" if str(s.rule_priority).lower() == "shop" else "hp"
        self.material = str(s.material).upper()
        self.profile = str(s.print_profile).lower()
        self._bvh, self._prof, self._pts, self._cand, self._fit = {}, {}, {}, {}, {}
        self.geo = [self._geom(p) for p in self.placed]
        self.is_cage = [p.template.source == CAGE_SOURCE for p in self.placed]
        cages = [g for g, c in zip(self.geo, self.is_cage) if c]
        # cage contents: inside a cage's bounds (measured, not the engine's 'in_cage' flag)
        self.in_cage = [not c and any(np.all(g["lo"] >= cg["lo"] - TOL) and np.all(g["hi"] <= cg["hi"] + TOL) for cg in cages)
                        for g, c in zip(self.geo, self.is_cage)]
        self.parts = [k for k in range(len(self.placed)) if not self.is_cage[k]]     # real parts (no cage)
        self.H_used = max((g["hi"][2] for g in self.geo), default=0.0)

    # ---- rows
    def add(self, rule, part, status, value="", expected="", note=""):
        assert status in STATUSES, status
        self.rows.append(dict(rule=rule, part=str(part), status=status, value=str(value), expected=str(expected),
                              note=str(note), source="; ".join(sources_of(rule))))

    def na(self, rule, reason, part="-"):
        self.add(rule, part, "INFO", "not applicable", "", reason)

    def guarded(self, rids, part, fn, *args):
        """run a check that owns the rule ids rids. When it raises, rids[0] gets an ERROR row with the traceback and
        every other owned rule it had not judged yet an ERROR row too: a crashed check must not read as 'not
        applicable' (run() fills the ids without rows)."""
        n0 = len(self.rows)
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

    def run(self):
        checks = [(("INV-count",), self.c_count), (("INV-box", "C-BOX"), self.c_box),
                  (("INV-gap", "C-GAP", "C-DENSEGAP", "C-PARALLEL"), self.c_gap),
                  (("ORI-optimal", "AMB", "INV-spin", "ISSUES") + ORIENT_IDS, self.c_orientation),
                  (("U-CRIT",), self.c_critical), (("P-CENTER",), self.c_center), (("P-EDGE",), self.c_edge),
                  (("P-LOW",), self.c_low), (("P-HOMOG",), self.c_homog), (("JUMPS", "P-JUMPS"), self.c_jumps),
                  (("GROUP", "U-GROUP", "P-ZSTAGGER", "P-NOARRAY"), self.c_group), (("FLOOR", "P-FLOOR"), self.c_floor),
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
        (a part or build gap setting below 3 mm does not lower it); TPU >= 6 mm (SH 2.2.1, 6.2)"""
        g = max(float((t.rules or {}).get("gap") or self.s.gap), GAP_FLOOR)
        return max(g, TPU_GAP) if self.material == "TPU" else g

    def req_gap(self, k):
        t, s = self.placed[k].template, self.s
        if self.in_cage[k] or self.is_cage[k]:
            g = float(s.cage_gap)
            if self.material == "TPU":
                g = max(g, TPU_GAP)
        else:
            g = self.base_gap(t)
            if s.dense_gap and (t.info.get("dense") or self.parallel(t)):
                g = max(g, float(s.dense_gap))
        return g

    def pair_need(self, i, j):
        inside = (self.in_cage[i] or self.is_cage[i]) and (self.in_cage[j] or self.is_cage[j])
        if inside:                                                # cage contents among themselves and to the bars
            return max(float(self.s.cage_gap), 6.0 if self.material == "TPU" else 0.0)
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
                         f"inside {self.lim_lo.tolist()} .. {self.lim_hi.tolist()}", "violates " + ", ".join(out))
            R = g["R"]
            if abs(np.linalg.det(R) - 1.0) > 1e-6 or np.abs(R @ R.T - np.eye(3)).max() > 1e-6:
                self.add("INV-box", g["name"], "FAIL", f"det(R) = {np.linalg.det(R):.6f}", "proper rotation", "bug: not a rotation")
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
        low = [f"{n} {v:g} < {m:g}" for n, v, m in (("side walls", s.wall_xy, 10.0), ("floor", s.wall_z, 5.0), ("ceiling", s.wall_top, 10.0))
               if float(v) < m - 1e-9]
        self.add("C-BOX", "settings", "WARN" if low else "PASS", f"wall_xy {s.wall_xy:g}, wall_z {s.wall_z:g}, wall_top {s.wall_top:g} mm",
                 ">= 10 / 5 / 10 mm (SH 6.2)", ("clearances below SH 6.2, allowed by the settings: " + ", ".join(low)) if low else "K15")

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
                if d < need - TOL:
                    viol.append(f"{G[i]['name']}/{G[j]['name']} {d:.2f}<{need:g}")
        self.add("INV-gap", "-", "FAIL" if viol else "PASS", f"min margin {_f(worst)} mm over {n * (n - 1) // 2} pairs",
                 ">= 0 (pair requirement max(gap_i, gap_j))", ("; ".join(viol[:6])) + (" - parts inside another: " + ", ".join(inside) if inside else ""))
        if unsure:
            self.add("INV-gap", "-", "WARN", f"{len(unsure)} pairs not tested for a part inside the other",
                     "point-in-solid test runs", "surface distance only for: " + "; ".join(unsure[:4]))
        # the engine's own gap requirements must not be smaller than the rule's
        low = [f"{G[k]['name']} {P[k].gap_req:g}<{self.req_gap(k):g}" for k in range(n)
               if getattr(P[k], "gap_req", None) is not None and not self.in_cage[k] and not self.is_cage[k]
               and float(P[k].gap_req) < self.req_gap(k) - 1e-9]
        if low:
            self.add("INV-gap", "-", "FAIL", f"{len(low)} parts with a smaller engine gap requirement", "engine gap_req >= rule gap",
                     "engine bookkeeping / DESIGN 3.1 (K13 floor 3 mm, TPU 6 mm, dense gap): " + ", ".join(low[:6]))
        # settings: the build gap and every part's own gap (a per-part gap below 3 mm breaks K13 as the build gap does)
        own = {t.name: float(t.rules["gap"]) for t in self.templates if (t.rules or {}).get("gap")}
        gmin = min([float(s.gap)] + list(own.values()))
        small = [f"{n} {g:g}" for n, g in own.items() if g < 5.0 - 1e-9]
        st = "FAIL" if base_worst < -TOL or gmin < GAP_FLOOR - 1e-9 else ("WARN" if gmin < 5.0 - 1e-9 else "PASS")
        note = "K13, K14"
        if base_viol:
            note += "; closer than the pair's requirement (never < 3 mm): " + ", ".join(base_viol[:6])
        if gmin < GAP_FLOOR - 1e-9:
            note += "; a gap setting below the 3 mm floor (K13)"
        elif st == "WARN":
            note += "; gap below HP56's 5 mm, allowed by the settings (SH 6.2 allows 3 mm)"
        self.add("C-GAP", "-", st, f"min pair distance margin {_f(base_worst)} mm; build gap {float(s.gap):g} mm"
                 + (f", part gaps {', '.join(small[:4])} mm" if small else "") + (", TPU >= 6 mm" if self.material == "TPU" else ""),
                 ">= 0; gap >= 5 mm (HP56 p5), never < 3 mm (K13)", note)
        dense = [k for k in self.parts if P[k].template.info.get("dense") and not self.in_cage[k]]
        if not dense:
            self.na("C-DENSEGAP", "no dense part in this job")
        for k in dense:
            if not s.dense_gap:
                self.add("C-DENSEGAP", G[k]["name"], "WARN", f"nearest part {_f(near[k], 1)} mm", ">= 10 mm (HP56 p5)",
                         "dense gap switched off in the settings")
                continue
            st = "PASS" if near[k] >= float(s.dense_gap) - TOL else "FAIL"
            self.add("C-DENSEGAP", G[k]["name"], st, f"nearest part {_f(near[k], 1)} mm" if np.isfinite(near[k]) else "alone",
                     f">= {float(s.dense_gap):g} mm", "K30 (HP56 p16: 10-15 mm)")
        self._parallel_rows(near)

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
                     f">= dense gap {float(self.s.dense_gap):g} mm", "HP56 p19: treated as dense")

    # =========================================================================== orientation (per template)
    def candidates(self, t, prio):
        """(Rs, totals, terms) of the rule book's candidates that are allowed and fit the usable box; two-stage
        scoring as DESIGN 2 prescribes (orientation_penalties: O-XSEC for the best 24)"""
        key = id(t)
        if key not in self._cand:
            s = self.s
            Rs = [R for R in pr.candidate_orientations(t, s.orient_level) if pr.allowed_orientation(R, t.rules)] or [np.eye(3)]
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
                groups.setdefault(tuple(np.round(self.geo[k]["R"][2], 3)), []).append(k)
            for gk in groups.values():
                self.guarded(("ORI-optimal", "INV-spin", "ISSUES") + ORIENT_IDS, t.name, self._orient_part, t, gk)

    def _orient_part(self, t, ks):
        s, info = self.s, t.info
        R = self.geo[ks[0]]["R"]
        label = t.name if len(ks) == 1 else f"{t.name} ({len(ks)} copies)"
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
            tol = quality_tol(q)
            regret = tot - best
            st = "PASS" if regret <= tol + 0.03 else "FAIL"
            note = ""
            if st == "FAIL":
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
        for sk in spins.values():
            Rk = self.geo[sk[0]]["R"]
            self._issues(t, Rk, label if len(spins) == 1 else self.geo[sk[0]]["name"] + ("" if len(sk) == 1 else f" (+{len(sk) - 1})"),
                         prio, terms if np.abs(Rk - R).max() < 1e-9 else self.full_terms(t, Rk, prio)[1])
        # ---- rule rows
        ctx = SimpleNamespace(t=t, R=R, ks=ks, label=label, prio=prio, q=q, sh=sh, terms=terms, best=bterms, Rb=Rs[ib],
                              mode=mode, info=info, th_up=prio["_stair"][0], th_dn=prio["_stair"][1])
        for fn in (self.o_stair, self.o_capil, self.o_last, self.o_first, self.o_xsec, self.o_bleed, self.o_height,
                   self.o_warp, self.o_long, self.o_longy, self.o_holes, self.o_small, self.o_thinwall, self.o_ribs,
                   self.o_hollow, self.o_dense, self.o_diag, self.o_tiger, self.o_matsurf, self.u_face, self.u_holes,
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
        if info.get("plate") and not info.get("big") and not (self.mode == "shop" and info.get("flat_panel")):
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
                why = ("bug in the rule book: xsec_term (packbox_rules.py:1252) runs area_profile on an open mesh, whose "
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
                   "K12" if c.info.get("flat_panel") else "")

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
        if self.mode == "shop" and info.get("flat_panel"):
            ok, exp = 3.0 - 0.5 <= phi <= 5.0 + 0.5, "3-5 deg tilt (SH 5.1.3, shop first)"
        elif info.get("length", 0) > float(self.s.big_part_mm):
            ok, exp = phi <= 3.0, "flat (HP56 p14, big part)"
        else:
            side = phi >= 85.0 and abs(la[1]) >= math.cos(math.radians(15)) * np.linalg.norm(la[:2])
            ok, exp = phi <= 3.0 or side, "flat, or sideways with the long axis along Y (HP56 p15 / p17)"
        self.judge("O-WARP", c, ok, f"thin axis {phi:.1f} deg from vertical (0 = lying flat)", exp, ("warp",), "K1, K12, K17")
        if info.get("flat_panel"):
            hp_ok = phi <= 3.0; shop_ok = 2.5 <= phi <= 5.5
            if hp_ok != shop_ok and c.prio.get("warp", 0) >= 0.5:
                self.add("O-WARP", c.label, "AMBIG", f"tilt {phi:.1f} deg: {'HP56' if hp_ok else 'SH'} satisfied",
                         "HP56 p14 flat / SH 5.1.3 3-5 deg", f"K1: the guides contradict; rule priority '{self.mode}' decides")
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
        # K2 as the rule book resolves it: the long axis horizontal in both modes (HP56 p14 along Y, p18 'minimize Z',
        # 'vertical (sideways)' = on its side, p15 / p17; SH 5.4). HP first, a strip (middle >= 1.5 x thin dimension)
        # stands on its edge when small and lies flat when big; shop first, the other rules decide.
        d = info.get("dims") or [1.0, 1.0, 1.0]
        strip = d[1] >= 1.5 * d[2]
        value = f"long axis {a:.0f} deg from vertical, length {info.get('length', 0):.0f} mm"
        e = None
        if strip:
            e = _from_vertical(c.R @ np.array(info["_thin_axis" if big else "_mid_axis"]))
            value += f", {'thin' if big else 'middle'} axis {e:.0f} deg from vertical"
        edge = "flat (thin axis vertical)" if big else "on its edge (middle axis vertical)"
        ok = a >= 80.0 and (self.mode == "shop" or e is None or e <= 10.0)
        self.judge("O-LONG", c, ok, value, "long axis horizontal (>= 80 deg)" + (f", the strip {edge}" if strip and
                                                                               self.mode != "shop" else ""), ("long",), "K2, K20")
        if strip:                                                 # K2: where HP first and shop first still differ
            other = "shop" if self.mode == "hp" else "hp"
            self.add("O-LONG", c.label, "INFO", value, f"{other} variant: " + (f"strip {edge} (HP56 p14-18, size threshold "
                     f"big_part_mm {big_mm:g} mm: HP56 defines none)" if other == "hp" else "horizontal, edge or flat as the "
                     "other rules decide (SH 5.4)"), f"K2 resolved by rule priority '{self.mode}'; the {other} variant is "
                     + ("met" if (a >= 80.0 and (other == "shop" or e <= 10.0)) else "not met"))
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
        for cl in cyl[:4]:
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
        # horizontal as the rule book's issue map has it for shop first (packbox_rules.issue_map: thin faces more than
        # 15 deg from horizontal are coloured); K1's 3-5 deg panel tilt stays horizontal
        horiz = float(a[nz >= math.cos(math.radians(15)) - 1e-9].sum() / a.sum())
        value = f"{100 * vert:.0f} % of the thin walls within 15 deg of vertical, {100 * horiz:.0f} % within 15 deg of horizontal"
        # K9, resolved by the rule priority (packbox_rules: hp_penalty's thinwall term follows the same variant)
        variants = {"hp": (vert <= 0.25, "<= 25 % within 15 deg of vertical (HP56 p32 / p34, HP first)"),
                    "shop": (horiz >= 0.75, ">= 75 % horizontal, face-down rather than inclined (SH 3.3 / 10.6, shop first)")}
        ok, expected = variants[self.mode]
        self.judge("O-THINWALL", c, ok, value, expected, ("thinwall",),
                   f"K9; thinwall term {c.terms.get('thinwall', 0.0):.3f}")
        other = "shop" if self.mode == "hp" else "hp"
        if variants[other][0] != ok:
            self.add("O-THINWALL", c.label, "INFO", value, f"{other} variant: {variants[other][1]}",
                     f"K9 resolved by rule priority '{self.mode}': the {other} variant is {'met' if variants[other][0] else 'not met'}")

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
                   "SH 10.3: 20-45 deg")

    def o_diag(self, c):
        if not self.s.diag_finish:
            return self.na("O-DIAG", "diagonal finish switched off in the settings", c.label)
        if not c.info.get("_planes"):
            return self.na("O-DIAG", "no big planar faces (>= 3 % of the surface)", c.label)
        v = c.terms["diag"]
        self.judge("O-DIAG", c, v <= 0.10, f"deviation {v:.2f} from {self.s.diag_min:g}-{self.s.diag_max:g} deg", "<= 0.10",
                   ("diag",), "shop rule, look & feel only")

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
        else:
            self.na("O-MATSURF", f"material {self.material} (PA12W / PA12FR only)", c.label)

    def u_face(self, c):
        regs = pr.face_role_regions(c.t)
        if not regs:
            return self.na("U-FACE", "no face roles set", c.label)
        m = c.t.mesh
        roles = [r for r, _ in regs]
        for role, f in regs:
            inf = pr.region_info(m, f)
            nb = c.R @ np.array(inf["normal"], float)
            up = role in ("text_debossed", "groove") or (role == "text_embossed" and self.mode == "shop")
            tilt = _ang(nb, [0, 0, 1] if up else [0, 0, -1])
            th = c.th_up if up else c.th_dn
            a = m.area_faces[f]
            nz = m.face_normals[f] @ c.R[2]
            wrong = float((a * ((1 - nz) / 2 if up else (1 + nz) / 2)).sum() / a.sum())
            facing = tilt < 60.0
            band = 0.05 <= tilt < th
            ok = facing and not band
            note = ("in the stepping band (tilt 0.05-%g deg)" % th) if facing and band else ("" if facing else "not facing %s" % ("up" if up else "down"))
            if self.material == "PA12W" and not up and tilt < th:
                ok, note = False, "K23: PA12W - a down-facing face must be tilted >= 10-15 deg"
            self.add("U-FACE", c.label, "PASS" if ok else "WARN",
                     f"{role} region ({inf['faces']} faces, {inf['area_mm2']:.0f} mm2): {tilt:.1f} deg from {'up' if up else 'down'}, "
                     f"wrong-facing share {wrong:.2f}", f"facing {'up' if up else 'down'}, flat or tilted >= {th:g} deg",
                     (note + "; " if note else "") + ("K8" if role in ("cosmetic", "datum") else ""))
            if role == "text_embossed":
                self.add("U-FACE", c.label, "AMBIG", f"embossed text {tilt:.0f} deg from {'up' if up else 'down'}",
                         "HP56 p7-8 Fig 4 down / SH 5.4 up", f"K4: the guides contradict; rule priority '{self.mode}' decides")
        if "groove" in roles and "datum" in roles:
            self.add("U-FACE", c.label, "AMBIG", "groove (up) and datum / sealing face (down) on one part", "-",
                     "K22: separate roles; their regions pull in opposite directions")
        if c.info.get("flat_panel") and c.sh["look"] >= 0.3 and c.sh["accuracy"] >= 0.3:
            self.add("U-FACE", c.label, "AMBIG", "thin cosmetic panel with look and accuracy goals", "-",
                     "K26: 3-5 deg (SH accuracy) vs. >= 20 deg (HP56 p8 look); the goal mix decides")

    def u_holes(self, c):
        if not (c.t.rules or {}).get("holes_critical"):
            return self.na("U-HOLES", "'holes critical' not set", c.label)
        cyl = [x for x in (c.info.get("_cyl") or []) if x.get("holes")]
        if not cyl:
            return self.add("U-HOLES", c.label, "INFO", "no holes detected", "-",
                            "'holes critical' is set but the analysis found no hole: mark the faces or the load axis")
        for cl in cyl[:4]:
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
                     "clearance or lower than the others)", "" if others else "no other part to compare with: absolute limits")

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
                     "<= 0.35 or not further out than the other parts", ", ".join(want[k]) + ("; K16" if len(cen) > 3 else ""))
        fr = [k for k in self.parts if self.placed[k].template.info.get("dense") and self.material == "PA12FR"]
        if fr:
            self.add("P-CENTER", ", ".join(self.geo[k]["name"] for k in fr[:4]), "INFO",
                     f"{len(fr)} dense part(s), PA12FR", "no centre pull", "K11: HP56 p31 (PA12FR) - no massive parts in the centre")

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
        if not inb:
            self.add("P-EDGE", "-", "PASS", f"no part within {band:g} mm of a side wall", f">= {band:g} mm (soft band, K15)", "")
        elif sens or self.material == "PA12S":
            self.add("P-EDGE", "-", "WARN", f"{len(inb)} part(s) in the {self.s.wall_xy:g}-{band:g} mm band: {names}",
                     f">= {band:g} mm for " + ("PA12S (HP56 p39 lava)" if self.material == "PA12S" else "critical / dense parts"), "K15")
        else:
            self.add("P-EDGE", "-", "INFO", f"{len(inb)} part(s) in the {self.s.wall_xy:g}-{band:g} mm band: {names}",
                     f">= {band:g} mm (soft cost)", "K15: 10 mm hard, the band to 15 mm is a soft cost")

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
                     f"lowest {'quarter' if target == 0.25 else 'half'} or lower than the others", ", ".join(why))
        dn = [k for k in self.parts if self.placed[k].template.info.get("dense") and k not in dict(low)]
        if dn:
            self.add("P-LOW", ", ".join(self.geo[k]["name"] for k in dn[:4]), "INFO",
                     f"{len(dn)} dense part(s) at " + ", ".join(f"{100 * self._zfrac(k):.0f} %" for k in dn[:4]),
                     "no height preference", "K10: HP56 p33 top quarter (sinks) vs. p11 / p14 low; resolved: no preference")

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
        """fused area (mm2) per CS_DZ slice of the whole box, from every placed mesh"""
        nz = int(math.ceil(self.box[2] / CS_DZ))
        sub = int(round(CS_DZ / CS_FINE))
        zc = ((np.arange(nz * sub) + 0.5) * CS_FINE)
        A = np.zeros(nz * sub)
        for k, p in enumerate(self.placed):
            t, g = p.template, self.geo[k]
            key = (id(t), tuple(np.round(g["R"][2], 6)))
            if key not in self._prof:
                self._prof[key] = area_profile(t.mesh, g["R"], CS_FINE)
            Ar = self._prof[key]
            zs = g["lo"][2] + (np.arange(len(Ar)) + 0.5) * CS_FINE
            A += np.interp(zc, zs, Ar, left=0.0, right=0.0)
        return A.reshape(nz, sub).mean(1)

    @staticmethod
    def _resample(A, dz):
        """an engine profile (dz mm per sample) on the audit's CS_DZ grid"""
        A = np.asarray(A, float)
        dz = float(dz or CS_DZ)
        if abs(dz - CS_DZ) < 1e-9 or len(A) < 2:
            return A
        z = (np.arange(int(math.ceil(len(A) * dz / CS_DZ))) + 0.5) * CS_DZ
        return np.interp(z, (np.arange(len(A)) + 0.5) * dz, A, left=0.0, right=0.0)

    def jump_metrics(self, A):
        L1 = 0.5 if self.profile == "fast" else 0.4
        L5 = 0.25
        nzr = np.flatnonzero(A > 1e-6)
        if not len(nzr):
            return None
        k0, k1 = int(nzr[0]), int(nzr[-1])
        a = A[k0:k1 + 1]
        mean = float(a.mean())
        fl = 0.25 * mean
        rel = lambda x, y: np.abs(y - x) / np.maximum(np.maximum(x, y), fl)
        r1 = rel(a[:-1], a[1:]) if len(a) > 1 else np.zeros(0)
        r5 = rel(a[:-5], a[5:]) if len(a) > 5 else np.zeros(0)
        viol = [dict(z_mm=round((k0 + i + 1) * CS_DZ, 1), kind="1mm", value=round(float(v), 3), limit=L1) for i, v in enumerate(r1) if v > L1]
        viol += [dict(z_mm=round((k0 + i + 5) * CS_DZ, 1), kind="5mm", value=round(float(v), 3), limit=L5) for i, v in enumerate(r5) if v > L5]
        low = a < 0.02 * mean
        gaps, run = 0, 0
        for x in low:
            run = run + 1 if x else 0
            if run == 6:                                          # > 5 mm of < 2 % of the mean area
                gaps += 1
        start = float(min(1.0, a[0] / max(a[0], fl))); end = float(min(1.0, a[-1] / max(a[-1], fl)))
        worst = max([v["value"] - v["limit"] for v in viol] or [0.0])
        return dict(L1=L1, L5=L5, max1=float(r1.max()) if len(r1) else 0.0, max5=float(r5.max()) if len(r5) else 0.0,
                    viol=viol, gaps=gaps, start=start, end=end, mean=mean, k0=k0, k1=k1, worst=worst)

    def c_jumps(self):
        if not self.placed:
            self.na("P-JUMPS", "nothing placed"); self.na("JUMPS", "nothing placed")
            return
        A = self.build_profile()
        self._A = A
        m = self.jump_metrics(A)
        if m is None:
            return self.add("JUMPS", "-", "ERROR", "empty fused-area profile", "area > 0", "meshes not closed?")
        nv1 = sum(1 for v in m["viol"] if v["kind"] == "1mm"); nv5 = len(m["viol"]) - nv1
        ok = not m["viol"] and not m["gaps"]
        wz = max(m["viol"], key=lambda v: v["value"] - v["limit"])["z_mm"] if m["viol"] else None
        self.add("P-JUMPS", "-", "PASS" if ok else "WARN",
                 f"max rel. change {m['max1']:.2f} / 1 mm, {m['max5']:.2f} / 5 mm; {nv1} + {nv5} violations"
                 + (f" (worst at {wz:g} mm)" if wz is not None else "") + f", {m['gaps']} near-zero gap(s)",
                 f"<= {m['L1']:.2f} / 1 mm, <= {m['L5']:.2f} / 5 mm, no near-zero gaps", "K24")
        self.add("P-JUMPS", "ends", "INFO", f"start {m['start']:.2f}, end {m['end']:.2f} of the floor area (0.25 x mean)",
                 "taper at both ends (SH 8.3.2)", "first / last layer jump from empty powder; not counted as a violation")
        jr = self.summ.get("jumps")
        if not jr:
            self.add("JUMPS", "-", "INFO", f"audit: max {m['max1']:.2f} / 1 mm, {m['max5']:.2f} / 5 mm", "-",
                     "engine does not report jumps")
        else:
            # like with like: the audit measures interior windows only. Newer engines report the interior figures
            # (max_rel_*_interior, ok_interior; onset / end windows kind 'taper'); older ones only figures that
            # include the jump from empty powder at the onset / end, which is no violation (SH 8.3.2)
            inner = "max_rel_1mm_interior" in jr or "ok_interior" in jr
            sfx = "_interior" if inner else ""
            e1, e5 = jr.get("max_rel_1mm" + sfx, jr.get("max_rel_1mm")), jr.get("max_rel_5mm" + sfx, jr.get("max_rel_5mm"))
            eok = jr.get("ok_interior", jr.get("ok"))
            off = [x for x, y in ((e1, m["max1"]), (e5, m["max5"])) if x is not None and abs(float(x) - y) > 0.15]
            contra = eok is True and m["worst"] > 0.10
            lim = (jr.get("limit_1mm"), jr.get("limit_5mm"))
            st = "FAIL" if (off and contra) else ("INFO" if off else "PASS")
            self.add("JUMPS", "-", st, f"engine{' (interior)' if inner else ''}: {e1} / 1 mm, {e5} / 5 mm, ok={eok}, "
                     f"limits {lim}; audit: {m['max1']:.2f} / {m['max5']:.2f}, {len(m['viol'])} violations",
                     "engine report = the final layout", "engine reports no violation the meshes show" if st == "FAIL" else
                     ("values differ (" + ("profile definition or the stagger pass after the report" if inner else
                                           "the engine's figures include the onset / end of the build") + ")" if off else ""))
            if lim[0] is not None and abs(float(lim[0]) - m["L1"]) > 1e-6:
                self.add("JUMPS", "-", "FAIL", f"engine 1 mm limit {lim[0]}", f"{m['L1']:.2f} ({self.profile})", "SH 8.3.3 / DESIGN 3.4")
        cs = self.summ.get("cross_section") or {}
        if cs.get("before") and cs.get("after"):
            mb = self.jump_metrics(self._resample(cs["before"], cs.get("dz_mm")))
            # the pass's own result: 'after' also holds the later stagger / settle moves (floor mode 'always' may
            # raise a jump on purpose - the floor wins there)
            ma = self.jump_metrics(self._resample(cs.get("after_pass") or cs["after"], cs.get("dz_mm")))
            if mb and ma:
                up = ma["worst"] > mb["worst"] + 1e-3
                self.add("JUMPS", "optimizer", "FAIL" if up else "PASS",
                         f"largest violation {mb['worst']:.3f} -> {ma['worst']:.3f} (engine profiles)", "never raised (DESIGN 3.6)",
                         f"{sum((cs.get('moves') or {}).values())} moves" + ("; engine: the cross-section optimizer accepted "
                                                                             "moves that raise the largest jump" if up else ""))
        elif cs and not cs.get("enabled", True):
            self.add("JUMPS", "optimizer", "INFO", "cross-section optimizer off", "-", "")

    # =========================================================================== grouping (U-GROUP, P-ZSTAGGER, P-NOARRAY)
    def _neigh(self, i, j):
        """XY footprints closer than their own size (UNDEFINED_TERMS 'neighbour (Z-stagger)')"""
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
            for rid in ("U-GROUP", "P-ZSTAGGER", "P-NOARRAY", "GROUP"):
                self.na(rid, "no part with two or more placed copies")
            return
        zs = float(self.s.zstagger_mm or 0.0)
        rep = {g.get("template"): g for g in (self.summ.get("groups") or []) if isinstance(g, dict)}
        any_grouped = False
        for ks in fam.values():
            t = self.placed[ks[0]].template
            mode = pr.part_grouping(t, self.s)
            G = [self.geo[k] for k in ks]
            n = len(ks)
            pairs = [(a, b) for a in range(n) for b in range(a + 1, n)]
            nb = [(a, b) for a, b in pairs if self._neigh(ks[a], ks[b])]
            aligned = [(a, b) for a, b in pairs if min(abs(G[a]["c"][0] - G[b]["c"][0]), abs(G[a]["c"][1] - G[b]["c"][1])) < 3.0]
            stacked = [(a, b) for a, b in pairs if _box_dist(G[a]["lo"][:2], G[a]["hi"][:2], G[b]["lo"][:2], G[b]["hi"][:2]) == 0
                       and (G[a]["lo"][2] >= G[b]["hi"][2] or G[b]["lo"][2] >= G[a]["hi"][2])]
            stack_bad = [(a, b) for a, b in stacked if np.linalg.norm(G[a]["c"][:2] - G[b]["c"][:2]) < 3.0]
            if mode != "grouped":
                spread = float(np.mean([np.linalg.norm(g["c"][:2] - np.mean([x["c"][:2] for x in G], 0)) for g in G]))
                self.add("U-GROUP", t.name, "INFO", f"scattered: {n} copies, mean distance to their centroid {spread:.0f} mm",
                         "copies fill gaps anywhere", "per-part setting" if (t.rules or {}).get("grouping") else "build setting")
                self.add("P-ZSTAGGER", t.name, "INFO", "not applicable", "", "scattered copies are not staggered")
                arr = self._array_rows(G)
                st = "WARN" if t.info.get("dense") and arr >= 3 else "INFO"
                self.add("P-NOARRAY", t.name, st, f"{len(aligned)} aligned pair(s), largest row of {arr} copies on one X / Y line",
                         "no array pattern for dense parts (HP56 p15)", "dense" if t.info.get("dense") else "")
                continue
            any_grouped = True
            # one orientation up to a rotation about Z (K19)
            ups = [g["R"][2] for g in G]
            dev = max(_ang(u, ups[0]) for u in ups)
            same = dev <= 2.0
            r = rep.get(t.name) or rep.get(getattr(t, "uid", None) or t.name)
            note = "K19"
            st = "PASS" if same else "WARN"
            if r is not None and r.get("orientation_same") is True and dev > 5.0:
                st, note = "FAIL", "engine reports one orientation, the layout has several (bookkeeping)"
            elif not same:
                note = "another orientation is allowed only when none of the family's fits (logged by the engine); K19"
            self.add("GROUP", t.name, st, f"up direction spread {dev:.1f} deg over {n} copies", "<= 2 deg (same up to a Z rotation)", note)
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
            self.add("GROUP", t.name, "PASS" if comp == 1 else "WARN", f"{comp} cluster(s) of neighbouring copies",
                     "1 (one neighbourhood)", "neighbour = XY footprints closer than their own size")
            bot = np.array([g["lo"][2] for g in G])
            spread = float(np.ptp(bot))
            self.add("GROUP", t.name, "PASS" if spread <= 2 * zs + 2.0 else "WARN", f"bottoms span {spread:.1f} mm",
                     f"<= {2 * zs + 2:g} mm (one level +- zstagger)", "HP56 p17 / K6")
            # Z-stagger of XY neighbours
            if zs <= 0:
                self.add("P-ZSTAGGER", t.name, "INFO", "zstagger_mm = 0", "", "Z-stagger switched off in the settings")
            elif not nb:
                self.add("P-ZSTAGGER", t.name, "INFO", "no XY-neighbouring copies", f">= {zs:g} mm between neighbours", "")
            else:
                dz = [abs(bot[a] - bot[b]) for a, b in nb]
                low = sum(1 for d in dz if d < zs - 0.5)
                self.add("P-ZSTAGGER", t.name, "PASS" if not low else "WARN",
                         f"{len(nb) - low} of {len(nb)} neighbour pairs staggered, min dz {min(dz):.1f} mm", f">= {zs:g} mm",
                         "K6" + ("; may be skipped where the lift would exceed the height limit" if low else ""))
                if r is not None and r.get("min_neighbour_dz_mm") is not None:
                    self.add("GROUP", t.name, "INFO", f"engine min neighbour dz {r.get('min_neighbour_dz_mm')} mm, audit {min(dz):.1f} mm",
                             "-", "engine 'groups' report")
            self.add("P-NOARRAY", t.name, "PASS" if not aligned and not stack_bad else "WARN",
                     f"{len(aligned)} pair(s) with centres within 3 mm in X or Y, {len(stack_bad)} stacked pair(s) not offset",
                     "0 (shuffled XY, HP56 p17)", "small cost only")
            self.add("U-GROUP", t.name, "PASS" if same and comp == 1 else "WARN", f"grouped: {n} copies, {comp} cluster(s), "
                     f"orientation {'same' if same else 'differs'}", "one neighbourhood, one orientation", "")
            if r is None and self.summ.get("groups") is None:
                self.add("GROUP", t.name, "INFO", "-", "-", "engine does not report groups")
        if not any_grouped:
            self.add("GROUP", "-", "INFO", "not applicable", "", "no grouped family (all scattered)")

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
            if sc is not None and sc_rep.get("floor_weight") is not None:
                fw = float(s.floor_weight)
                exp = {"always": fw, "off": 0.0}.get(fm, fw * max(float(sc), 0.05))
                if abs(float(sc_rep["floor_weight"]) - exp) > 0.01 * max(1.0, exp):
                    bad.append(f"floor weight {sc_rep['floor_weight']} != {exp:.3f} ({fm})")
            if sc is not None and Hmin is not None and sc_rep.get("allowance_mm") is not None:
                Hm, scf = float(Hmin), float(sc)
                # floor mode 'always' = floor first whatever the scarcity: no allowance (as J counts it scarce)
                exp = 0.0 if (scf >= 1.0 or fm == "always") else min(self.H_usable - Hm, max(10.0, 0.25 * Hm)) * (1 - scf)
                exp += float(s.cs_extra_height or 0.0)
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

    def _aabb_free(self, size, need, others, z_below=None, step=None):
        """lowest box position (x, y, z) where an AABB of `size` keeps `need[j] + margin` from every other AABB and
        stays inside the clearances, on a grid; None if there is none (below z_below if given)"""
        step = step or max(self.pitch, 4.0)
        margin = 2.0 * self.pitch                     # beyond the voxel conservativeness of the engine
        hi = self.lim_hi - size
        if np.any(hi < self.lim_lo):
            return None
        axes = [np.arange(self.lim_lo[j], hi[j] + 1e-9, step) for j in range(3)]
        if z_below is not None:
            axes[2] = axes[2][axes[2] < z_below]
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
        """the part fits the empty usable box in at least one allowed candidate orientation"""
        if id(t) not in self._fit:
            inner = np.array([self.box[0] - 2 * self.s.wall_xy, self.box[1] - 2 * self.s.wall_xy, self.H_usable]) + 1e-3
            hv = t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices
            Rs = [R for R in pr.candidate_orientations(t, "fast") if pr.allowed_orientation(R, t.rules)] or [np.eye(3)]
            self._fit[id(t)] = any(np.all(np.ptp(hv @ R.T, axis=0) <= inner) for R in Rs)
        return self._fit[id(t)]

    def _drop_test(self, scarce, why):
        cand = [k for k in range(len(self.placed)) if not self.in_cage[k]]
        if len(cand) < 1:
            return self.add("FLOOR", "-", "INFO", "nothing placed", "", "")
        tops = sorted(cand, key=lambda k: -self.geo[k]["hi"][2])[:3]
        found = []
        for k in tops:
            g = self.geo[k]
            others = [j for j in range(len(self.placed)) if j != k]
            need = [self.pair_need(k, j) for j in others]
            # 1) anywhere: an empty region the size of the part's box, clearly lower
            p = self._aabb_free(g["hi"] - g["lo"], need, [(self.geo[j]["lo"], self.geo[j]["hi"]) for j in others],
                                z_below=g["lo"][2] - 10.0)
            if p is not None:
                found.append((k, "definite", g["lo"][2] - p[2], f"its bounding box fits at z {p[2]:.0f} mm"))
                continue
            # 2) straight down at the same XY: exact gap check with FCL
            d = self._vertical_drop(k, others, need)
            if d is not None and d >= max(2.0, 2 * self.pitch):
                found.append((k, "exact", d, f"same XY, {d:.1f} mm lower passes the exact gap check"))
        if not found:
            self.add("FLOOR", ", ".join(self.geo[k]["name"] for k in tops), "PASS", "top parts cannot drop",
                     "no part can sit >= 2 voxels lower", why)
            return
        for k, kind, d, how in found:
            if not scarce:
                st = "INFO"
            else:
                st = "FAIL" if kind == "definite" else "WARN"
            self.add("FLOOR", self.geo[k]["name"], st, f"could drop {d:.1f} mm ({how})", "no droppable part when scarce",
                     f"{'scarce' if scarce else 'relaxed: allowed'} ({why})" + ("; the packer missed free space" if st == "FAIL" else ""))

    def _vertical_drop(self, k, others, need):
        g = self.geo[k]
        z0 = g["lo"][2]
        objs = {j: self.obj(j) for j in others}
        for z in np.arange(self.lim_lo[2], z0 - 2.0, 2.0):
            dz = z0 - z
            lo, hi = g["lo"] - [0, 0, dz], g["hi"] - [0, 0, dz]
            ok = True
            o = None
            for j, nd in zip(others, need):
                bd = _box_dist(lo, hi, self.geo[j]["lo"], self.geo[j]["hi"])
                if bd >= nd + 0.01:
                    continue
                if o is None:
                    o = self.obj(k, tr=g["t"] - [0, 0, dz])
                if self.dist(o, objs[j]) < nd + 0.01:
                    ok = False
                    break
            if ok:
                return float(dz)
        return None

    def _unplaced_test(self):
        if not self.unplaced:
            return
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
            keep = [R for R, v in zip(Rs, tot) if mode != "auto" or v <= tot.min() + quality_tol(pr.part_quality(t, self.s))]
            req = float(t.rules.get("gap") or self.s.gap)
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
                         "unplaced parts do not fit", "")
            else:
                self.add("FLOOR", f"{t.name} (x{n} unplaced)", "FAIL", f"its bounding box fits at {np.round(hit[1], 0).tolist()} mm",
                         "unplaced parts do not fit", "the packer left out a part that fits into free space (allowed orientation)")

    # =========================================================================== process
    def c_density(self):
        if not self.placed:
            return self.na("B-DENSITY", "nothing placed")
        vol = sum(abs(float(p.template.mesh.volume)) for p in self.placed)
        X, Y = self.box[:2]
        dens = vol / (X * Y * self.H_used) if self.H_used > 0 else 0.0
        used = [p.template for k, p in enumerate(self.placed) if not self.is_cage[k]]
        dense = any(t.info.get("dense") for t in used)
        mech = any(pr.part_shares(t, self.s)["mechanical"] >= 0.5 for t in used)
        hp = (0.08, 0.10) if (dense or mech) else (0.08, 0.12)
        shop = (0.12, 0.22) if (dense or mech) else (0.15, 0.22)
        in_hp, in_sh = hp[0] <= dens <= hp[1], shop[0] <= dens <= shop[1]
        st = "WARN" if dens > 0.20 and dense else ("AMBIG" if in_hp != in_sh else "INFO")
        self.add("B-DENSITY", "-", st, f"{100 * dens:.1f} % of the used height ({100 * vol / float(np.prod(self.box)):.1f} % of the box)",
                 f"HP56 {100 * hp[0]:.0f}-{100 * hp[1]:.0f} % / SH {100 * shop[0]:.0f}-{100 * shop[1]:.0f} %",
                 ("K5: inside one source's band only" if st == "AMBIG" else "K5") + ("; > 20 % with dense parts (HP56 p15)" if st == "WARN" else ""))
        dn = (self.summ.get("density") or {}).get("used")
        if dn is not None and dens > 0:
            rel = abs(float(dn) - dens) / dens
            self.add("B-DENSITY", "summary", "FAIL" if rel > 0.05 else "PASS", f"engine {100 * float(dn):.2f} %, audit {100 * dens:.2f} %",
                     "equal (+-5 %)", "engine bookkeeping" if rel > 0.05 else "")
        A = getattr(self, "_A", None)
        if A is not None:
            nzr = np.flatnonzero(A > 1e-6)
            if len(nzr) > 5:
                k0, k1 = nzr[0], nzr[-1]
                mid = A[int(k0 + 0.2 * (k1 - k0)):int(k0 + 0.8 * (k1 - k0)) + 1] / (X * Y)
                self.add("B-DENSITY", "layers", "INFO", f"fused area per layer in the middle 60 %: {100 * mid.min():.1f}-{100 * mid.max():.1f} %",
                         "SH 8.3.2: 15-22 %", "K25")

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
            if "quality" in terms:
                qs = 0.0
                for k in self.parts:
                    t = self.placed[k].template
                    qs += pr.part_quality(t, self.s) * pr.hp_penalty(t, self.geo[k]["R"], pr.part_weights(t, self.s))[0]
                self.add("INV-summary", "objective.quality", "INFO", f"engine {float(terms['quality']):.3f}, audit {qs:.3f}",
                         "sum(q x hp_penalty) (fast penalties)", "")
        op = S.get("optimizer")
        if not op:
            self.add("INV-summary", "optimizer", "INFO", "-", "-", "engine does not report optimizer")
        else:
            bad = []
            Jg, Jf = op.get("J_greedy"), op.get("J_final")
            if Jg is not None and Jf is not None and float(Jf) > float(Jg) + 1e-6:
                bad.append(f"J_final {Jf} > J_greedy {Jg}")
            tr = op.get("trace") or []
            bj = [float(x[1]) for x in tr if isinstance(x, (list, tuple)) and len(x) > 1 and x[1] is not None]
            if any(b > a + 1e-6 for a, b in zip(bj[:-1], bj[1:])):
                bad.append("best J rises in the trace")
            if ob and ob.get("J") is not None and Jf is not None and abs(float(ob["J"]) - float(Jf)) > 1e-3 * max(1.0, abs(float(Jf))):
                bad.append(f"J_final {Jf} != objective J {ob['J']}")
            self.add("INV-summary", "optimizer", "FAIL" if bad else "PASS",
                     f"{op.get('method')} {op.get('chains')} chains, {op.get('evaluations')} evaluations, {op.get('runtime_s')} s, "
                     f"J {Jg} -> {Jf}", "J_final <= J_greedy, monotone best-J trace", "; ".join(bad))
        tl = S.get("templates")
        if tl is None:
            self.add("INV-summary", "templates", "INFO", "-", "-", "engine does not report templates")
        else:
            keys = {d.get("key") for d in tl if isinstance(d, dict)} | {d.get("name") for d in tl if isinstance(d, dict)}
            miss = sorted({p.template.name for p in self.placed if (getattr(p.template, "uid", "") or p.template.name) not in keys
                           and p.template.name not in keys})
            self.add("INV-summary", "templates", "FAIL" if miss else "PASS", f"{len(tl)} templates reported",
                     "every placed template (cage included)", ("missing: " + ", ".join(miss[:5])) if miss else "")
        ca = S.get("conflicts_applied")
        if ca is None:
            self.add("AMB", "conflicts", "INFO", "-", "-", "engine does not report conflicts_applied")
        else:
            unk = [c.get("id") for c in ca if isinstance(c, dict) and c.get("id") not in CONFLICT_BY_ID]
            ids = ", ".join(f"{c.get('id')} ({c.get('mode')})" for c in ca if isinstance(c, dict))
            self.add("AMB", "conflicts", "FAIL" if unk else "INFO", ids or "none", "ids from packbox_rules.CONFLICTS",
                     ("unknown ids: " + ", ".join(map(str, unk))) if unk else "conflicts the engine applied")
