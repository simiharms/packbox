"""
packbox_core - packing engine with HP Multi Jet Fusion orientation rules.

Used by the command line (packbox.py) and the browser interface (packbox_app.py).
All lengths in mm, box coordinates 0..X, 0..Y, 0..Z, Z = build height.

Rules are derived from "HP Multi Jet Fusion printing tips and tricks" (3D Customer Assurance, Aug 2017);
see RULES.md for the mapping guide -> code.
"""
from __future__ import annotations

__version__ = "2.5"

import heapq, json, math, os, random, tempfile, time, warnings, zlib
from dataclasses import dataclass, field, asdict
from pathlib import Path

import numpy as np
import trimesh
import fcl
import scipy.fft
import scipy.signal
from scipy.ndimage import binary_dilation, distance_transform_edt, label
from scipy.spatial.transform import Rotation as Rot

SUPPORTED = {".step", ".stp", ".stl", ".3mf"}
TESS_TOL = 0.05                     # mm, B-rep -> mesh chordal tolerance (added to every safety check)

from packbox_rules import (                                          # the rule book (v3)
    BOX_PRESETS, PRIORITIES, COSMETIC_W, HOLES_CRITICAL_X, GOALS, GOAL_LABELS, EMPHASIS_PRESETS, PRIORITY_LABELS,
    ORIENT_RULES, RULES, CONFLICTS, TERM_WEIGHTS, MATERIALS, PRINT_PROFILES, goal_shares, mix_weights, part_shares,
    part_weights, part_quality, part_grouping, analyze, reclassify, candidate_orientations, allowed_orientation,
    hp_penalty, best_orientation, process_advice, dst_axis_name, rulebook_json, explain_terms, segment_region,
    seed_face, region_info, face_role_regions)
from packbox_geom import pool2, ball, dilate, fill_holes, surface_points, surface_samples

HP_RULES = RULES                                                     # v2 name


@dataclass
class Settings:
    box: tuple = (380.0, 284.0, 380.0)
    gap: float = 5.0                  # min distance between parts
    wall_xy: float = 10.0             # min distance to the side walls (SH 6.2; HP56 p39: 10-15 mm edge)
    wall_z: float = 5.0               # min distance to the floor (SH 6.2: 5 mm)
    wall_top: float = 10.0            # min distance below the maximum height (SH 6.2: 10 mm)
    quality: float = 0.5              # 0 = max quantity (pure packing) ... 1 = max quality (HP rules dominate)
    priority: str = "balanced"        # preset: balanced | look | accuracy | mechanical | custom
    emphasis: dict = None             # custom goal emphasis {look, accuracy, mechanical} 0..100 (priority = custom)
    grouping: str = "scattered"       # build default for parts set to "build": scattered | grouped (per part: rules.grouping)
    orient_level: str = "normal"      # fast | normal | thorough
    attempts: int = 4                 # Monte Carlo restarts (order + strategy), parallel on all cores
    pitch: float | None = None        # voxel size, default box/150
    dense_gap: float = 10.0           # HP: >= 10 mm between dense parts (elephant skin), 0 = off
    dense_wall: float = 10.0          # mm: dense = >= 10 % of the material inside walls thicker than this (HP56 flowcharts: > 10 mm)
    cross_section: bool = True        # HP p10: cross-section optimizer (balance the fused area over the height)
    cs_extra_height: float = 0.0      # mm the optimizer may add to the build height to stagger parts
    cs_time: float = 0.0              # s time budget of the optimizer, 0 = automatic
    search: str = "fast"              # fast: coarse pre-selection of orientations | exact: full search
    cage_small: bool = True           # parts below cage_volume go into a printed grid cage (do not get lost)
    cage_volume: float = 1.0          # cm³ threshold for "small"
    cage_bar: float = 1.5             # mm bar thickness of the cage
    cage_gap: float = 3.0             # mm between the small parts and to the cage bars
    cage_opening: float = 0.0         # mm grid opening, 0 = automatic (smaller than the parts, >= 1.5 mm)
    fine_k: int = 6                   # fast search: orientations evaluated at full resolution per part
    diag_finish: bool = True          # look & feel: big planar faces 30-60 deg to the base plate
    diag_min: float = 20.0            # deg (SH 5.2.5: 20-45 deg; HP56 p8: > 20 deg)
    diag_max: float = 45.0            # deg
    floor_first: bool = True          # fill the floor / lower part of the box before the build grows upwards
    floor_weight: float = 6.0         # cost of growing the build (x gravity); higher = flatter builds
    compact: bool = True              # Monte Carlo compaction after packing (lower build, more parts)
    compact_time: float = 0.0         # s, 0 = automatic
    workers: int = 0                  # parallel processes for attempts (0 = automatic)
    material: str = "PA12"            # PA12 | PA12S | PA12W | PA12GB | PA12FR | TPU
    print_profile: str = "balanced"   # balanced | standard | fast (stair-stepping limits, advice)
    rule_priority: str = "hp"         # hp: official HP guide first on conflicts | shop: Slicing Handbook first
    big_part_mm: float = 200.0        # "big part" (HP56 p18 flowchart does not define it; HP17 used 200 mm)
    thin_wall_mm: float = 2.0         # thin walls / small features (HP56 p33: ~2 mm or less)
    zstagger_mm: float = 5.0          # Z offset between neighbouring grouped identical parts (SH 5.5), 0 = off
    floor_mode: str = "auto"          # auto: floor first only when the volume is scarce (USER) | always | off
    optimizer_time: float = 0.0       # s budget of the global optimizer, 0 = automatic

    @staticmethod
    def from_dict(d):
        s = Settings()
        d = dict(d)
        if "layer_balance" in d and "cross_section" not in d:      # v2.0 name
            d["cross_section"] = d.pop("layer_balance")
        for k, v in d.items():
            if hasattr(s, k) and v is not None:
                setattr(s, k, tuple(map(float, v)) if k == "box" else v)
        s.quality = float(np.clip(float(s.quality), 0.0, 1.0))
        if s.priority not in EMPHASIS_PRESETS and s.priority != "custom":
            s.priority = "balanced"
        if s.grouping == "mixed":                                   # v2 name
            s.grouping = "scattered"
        if "wall_z" in d and "wall_top" not in d:                   # v2 job files: one value for floor and top
            s.wall_top = max(float(s.wall_z), 0.0)
        s.cross_section = bool(s.cross_section)
        s.cs_extra_height = max(0.0, float(s.cs_extra_height or 0))
        return s

    def shares(self):
        return goal_shares(self.priority, self.emphasis)

    def weights(self):
        return mix_weights(self.shares())

    def priority_text(self):
        if self.priority != "custom":
            return PRIORITY_LABELS.get(self.priority, self.priority)
        sh = self.shares()
        return "custom " + " / ".join(f"{g} {100 * sh[g]:.0f}%" for g in GOALS)


# =========================================================================== part data
@dataclass
class Template:
    name: str
    source: str
    mesh: trimesh.Trimesh
    shape: object = None              # cadquery Shape (B-rep sources)
    qty: int = 1
    rules: dict = field(default_factory=dict)       # orientation: auto|free|upright|fixed, critical: bool, gap: float
    info: dict = field(default_factory=dict)        # analysis results
    # runtime caches
    pts: np.ndarray = None
    bvh: object = None
    orients: list = None
    penalty: np.ndarray = None
    kernels: dict = field(default_factory=dict)
    profiles: dict = field(default_factory=dict)     # orientation index -> fused-area profile (mm² per CS_FINE)
    solid_for_step: object = None
    uid: str = ""
    planar_groups: tuple = None       # (order, starts, group of each face): planar facets, for the last / first area


@dataclass
class Placement:
    template: Template
    copy: int
    R: np.ndarray
    t: np.ndarray
    gap: float
    obj: object = None
    orient_index: int = 0
    lo: np.ndarray = None
    hi: np.ndarray = None
    gap_req: float = 0.0
    abc: tuple = None                 # voxel position of the kernel
    r: int = 0                        # voxel dilation radius (gap)

    @property
    def name(self):
        return f"{self.template.name}_{self.copy}"


# =========================================================================== loading
def _mesh_from_shape(shape):
    verts, tris = shape.tessellate(TESS_TOL, 0.2)
    v = np.array([p.toTuple() for p in verts], float)
    return trimesh.Trimesh(v, np.array(tris, int), process=True)


def load_file(path, qty=1, step_mode="solid", rules=None, name=None) -> list[Template]:
    path = Path(path)
    rules = rules or {}
    ext = path.suffix.lower()
    stem = name or path.stem
    out = []
    if ext in (".step", ".stp"):
        import cadquery as cq
        solids = cq.importers.importStep(str(path)).solids().vals()
        if not solids:
            raise ValueError(f"{path.name}: no solids found")
        if step_mode == "file" or len(solids) == 1:
            shape = solids[0] if len(solids) == 1 else cq.Compound.makeCompound(solids)
            out.append(Template(stem, str(path), _mesh_from_shape(shape), shape, qty, dict(rules)))
        else:
            for i, s in enumerate(solids, 1):
                out.append(Template(f"{stem}_s{i}", str(path), _mesh_from_shape(s), s, qty, dict(rules)))
    elif ext == ".stl":
        out.append(Template(stem, str(path), trimesh.load(str(path), force="mesh"), None, qty, dict(rules)))
    elif ext == ".3mf":
        sc = trimesh.load(str(path))
        if isinstance(sc, trimesh.Trimesh):
            out.append(Template(stem, str(path), sc, None, qty, dict(rules)))
        else:
            groups = {}
            for node in sc.graph.nodes_geometry:
                T, gname = sc.graph[node]
                groups.setdefault(gname, []).append(T)
            for gname, Ts in groups.items():
                m = sc.geometry[gname].copy(); m.apply_transform(Ts[0])
                out.append(Template(f"{stem}_{gname}", str(path), m, None, qty * len(Ts), dict(rules)))
    else:
        raise ValueError(f"unsupported file type: {path.name}")
    for t in out:
        analyze(t)
    return out


# =========================================================================== geometry helpers
FFT_WORKERS = os.cpu_count() or 1        # threads per FFT (set per process when attempts run in parallel)


def _rfftn(a, s):
    return scipy.fft.rfftn(a, s, workers=FFT_WORKERS)


def _irfftn(a, s):
    return scipy.fft.irfftn(a, s, workers=FFT_WORKERS)


class FreeSpace:
    """Feasible kernel positions (a, b, c) by FFT correlation against an occupancy grid.

    occ:  grid, > 0.5 = blocked (placed parts dilated by their own gap, plus the walls)
    lo, hi: the free interior [lo, hi) of the grid inside the walls; a kernel must lie completely inside it
    kmax: largest kernel shape that will be asked for (sets the FFT size)
    raw, r: optional larger-gap check - raw = placed parts (not dilated); positions(K, Kd) then also blocks a
          position where Kd (K padded and dilated by r) touches a placed part

    Exact, and much cheaper than correlating the whole box: above the highest occupied slice `zcut` nothing can
    collide, so the FFT only spans the grid up to zcut. Of the free region above zcut only the first `n_above`
    slices are returned (every placement score is monotone in c there, so higher positions never rank better);
    n_above=None returns all of them."""

    def __init__(self, occ, lo, hi, kmax, raw=None, r=0, n_above=2, timing=None, zcut=None):
        N = self.N = np.array(occ.shape)
        self.lo, self.hi = np.asarray(lo, int), np.asarray(hi, int)
        self.r, self.n_above, self.timing = r, n_above, timing
        lo, hi = self.lo, self.hi
        if zcut is None:                                     # else: given by the caller (it tracks the build top)
            zs = np.flatnonzero((occ[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]] > 0.5).any(axis=(0, 1)))
            zcut = int(lo[2] + zs[-1] + 1) if len(zs) else 0
            if raw is not None:
                zr = np.flatnonzero((raw > 0.5).any(axis=(0, 1)))
                zcut = max(zcut, int(zr[-1] + 1 + r) if len(zr) else 0)
        self.zcut = zcut = min(zcut, int(N[2]))
        self.Focc = self.Fraw = None
        if zcut > 0:
            km = np.asarray(kmax, int) + (2 * r if raw is not None else 0)
            self.fshape = [scipy.fft.next_fast_len(int(n + k - 1), real=True) for n, k in zip((N[0], N[1], zcut), km)]
            self.Focc = _rfftn((occ[:, :, :zcut] > 0.5).astype(np.float32), self.fshape)
            if raw is not None:
                self.Fraw = _rfftn((raw[:, :, :zcut] > 0.5).astype(np.float32), self.fshape)

    def positions(self, K, Kd=None):
        lo, hi, zcut, fshape = self.lo, self.hi, self.zcut, getattr(self, "fshape", None)
        ks = np.array(K.shape)
        pmax = hi - ks                                       # last allowed position per axis (inclusive)
        if np.any(pmax < lo):
            return np.zeros((0, 3), int)
        parts = []
        cl = min(zcut, int(pmax[2]) + 1)                     # positions c in [lo_c, cl) need the correlation
        if cl > lo[2]:
            tf = time.time()
            C = _irfftn(self.Focc * _rfftn(K[::-1, ::-1, ::-1].astype(np.float32), fshape), fshape)
            o = ks - 1
            bad = C[o[0] + lo[0]:o[0] + pmax[0] + 1, o[1] + lo[1]:o[1] + pmax[1] + 1, o[2] + lo[2]:o[2] + cl] > 0.5
            if self.Fraw is not None and Kd is not None:
                C2 = _irfftn(self.Fraw * _rfftn(Kd[::-1, ::-1, ::-1].astype(np.float32), fshape), fshape)
                o = ks - 1 + self.r
                bad |= C2[o[0] + lo[0]:o[0] + pmax[0] + 1, o[1] + lo[1]:o[1] + pmax[1] + 1, o[2] + lo[2]:o[2] + cl] > 0.5
            if self.timing is not None:
                self.timing["fft"] = self.timing.get("fft", 0.0) + time.time() - tf
                self.timing["fft_n"] = self.timing.get("fft_n", 0) + 1
            parts.append(np.argwhere(~bad) + lo)
        c0 = max(zcut, int(lo[2]))
        c1 = int(pmax[2]) + 1 if self.n_above is None else min(int(pmax[2]) + 1, c0 + self.n_above)
        if c1 > c0:                                          # above zcut the whole interior is free
            parts.append(np.mgrid[lo[0]:pmax[0] + 1, lo[1]:pmax[1] + 1, c0:c1].reshape(3, -1).T)
        return np.vstack(parts) if len(parts) > 1 else (parts[0] if parts else np.zeros((0, 3), int))


def make_bvh(mesh):
    m = fcl.BVHModel()
    m.beginModel(len(mesh.vertices), len(mesh.faces))
    m.addSubModel(mesh.vertices.astype(np.float64), mesh.faces.astype(np.int32))
    m.endModel()
    return m


def dist(a, b):
    return fcl.distance(a, b, fcl.DistanceRequest(), fcl.DistanceResult())


class Cancelled(Exception):
    pass


# =========================================================================== packer
class Packer:
    def __init__(self, settings: Settings, log=print, progress=None, cancel=None):
        s = self.s = settings
        self.box = np.array(s.box, float)
        self.pitch = float(s.pitch) if s.pitch else float(np.clip(self.box.max() / 150.0, 0.5, 5.0))
        self.N = np.floor(self.box / self.pitch).astype(int)
        w = np.array([math.ceil(s.wall_xy / self.pitch)] * 2 + [math.ceil(s.wall_z / self.pitch)])
        self.in_lo, self.in_hi = w, self.N - w                     # free interior [in_lo, in_hi) inside the walls
        self.log = log or (lambda *a, **k: None)
        self.progress = progress or (lambda d: None)
        self.cancel = cancel or (lambda: False)
        self.q = float(s.quality)
        self.timing = {}
        self.done_offset, self.total_all, self.estimate_s = 0, 0, None

    # ---- per template
    def part_gap(self, t: Template):
        g = float(t.rules.get("gap") or self.s.gap)
        if t.info.get("dense") and self.s.dense_gap:
            g = max(g, float(self.s.dense_gap))              # HP p7, p20: massive parts >= 10 mm apart
        return g

    def dil_of(self, gap):
        return int(math.ceil((gap + 0.75 * self.pitch) / self.pitch))

    def prepare(self, t: Template):
        if t.pts is not None:
            if t.bvh is None:                                      # prepared in another process (attempt worker)
                t.bvh = make_bvh(t.mesh)
            return
        pts = surface_points(np.asarray(t.mesh.vertices, float), np.asarray(t.mesh.faces), self.pitch / 3)
        q = np.round(pts / (self.pitch / 6)).astype(np.int64)        # dedupe finer than the voxel (fewer missed slivers)
        q -= q.min(0)
        key = (q[:, 0] * (q[:, 1].max() + 1) + q[:, 1]) * (q[:, 2].max() + 1) + q[:, 2]   # 1-D key: much faster unique
        _, keep = np.unique(key, return_index=True)
        t.pts = pts[keep]
        t.bvh = make_bvh(t.mesh)
        mode = t.rules.get("orientation", "auto")
        Rs = [R for R in candidate_orientations(t, self.s.orient_level) if allowed_orientation(R, t.rules)] or [np.eye(3)]
        prio = part_weights(t, self.s)
        pen = np.array([hp_penalty(t, R, prio)[0] for R in Rs]) if mode == "auto" else np.zeros(len(Rs))
        if mode == "auto":
            Rs, pen = self._refine_orientations(t, Rs, pen, prio)
        # orientations that cannot fit the empty box (inside the wall clearances) are useless
        s = self.s
        inner = np.array([s.box[0] - 2 * s.wall_xy, s.box[1] - 2 * s.wall_xy, s.box[2] - 2 * s.wall_z]) + 1e-3
        hv = t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices
        fits = np.array([np.all(np.ptp(hv @ R.T, axis=0) <= inner) for R in Rs])
        if fits.any() and not fits.all():
            if mode == "auto" and pen[~fits].min() < pen[fits].min() - 1e-9:
                self.log(f"packbox:   {t.name}: HP-best orientation does not fit the box - using the best one that fits")
            Rs = [R for R, f in zip(Rs, fits) if f]; pen = pen[fits]
        # quality filter: the higher the quality, the closer to the HP-best (fitting) orientation a candidate must be
        if mode == "auto" and len(Rs) > 1:
            delta = 3.0 * (1 - part_quality(t, self.s)) ** 2 + 0.08
            keep_i = [i for i in range(len(Rs)) if pen[i] <= pen.min() + delta]
            Rs = [Rs[i] for i in keep_i]; pen = pen[keep_i]
        t.orients, t.penalty = Rs, pen

    def _refine_orientations(self, t, Rs, pen, prio):
        """Monte Carlo refinement of the orientation (step 1 of floor-first packing): random rotations around the
        best candidates with a shrinking step; a better orientation is added as a new candidate. Deterministic per
        part name, so parallel attempts see identical candidate lists."""
        n_it = dict(fast=0, normal=24, thorough=48).get(self.s.orient_level, 24)
        if n_it == 0 or len(Rs) == 0:
            return Rs, pen
        rng = np.random.default_rng(zlib.crc32(t.name.encode()))
        Rs, pen, new = list(Rs), np.asarray(pen, float), []
        for k in np.argsort(pen)[:4]:
            Rb, pb, step = Rs[k], float(pen[k]), 20.0
            for _ in range(n_it):
                ax = rng.normal(size=3); ax /= np.linalg.norm(ax) + 1e-12
                Rc = Rot.from_rotvec(ax * math.radians(step * rng.uniform(0.3, 1.0))).as_matrix() @ Rb
                pc = hp_penalty(t, Rc, prio)[0]
                if pc < pb - 1e-6:
                    Rb, pb = Rc, pc
                else:
                    step = max(3.0, step * 0.92)
            if pb < pen[k] - 0.01 and not any(np.abs(Rb - X).max() < 1e-3 for X, _ in new):
                new.append((Rb, pb))
        if new:
            Rs += [X for X, _ in new]; pen = np.r_[pen, [v for _, v in new]]
        return Rs, pen

    def kernel(self, t: Template, i: int):
        if i not in t.kernels:
            R = t.orients[i]
            q = t.pts @ R.T
            o = q.min(0)
            idx = np.floor((q - o) / self.pitch).astype(int)
            K = np.zeros(idx.max(0) + 1, bool)
            K[idx[:, 0], idx[:, 1], idx[:, 2]] = True
            K = fill_holes(K)
            prof = K.sum(axis=(0, 1)).astype(np.float32)          # cross-section per layer (voxels)
            t.kernels[i] = (K, o, np.argwhere(K).mean(0), hash((K.shape, np.packbits(K).tobytes())), prof)
        return t.kernels[i]

    def dilated(self, t: Template, i: int, r: int):
        """kernel i padded by r and dilated by its gap ball (cached: used for every stamp and larger-gap check)"""
        key = ("d", i, r)
        if key not in t.kernels:
            t.kernels[key] = dilate(self.kernel(t, i)[0], r)
        return t.kernels[key]

    # ---- main loop
    def run(self, templates, order, seed=0, max_verify=300, topk=12):
        s, N, q = self.s, self.N, self.q
        rnd = random.Random(seed)
        wx, wy = (0.04, 0.02) if seed == 0 else (rnd.uniform(0, 0.08), rnd.uniform(0, 0.08))
        wx, wy = wx * (1 - q), wy * (1 - q)                       # quality: less corner bias
        if s.floor_first:                                          # keep parts together: one free floor area, not slivers
            wx, wy = max(wx, 0.012), max(wy, 0.006)
        occ = np.zeros(N, np.float32)                              # placed parts dilated by their own gap
        raw = np.zeros(N, np.float32)                              # placed parts, not dilated
        wxy = int(math.ceil(s.wall_xy / self.pitch)); wz = int(math.ceil(s.wall_z / self.pitch))
        if wxy:                                                    # walls only in the gap-checked grid
            occ[:wxy] = occ[-wxy:] = 1; occ[:, :wxy] = occ[:, -wxy:] = 1
        if wz:
            occ[:, :, :wz] = 1; occ[:, :, -wz:] = 1
        lim_lo = np.array([s.wall_xy, s.wall_xy, s.wall_z]) + TESS_TOL
        lim_hi = self.box - np.array([s.wall_xy, s.wall_xy, s.wall_z]) - TESS_TOL
        layer = np.zeros(N[2], np.float32)                         # build cross-section profile
        base_gap = min(self.part_gap(t) for t in templates)
        placed, unplaced, copies = [], [], {}
        t0 = time.time()
        cen_box = (N - 1) / 2.0
        top_cur = 0                                                # current build top (voxels)
        top_occ = 0                                                # top of the dilated occupancy (voxels)
        W_RAISE = float(s.floor_weight) if s.floor_first else 0.0  # growing the build costs W x gravity
        if seed >= 2 and W_RAISE:                                  # Monte Carlo attempts also vary the strategy
            W_RAISE *= rnd.choice([0.4, 0.7, 1.0, 1.5])
        for n, ti in enumerate(order):
            if self.cancel():
                raise Cancelled()
            t = templates[ti]
            copies[ti] = copies.get(ti, 0) + 1
            self.progress(dict(stage="placing", index=n, total=len(order), part=f"{t.name}_{copies[ti]}",
                               done=self.done_offset + n, total_all=self.total_all or len(order), estimate_s=self.estimate_s))
            self.prepare(t)
            g_t = self.part_gap(t)
            r_t = self.dil_of(g_t)
            prio = part_weights(t, s)
            q_t = part_quality(t, s)
            gw = 1.0 + q * prio.get("jobh", 0.0)                  # HP p9: short builds (mechanical)
            same = [p for p in placed if p.template is t]
            crit = 3.0 if t.rules.get("critical") else 1.0
            ok = False
            seen, todo = set(), []
            for i in range(len(t.orients)):
                K, o, cen, h, prof = self.kernel(t, i)
                if h in seen or np.any(np.array(K.shape) > N - 2 * np.array([wxy, wxy, wz])):
                    continue
                seen.add(h)
                lb = gw * (cen[2] + wx * cen[0] + wy * cen[1]) / N[2] + q_t * float(t.penalty[i])
                lb += W_RAISE * max(0, wz + K.shape[2] - top_cur) / N[2]       # lower bound of the raise term
                todo.append((lb, i))
            todo.sort()

            def score(feas, i, cen, prof):
                cx, cy, cz = (feas[:, 0] + cen[0]), (feas[:, 1] + cen[1]), (feas[:, 2] + cen[2])
                sc = gw * (cz + wx * cx + wy * cy) / N[2] + q_t * float(t.penalty[i])
                if W_RAISE:                                  # floor first: do not grow the build while there is room
                    sc = sc + W_RAISE * np.maximum(0, feas[:, 2] + self.kernel(t, i)[0].shape[2] - top_cur) / N[2]
                if q > 0:                                    # HP: away from the borders / critical parts in the centre
                    dxy = np.hypot((cx - cen_box[0]) / N[0], (cy - cen_box[1]) / N[1]) / 0.7071
                    if crit > 1:                             # critical: pulled to the centre (p10, p12)
                        sc = sc + q * prio["center"] * crit * 0.5 * dxy
                    else:                                    # others: only the border band costs (flowchart: avoid
                        sc = sc + q * prio["center"] * 0.5 * np.clip((dxy - 0.55) / 0.45, 0, 1)   # the borders)
                if q > 0 and s.cross_section and layer.any():   # HP p10: big cross-sections not in crowded layers
                    corr = np.correlate(np.pad(layer, (0, len(prof))), prof, mode="valid")[:N[2]]
                    norm = float(prof.sum()) * float(layer.max()) + 1e-9
                    sc = sc + q * prio["layer"] * 0.3 * corr[np.clip(feas[:, 2], 0, len(corr) - 1)] / norm
                if s.grouping == "grouped" and same:          # copies close together, same orientation
                    gc = np.mean([(p.lo + p.hi) / 2 for p in same], axis=0) / self.pitch
                    dd = np.sqrt((cx - gc[0]) ** 2 + (cy - gc[1]) ** 2 + (cz - gc[2]) ** 2) / np.linalg.norm(N)
                    sc = sc + 1.5 * dd + (0.0 if i == same[0].orient_index else 0.15)
                return sc

            if s.search == "fast" and len(todo) > max(1, s.fine_k) and placed:
                todo = self._coarse_rank(t, todo, occ, score, max(1, s.fine_k), top_occ)
            if s.grouping == "grouped" and same:
                # grouped copies keep the orientation of the first copy; others only if it does not fit anymore
                oi0 = same[0].orient_index
                first = [(-1.0, i) for _, i in todo if i == oi0] or ([(-1.0, oi0)] if oi0 < len(t.orients) else [])
                todo = first + [(float("inf"), i) for _, i in todo if i != oi0]
            if todo:
                big_gap = g_t > base_gap + 1e-9 and placed          # this part needs a larger gap than its neighbours
                space = FreeSpace(occ, self.in_lo, self.in_hi, np.max([self.kernel(t, i)[0].shape for _, i in todo], axis=0),
                                  raw if big_gap else None, r_t, timing=self.timing,
                                  zcut=min(int(N[2]), max(top_occ, top_cur + r_t if big_gap else 0)))
            heap, verified = [], 0
            for oi in range(len(todo) + 1):
                if self.cancel():
                    raise Cancelled()
                lb_next = todo[oi][0] if oi < len(todo) else float("inf")
                while heap and heap[0][0] <= lb_next and verified < max_verify:
                    sc_, i, abc = heapq.heappop(heap); verified += 1
                    tv = time.time()
                    res = self._try(t, i, abc, placed, lim_lo, lim_hi, g_t)
                    self.timing["verify"] = self.timing.get("verify", 0.0) + time.time() - tv
                    if res is None:
                        continue
                    R, tr, d, obj, vlo, vhi, K = res
                    self._stamp(occ, self.dilated(t, i, r_t), np.array(abc) - r_t)
                    self._stamp(raw, K, np.array(abc))
                    prof = self.kernel(t, i)[4]
                    layer[abc[2]:abc[2] + len(prof)] += prof[:max(0, min(len(prof), N[2] - abc[2]))]
                    if s.grouping == "grouped" and same and i != same[0].orient_index:
                        self.log(f"    {t.name}_{copies[ti]}: no room in the group orientation - placed in another orientation")
                    pl = Placement(t, copies[ti], R, tr, d, obj, i, vlo, vhi, g_t, tuple(int(x) for x in abc), r_t)
                    placed.append(pl); ok = True
                    top_cur = max(top_cur, int(abc[2]) + K.shape[2])
                    top_occ = max(top_occ, int(abc[2]) + K.shape[2] + r_t)
                    self.log(f"    [{time.time()-t0:6.1f}s] {n+1:3d}/{len(order)} {pl.name:28s} gap {min(d, 9999):6.1f} mm"
                             f"  top {vhi[2]:6.1f}  HP penalty {t.penalty[i]:.2f}  ({oi}/{len(todo)} orientations)")
                    break
                if ok or oi == len(todo) or verified >= max_verify:
                    break
                _, i = todo[oi]
                K, o, cen, h, prof = self.kernel(t, i)
                feas = space.positions(K, self.dilated(t, i, r_t) if big_gap else None)
                if len(feas) == 0:
                    continue
                sc = score(feas, i, cen, prof)
                k = min(topk, len(sc))
                for b in np.argpartition(sc, k - 1)[:k]:
                    heapq.heappush(heap, (float(sc[b]), i, tuple(int(x) for x in feas[b])))
            if not ok:
                unplaced.append((t, copies[ti]))
                self.log(f"    [{time.time()-t0:6.1f}s] {n+1:3d}/{len(order)} {t.name}_{copies[ti]:<3d} DOES NOT FIT")
        return placed, unplaced

    def _coarse_rank(self, t, todo, occ, score, k_fine, top_occ=None):
        """Fast search: correlate every orientation on a 2x coarser grid (8x fewer voxels, conservative),
        keep the k_fine orientations with the best coarse score for the exact full-resolution search; the rest
        stay as fallback, evaluated only if none of the selected ones can be verified."""
        t0 = time.time()
        occ_c = pool2(occ > 0.5)
        kc = {}
        for _, i in todo:
            key = ("c", i)
            if key not in t.kernels:
                t.kernels[key] = pool2(self.kernel(t, i)[0])
            kc[i] = t.kernels[key]
        # a coarse cell is wall-free if both of its fine voxels are inside the interior
        space = FreeSpace(occ_c, -(-self.in_lo // 2), self.in_hi // 2, np.max([kc[i].shape for _, i in todo], axis=0),
                          zcut=None if top_occ is None else min(occ_c.shape[2], -(-top_occ // 2)))
        ranked, best = [], []                              # best: max-heap (negated) of the k_fine best coarse scores
        todo = sorted(todo)
        for n, (lb, i) in enumerate(todo):
            # lb is a lower bound of every score of orientation i (see run); once it cannot beat the k_fine-th best
            # coarse score, neither can any later orientation (todo is sorted by lb): the selection is complete
            if len(best) == k_fine and lb >= -best[0]:
                ranked += [(float("inf"), lb_, i_) for lb_, i_ in todo[n:]]
                break
            feas = space.positions(kc[i])
            if len(feas) == 0:
                ranked.append((float("inf"), lb, i)); continue
            Kf, o, cen, h, prof = self.kernel(t, i)
            sc = float(score(feas * 2, i, cen, prof).min())
            ranked.append((sc, lb, i))
            if len(best) < k_fine:
                heapq.heappush(best, -sc)
            elif sc < -best[0]:
                heapq.heapreplace(best, -sc)
        ranked.sort()
        top = [(-1.0, i) for sc, lb, i in ranked[:k_fine] if np.isfinite(sc)]
        sel = {i for _, i in top}
        rest = [(float("inf"), i) for sc, lb, i in ranked if i not in sel]
        self.timing["coarse"] = self.timing.get("coarse", 0.0) + time.time() - t0
        return (top + rest) if top else todo

    def _stamp(self, arr, K, a):
        lo = np.maximum(a, 0); hi = np.minimum(a + K.shape, self.N)
        if np.any(hi <= lo):
            return
        ks = tuple(slice(lo[j] - a[j], hi[j] - a[j]) for j in range(3))
        sl = tuple(slice(lo[j], hi[j]) for j in range(3))
        arr[sl] = np.maximum(arr[sl], K[ks])

    def _try(self, t, i, abc, placed, lim_lo, lim_hi, g_t):
        K, o, cen, _h, _p = self.kernel(t, i)
        R = t.orients[i]
        tr = np.array(abc) * self.pitch - o
        V = t.mesh.vertices @ R.T + tr
        tr = tr + np.maximum(lim_lo - V.min(0), 0) - np.maximum(V.max(0) - lim_hi, 0)
        V = t.mesh.vertices @ R.T + tr
        vlo, vhi = V.min(0), V.max(0)
        if np.any(vlo < lim_lo - 1e-9) or np.any(vhi > lim_hi + 1e-9):
            return None
        obj = fcl.CollisionObject(t.bvh, fcl.Transform(R, tr))
        d = float("inf")
        for p in placed:
            need = max(g_t, p.gap_req) + 2 * TESS_TOL
            agap = max(np.max(p.lo - vhi), np.max(vlo - p.hi))
            if agap >= need:
                d = min(d, agap); continue
            dd = dist(obj, p.obj)
            d = min(d, dd)
            if dd < need:
                return None
        return R, tr, d, obj, vlo, vhi, K


_COUNTER = None


def _init_worker(counter):
    global _COUNTER
    _COUNTER = counter


def _count(_d):
    if _COUNTER is not None:
        with _COUNTER.get_lock():
            _COUNTER.value += 1


def _attempt_worker(args):
    """one packing attempt in a separate process (templates without CAD / FCL objects)"""
    global FFT_WORKERS
    tdata, sdict, order, seed, fftw = args
    FFT_WORKERS = fftw
    ts = [Template(name=d["name"], source=d["source"], mesh=d["mesh"], qty=d["qty"], rules=d["rules"], info=d["info"],
                   pts=d["pts"], orients=d["orients"], penalty=d["penalty"]) for d in tdata]
    pk = Packer(Settings.from_dict(sdict), log=None, progress=_count)
    placed, unplaced = pk.run(ts, order, seed)
    idx = {id(t): k for k, t in enumerate(ts)}
    return ([(idx[id(p.template)], p.copy, p.R, p.t, p.orient_index, p.abc, p.r, p.gap, p.gap_req) for p in placed],
            [(idx[id(t)], c) for t, c in unplaced], pk.timing)


def _rebuild(pk, templates, res):
    pl_data, un_data, _ = res
    placed = []
    for k, c, R, tr, oi, abc, r, gap, greq in pl_data:
        t = templates[k]
        pk.prepare(t)
        V = t.mesh.vertices @ R.T + tr
        obj = fcl.CollisionObject(t.bvh, fcl.Transform(R, tr))
        placed.append(Placement(t, c, R, tr, gap, obj, oi, V.min(0), V.max(0), greq, abc, r))
    return placed, [(templates[k], c) for k, c in un_data]


def estimate_time(pk, templates, settings, orders, nproc):
    """rough a-priori run time: one timed FFT pair on this box x expected orientations per part"""
    try:
        shp = [scipy.fft.next_fast_len(int(n + 40), real=True) for n in pk.N]
        a = np.zeros(pk.N, np.float32); t0 = time.time()
        F = _rfftn(a, shp); _irfftn(F * F, shp)
        t_pair = (time.time() - t0) * 1.6                      # kernel FFT + product + crop
    except Exception:
        t_pair = 0.2
    n_or = dict(fast=24, normal=100, thorough=200).get(settings.orient_level, 100)
    keep = min(1.0, 0.3 + 0.7 * (1 - settings.quality))        # quality filter keeps fewer orientations
    n_or = max(1.0, n_or * keep)
    per_part = (n_or * t_pair / 8 + min(settings.fine_k, n_or) * t_pair) if settings.search == "fast" else n_or * t_pair * 0.6
    parts = sum(len(o) for o in orders)
    place = parts * per_part / max(1, min(nproc, len(orders)))
    prep = 1.5 * len(templates)
    cs = float(np.clip(0.5 * place, 15, 120)) if settings.cross_section else 0.0
    return round(place + prep + cs + 3, 1)


def run_attempts(pk, templates, settings, orders, log, progress, cancel):
    """all attempts, in parallel processes when there is more than one; returns the list of (placed, unplaced)"""
    global FFT_WORKERS
    ncpu = os.cpu_count() or 1
    nproc = min(len(orders), settings.workers or ncpu, ncpu)
    total = sum(len(o) for o in orders)
    pk.estimate_s = estimate_time(pk, templates, settings, orders, nproc if len(orders) > 1 else 1)
    if progress:
        progress(dict(stage="placing", index=0, total=total, done=0, total_all=total, estimate_s=pk.estimate_s, part=""))
    if len(orders) == 1 or nproc <= 1:
        out = []
        pk.total_all = total
        for a, order in enumerate(orders):
            log(f"  attempt {a+1}/{len(orders)}")
            pk.done_offset = sum(len(o) for o in orders[:a])
            out.append(pk.run(templates, order, seed=a))
        return out
    import concurrent.futures as cf, multiprocessing as mp
    fftw = max(1, ncpu // nproc)
    for t in templates:                     # surface samples, orientations and HP penalties once, not once per process
        pk.prepare(t)
    tdata = [dict(name=t.name, source=t.source, mesh=t.mesh, qty=t.qty, rules=t.rules, info=t.info,
                  pts=t.pts, orients=t.orients, penalty=t.penalty) for t in templates]
    sdict = asdict(settings)
    log(f"  {len(orders)} attempts in {nproc} parallel processes ({fftw} FFT thread{'s' if fftw > 1 else ''} each)")
    results = [None] * len(orders)
    ctx = mp.get_context("spawn")
    counter = ctx.Value("i", 0)
    ex = cf.ProcessPoolExecutor(max_workers=nproc, mp_context=ctx, initializer=_init_worker, initargs=(counter,))
    try:
        futs = {ex.submit(_attempt_worker, (tdata, sdict, o, a, fftw)): a for a, o in enumerate(orders)}
        pending, done_n = set(futs), 0
        while pending:
            done, pending = cf.wait(pending, timeout=0.5, return_when=cf.FIRST_COMPLETED)
            if progress:
                progress(dict(stage="placing", index=done_n, total=len(orders), part=f"{done_n}/{len(orders)} attempts done",
                              done=int(counter.value), total_all=total, estimate_s=pk.estimate_s))
            if cancel and cancel():
                for f in pending:
                    f.cancel()
                for pr in list(getattr(ex, "_processes", {}).values()):
                    pr.terminate()
                raise Cancelled()
            for f in done:
                a = futs[f]; res = f.result(); done_n += 1
                results[a] = _rebuild(pk, templates, res)
                for k, v in res[2].items():
                    pk.timing[k] = pk.timing.get(k, 0) + v
                log(f"  attempt {a+1}: {len(results[a][0])} placed ({done_n}/{len(orders)} done)")
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return results


def make_orders(templates, settings: Settings, attempts):
    q = settings.quality
    def expand(idx):
        return [i for i in idx for _ in range(templates[i].qty)]
    vol = [t.mesh.convex_hull.volume for t in templates]
    ext = [t.mesh.extents.max() for t in templates]
    # HP: thin & long parts at the bottom of the bucket -> place them first in quality mode
    # HP p12, p16: warpage-prone plates as low as possible -> also first
    lt = [1 if (q > 0 and (t.info.get("long_thin") or t.info.get("plate"))) else 0 for t in templates]
    base = sorted(range(len(templates)), key=lambda i: (-lt[i], -vol[i]))
    orders = [expand(base), expand(sorted(range(len(templates)), key=lambda i: (-lt[i], -ext[i])))]
    rnd = random.Random(0)
    while len(orders) < attempts:
        o = expand(range(len(templates)))
        if settings.grouping == "grouped":
            idx = list(range(len(templates))); rnd.shuffle(idx); o = expand(idx)
        else:
            rnd.shuffle(o)
        orders.append(o)
    return orders[:max(1, attempts)]


def final_check(placed, near_mm=25.0):
    """exact pairwise distances; pairs whose bounding boxes are further apart than near_mm are bounded by the
    box distance (exact distance >= box distance), which keeps large jobs fast"""
    # every pair that could be closer than its required gap is measured exactly (gaps above 25 mm were reported
    # by their box distance, which can look like a violation)
    near_mm = max(near_mm, max((p.gap_req for p in placed), default=0.0) + 5.0)
    dmin, pair = float("inf"), None
    near = [float("inf")] * len(placed)
    for i in range(len(placed)):
        for j in range(i + 1, len(placed)):
            a, b = placed[i], placed[j]
            gap = np.maximum(np.maximum(a.lo - b.hi, b.lo - a.hi), 0.0)
            d = float(np.linalg.norm(gap))
            if d < near_mm:
                d = dist(a.obj, b.obj)
            near[i] = min(near[i], d); near[j] = min(near[j], d)
            if d < dmin:
                dmin, pair = d, (a.name, b.name)
    for p, d in zip(placed, near):
        p.gap = d
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for p in placed:
        lo, hi = np.minimum(lo, p.lo), np.maximum(hi, p.hi)
    return dmin, pair, lo, hi


# =========================================================================== cross-section (fused area per layer)
CS_DZ = 1.0          # mm, resolution of the build profile (≈ 12 MJF layers)
CS_FINE = 0.25       # mm, resolution of the per-part profile


def area_profile(mesh, R, step=CS_FINE):
    """Exact cross-sectional area (mm²) of a closed mesh in orientation R at heights (j + 0.5)·step above its
    lowest point. Each slice segment is oriented by its face normal, so the shoelace sum needs no loop assembly
    (holes subtract automatically)."""
    V = mesh.vertices @ R.T
    V = V - V.min(0)
    F = mesh.faces
    nrm = mesh.face_normals @ R.T
    zf = V[F][:, :, 2]
    nplanes = max(1, int(math.ceil(V[:, 2].max() / step)))
    hs = (np.arange(nplanes) + 0.5) * step
    j0 = np.searchsorted(hs, zf.min(1), "right")
    j1 = np.searchsorted(hs, zf.max(1), "left")
    cnt = np.maximum(j1 - j0, 0)
    A = np.zeros(nplanes)
    faces = np.nonzero(cnt)[0]
    if len(faces) == 0:
        return A
    # chunks of faces, so that (face, plane) pairs stay below ~400k per step
    csum = np.cumsum(cnt[faces])
    bounds = np.searchsorted(csum, np.arange(400_000, csum[-1] + 400_000, 400_000))
    lo = 0
    for hi in list(bounds) + [len(faces)]:
        hi = min(max(hi, lo + 1), len(faces))
        if hi <= lo:
            continue
        fs = faces[lo:hi]; lo = hi
        c = cnt[fs]
        fi = np.repeat(fs, c)
        jj = np.repeat(j0[fs], c) + (np.arange(c.sum()) - np.repeat(np.cumsum(c) - c, c))
        T = V[F[fi]]                                       # (M,3,3)
        sd = T[:, :, 2] - hs[jj][:, None]                  # signed height of the 3 vertices above the plane
        pos = sd > 0
        npos = pos.sum(1)
        lone = np.where(npos == 1, np.argmax(pos, 1), np.argmax(~pos, 1))
        o1, o2 = (lone + 1) % 3, (lone + 2) % 3
        r = np.arange(len(T))
        L, P1, P2 = T[r, lone], T[r, o1], T[r, o2]
        sl, s1, s2 = sd[r, lone], sd[r, o1], sd[r, o2]
        pa = L + (P1 - L) * (sl / (sl - s1))[:, None]
        pb = L + (P2 - L) * (sl / (sl - s2))[:, None]
        n = nrm[fi]
        dx, dy = pb[:, 0] - pa[:, 0], pb[:, 1] - pa[:, 1]
        sign = np.sign(dy * n[:, 0] - dx * n[:, 1])        # outward normal must point to the right of the segment
        A += np.bincount(jj, 0.5 * (pa[:, 0] * pb[:, 1] - pb[:, 0] * pa[:, 1]) * sign, minlength=nplanes)
    return np.abs(A)


def profile_at(prof, zb, nz):
    """part profile (CS_FINE steps from its bottom) sampled on the build grid (CS_DZ slices), part bottom at zb"""
    zs = (np.arange(nz) + 0.5) * CS_DZ - zb
    j = np.floor(zs / CS_FINE).astype(int)
    ok = (j >= 0) & (j < len(prof))
    out = np.zeros(nz)
    out[ok] = prof[j[ok]]
    return out


def cs_cost(A, ref, top=None, H0=None):
    """0 = ideal. In units of the build's mean fused area `ref`: largest layer-to-layer jump (HP's 'critical
    layer', p10) + 0.5 × root-sum-square of all jumps + 0.5 × peak fused area, plus a small cost for extra height."""
    d = np.diff(np.r_[0.0, A, 0.0])
    ad = np.abs(d)
    c = (ad.max() + 0.5 * np.sqrt((d * d).sum()) + 0.5 * A.max()) / (ref + 1e-9)
    if top is not None and H0:
        c += 0.5 * max(0.0, top - H0) / H0
    return float(c)


def cs_peaks(A):
    """(largest layer-to-layer jump, peak fused area) - the two numbers the optimizer may never make worse"""
    return float(np.abs(np.diff(np.r_[0.0, A, 0.0])).max()), float(A.max())


def cs_metrics(A, top):
    n = max(1, int(math.ceil(top / CS_DZ)))
    a = A[:n]
    m = float(a.mean()) + 1e-9
    d = np.diff(np.r_[0.0, a, 0.0])
    k = int(np.argmax(np.abs(d)))
    return dict(peak_cm2=round(float(a.max()) / 100, 2), mean_cm2=round(m / 100, 2),
                peak_ratio=round(float(a.max()) / m, 3), max_jump_cm2=round(float(abs(d[k])) / 100, 2),
                jump_ratio=round(float(abs(d[k])) / m, 3), critical_height_mm=round(k * CS_DZ, 1),
                rss_jumps_cm2=round(float(np.sqrt((d * d).sum())) / 100, 2), score=round(cs_cost(A, m), 4))


class CrossSectionOptimizer:
    """Local search after packing (HP p10, 'staircase'): moves single parts so that the build's fused-area profile
    has smaller layer-to-layer jumps and peaks.
      * vertical shift: same XY and orientation, any free height
      * relocate: anywhere in the box, current orientation or an equally good one (not for grouped/critical parts)
    A move is kept only if it lowers cs_cost, passes the exact mesh-distance check, keeps the build height
    (plus the allowed extra) and does not worsen the part's HP orientation penalty."""

    def __init__(self, pk, templates, placed, log=None, progress=None, cancel=None):
        self.pk, self.s, self.placed = pk, pk.s, placed
        self.log = log or (lambda *a: None)
        self.progress = progress or (lambda d: None)
        self.cancel = cancel or (lambda: False)
        s, N = self.s, pk.N
        self.N = N
        self.H0 = max(float(p.hi[2]) for p in placed)
        self.Hlim = min(pk.box[2] - s.wall_z - TESS_TOL, self.H0 + s.cs_extra_height)
        self.nz = int(math.ceil(pk.box[2] / CS_DZ))
        self.n_use = int(math.ceil(self.Hlim / CS_DZ))
        self.lim_lo = np.array([s.wall_xy, s.wall_xy, s.wall_z]) + TESS_TOL
        self.lim_hi = pk.box - np.array([s.wall_xy, s.wall_xy, s.wall_z]) - TESS_TOL
        self.lim_hi[2] = min(self.lim_hi[2], self.Hlim)
        self.vext = {}
        self.C = np.array([self.contrib(p, float(p.lo[2])) for p in placed])
        self.A = self.C.sum(0)
        self.ref = float(self.A[:max(1, int(math.ceil(self.H0 / CS_DZ)))].mean()) + 1e-9   # fixed scale for the cost
        self.tops = np.array([float(p.hi[2]) for p in placed])
        # occupancy as counts so single parts can be removed again (walls = large constant)
        self.occ = np.zeros(N, np.int16)
        self.raw = np.zeros(N, np.int16)
        wxy = int(math.ceil(s.wall_xy / pk.pitch)); wz = int(math.ceil(s.wall_z / pk.pitch))
        if wxy:
            self.occ[:wxy] = self.occ[-wxy:] = 1000; self.occ[:, :wxy] = self.occ[:, -wxy:] = 1000
        if wz:
            self.occ[:, :, :wz] = 1000; self.occ[:, :, -wz:] = 1000
        for p in placed:
            self.stamp(p, +1)

    # ---- helpers
    def prof(self, t, i):
        if i not in t.profiles:
            t.profiles[i] = area_profile(t.mesh, t.orients[i])
        return t.profiles[i]

    def contrib(self, p, zb, i=None):
        return profile_at(self.prof(p.template, p.orient_index if i is None else i), zb, self.nz)

    def ext(self, t, i):
        """z of the lowest / highest mesh point relative to the kernel origin (voxel abc * pitch)"""
        key = (id(t), i)
        if key not in self.vext:
            K, o, *_ = self.pk.kernel(t, i)
            V = t.mesh.vertices @ t.orients[i].T
            self.vext[key] = (float(V[:, 2].min() - o[2]), float(V[:, 2].max() - o[2]))
        return self.vext[key]

    def kd(self, t, i, r):
        return self.pk.dilated(t, i, r)

    def _add(self, arr, K, a, v):
        lo = np.maximum(a, 0); hi = np.minimum(np.array(a) + K.shape, self.N)
        if np.any(hi <= lo):
            return
        ks = tuple(slice(lo[j] - a[j], hi[j] - a[j]) for j in range(3))
        sl = tuple(slice(lo[j], hi[j]) for j in range(3))
        arr[sl] += (v * K[ks]).astype(np.int16)

    def stamp(self, p, v):
        t, i = p.template, p.orient_index
        K = self.pk.kernel(t, i)[0]
        self._add(self.raw, K, np.array(p.abc), v)
        self._add(self.occ, self.kd(t, i, p.r), np.array(p.abc) - p.r, v)

    def cost(self, A, top):
        return cs_cost(A, self.ref, top, self.H0)

    def _slab(self, arr, x0, y0, sx, sy, zpad):
        """arr[x0:x0+sx, y0:y0+sy, :] > 0 as float, zero outside the grid, padded by zpad in z"""
        out = np.zeros((sx, sy, self.N[2] + 2 * zpad), np.float32)
        xa, ya = max(x0, 0), max(y0, 0)
        xb, yb = min(x0 + sx, self.N[0]), min(y0 + sy, self.N[1])
        if xb > xa and yb > ya:
            out[xa - x0:xb - x0, ya - y0:yb - y0, zpad:zpad + self.N[2]] = arr[xa:xb, ya:yb, :] > 0
        return out

    def _other_r_min(self, k):
        rs = [q.r for j, q in enumerate(self.placed) if j != k]
        return min(rs) if rs else 0

    # ---- moves (part k is removed from the grids by the caller)
    def _evaluate(self, k, cands):
        """cands: list of (i, abc). Returns [(cost, i, abc)] sorted, only moves that do not worsen the largest
        jump or the peak (so the reported numbers can only improve)."""
        p = self.placed[k]
        A_wo = self.A - self.C[k]
        top_wo = np.max(np.delete(self.tops, k)) if len(self.tops) > 1 else 0.0
        j0, pk0 = cs_peaks(self.A)
        out, memo = [], {}
        low = p.template.info.get("long_thin") or p.template.info.get("plate")
        z_now = float(p.lo[2])
        for i, abc in cands:
            zmin, zmax = self.ext(p.template, i)
            zb = abc[2] * self.pk.pitch + zmin
            zb = max(zb, self.lim_lo[2])
            if low and zb > z_now + 1e-6:              # HP p5, p12: thin & long / flat parts stay low (warpage)
                continue
            top = zb + (zmax - zmin)
            if top > self.lim_hi[2] + 1e-6:
                continue
            key = (i, round(zb / (CS_DZ / 4)))
            if key not in memo:
                An = A_wo + profile_at(self.prof(p.template, i), zb, self.nz)
                j, pk = cs_peaks(An)
                memo[key] = self.cost(An, max(top_wo, top)) if (j <= j0 * (1 + 1e-6) + 1e-6 and pk <= pk0 * (1 + 1e-6) + 1e-6) else None
            if memo[key] is not None:
                out.append((memo[key], i, abc))
        out.sort(key=lambda x: x[0])
        return out

    def _commit(self, k, cands, cur, tries=6):
        p = self.placed[k]
        others = [q for j, q in enumerate(self.placed) if j != k]
        t = p.template
        for c, i, abc in cands[:tries]:
            if c >= cur - 1e-4:
                break
            res = self.pk._try(t, i, abc, others, self.lim_lo, self.lim_hi, p.gap_req)
            if res is None:
                continue
            R, tr, d, obj, vlo, vhi, K = res
            p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc = R, tr, obj, vlo, vhi, i, tuple(int(x) for x in abc)
            p.gap = d
            self.C[k] = self.contrib(p, float(vlo[2]))
            self.A = self.C.sum(0)
            self.tops[k] = float(vhi[2])
            return True
        return False

    def vertical(self, k, cur):
        p = self.placed[k]; t, i = p.template, p.orient_index
        K = self.pk.kernel(t, i)[0]
        ax, ay, _ = p.abc
        S = self._slab(self.occ, ax, ay, K.shape[0], K.shape[1], 0)
        ov = scipy.signal.fftconvolve(S, K[::-1, ::-1, ::-1].astype(np.float32), mode="valid")[0, 0, :]
        ok = ov < 0.5
        if p.r > self._other_r_min(k):                      # this part needs more gap than (some of) its neighbours
            Kd = self.kd(t, i, p.r)
            S2 = self._slab(self.raw, ax - p.r, ay - p.r, Kd.shape[0], Kd.shape[1], p.r)
            ov2 = scipy.signal.fftconvolve(S2, Kd[::-1, ::-1, ::-1].astype(np.float32), mode="valid")[0, 0, :]
            n = min(len(ov), len(ov2)); ok = ok[:n] & (ov2[:n] < 0.5)
        cands = [(i, (ax, ay, int(az))) for az in np.nonzero(ok)[0] if az != p.abc[2]]
        return self._commit(k, self._evaluate(k, cands), cur)

    def relocate(self, k, cur):
        p = self.placed[k]; t = p.template
        pen0 = float(t.penalty[p.orient_index])
        N = self.N
        wall = np.array(self.N) - np.array([2, 2, 2])
        idx = [p.orient_index] + [i for i in np.argsort(t.penalty) if i != p.orient_index and t.penalty[i] <= pen0 + 0.02]
        seen, ois = set(), []
        for i in idx:
            K, o, cen, h, prof = self.pk.kernel(t, int(i))
            if h in seen or np.any(np.array(K.shape) > wall):
                continue
            seen.add(h); ois.append(int(i))
            if len(ois) >= 4:
                break
        if not ois:
            return False
        big_gap = p.r > self._other_r_min(k)
        lo, hi = self.pk.in_lo, self.pk.in_hi
        space = FreeSpace(self.occ, lo, hi, np.max([self.pk.kernel(t, i)[0].shape for i in ois], axis=0),
                          self.raw if big_gap else None, p.r, n_above=0, timing=self.pk.timing)
        cen0 = (np.array(p.lo) + np.array(p.hi)) / 2 / self.pk.pitch
        cands = []
        for i in ois:
            K, o, cen, h, prof = self.pk.kernel(t, i)
            feas = space.positions(K, self.kd(t, i, p.r) if big_gap else None)
            # per height level keep the free spot closest to where the part is now (keeps the layout calm)
            if len(feas):
                dxy = (feas[:, 0] + cen[0] - cen0[0]) ** 2 + (feas[:, 1] + cen[1] - cen0[1]) ** 2
                order = np.lexsort((dxy, feas[:, 2]))
                fz = feas[order, 2]
                first = np.r_[True, fz[1:] != fz[:-1]]
                cands += [(i, tuple(int(x) for x in feas[b])) for b in order[first]]
            # above the occupied height every interior spot is free: the closest one is the clamped current spot
            pmax = hi - np.array(K.shape)
            if np.all(pmax >= lo):
                a, b = (int(np.clip(round(cen0[j] - cen[j]), lo[j], pmax[j])) for j in (0, 1))
                cands += [(i, (a, b, c)) for c in range(max(space.zcut, int(lo[2])), int(pmax[2]) + 1)]
        return self._commit(k, self._evaluate(k, cands), cur)

    # ---- main loop
    def run(self, budget):
        t0 = time.time()
        n = len(self.placed)
        c0 = cur = self.cost(self.A, float(self.tops.max()))
        moves = dict(vertical=0, relocate=0)
        grouped = self.s.grouping == "grouped"
        for pas in range(8):
            improved = False
            # parts whose cross-sections sit in the worst layers first
            a = self.A[:self.n_use]; m = a.mean() + 1e-9
            d = np.abs(np.diff(np.r_[0.0, a, 0.0]))
            hot = np.maximum(a - m, 0) / m + np.maximum(d[:-1], d[1:]) / m
            hot = np.r_[hot, np.zeros(self.nz - len(hot))]
            order = np.argsort([-(self.C[k] * hot).sum() / (self.C[k].sum() + 1e-9) for k in range(n)])
            for nk, k in enumerate(order):
                if self.cancel():
                    raise Cancelled()
                if time.time() - t0 > budget:
                    break
                p = self.placed[k]
                self.progress(dict(stage="cross-section", index=nk, total=n, part=p.name, pass_=pas + 1,
                                   cost0=round(c0, 4), cost=round(cur, 4), budget_s=round(budget, 1),
                                   elapsed_s=round(time.time() - t0, 1)))
                self.stamp(p, -1)
                ok = self.vertical(k, cur)
                kind = "vertical"
                if not ok and not grouped and not p.template.rules.get("critical"):
                    ok = self.relocate(k, cur); kind = "relocate"
                self.stamp(p, +1)
                if ok:
                    new = self.cost(self.A, float(self.tops.max()))
                    moves[kind] += 1; improved = True
                    self.log(f"    cross-section: {p.name:28s} {kind:8s} -> bottom {p.lo[2]:6.1f} mm   score {cur:.3f} -> {new:.3f}")
                    cur = new
            if not improved or time.time() - t0 > budget:
                break
        return dict(score_before=round(c0, 4), score_after=round(cur, 4), moves=moves,
                    runtime_s=round(time.time() - t0, 1), passes=pas + 1)


class FloorCompactor:
    """Monte Carlo compaction after the greedy packing (floor first; netfabb-style random improvement).

    Objective J = 1000 * unplaced parts + build height + 0.35 * volume-weighted mean part height (mm).
    Moves, each kept only if J goes down and the exact gap / wall check passes:
      * drop:  a part at the top of the build is re-placed as low as possible (its orientation or an equally
               good one within +0.05 HP penalty)
      * shake: 1-3 random parts low in the box are pushed towards a random corner ("move the parts by a bit"),
               then the top part is dropped into the room that opened; the whole move is undone if J does not improve
      * ruin & recreate: the top parts and some random neighbours are taken out and put back one by one in a
               random order, floor first (any orientation the quality slider allows)
      * refill: parts that did not fit are tried again after every gain
    Grouped and cage parts keep their orientation, critical parts are not moved, thin & long parts and plates
    never move up (HP p5, p12)."""
    LAMBDA = 0.35

    def __init__(self, pk, templates, placed, unplaced, log=None, progress=None, cancel=None, seed=0):
        self.pk, self.s, self.N = pk, pk.s, pk.N
        self.placed, self.unplaced = list(placed), list(unplaced)
        self.log = log or (lambda *a: None)
        self.progress = progress or (lambda d: None)
        self.cancel = cancel or (lambda: False)
        self.rng = random.Random(seed)
        s, N = self.s, self.N
        self.lim_lo = np.array([s.wall_xy, s.wall_xy, s.wall_z]) + TESS_TOL
        self.lim_hi = pk.box - np.array([s.wall_xy, s.wall_xy, s.wall_z]) - TESS_TOL
        self.occ = np.zeros(N, np.int16)
        self.raw = np.zeros(N, np.int16)
        wxy = int(math.ceil(s.wall_xy / pk.pitch)); wz = int(math.ceil(s.wall_z / pk.pitch))
        if wxy:
            self.occ[:wxy] = self.occ[-wxy:] = 1000; self.occ[:, :wxy] = self.occ[:, -wxy:] = 1000
        if wz:
            self.occ[:, :, :wz] = 1000; self.occ[:, :, -wz:] = 1000
        for p in self.placed:
            self.stamp(p, +1)
        self.vol = {}

    # ---- grids
    def kd(self, t, i, r):
        return self.pk.dilated(t, i, r)

    def _add(self, arr, K, a, v):
        lo = np.maximum(a, 0); hi = np.minimum(np.array(a) + K.shape, self.N)
        if np.any(hi <= lo):
            return
        ks = tuple(slice(lo[j] - a[j], hi[j] - a[j]) for j in range(3))
        sl = tuple(slice(lo[j], hi[j]) for j in range(3))
        arr[sl] += (v * K[ks]).astype(np.int16)

    def stamp(self, p, v):
        t, i = p.template, p.orient_index
        self._add(self.raw, self.pk.kernel(t, i)[0], np.array(p.abc), v)
        self._add(self.occ, self.kd(t, i, p.r), np.array(p.abc) - p.r, v)

    # ---- objective
    def _v(self, t):
        if id(t) not in self.vol:
            self.vol[id(t)] = max(abs(float(t.mesh.volume)), 1e-6) if t.mesh.is_watertight else float(t.mesh.convex_hull.volume)
        return self.vol[id(t)]

    def J(self):
        if not self.placed:
            return 1000.0 * len(self.unplaced)
        H = max(float(p.hi[2]) for p in self.placed)
        w = np.array([self._v(p.template) for p in self.placed])
        zc = np.array([(p.lo[2] + p.hi[2]) / 2 for p in self.placed])
        return 1000.0 * len(self.unplaced) + H + self.LAMBDA * float((w * zc).sum() / w.sum())

    def height(self):
        return max((float(p.hi[2]) for p in self.placed), default=0.0)

    # ---- search
    def _orients(self, t, i0, free=True):
        if not free or self.s.grouping == "grouped" or t.rules.get("orientation") == "fixed" or t.source == "(generated cage)":
            return [i0]
        pen0 = float(t.penalty[i0])
        out, seen = [i0], {self.pk.kernel(t, i0)[3]}
        for i in np.argsort(t.penalty):
            i = int(i)
            if i == i0 or t.penalty[i] > pen0 + 0.05:
                continue
            h = self.pk.kernel(t, i)[3]
            if h in seen:
                continue
            seen.add(h); out.append(i)
            if len(out) >= 4:
                break
        return out

    def _feasible(self, t, ois, r):
        N = self.N
        wall = np.array(N) - 2
        ois = [i for i in ois if not np.any(np.array(self.pk.kernel(t, i)[0].shape) > wall)]
        if not ois:
            return []
        rmin = min([q.r for q in self.placed] or [r])
        big_gap = r > rmin and bool(self.placed)
        space = FreeSpace(self.occ, self.pk.in_lo, self.pk.in_hi, np.max([self.pk.kernel(t, i)[0].shape for i in ois], axis=0),
                          self.raw if big_gap else None, r, timing=self.pk.timing)
        out = []
        for i in ois:
            feas = space.positions(self.pk.kernel(t, i)[0], self.kd(t, i, r) if big_gap else None)
            if len(feas):
                out.append((i, feas))
        return out

    def _place(self, t, ois, r, gap_req, others, score_fn, zmax_vox=None, tries=8):
        """best verified position over the orientations ois; returns the _try result + (i, abc) or None"""
        cands = []
        for i, feas in self._feasible(t, ois, r):
            K = self.pk.kernel(t, i)[0]
            if zmax_vox is not None:
                feas = feas[feas[:, 2] <= zmax_vox]
                if not len(feas):
                    continue
            sc = score_fn(t, i, feas, K)
            k = min(tries, len(sc))
            for b in np.argpartition(sc, k - 1)[:k]:
                cands.append((float(sc[b]), i, tuple(int(x) for x in feas[b])))
        cands.sort()
        for _, i, abc in cands[:tries]:
            res = self.pk._try(t, i, abc, others, self.lim_lo, self.lim_hi, gap_req)
            if res is not None:
                return res, i, abc
        return None

    def _group_term(self, t, k):
        if self.s.grouping != "grouped":
            return None
        mates = [q for j, q in enumerate(self.placed) if q.template is t and j != k]
        if not mates:
            return None
        return np.mean([(q.lo + q.hi) / 2 for q in mates], axis=0) / self.pk.pitch

    def _score_drop(self, k):
        N, H = self.N, self.height() / self.pk.pitch
        p = self.placed[k]
        g = self._group_term(p.template, k)
        c0 = (np.array(p.lo) + np.array(p.hi)) / 2 / self.pk.pitch

        def f(t, i, feas, K):
            cen = self.pk.kernel(t, i)[2]
            top = feas[:, 2] + K.shape[2]
            sc = top + 0.5 * (feas[:, 2] + cen[2]) + 0.02 * np.hypot(feas[:, 0] + cen[0] - c0[0], feas[:, 1] + cen[1] - c0[1])
            if g is not None:
                sc = sc + 0.5 * np.linalg.norm(feas + cen - g, axis=1)
            return sc
        return f

    def _score_shake(self, k, d):
        p = self.placed[k]
        g = self._group_term(p.template, k)

        def f(t, i, feas, K):
            cen = self.pk.kernel(t, i)[2]
            sc = (feas[:, 2] + cen[2]) + 0.08 * ((feas[:, 0] + cen[0]) * d[0] + (feas[:, 1] + cen[1]) * d[1])
            if g is not None:
                sc = sc + 0.5 * np.linalg.norm(feas + cen - g, axis=1)
            return sc
        return f

    def _state(self, p):
        return (p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc, p.gap)

    def _restore(self, p, st):
        p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc, p.gap = st

    def _move(self, k, score_fn, free=True, lower_only=False):
        """re-place part k (already removed from the grids by the caller); True if moved"""
        p = self.placed[k]; t = p.template
        others = [q for j, q in enumerate(self.placed) if j != k]
        low = lower_only or t.info.get("long_thin") or t.info.get("plate")
        zmax = p.abc[2] if low else None
        r = self._place(t, self._orients(t, p.orient_index, free), p.r, p.gap_req, others, score_fn, zmax)
        if r is None:
            return False
        (R, tr, d, obj, vlo, vhi, K), i, abc = r
        if i == p.orient_index and tuple(abc) == tuple(p.abc):
            return False
        p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc, p.gap = R, tr, obj, vlo, vhi, i, tuple(abc), d
        return True

    def _score_insert(self, t, H):
        q_t, Nz = part_quality(t, self.s), self.N[2]
        W = float(self.s.floor_weight) if self.s.floor_first else 0.0
        same = [q for q in self.placed if q.template is t]
        g = (np.mean([(q.lo + q.hi) / 2 for q in same], axis=0) / self.pk.pitch
             if self.s.grouping == "grouped" and same else None)

        def f(t_, i, feas, K):
            cen = self.pk.kernel(t_, i)[2]
            top = feas[:, 2] + K.shape[2]
            sc = (feas[:, 2] + cen[2]) / Nz + W * np.maximum(0, top - H) / Nz + q_t * float(t_.penalty[i])
            if g is not None:
                sc = sc + 1.5 * np.linalg.norm(feas + cen - g, axis=1) / np.linalg.norm(self.N)
            return sc
        return f

    def _insert_orients(self, t, p=None):
        if p is not None and (self.s.grouping == "grouped" or t.rules.get("orientation") == "fixed"
                              or t.source == "(generated cage)"):
            return [p.orient_index]
        ois = [int(i) for i in np.argsort(t.penalty)][:max(1, self.s.fine_k)]
        if p is not None and p.orient_index not in ois:
            ois = [p.orient_index] + ois[:-1]
        return ois

    def ruin_recreate(self, k):
        """take out the top part k plus 1-4 random neighbours, put them back floor first in random order.
        Returns the saved states (for undo) and whether every part found a place."""
        p0 = self.placed[k]
        c0 = (p0.lo + p0.hi) / 2
        others = [j for j, q in enumerate(self.placed) if j != k and not q.template.rules.get("critical")]
        others.sort(key=lambda j: np.linalg.norm((self.placed[j].lo + self.placed[j].hi) / 2 - c0) + self.rng.uniform(0, 80))
        ks = [k] + others[:self.rng.randint(1, 4)]
        saved = {j: self._state(self.placed[j]) for j in ks}
        for j in ks:
            self.stamp(self.placed[j], -1)
        out = set(ks)
        H = max((float(q.hi[2]) for j, q in enumerate(self.placed) if j not in out), default=0.0) / self.pk.pitch
        order = sorted(ks, key=lambda j: -self._v(self.placed[j].template) * self.rng.uniform(0.6, 1.4))
        ok = True
        for j in order:
            p = self.placed[j]; t = p.template
            fixed = [q for jj, q in enumerate(self.placed) if jj not in out]
            res = self._place(t, self._insert_orients(t, p), p.r, p.gap_req, fixed, self._score_insert(t, H))
            if res is None:
                ok = False
                break
            (R, tr, d, obj, vlo, vhi, K), i, abc = res
            p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc, p.gap = R, tr, obj, vlo, vhi, i, tuple(abc), d
            self.stamp(p, +1); out.discard(j)
            H = max(H, (abc[2] + K.shape[2]))
        for j in out:                                    # not re-inserted: back where they were (undo follows)
            self._restore(self.placed[j], saved[j]); self.stamp(self.placed[j], +1)
        return saved, ok

    def refill(self):
        """try the parts that did not fit again"""
        added = 0
        for t, c in list(self.unplaced):
            if self.cancel():
                raise Cancelled()
            self.pk.prepare(t)
            g = self.pk.part_gap(t); r = self.pk.dil_of(g)
            ois = self._insert_orients(t)
            same = [q for q in self.placed if q.template is t]
            if self.s.grouping == "grouped" and same:
                ois = [same[0].orient_index] + [i for i in ois if i != same[0].orient_index]
            res = self._place(t, ois, r, g, self.placed, self._score_insert(t, self.height() / self.pk.pitch))
            if res is None:
                continue
            (R, tr, d, obj, vlo, vhi, K), i, abc = res
            pl = Placement(t, c, R, tr, d, obj, i, vlo, vhi, g, tuple(abc), r)
            self.placed.append(pl); self.stamp(pl, +1)
            self.unplaced.remove((t, c)); added += 1
            self.log(f"    compaction: {pl.name} now fits (bottom {vlo[2]:.1f} mm)")
        return added

    def run(self, budget):
        t0 = time.time()
        J0, H0, n0 = self.J(), self.height(), len(self.placed)
        moves = dict(drop=0, shake=0, rr=0, refill=0)
        tried = fails = 0
        if self.unplaced:
            moves["refill"] += self.refill()
        movable = lambda q: not q.template.rules.get("critical")
        limit = max(8, 2 * len(self.placed))
        while self.placed and time.time() - t0 < budget and fails < limit:
            if self.cancel():
                raise Cancelled()
            cur = self.J(); H = self.height()
            self.progress(dict(stage="compaction", index=int(time.time() - t0), total=int(max(1, budget)),
                               part=f"build height {H:.0f} mm", height_mm=round(H, 1), height0_mm=round(H0, 1),
                               elapsed_s=round(time.time() - t0, 1), budget_s=round(budget, 1)))
            # the part that defines the build top (random among the top 3)
            tops = sorted([k for k, q in enumerate(self.placed) if movable(q)], key=lambda k: -self.placed[k].hi[2])[:3]
            if not tops:
                break
            k = self.rng.choice(tops)
            u = self.rng.random()
            kind = "drop" if u < 0.25 else ("shake" if u < 0.45 else "rr")
            saved = {k: self._state(self.placed[k])}
            shaken = []
            if kind == "rr":
                saved, ok = self.ruin_recreate(k)
                new = self.J(); tried += 1
                if ok and new < cur - 0.05:
                    moves["rr"] += 1; fails = 0
                    self.log(f"    compaction: ruin & recreate around {self.placed[k].name:20s}  {len(saved)} parts"
                             f"   build height {H:.1f} -> {self.height():.1f} mm")
                    if self.unplaced:
                        moves["refill"] += self.refill()
                else:
                    fails += 1
                    for j, st in saved.items():
                        q = self.placed[j]
                        self.stamp(q, -1); self._restore(q, st); self.stamp(q, +1)
                continue
            if kind == "shake":
                d = np.array(self.rng.choice([(-1, -1), (1, -1), (-1, 1), (1, 1), (-1, 0), (1, 0), (0, -1), (0, 1)]), float)
                p_top = self.placed[k]
                # low parts near the top part's footprint first (that is where room helps)
                cand = [j for j, q in enumerate(self.placed) if j != k and movable(q) and q.lo[2] < p_top.lo[2] - 1e-6]
                cand.sort(key=lambda j: np.hypot(*((self.placed[j].lo[:2] + self.placed[j].hi[:2] - p_top.lo[:2] - p_top.hi[:2]) / 2))
                          + self.rng.uniform(0, 60))
                for j in cand[:self.rng.randint(1, 3)]:
                    saved[j] = self._state(self.placed[j])
                    self.stamp(self.placed[j], -1)
                    if self._move(j, self._score_shake(j, d), free=False, lower_only=True):
                        shaken.append(j)
                    self.stamp(self.placed[j], +1)
            self.stamp(self.placed[k], -1)
            moved = self._move(k, self._score_drop(k))
            self.stamp(self.placed[k], +1)
            new = self.J()
            tried += 1
            if (moved or shaken) and new < cur - 0.05:
                moves[kind] += 1; fails = 0
                self.log(f"    compaction: {kind:5s} {self.placed[k].name:28s} -> bottom {self.placed[k].lo[2]:6.1f} mm"
                         f"   build height {H:.1f} -> {self.height():.1f} mm")
                if self.unplaced:
                    moves["refill"] += self.refill()
            else:
                fails += 1
                for j, st in saved.items():          # undo everything of this move
                    q = self.placed[j]
                    self.stamp(q, -1); self._restore(q, st); self.stamp(q, +1)
        return dict(enabled=True, height_before_mm=round(H0, 1), height_after_mm=round(self.height(), 1),
                    placed_before=n0, placed_after=len(self.placed), moves=moves, tried=tried,
                    score_before=round(J0, 2), score_after=round(self.J(), 2), runtime_s=round(time.time() - t0, 1))


# =========================================================================== small-parts cage
def rect_voxel_surface(solid, xs, ys, zs):
    """Watertight boundary mesh of a boolean grid with non-uniform cell edges xs, ys, zs (len n+1 per axis)."""
    P = np.pad(solid.astype(bool), 1)
    axes = [np.asarray(xs, float), np.asarray(ys, float), np.asarray(zs, float)]
    quads = []
    for a in range(3):
        lo = np.take(P, range(0, P.shape[a] - 1), axis=a)
        hi = np.take(P, range(1, P.shape[a]), axis=a)
        idx = np.argwhere(lo != hi)                    # padded indices; the face lies on grid line idx[a]
        if len(idx) == 0:
            continue
        b, c = [k for k in range(3) if k != a]
        g = idx.copy()
        # corner grid-line indices (original grid): along a -> idx[a]; along b, c -> cell (i-1) spans lines i-1 .. i
        ia = g[:, a]
        ib0, ic0 = g[:, b] - 1, g[:, c] - 1
        corners = []
        for db, dc in ((0, 0), (1, 0), (1, 1), (0, 1)):
            v = np.zeros((len(g), 3), np.int64)
            v[:, a] = ia; v[:, b] = ib0 + db; v[:, c] = ic0 + dc
            corners.append(v)
        quads.append(np.stack(corners, 1))
    Q = np.concatenate(quads)                           # (n,4,3) grid-line indices
    flat = Q.reshape(-1, 3)
    uniq, inv = np.unique(flat, axis=0, return_inverse=True)
    V = np.stack([axes[k][uniq[:, k]] for k in range(3)], 1)
    q = inv.reshape(-1, 4)
    F = np.concatenate([q[:, [0, 1, 2]], q[:, [0, 2, 3]]])
    m = trimesh.Trimesh(V, F, process=True)
    m.fix_normals()
    return m


def cage_mesh(inner, bar, opening):
    """grid cage around an inner box (0..inner): frame + bars on all six faces, openings <= `opening`"""
    lines, cls = [], []
    for L in inner:
        n = max(1, int(round((L + bar) / (opening + bar))))
        pe = (L + bar) / n                               # period: opening + bar, fits the side exactly
        oe = pe - bar
        e = [0.0, bar]                                   # outer shell (frame)
        c = [1]                                          # 1 = shell, 2 = bar, 0 = opening
        for k in range(n):
            x0 = bar + k * pe
            e += [x0 + oe]; c += [0]
            if k < n - 1:
                e += [x0 + pe]; c += [2]
        e += [L + 2 * bar]; c += [1]
        lines.append(np.array(e)); cls.append(np.array(c))
    S = [c == 1 for c in cls]
    B = [(c == 1) | (c == 2) for c in cls]
    sx, sy, sz = np.meshgrid(S[0], S[1], S[2], indexing="ij")
    bx, by, bz = np.meshgrid(B[0], B[1], B[2], indexing="ij")
    shell = sx | sy | sz
    solid = shell & ((bx.astype(int) + by.astype(int) + bz.astype(int)) >= 2)
    return rect_voxel_surface(solid, *lines)


def build_cage(small, settings, log=print):
    """Pack the small parts tightly, build a cage around them. Returns (composite template, cage template,
    sub-placements) or None."""
    s = settings
    gap = float(s.cage_gap)
    exts = [np.sort(t.mesh.extents) for t in small]
    mid = min(e[1] for e in exts)                        # 2nd-smallest size of the smallest part
    opening = float(s.cage_opening) if s.cage_opening else float(np.clip(mid / 1.5, 1.5, 6.0))
    vol = sum(t.qty * float(t.mesh.convex_hull.volume) for t in small)
    biggest = max(float(e[2]) for e in exts)
    L = max(biggest + 2 * gap + 1, (vol * 6.0) ** (1 / 3) + 2 * gap)
    for it in range(10):
        box = (L, L, L)
        sub = Settings.from_dict(dict(asdict(s), box=box, gap=gap, wall_xy=0.0, wall_z=0.0, attempts=1, cross_section=False,
                                      grouping="mixed", cage_small=False, dense_gap=0.0,
                                      pitch=float(np.clip(L / 70.0, 0.4, 2.0))))
        pk = Packer(sub, log=None)
        for t in small:
            t.pts = None; t.kernels = {}; t.profiles = {}
        placed, unplaced = pk.run(small, make_orders(small, sub, 1)[0])
        if not unplaced:
            break
        L *= 1.2
    else:
        log("packbox:   small parts cage: the small parts could not be packed")
        return None
    lo = np.min([p.lo for p in placed], 0) - gap
    hi = np.max([p.hi for p in placed], 0) + gap
    inner = hi - lo
    bar = float(s.cage_bar)
    cm = cage_mesh(inner, bar, opening)
    shift = -lo + bar                                    # small parts into cage coordinates
    for p in placed:
        p.t = p.t + shift; p.lo = p.lo + shift; p.hi = p.hi + shift
        p.gap_req = gap
    comp_mesh = trimesh.util.concatenate([cm] + [p.template.mesh.copy().apply_transform(_T(p)) for p in placed])
    cage_t = Template(name="small_parts_cage", source="(generated cage)", mesh=cm, qty=1, rules=dict(orientation="fixed"))
    analyze(cage_t); cage_t.info["classes"] = ["cage"]
    comp = Template(name="small_parts_cage", source="(generated cage)", mesh=comp_mesh, qty=1,
                    rules=dict(orientation="upright"))
    analyze(comp); comp.info.update(classes=["cage"], dense=False, plate=False, long_thin=False, _cyl=[], holes=0)
    comp.info["cage_contents"] = sum(t.qty for t in small)
    log(f"packbox:   small parts cage: {len(placed)} parts < {s.cage_volume:g} cm³ in a "
        f"{inner[0] + 2 * bar:.0f} x {inner[1] + 2 * bar:.0f} x {inner[2] + 2 * bar:.0f} mm cage "
        f"(bars {bar:g} mm, openings {opening:.1f} mm, {len(cm.faces)} triangles)")
    return comp, cage_t, placed


def expand_cage(placed, comp, cage_t, sub):
    """replace the composite placement by the cage and its contents (in box coordinates)"""
    out = []
    for p in placed:
        if p.template is not comp:
            out.append(p); continue
        Tm = _T(p)
        cage_t.orients, cage_t.penalty = [np.eye(3)], np.zeros(1)
        cage_t.bvh = make_bvh(cage_t.mesh)
        R, t = Tm[:3, :3], Tm[:3, 3]
        V = cage_t.mesh.vertices @ R.T + t
        cg = Placement(cage_t, 1, R, t, p.gap, fcl.CollisionObject(cage_t.bvh, fcl.Transform(R, t)), 0, V.min(0), V.max(0),
                       sub[0].gap_req if sub else p.gap_req)
        out.append(cg)
        for q in sub:
            T = Tm @ _T(q)
            Rq, tq = T[:3, :3], T[:3, 3]
            if q.template.bvh is None:
                q.template.bvh = make_bvh(q.template.mesh)
            Vq = q.template.mesh.vertices @ Rq.T + tq
            q.template.info["in_cage"] = "small_parts_cage"
            out.append(Placement(q.template, q.copy, Rq, tq, q.gap, fcl.CollisionObject(q.template.bvh, fcl.Transform(Rq, tq)),
                                 q.orient_index, Vq.min(0), Vq.max(0), q.gap_req))
    return out


# =========================================================================== output
PALETTE = [(0.40, 0.45, 0.55), (0.85, 0.85, 0.80), (0.30, 0.55, 0.85), (0.95, 0.60, 0.20), (0.45, 0.70, 0.40),
           (0.75, 0.35, 0.40), (0.55, 0.40, 0.70), (0.90, 0.80, 0.30), (0.35, 0.70, 0.70), (0.60, 0.50, 0.40)]


def mesh_to_tessellated(mesh):
    import cadquery as cq
    from OCP.Poly import Poly_Triangulation, Poly_Triangle
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS_Face
    from OCP.BRep import BRep_Builder
    tri = Poly_Triangulation(len(mesh.vertices), len(mesh.faces), False)
    for i, v in enumerate(mesh.vertices, 1):
        tri.SetNode(i, gp_Pnt(float(v[0]), float(v[1]), float(v[2])))
    for i, f in enumerate(mesh.faces, 1):
        tri.SetTriangle(i, Poly_Triangle(int(f[0]) + 1, int(f[1]) + 1, int(f[2]) + 1))
    face = TopoDS_Face(); BRep_Builder().MakeFace(face, tri)
    return cq.Face(face)


def mesh_to_solid(mesh):
    import cadquery as cq
    from OCP.StlAPI import StlAPI_Reader
    from OCP.TopoDS import TopoDS_Shape, TopoDS
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    with tempfile.NamedTemporaryFile(suffix=".stl", delete=False) as f:
        path = f.name
    mesh.export(path)
    sh = TopoDS_Shape(); StlAPI_Reader().Read(sh, path); os.unlink(path)
    sew = BRepBuilderAPI_Sewing(1e-4); sew.Add(sh); sew.Perform(); sewed = sew.SewedShape()
    ex = TopExp_Explorer(sewed, TopAbs_SHELL); mk = BRepBuilderAPI_MakeSolid(); n = 0
    while ex.More():
        mk.Add(TopoDS.Shell_s(ex.Current())); ex.Next(); n += 1
    return cq.Solid(mk.Solid()) if n else cq.Shape.cast(sewed)


def set_step_schema(tessellated):
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_Controller
    STEPControl_Controller.Init_s()
    Interface_Static.SetCVal_s("write.step.schema", "AP242DIS" if tessellated else "AP214IS")
    Interface_Static.SetIVal_s("write.step.tessellated", 2 if tessellated else 0)


def template_colors(templates):
    return {id(t): PALETTE[i % len(PALETTE)] for i, t in enumerate(templates)}


def _T(p):
    T = np.eye(4); T[:3, :3] = p.R; T[:3, 3] = p.t
    return T


def placed_scene(placed, templates):
    """viewer scene: every part shape is stored once, copies are nodes with a transform (small, fast)"""
    color = template_colors(templates)
    scene = trimesh.Scene()
    done = set()
    for p in placed:
        t = p.template
        g = f"geom_{t.name}"
        if g not in done:
            m = t.mesh.copy()
            c = (np.array(color[id(t)]) * 255).astype(np.uint8)
            m.visual = trimesh.visual.ColorVisuals(m, face_colors=np.tile(np.r_[c, 255], (len(m.faces), 1)))
            scene.add_geometry(m, geom_name=g, node_name=p.name, transform=_T(p))
            done.add(g)
        else:
            scene.graph.update(frame_to=p.name, frame_from=scene.graph.base_frame, matrix=_T(p), geometry=g)
    return scene, color


def write_glb(placed, templates, path):
    scene, _ = placed_scene(placed, templates)
    scene.export(str(path))
    return str(path)


def write_3mf(placed, templates, path, precision=4):
    """3MF core: one <object> per part shape, one build <item> per copy with its transform (like the STEP
    instancing). Streams with zip64, so builds of any size work (trimesh's writer fails above 2 GB)."""
    import zipfile, uuid as _uuid
    color = template_colors(templates)
    used = []
    for p in placed:
        if p.template not in used:
            used.append(p.template)
    oid = {id(t): k + 2 for k, t in enumerate(used)}           # id 1 = base materials
    fmt = f"{{:.{precision}f}}"
    vfrag = f'<vertex x="{fmt}" y="{fmt}" z="{fmt}"/>'
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=5, allowZip64=True) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
        with z.open("3D/3dmodel.model", "w", force_zip64=True) as f:
            w = lambda txt: f.write(txt.encode("utf-8"))
            w('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" '
              'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
              '<metadata name="Application">packbox</metadata>\n<resources>\n<basematerials id="1">')
            for t in used:
                c = (np.array(color[id(t)]) * 255).astype(int)
                w(f'<base name="{_xml(t.name)}" displaycolor="#{c[0]:02X}{c[1]:02X}{c[2]:02X}FF"/>')
            w('</basematerials>\n')
            for k, t in enumerate(used):
                m = t.mesh
                w(f'<object id="{oid[id(t)]}" type="model" name="{_xml(t.name)}" pid="1" pindex="{k}"><mesh><vertices>')
                V = np.asarray(m.vertices, float)
                for i in range(0, len(V), 8192):
                    blk = V[i:i + 8192]
                    w((vfrag * len(blk)).format(*blk.ravel()))
                w('</vertices><triangles>')
                F = np.asarray(m.faces, np.int64)
                for i in range(0, len(F), 8192):
                    blk = F[i:i + 8192]
                    w(('<triangle v1="{}" v2="{}" v3="{}"/>' * len(blk)).format(*blk.ravel()))
                w('</triangles></mesh></object>\n')
            w('</resources>\n<build>\n')
            for p in placed:
                M = _T(p)[:3, :4].T.ravel()            # 3MF row-vector convention: m00 m01 m02 m10 ... m30 m31 m32
                w(f'<item objectid="{oid[id(p.template)]}" partnumber="{_xml(p.name)}" transform="'
                  + " ".join(f"{x:.6f}" for x in M) + '"/>\n')
            w('</build>\n</model>\n')
    return str(path)


def _xml(s):
    return str(s).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def write_step(placed, templates, path, mesh_in_step="tessellated", log=print):
    import cadquery as cq
    color = template_colors(templates)
    asm = cq.Assembly(name=Path(path).stem)
    skipped, any_tess = 0, False
    for p in placed:
        t = p.template
        if t.shape is None and t.solid_for_step is None and mesh_in_step != "none":
            if mesh_in_step == "brep":
                log(f"  converting mesh {t.name} to a faceted solid ({len(t.mesh.faces)} triangles) ...")
                t.solid_for_step = mesh_to_solid(t.mesh)
            else:
                t.solid_for_step = mesh_to_tessellated(t.mesh)
        shape = t.shape if t.shape is not None else t.solid_for_step
        if shape is None:
            skipped += 1; continue
        any_tess |= (t.shape is None and mesh_in_step == "tessellated")
        rv = Rot.from_matrix(p.R).as_rotvec(); ang = float(np.linalg.norm(rv))
        ax = rv / ang if ang > 1e-12 else np.array([0, 0, 1.0])
        loc = cq.Location(cq.Vector(*p.t), cq.Vector(*ax), math.degrees(ang))
        asm.add(shape, name=p.name, loc=loc, color=cq.Color(*color[id(t)]))
    if not placed or skipped == len(placed):
        return None
    set_step_schema(any_tess)
    asm.export(str(path))
    return str(path)


def report_rows(placed, unplaced):
    rows = []
    for p in placed:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            e = Rot.from_matrix(p.R).as_euler("xyz", degrees=True)
        t = p.template
        rows.append(dict(part=p.name, source=Path(t.source).name, placed=True,
                         rx_deg=round(e[0], 3), ry_deg=round(e[1], 3), rz_deg=round(e[2], 3),
                         tx=round(p.t[0], 3), ty=round(p.t[1], 3), tz=round(p.t[2], 3),
                         gap_required_mm=p.gap_req, nearest_part_mm=round(min(p.gap, 1e6), 2),
                         hp_penalty=round(float(t.penalty[p.orient_index]), 3) if t.penalty is not None and len(t.penalty) > p.orient_index else 0.0,
                         classes=" ".join(t.info.get("classes", [])),
                         in_cage=t.info.get("in_cage", ""),
                         part_settings=json.dumps({k: v for k, v in t.rules.items() if k not in ("orientation",) and v}) or "",
                         matrix=[[round(float(x), 7) for x in row] for row in _T(p)[:3]]))
    for t, c in unplaced:
        rows.append(dict(part=f"{t.name}_{c}", source=Path(t.source).name, placed=False))
    return rows


def write_outputs(placed, unplaced, templates, settings: Settings, out, summary, mesh_in_step="tessellated",
                  preview=True, log=print, formats=("step", "3mf", "png")):
    """always: viewer GLB + CSV / JSON report (fast). formats: the slow files (step, 3mf, png) - the app makes
    them on demand when the download button is pressed."""
    out = Path(out); out.parent.mkdir(parents=True, exist_ok=True)
    files = {}
    tw = {}
    if placed:
        t0 = time.time(); files["glb"] = write_glb(placed, templates, out.parent / (out.stem + "_view.glb")); tw["glb"] = time.time() - t0
    rows = report_rows(placed, unplaced)
    import csv
    csvp = out.parent / (out.stem + "_report.csv")
    keys = []
    for r in rows:
        for k in r:
            if k not in keys and k != "matrix":
                keys.append(k)
    with open(csvp, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=keys or ["part"], extrasaction="ignore"); wr.writeheader(); [wr.writerow(r) for r in rows]
    files["csv"] = str(csvp)
    summary = dict(summary, parts=rows)
    jp = out.parent / (out.stem + "_report.json"); jp.write_text(json.dumps(summary, indent=1, default=float))
    files["json"] = str(jp)
    files.update(export_files(placed, templates, settings, out, summary, formats if preview else [f for f in formats if f != "png"],
                              mesh_in_step, log, tw))
    return files


def export_files(placed, templates, settings, out, summary, formats, mesh_in_step="tessellated", log=print, tw=None):
    out = Path(out); files = {}
    tw = tw if tw is not None else {}
    if not placed:
        return files
    for kind in formats:
        t0 = time.time()
        try:
            if kind == "step":
                r = write_step(placed, templates, out.with_suffix(".step"), mesh_in_step, log)
                if r:
                    files["step"] = r
            elif kind == "3mf":
                files["3mf"] = write_3mf(placed, templates, out.with_suffix(".3mf"))
            elif kind == "png":
                pp = out.parent / (out.stem + "_preview.png")
                render_preview(placed, settings.box, summary, pp, template_colors(templates)); files["png"] = str(pp)
        except Exception as ex:
            log(f"  ({kind} failed: {type(ex).__name__}: {ex})")
        tw[kind] = time.time() - t0
    return files


def render_preview(placed, box, summary, path, color):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    from matplotlib.patches import Patch
    X, Y, Z = box
    L = np.array([0.35, -0.55, 0.75]); L /= np.linalg.norm(L)
    meshes = []
    budget = max(2000, 400_000 // max(1, len(placed)))            # triangles per part in the picture (speed)
    for p in placed:
        m = p.template.mesh
        sel = slice(None) if len(m.faces) <= budget else np.argsort(-m.area_faces)[:budget]
        meshes.append((m.triangles[sel] @ p.R.T + p.t, m.face_normals[sel] @ p.R.T, color[id(p.template)]))
    cs = summary.get("cross_section")
    fig = plt.figure(figsize=(21, 7.4), dpi=100)
    gs = fig.add_gridspec(1, 4, width_ratios=[1, 1, 1, 0.55] if cs else [1, 1, 1, 0.001])
    fig.suptitle(f"packbox: {summary['placed']}/{summary['requested']} parts in {X:g} × {Y:g} × {Z:g} mm, "
                 f"min gap {summary['min_gap_mm']:.1f} mm, used height {summary['used_height_mm']:.0f} mm, "
                 f"quality {summary['settings']['quality']:.2f}, {summary.get('priority_text', summary['settings']['priority'])}",
                 fontsize=12, weight="bold")
    dn = summary.get("density") or {}
    if dn:
        fig.text(0.012, 0.955, f"Packing density {100 * dn['used']:.1f} %", fontsize=15, weight="bold", color="#1565c0", va="top")
        sub = f"of the used height  ·  {100 * dn['box']:.1f} % of the full box"
        if dn.get("thirds_share"):
            sub += f"  ·  lower third holds {100 * dn['thirds_share'][0]:.0f} % of the part volume"
        fig.text(0.012, 0.915, sub, fontsize=10, color="#37474f", va="top")
    E = [((0, 0, 0), (X, 0, 0)), ((0, Y, 0), (X, Y, 0)), ((0, 0, Z), (X, 0, Z)), ((0, Y, Z), (X, Y, Z)),
         ((0, 0, 0), (0, Y, 0)), ((X, 0, 0), (X, Y, 0)), ((0, 0, Z), (0, Y, Z)), ((X, 0, Z), (X, Y, Z)),
         ((0, 0, 0), (0, 0, Z)), ((X, 0, 0), (X, 0, Z)), ((0, Y, 0), (0, Y, Z)), ((X, Y, 0), (X, Y, Z))]
    m_ = max(box)
    for k, (el, az, title) in enumerate([(24, -55, "isometric"), (89.9, -90, "top"), (0, -90, "front")]):
        ax = fig.add_subplot(gs[0, k], projection="3d")
        for tri, nrm, c in meshes:
            sh = 0.45 + 0.55 * np.clip(nrm @ L, 0, 1)
            ax.add_collection3d(Poly3DCollection(tri, facecolors=np.clip(np.outer(sh, c), 0, 1), edgecolor="none"))
        for a, b in E:
            ax.plot(*zip(a, b), color="k", lw=0.8)
        ax.set_xlim(X / 2 - m_ / 2, X / 2 + m_ / 2); ax.set_ylim(Y / 2 - m_ / 2, Y / 2 + m_ / 2); ax.set_zlim(Z / 2 - m_ / 2, Z / 2 + m_ / 2)
        ax.set_box_aspect((1, 1, 1)); ax.view_init(el, az); ax.set_axis_off(); ax.set_title(title)
        if k:
            ax.set_proj_type("ortho")
    if cs:
        _profile_panel(fig.add_subplot(gs[0, 3]), cs, Z)
    used = {id(p.template): p.template for p in placed}
    fig.legend(handles=[Patch(color=color[i], label=f"{t.name} ×{sum(1 for p in placed if p.template is t)}") for i, t in used.items()],
               loc="lower center", ncol=min(5, max(1, len(used))), fontsize=9, frameon=False)
    plt.tight_layout(rect=(0, 0.06, 1, 0.95)); plt.savefig(path); plt.close(fig)


def _profile_panel(ax, cs, Z):
    """fused area per mm of height, vertical like the build; before = grey dashed, after = accent"""
    ink, muted, grid = "#1d2330", "#6b7280", "#e3e5ea"
    dz = cs["dz_mm"]
    for key, col, ls, lw, lab in (("before", "#7c8594", (0, (4, 3)), 1.5, "after packing"),
                                  ("after", "#0b7bd8", "-", 2.0, "after optimizer" if cs.get("before") else "fused area")):
        v = cs.get(key)
        if not v:
            continue
        z = (np.arange(len(v)) + 0.5) * dz
        ax.plot(v, z, color=col, lw=lw, ls=ls, solid_joinstyle="round", label=lab)
        m = cs["metrics_" + key]
        k = int(round(m["critical_height_mm"] / dz))
        ax.plot([v[min(k, len(v) - 1)]], [m["critical_height_mm"]], "o", ms=7, color=col, mec="white", mew=2)
    ma, mb = cs["metrics_after"], cs.get("metrics_before")
    txt = f"largest jump {ma['max_jump_cm2']:.0f} cm² at {ma['critical_height_mm']:.0f} mm\npeak {ma['peak_cm2']:.0f} cm²"
    if mb:
        txt = (f"largest jump {mb['max_jump_cm2']:.0f} → {ma['max_jump_cm2']:.0f} cm²\n"
               f"peak {mb['peak_cm2']:.0f} → {ma['peak_cm2']:.0f} cm²\n"
               f"all jumps {mb['rss_jumps_cm2']:.0f} → {ma['rss_jumps_cm2']:.0f} cm²")
    ax.set_title("fused area per height (HP p10)", fontsize=11, color=ink)
    ax.text(0.97, 0.98, txt, transform=ax.transAxes, ha="right", va="top", fontsize=9, color=ink)
    ax.set_ylim(0, Z); ax.set_xlim(left=0)
    ax.set_xlabel("fused area [cm²]", color=muted, fontsize=9); ax.set_ylabel("height [mm]", color=muted, fontsize=9)
    ax.grid(True, color=grid, lw=0.8); ax.set_axisbelow(True)
    for sp in ax.spines.values():
        sp.set_color(grid)
    ax.tick_params(colors=muted, labelsize=8)
    if cs.get("before"):
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.11), ncol=2, fontsize=9, frameon=False)


# =========================================================================== one-call API
def pack(templates, settings: Settings, out, mesh_in_step="tessellated", preview=True, log=print, progress=None, cancel=None,
         formats=("step", "3mf", "png")):
    pk = Packer(settings, log, progress, cancel)
    n_req = sum(t.qty for t in templates)
    log(f"packbox: box {tuple(settings.box)} mm, gap {settings.gap} mm, walls {settings.wall_xy}/{settings.wall_z} mm, "
        f"{n_req} parts, quality {settings.quality:.2f} ({settings.priority_text()}), {settings.grouping}, voxel {pk.pitch:.2f} mm, "
        f"cross-section optimizer {'on' if settings.cross_section else 'off'}")
    seen = {}
    for t in templates:                                       # unique names (STEP assembly, reports)
        base = t.name
        if base in seen:
            seen[base] += 1
            t.name = f"{base}_{seen[base]}"
            while t.name in seen:
                seen[base] += 1; t.name = f"{base}_{seen[base]}"
        seen.setdefault(t.name, 1)
    for t in templates:
        t.pts = None; t.kernels = {}; t.profiles = {}         # settings may have changed
        reclassify(t, settings)
        log(f"  {t.name:28s} x{t.qty:<3d} {t.info['dims']} mm  classes: {', '.join(t.info['classes']) or '-'}  "
            f"gap {pk.part_gap(t):g} mm")
    t0 = time.time()
    # ---- small parts into a printed cage (they must not get lost in the powder)
    work, cage = list(templates), None
    if settings.cage_small:
        small = [t for t in templates if t.qty > 0 and t.info.get("volume_cm3") is not None
                 and t.info["volume_cm3"] < settings.cage_volume]
        if small:
            if progress:
                progress(dict(stage="cage", index=0, total=1, part=f"{sum(t.qty for t in small)} small parts"))
            tc = time.time()
            cage = build_cage(small, settings, log)
            pk.timing["cage"] = time.time() - tc
            if cage:
                work = [t for t in templates if t not in small] + [cage[0]]
    best = None
    t_run = time.time()
    results = run_attempts(pk, work, settings, make_orders(work, settings, settings.attempts), log, progress, cancel)
    pk.timing["placement_wall"] = time.time() - t_run
    for a, (placed, unplaced) in enumerate(results):
        top = max((float(p.hi[2]) for p in placed), default=0.0)
        pen = float(np.mean([p.template.penalty[p.orient_index] for p in placed])) if placed else 0.0
        key = (len(placed), -(top / settings.box[2]) - settings.quality * pen)
        log(f"  attempt {a+1}: {len(placed)}/{n_req} placed, used height {top:.1f} mm, mean HP penalty {pen:.2f}")
        if best is None or key > best[0]:
            best = (key, placed, unplaced)
    _, placed, unplaced = best
    t_pack = time.time() - t0
    # ---- Monte Carlo compaction: lower build, room for the parts that did not fit
    comp_res = None
    if settings.compact and placed and (len(placed) > 1 or unplaced):
        tcm = time.time()
        budget = settings.compact_time if settings.compact_time and settings.compact_time > 0 else float(np.clip(0.3 * t_pack, 10, 60))
        log(f"  compaction (Monte Carlo, budget {budget:.0f} s) ...")
        fc = FloorCompactor(pk, work, placed, unplaced, log, progress, cancel)
        comp_res = fc.run(budget)
        placed, unplaced = fc.placed, fc.unplaced
        log(f"  compaction: build height {comp_res['height_before_mm']:.1f} -> {comp_res['height_after_mm']:.1f} mm, "
            f"{comp_res['placed_before']} -> {comp_res['placed_after']} placed, moves {comp_res['moves']} "
            f"({comp_res['tried']} tried) in {comp_res['runtime_s']} s")
        pk.timing["compaction"] = time.time() - tcm
    # ---- cross-section (HP p10)
    cs = None
    if placed:
        opt = CrossSectionOptimizer(pk, work, placed, log, progress, cancel)
        A0, top0 = opt.A.copy(), float(opt.tops.max())
        cs = dict(enabled=bool(settings.cross_section), dz_mm=CS_DZ, before=None, metrics_before=None)
        t_cs = time.time()
        if settings.cross_section:
            budget = settings.cs_time if settings.cs_time and settings.cs_time > 0 else float(np.clip(0.5 * t_pack, 15, 120))
            log(f"  cross-section optimizer (budget {budget:.0f} s, height limit {opt.Hlim:.1f} mm) ...")
            res = opt.run(budget)
            cs.update(res, before=[round(float(x) / 100, 3) for x in A0[:opt.nz]], metrics_before=cs_metrics(A0, top0))
        pk.timing["cross_section"] = time.time() - t_cs
        top = float(opt.tops.max())
        cs.update(after=[round(float(x) / 100, 3) for x in opt.A[:opt.nz]], metrics_after=cs_metrics(opt.A, top),
                  height_limit_mm=round(opt.Hlim, 2))
        mb, ma = cs["metrics_before"], cs["metrics_after"]
        if mb:
            log(f"  cross-section: largest jump {mb['max_jump_cm2']:.1f} -> {ma['max_jump_cm2']:.1f} cm², peak {mb['peak_cm2']:.1f} -> "
                f"{ma['peak_cm2']:.1f} cm², all jumps {mb['rss_jumps_cm2']:.0f} -> {ma['rss_jumps_cm2']:.0f} cm², "
                f"{sum(cs['moves'].values())} moves in {cs['runtime_s']} s")
        else:
            log(f"  cross-section: largest jump {ma['max_jump_cm2']:.1f} cm² at {ma['critical_height_mm']:.0f} mm, "
                f"peak {ma['peak_cm2']:.1f} cm² (optimizer off)")
    out_templates = list(templates)
    if cage:
        comp, cage_t, sub = cage
        placed = expand_cage(placed, comp, cage_t, sub)
        if any(t is comp for t, c in unplaced):
            log("packbox: the small-parts cage did not fit")
            unplaced = [(t, c) for t, c in unplaced if t is not comp] + [(q.template, q.copy) for q in sub]
        out_templates.append(cage_t)
    if progress:
        progress(dict(stage="writing", index=len(placed), total=n_req))
    t_fc = time.time()
    dmin, pair, lo, hi = final_check(placed)
    pk.timing["final_check"] = time.time() - t_fc
    vol = sum(abs(p.template.mesh.volume) for p in placed)
    is_cage = lambda p: p.template.source == "(generated cage)"
    used_h = float(hi[2]) if placed else 0.0
    bx, by, bz = settings.box
    density = dict(used=vol / (bx * by * used_h) if used_h > 0 else 0.0, box=vol / (bx * by * bz))
    if cs and cs.get("after"):                                # volume per third of the box height (fused-area profile)
        A = np.array(cs["after"], float) * 100 * CS_DZ          # mm³ per slab
        zz = (np.arange(len(A)) + 0.5) * CS_DZ
        tot = A.sum() + 1e-9
        thirds = [float(A[(zz >= k * bz / 3) & (zz < (k + 1) * bz / 3)].sum()) for k in range(3)]
        density.update(thirds_share=[x / tot for x in thirds], thirds_density=[x / (bx * by * bz / 3) for x in thirds])
    summary = dict(settings=asdict(settings), requested=n_req, placed=sum(1 for p in placed if not is_cage(p)),
                   cage=(dict(parts=sum(1 for p in placed if p.template.info.get("in_cage")),
                              size_mm=[round(float(x), 1) for x in cage[1].mesh.extents])
                         if cage and any(is_cage(p) for p in placed) else None),
                   unplaced=[f"{t.name}_{c}" for t, c in unplaced],
                   min_gap_mm=float(dmin) if np.isfinite(dmin) else None, closest_pair=pair,
                   envelope_mm=[lo.tolist(), hi.tolist()] if placed else None,
                   used_height_mm=float(hi[2]) if placed else 0.0,
                   part_volume_cm3=vol / 1000, fill_ratio=vol / float(np.prod(settings.box)), density=density,
                   compaction=comp_res,
                   mean_hp_penalty=float(np.mean([p.template.penalty[p.orient_index] for p in placed])) if placed else None,
                   advice=process_advice(templates, placed, settings), runtime_s=round(time.time() - t0, 1),
                   priority_text=settings.priority_text(), goal_shares=settings.shares(), cross_section=cs,
                   per_part=[dict(name=t.name, requested=t.qty, placed=sum(1 for p in placed if p.template is t))
                             for t in templates if t.qty > 0])
    if summary["min_gap_mm"] is None:
        summary["min_gap_mm"] = float("inf")
    log(f"packbox: {summary['placed']}/{n_req} placed | min gap {summary['min_gap_mm']:.2f} mm | used height "
        f"{summary['used_height_mm']:.0f} mm | packing density {100*density['used']:.1f} % of the used height "
        f"({100*summary['fill_ratio']:.1f} % of the box)"
        + (f" | lower third holds {100*density['thirds_share'][0]:.0f} % of the part volume" if density.get("thirds_share") else ""))
    if unplaced:
        log("packbox: NOT placed: " + ", ".join(summary["unplaced"]))
        log("packbox: fitted per part: " + ", ".join(f"{d['name']} {d['placed']}/{d['requested']}" for d in summary["per_part"]))
    t_out = time.time()
    files = write_outputs(placed, unplaced, out_templates, settings, out, summary, mesh_in_step, preview, log, formats)
    summary["files"] = files
    pk.timing["outputs"] = time.time() - t_out
    tm = {k: (round(v, 1) if isinstance(v, float) else v) for k, v in pk.timing.items()}
    summary["timing"] = tm
    if files.get("json"):                                 # add the timing to the written report
        try:
            jd = json.loads(Path(files["json"]).read_text()); jd["timing"] = tm
            Path(files["json"]).write_text(json.dumps(jd, indent=1, default=float))
        except Exception:
            pass
    log("packbox: time " + ", ".join(f"{k} {v}{'' if k.endswith('_n') else ' s'}" for k, v in tm.items()))
    return summary, placed, unplaced
