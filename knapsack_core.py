"""
knapsack_core - packing engine with the HP Multi Jet Fusion rule book (knapsack_rules).

Used by the command line (knapsack.py) and the browser interface (knapsack_app.py).
All lengths in mm, box coordinates 0..X, 0..Y, 0..Z, Z = build height.

Pipeline of pack() (docs/DESIGN_v3.md section 3):
  1. analysis and orientation candidates per part (rule book penalties, Monte Carlo refinement)
  2. scarcity: a quick compact pre-pack decides how much the build height matters (P-FLOOR)
  3. greedy placement (voxel FFT correlation, exact FCL gap check; thermal, grouping and placement rules)
  4. global optimizer (knapsack_optimizer): parallel tempering over part order, orientations and strategy
  5. relaxed searches, only for copies that fit in no orientation the quality filter allows (RELAX_STEPS): each one
     continues from the best solution so far (decoded again with the wider orientation lists, then optimized further)
  6. large neighbourhood search (ruin & recreate compaction), level merge of grouped families, cross-section optimizer
  7. final check: distances, limits and detangling (P-NEST: every pair of parts whose boxes overlap comes apart along a
     straight path keeping its gap; every placement and move above was already tested, section "P-NEST")
The learning data (knapsack_learn) is written at the end; learned multipliers are used only when activated.
Every layout is judged by one holistic objective J (objective(), section "holistic objective"), tiered by the rule
hierarchy: J = J0 (unplaced parts) + J1 (L1 units) + Js (the continuous terms, capped below one L1 unit); every
selection of a layout compares (unplaced copies, J).
"""
from __future__ import annotations

__version__ = "7.0"                # v7: knapsack 7 (E6)
__date__ = "2026-12-07"          # the release date: the app and every report show it beside the version

import hashlib, heapq, json, math, os, random, tempfile, threading, time, warnings, zlib
from dataclasses import dataclass, field, asdict
from pathlib import Path

import numpy as np
import trimesh
import fcl
import scipy.fft
import scipy.signal
from scipy.ndimage import binary_dilation, binary_erosion, distance_transform_edt, label
from scipy.spatial.transform import Rotation as Rot

SUPPORTED = {".step", ".stp", ".stl", ".3mf"}
TESS_TOL = 0.05                     # mm, B-rep -> mesh chordal tolerance (added to every safety check)

from knapsack_rules import (                                          # the rule book (v3)
    BOX_PRESETS, PRIORITIES, COSMETIC_W, HOLES_CRITICAL_X, GOALS, GOAL_LABELS, EMPHASIS_PRESETS, PRIORITY_LABELS,
    ORIENT_RULES, RULES, CONFLICTS, CONFLICT_BY_ID, TERM_WEIGHTS, TERM_RULE, MATERIALS, PRINT_PROFILES, GROUPING, L1_TERMS,
    goal_shares, mix_weights, part_shares, part_weights, part_quality, part_grouping, analyze, reclassify,
    candidate_orientations, allowed_orientation, allowed_candidates, base_rotation, orientation_penalties, hp_penalty, xsec_term, best_orientation, process_advice,
    dst_axis_name, rulebook_json, explain_terms, segment_region, seed_face, region_info, face_role_regions)
from knapsack_geom import (pool2, ball, dilate, fill_holes, surface_points, surface_samples, area_profile, LATTICE_DIRS,
                           line_family, line_maps, dilate_line_maps, ray_blocked, seal_cavities, line_fill)

HP_RULES = RULES                                                     # v2 name
GAP_MIN = 3.0                       # mm, L0 C-GAP floor of every gap: build, part and cage gaps (K13; HPDG 3 mm)
FLOOR_MODES = ("auto", "always", "off")


@dataclass
class Settings:
    box: tuple = (380.0, 284.0, 380.0)
    gap: float = 5.0                  # min distance between parts
    wall_xy: float = 10.0             # min distance to the side walls (HP56 p39: avoid the 10-15 mm edge)
    wall_z: float = 10.0              # min distance to the floor (RM ch. 5: 10-20 mm from the walls; HP56 gives no number)
    wall_top: float = 10.0            # min distance below the maximum height (knapsack default: HP gives no number)
    quality: float = 0.5              # 0 = max quantity (pure packing) ... 1 = max quality (HP rules dominate)
    priority: str = "balanced"        # preset: balanced | look | accuracy | mechanical | custom
    emphasis: dict = None             # custom goal mix {look, accuracy, mechanical} in % of one mix (priority = custom;
                                      # any non-negative numbers are normalised to shares, as the app's dependent bars)
    grouping: str = "scattered"       # default of parts without their own setting (v4: grouping is set per part)
    group_stagger: float = 10.0       # mm: the bottoms of a grouped family's level may differ by up to this (USER
                                      # 2026-12-07: side by side in one orientation, starts a few mm apart - a ramp
                                      # instead of a step of the fused area); 0 = one plane (USER 2026-10-17)
    orient_level: str = "normal"      # fast | normal | thorough
    attempts: int = 4                 # chains of the global optimizer (v2: Monte Carlo restarts), parallel on all cores
    pitch: float | None = None        # voxel size, default box/150
    dense_gap: float = 15.0           # HP56 p16: 10-15 mm, Fig 1 drawn at 15 mm; RM ch. 5 (elephant skin), 0 = off
    dense_wall: float = 10.0          # mm: dense = >= half of the material inside walls thicker than this (HP56 flowcharts: > 10 mm)
    cross_section: bool = True        # HP p10: cross-section optimizer (balance the fused area over the height)
    cs_extra_height: float = 0.0      # mm the cross-section optimizer may add to the build height
    cs_time: float = 0.0              # s time budget of the optimizer, 0 = automatic
    search: str = "fast"              # fast: coarse pre-selection of orientations | exact: full search
    cage_small: bool = True           # parts below cage_volume go into a printed grid cage (do not get lost)
    cage_volume: float = 1.0          # cm³ threshold for "small"
    cage_bar: float = 1.5             # mm bar thickness of the cage
    cage_gap: float = 3.0             # mm between the small parts and to the cage bars
    cage_opening: float = 0.0         # mm grid opening, 0 = automatic (smaller than the parts, >= 1.5 mm)
    fine_k: int = 6                   # fast search: orientations evaluated at full resolution per part
    jump_1mm: float = 0.40            # fused-area jump limits (knapsack defaults, HP gives no number - K24): within 1 mm
                                      # (+0.10 in the Fast profile) ...
    jump_5mm: float = 0.25            # ... and within 5 mm
    peak_x: float = 1.5               # a layer above peak_x x the reference area is a peak
    floor_first: bool = True          # v2 switch; False = floor_mode "off"
    floor_weight: float = 6.0         # cost of growing the build (x gravity) when the volume is scarce; higher = flatter
    compact: bool = True              # Monte Carlo compaction after packing (lower build, more parts)
    compact_time: float = 0.0         # s, 0 = automatic
    workers: int = 0                  # parallel processes for attempts (0 = automatic)
    material: str = "PA12"            # PA12 | PA12S | PA12W | PA12GB | PA12FR | TPU
    print_profile: str = "balanced"   # balanced | standard | fast (stair-stepping limits, advice)
    rule_priority: str = "hp"         # v3 only: ignored since v4 - HP documents only
    big_part_mm: float = 200.0        # "big part" (HP56 p18 flowchart does not define it; HP17 used 200 mm)
    thin_wall_mm: float = 2.0         # thin walls / small features (HP56 p33: ~2 mm or less)
    zstagger_mm: float = 0.0          # v3 only (Z-stagger of grouped copies): ignored since v4
    floor_mode: str = "auto"          # auto: floor first only when the volume is scarce (USER) | always | off
    run_time: str = "normal"          # automatic budgets: normal (about 2x the greedy time, up to ~5 min) | quick
    relax_orientation: bool = True    # copies that fit in no allowed orientation: search again (RELAX_STEPS)
    loosen: str = "auto"              # orientations loosened for the build (LOOSEN): off | auto | more
    spread_density: tuple = (0.05, 0.08)   # SPREAD: a roomy build spreads its parts over the height towards this
                                           # packing density (lo, hi; the owner's target); () = off
    learn_log: bool = True            # write the job as learning data (knapsack_learn; local folder learn_dir)
    learn_dir: str = ""               # learning folder ("" = ~/.knapsack/learning or KNAPSACK_LEARN_DIR)
    use_learned: str = "auto"         # learned weight multipliers: auto (if activated in the Learning page) | on | off
    learned_weights: dict = None      # filled by pack() from knapsack_learn: {"orient": {term: x}, "build": {term: x}}
    optimizer_time: float = 0.0       # s budget of the global optimizer, 0 = automatic (run_time)
    optimizer_evals: int = 0          # > 0: the optimizer stops after this many evaluations instead (same seed = same layout
                                      # on any machine and load; the time budget is then only a safety cap)
    optimize: bool = True             # global optimizer (knapsack_optimizer); off = v2 restarts ('attempts')
    seed: int = 0                     # random seed of the optimizers (same seed and rounds = same layout)
    nest_cavities: bool = True        # P-NEST (USER 2026-10-19): smaller parts may lie in the open cavities of larger
                                      # ones when they can be taken out after unpacking; off = every cavity closed
    nest_min_cavity_mm: float = 15.0  # a cavity behind an opening narrower than this counts as closed (0 = any opening)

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
        g = float(s.group_stagger or 0)
        s.group_stagger = min(max(0.0, g), STAGGER_MAX) if math.isfinite(g) else 0.0
        fm = str(s.floor_mode).lower()
        fm = {"on": "always", "true": "always", "false": "off", "none": "off"}.get(fm, fm)
        if d.get("floor_first") is False and "floor_mode" not in d:  # v2 job files: floor first switched off
            fm = "off"
        s.floor_mode = fm if fm in FLOOR_MODES else "auto"
        s.material = str(s.material).upper() if str(s.material).upper() in MATERIALS else "PA12"
        s.print_profile = str(s.print_profile).lower() if str(s.print_profile).lower() in PRINT_PROFILES else "balanced"
        s.rule_priority = "hp"
        s.jump_1mm = float(np.clip(float(s.jump_1mm), 0.05, 1.0))
        s.jump_5mm = float(np.clip(float(s.jump_5mm), 0.05, 1.0))
        s.peak_x = float(np.clip(float(s.peak_x), 1.05, 5.0))
        s.zstagger_mm = 0.0                                         # v4: grouped copies share one level (HP56 p17)
        s.optimizer_time = float(s.optimizer_time or 0)
        s.run_time = "quick" if str(s.run_time).lower() == "quick" else "normal"
        s.loosen = str(s.loosen).lower() if str(s.loosen).lower() in ("off", "auto", "more") else "auto"
        s.spread_density = spread_target(s.spread_density)
        s.use_learned = str(s.use_learned).lower() if str(s.use_learned).lower() in ("auto", "on", "off") else "auto"
        if s.use_learned == "off":                                  # switched off: no multipliers, whatever was carried in
            s.learned_weights = None
        s.learn_log = bool(s.learn_log)
        s.optimizer_evals = max(0, int(s.optimizer_evals or 0))
        s.optimize, s.seed = bool(s.optimize), int(s.seed or 0)
        nc = s.nest_cavities
        s.nest_cavities = str(nc).lower() not in ("false", "off", "0", "no", "none") if isinstance(nc, str) else bool(nc)
        s.nest_min_cavity_mm = float(np.clip(float(s.nest_min_cavity_mm or 0.0), 0.0, 500.0))
        s.clamped = []                                              # L0 C-GAP: no gap below GAP_MIN (pack() logs it)
        for k in ("gap", "cage_gap"):
            v = float(getattr(s, k))
            if v < GAP_MIN:
                s.clamped.append(f"{k} {v:g} mm -> {GAP_MIN:g} mm")
                setattr(s, k, GAP_MIN)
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
    terms: list = None                # penalty terms per orientation (explain_terms, report)
    n_free: int = 0                   # orients[:n_free] are the candidates; the rest are Z spins for grouped families
    spins: dict = None                # orientation index -> indices of its Z spins (grouped families, K19)
    spin_base: dict = None            # orientation index -> the candidate it is a spin of
    ext: dict = field(default_factory=dict)          # orientation index -> (min, max) of the rotated vertices
    reserve: list = field(default_factory=list)      # (R, penalty, terms) the quality filter rejected (best 8)
    pen_lock: float = float("inf")    # best penalty + the quality filter's tolerance (orient_cost; relaxed search)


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
    turn: dict = None                 # a copy placed in a relaxed orientation: its turn (Packer._turn, strict D5)

    @property
    def name(self):
        return f"{self.template.name}_{self.copy}"


@dataclass
class PackState:
    """state of the greedy placer after the first n positions of an order (prefix cache of the optimizer's decoder)"""
    n: int
    occ: np.ndarray                   # placed parts dilated by their gap + walls (bool)
    raw: np.ndarray                   # placed parts (bool)
    layer: np.ndarray                 # fused area per layer (voxel cells, Packer.layer_area)
    cells: np.ndarray                 # part volume per XY cell (P-HOMOG crowding)
    placed: list
    unplaced: list
    copies: dict
    top_cur: int
    top_occ: int

    def copy(self):
        return PackState(self.n, self.occ.copy(), self.raw.copy(), self.layer.copy(), self.cells.copy(), list(self.placed),
                         list(self.unplaced), dict(self.copies), self.top_cur, self.top_occ)


def clone_template(t, share=True):
    """a copy of a template with its own pitch-dependent caches (samples, kernels). share=True keeps the orientation
    list, penalties and pitch-independent caches (profiles, extents) of t; False starts from scratch."""
    c = Template(t.name, t.source, t.mesh, t.shape, t.qty, t.rules, t.info, uid=t.uid)
    c.planar_groups = t.planar_groups
    if share:
        c.orients, c.penalty, c.terms, c.n_free, c.spins, c.spin_base = (t.orients, t.penalty, t.terms, t.n_free,
                                                                         t.spins, t.spin_base)
        c.reserve, c.pen_lock = t.reserve, t.pen_lock
        c.profiles, c.ext, c.bvh = t.profiles, t.ext, t.bvh
    return c


# The orientation rating of a part (Packer.rulebook_candidates: the rule-book candidates, their refinement and their
# penalties) memoised: the same part rated again with the same inputs - the same job run again in the app, the Parts
# step's preview and the packer - reads the stored result. The key holds everything the rating reads: the mesh where it
# is (the refinement's seed and the part analysis depend on the position: a copy elsewhere in an assembly is rated on
# its own - sharing one rating between moved copies gave a copy penalties its own rule book does not give, review of
# 2026-12-03), the part's rules, its whole analysis and quantity, and the settings without the run controls. The owner's
# 47-part job of 2026-12-03 spent 440 s rating orientations: a second run of it skips them.
RATE_CACHE_N = 256                                  # entries (each a few dozen 3x3 matrices and term dicts)
RATE_SKIP = ("seed", "workers", "run_time", "optimizer_time", "optimizer_evals", "learn_log", "learn_dir", "attempts",
             "group_stagger",
             "optimize", "compact", "compact_time", "cross_section", "cs_time", "cs_extra_height", "spread_density",
             "loosen", "floor_mode", "floor_first", "floor_weight", "search", "nest_cavities", "nest_min_cavity_mm")
_RATE_CACHE: "dict" = {}
_RATE_LOCK = threading.Lock()


def rating_key(t, s):
    """the key of a part's orientation rating (RATE_CACHE), None for the small-parts cage (its turns depend on its
    contents)"""
    if t.source == CAGE_SRC or t.mesh is None:
        return None
    g = geometry_seed(t.mesh)                                       # the refinement's own seed: the mesh where it is
    v = np.asarray(t.mesh.vertices)
    info = dict(t.info or {})                                       # the whole analysis ('_' axes, cylinders, ...)
    st = {k: x for k, x in asdict(s).items() if k not in RATE_SKIP}
    # digests, not the texts: the analysis holds arrays as long as the mesh (thin faces)
    js = lambda x: hashlib.blake2b(json.dumps(x, sort_keys=True, default=lambda o: o.tolist() if hasattr(o, "tolist")
                                              else str(o)).encode(), digest_size=16).hexdigest()
    return (g, len(v), len(t.mesh.faces), int(t.qty), js(t.rules or {}), js(info), js(st))


def clear_rating_cache():
    """forget every cached orientation rating (a test that changes the rule book's functions calls this)"""
    with _RATE_LOCK:
        _RATE_CACHE.clear()


def _rating_copy(r):
    """(Rs, pen, terms, mode) copied: a cache entry and what a caller gets never share a list, array or dict"""
    Rs, pen, terms, mode = r
    return ([np.array(R, float) for R in Rs], np.array(pen, float),
            [dict(x) if isinstance(x, dict) else x for x in terms], mode)


def geometry_seed(mesh):
    """a random seed that only depends on the part geometry (vertices to 1 nm, faces)"""
    v = np.ascontiguousarray(np.round(np.asarray(mesh.vertices, float), 6))
    return zlib.crc32(np.ascontiguousarray(np.asarray(mesh.faces, np.int64)).tobytes(), zlib.crc32(v.tobytes()))


# =========================================================================== loading
def _mesh_from_shape(shape):
    verts, tris = shape.tessellate(TESS_TOL, 0.2)
    v = np.array([p.toTuple() for p in verts], float)
    return trimesh.Trimesh(v, np.array(tris, int), process=True, validate=True)   # validate drops degenerate pole / apex triangles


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


def _room_probe(D, K):
    """P-NEST precise cavities, a fast exact 'no': False when kernel K meets D (the host kernel dilated by the tight
    radius) at every anchor inside D's box - tested with up to NEST_PROBES of K's voxels spread over it, so that a part
    which cannot lie in a host (the usual case: no part of a job fits in another's cavity) costs no correlation; True:
    maybe room (the caller correlates exactly) - also when more than NEST_PROBE_ANCHORS anchors, or half of them, are
    still free after a quarter of the probes (room is likely: the correlation is cheaper than probing on)."""
    v = np.array(D.shape) - np.array(K.shape) + 1
    if np.any(v < 1):
        return False
    n0 = int(np.prod(v))
    if n0 > NEST_PROBE_ANCHORS:
        return True
    O = np.stack(np.meshgrid(*[np.arange(int(n)) for n in v], indexing="ij"), -1).reshape(-1, 3)
    P = np.argwhere(K)
    if len(P) > NEST_PROBES:
        P = P[np.linspace(0, len(P) - 1, NEST_PROBES).astype(int)]
    for k, p in enumerate(P):
        Q = O + p
        O = O[~D[Q[:, 0], Q[:, 1], Q[:, 2]]]
        if not len(O):
            return False
        if k == len(P) // 4 and 2 * len(O) > n0:
            return True
    return True


def corr_valid(A, K):
    """C[a] = sum_k A[a + k] K[k] for every anchor a with K inside A (shape A.shape - K.shape + 1), by a circular FFT
    correlation of A's own size: no index wraps for these anchors, so it needs no padding to A + K (several times
    cheaper than scipy.signal.fftconvolve's 'valid' mode for a kernel almost as large as A)"""
    fs = [scipy.fft.next_fast_len(int(n), real=True) for n in A.shape]
    C = _irfftn(_rfftn(np.asarray(A, np.float32), fs) * np.conj(_rfftn(np.asarray(K, np.float32), fs)), fs)
    v = np.array(A.shape) - np.array(K.shape) + 1
    return C[:v[0], :v[1], :v[2]]


ZBUCKET = 1.2                       # FreeSpace: z FFT lengths rounded up to steps of about 20 % (kernel spectra recur)
KSPEC_MB = 128                      # kspec_cache(): memory bound of the kernel spectra of one process (all its Packers)
MONO_ANCHORS = True                 # Packer.run: score only the lowest free anchors per column where that is exact
GSPEC_N = 6                         # grid spectra kept per grid owner (FloorCompactor: an undone move restores a grid)
REFILL_SKIP = True                  # FloorCompactor.refill: no second search for a part while nothing was placed (exact)
COARSE_POSE_R = 1                   # knapsack 7 (research item 10c, knapsack_optimizer.OPT_COARSE_POSE): a copy that finds no
                                    # place in a full-resolution decode tries its pose of the coarse decode (Packer.run
                                    # hints), mapped to the fine grid, and the anchors within this many voxels of it


def _zfast_table():
    out, n = [], 4
    while n < 1 << 14:
        n = scipy.fft.next_fast_len(n, real=True)
        out.append(n)
        n = max(n + 1, int(math.ceil(n * ZBUCKET)))
    return out


ZFAST = _zfast_table()


def zfast(n):
    """the FFT length FreeSpace uses along z for at least n layers: one of a few fast lengths (ZFAST), so that the
    spectrum of a kernel, which depends on the FFT shape, can be reused while the build grows"""
    n = int(n)
    k = int(np.searchsorted(ZFAST, n))
    return ZFAST[k] if k < len(ZFAST) else scipy.fft.next_fast_len(n, real=True)


class SpectrumCache:
    """bounded LRU of spectra: the kernel spectra of FreeSpace.positions (rfftn of the reversed kernel at an FFT shape,
    keyed by the kernel array and the shape - the kernels live in Template.kernels, the entry keeps its array alive so
    that its id stays unique) or the grid spectra of one occupancy owner (keyed by its grid version). Exact: a hit
    returns the very array the FFT gave the first time."""

    def __init__(self, mb=KSPEC_MB, n=None):
        from collections import OrderedDict
        self.max_bytes, self.max_n, self.bytes, self.d = float(mb) * 2 ** 20, n, 0, OrderedDict()
        self.hits = self.misses = 0
        self.lock = threading.Lock()                        # the process's kernel cache is shared by app job threads

    def get(self, key, make, keep=None):
        with self.lock:
            e = self.d.get(key)
            if e is not None and e[0] is keep:
                self.d.move_to_end(key)
                self.hits += 1
                return e[1]
            self.misses += 1
        F = make()
        with self.lock:
            old = self.d.pop(key, None)
            if old is not None:
                self.bytes -= old[1].nbytes
            self.d[key] = (keep, F)
            self.bytes += F.nbytes
            while len(self.d) > 1 and (self.bytes > self.max_bytes or (self.max_n and len(self.d) > self.max_n)):
                _, (_, old) = self.d.popitem(last=False)
                self.bytes -= old.nbytes
        return F

    def clear(self):
        with self.lock:
            self.d.clear()
            self.bytes = 0

    def kernel(self, K, fshape):
        """spectrum of the reversed kernel K at fshape"""
        fs = tuple(int(n) for n in fshape)
        return self.get((id(K), fs), lambda: _rfftn(K[::-1, ::-1, ::-1].astype(np.float32), fs), keep=K)


_KSPEC = []                         # the kernel spectrum cache of this process (kspec_cache)
_KSPEC_USERS = [0]                  # pack() calls running in this process (app job threads)
_KSPEC_LOCK = threading.Lock()


def kspec_cache():
    """the kernel spectra of this process, one bounded LRU (KSPEC_MB) for every Packer in it: the main search, the
    scarcity pre-pack, an optimizer Host's coarse decoder and its finish decoder (Packer.kspec). One cache per Packer
    multiplied the bound by the Packers of a job - 1 + 2 x workers of them, 4-7 GB on a 16-part job"""
    with _KSPEC_LOCK:
        if not _KSPEC:
            _KSPEC.append(SpectrumCache(KSPEC_MB))
        return _KSPEC[0]


class FreeSpace:
    """Feasible kernel positions (a, b, c) by FFT correlation against an occupancy grid.

    occ:  grid, > 0.5 = blocked (placed parts dilated by their own gap, plus the walls)
    lo, hi: the free interior [lo, hi) of the grid inside the walls; a kernel must lie completely inside it
    kmax: largest kernel shape that will be asked for (sets the FFT size along z)
    raw, r: optional larger-gap check - raw = placed parts (not dilated); positions(K, Kd) then also blocks a
          position where Kd (K padded and dilated by r) touches a placed part
    kspec: optional SpectrumCache of the kernel spectra (Packer.kspec); gspec, gver: optional SpectrumCache of grid
          spectra and the version of occ / raw it is valid for (the owner gives a new version whenever it stamps)

    Exact, and much cheaper than correlating the whole box: above the highest occupied slice `zcut` nothing can
    collide, so the FFT only spans the grid up to zcut. Of the free region above zcut only the first `n_above`
    slices are returned; n_above=None returns all of them. Two slices suffice only for a placement score that is
    monotone in c (gravity and the raise terms alone): the thermal, group and room terms are not, and Packer.run
    then asks for TH_GROW_MM + one layer (DEC_ABOVE_TOP, research item 3: the decoder may buy height for
    continuity within the growth guard), with top_max (a voxel layer) capping the listed copies' tops there - never
    below the two slices.
    No padding in x and y (as corr_valid): an anchor a in [lo, hi - k] reads the grid at a .. a + k - 1 < hi <= N and
    lands at a + k - 1 < N in the circular correlation, so no index wraps. The larger-gap check reads raw r voxels
    beyond the kernel on each side: it pads only as far as that reaches past the grid (walls thinner than r). Along z
    the grid is cut at zcut, and the FFT length (zfast) covers zcut + the kernel's height."""

    def __init__(self, occ, lo, hi, kmax, raw=None, r=0, n_above=2, timing=None, zcut=None, kspec=None, gspec=None,
                 gver=None, top_max=None):
        N = self.N = np.array(occ.shape)
        self.lo, self.hi = np.asarray(lo, int), np.asarray(hi, int)
        self.r, self.n_above, self.timing, self.top_max = r, n_above, timing, top_max
        self.kmax, self.raw = np.asarray(kmax, int), raw          # positions() is exact for kernels up to kmax
        self.kspec = kspec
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
            kz = int(self.kmax[2])
            self.fshape = [scipy.fft.next_fast_len(int(max(N[0], hi[0])), real=True),
                           scipy.fft.next_fast_len(int(max(N[1], hi[1])), real=True), zfast(zcut + kz - 1)]
            self.Focc = self._grid("occ", occ, self.fshape, gspec, gver)
            if raw is not None:
                self.fshape_raw = [scipy.fft.next_fast_len(int(max(N[j], hi[j] + r, N[j] + r - lo[j])), real=True)
                                   for j in (0, 1)] + [zfast(zcut + kz + r - 1)]
                self.Fraw = self._grid("raw", raw, self.fshape_raw, gspec, gver)

    def _grid(self, tag, arr, fshape, gspec, gver):
        zcut = self.zcut

        def make():
            tg = time.time()
            F = _rfftn((arr[:, :, :zcut] > 0.5).astype(np.float32), fshape)
            if self.timing is not None:
                self.timing["fft_grid"] = self.timing.get("fft_grid", 0.0) + time.time() - tg
                self.timing["fft_grid_n"] = self.timing.get("fft_grid_n", 0) + 1
            return F
        if gspec is None or gver is None:
            return make()
        return gspec.get((gver, tag, zcut, tuple(fshape)), make)

    def fits(self, ks):
        """True if positions() is exact for a kernel of shape ks (x and y: any kernel; z: the FFT length)"""
        return int(ks[2]) <= int(self.kmax[2])

    def _kernel(self, K, fshape):
        if self.kspec is not None:
            return self.kspec.kernel(K, fshape)
        return _rfftn(K[::-1, ::-1, ::-1].astype(np.float32), fshape)

    def positions(self, K, Kd=None):
        return self.free(K, Kd).all()

    def free(self, K, Kd=None):
        """the free anchors of kernel K (FreeSet): positions() lists them all, FreeSet.lowest only the lowest of each
        (a, b) column"""
        lo, hi, zcut, fshape = self.lo, self.hi, self.zcut, getattr(self, "fshape", None)
        ks = np.array(K.shape)
        pmax = hi - ks                                       # last allowed position per axis (inclusive)
        if np.any(pmax < lo):
            return FreeSet(lo, pmax)
        bad = None
        cl = min(zcut, int(pmax[2]) + 1)                     # positions c in [lo_c, cl) need the correlation
        if cl > lo[2]:
            tf = time.time()
            C = _irfftn(self.Focc * self._kernel(K, fshape), fshape)
            o = ks - 1
            bad = C[o[0] + lo[0]:o[0] + pmax[0] + 1, o[1] + lo[1]:o[1] + pmax[1] + 1, o[2] + lo[2]:o[2] + cl] > 0.5
            if self.Fraw is not None and Kd is not None:
                fr = self.fshape_raw
                C2 = _irfftn(self.Fraw * self._kernel(Kd, fr), fr)
                o = ks - 1 + self.r
                bad |= C2[o[0] + lo[0]:o[0] + pmax[0] + 1, o[1] + lo[1]:o[1] + pmax[1] + 1, o[2] + lo[2]:o[2] + cl] > 0.5
            if self.timing is not None:
                self.timing["fft"] = self.timing.get("fft", 0.0) + time.time() - tf
                self.timing["fft_n"] = self.timing.get("fft_n", 0) + 1
        c0 = max(zcut, int(lo[2]))
        c1 = int(pmax[2]) + 1 if self.n_above is None else min(int(pmax[2]) + 1, c0 + self.n_above)
        if self.top_max is not None and self.n_above is not None and self.n_above > 2:
            c1 = min(c1, max(min(c1, c0 + 2), int(math.floor(self.top_max)) - int(ks[2]) + 1))
        return FreeSet(lo, pmax, None if bad is None else ~bad, c0, c1)   # above zcut the whole interior is free


class FreeSet:
    """the free anchors of one kernel in a FreeSpace: the correlated layers as a mask (free), the layers [c0, c1)
    above zcut, where the whole interior is free, as a range"""

    def __init__(self, lo, pmax, free=None, c0=0, c1=0):
        self.lo, self.pmax, self.mask, self.c0, self.c1 = lo, pmax, free, int(c0), int(c1)
        self._all = None

    def _above(self):
        lo, pmax = self.lo, self.pmax
        return np.mgrid[lo[0]:pmax[0] + 1, lo[1]:pmax[1] + 1, self.c0:self.c1].reshape(3, -1).T

    def all(self):
        """every free anchor: the correlated ones in argwhere order, then those above zcut"""
        if self._all is None:
            parts = []
            if self.mask is not None:
                parts.append(np.argwhere(self.mask) + self.lo)
            if self.c1 > self.c0:
                parts.append(self._above())
            self._all = np.vstack(parts) if len(parts) > 1 else (parts[0] if parts else np.zeros((0, 3), int))
        return self._all

    def contains(self, F):
        """which anchors of F (rows a, b, c) are free"""
        F = np.asarray(F, int).reshape(-1, 3)
        out = np.zeros(len(F), bool)
        if not len(F) or np.any(self.pmax < self.lo):
            return out
        inb = np.all((F >= self.lo) & (F <= self.pmax), axis=1)
        if self.mask is not None:
            r = F - self.lo
            m = inb & (r[:, 2] < self.mask.shape[2])
            out[m] = self.mask[r[m, 0], r[m, 1], r[m, 2]]
        return out | (inb & (F[:, 2] >= self.c0) & (F[:, 2] < self.c1))

    def count(self):
        n = 0 if self.mask is None else int(np.count_nonzero(self.mask))
        if self.c1 > self.c0 and np.all(self.pmax >= self.lo):
            n += int((self.pmax[0] - self.lo[0] + 1) * (self.pmax[1] - self.lo[1] + 1)) * (self.c1 - self.c0)
        return n

    def lowest(self, m):
        """(anchors, tails): a superset of the m lowest free anchors of every (a, b) column - of the correlated layers
        the first m per column (in the order of all()), then every anchor above zcut - and the indices in it of the
        last listed anchor of each column that has more correlated ones (those beyond it are not listed)"""
        if self.mask is None:
            return self.all(), np.zeros(0, int)
        cs = np.cumsum(self.mask, axis=2, dtype=np.int32)
        parts = [np.argwhere(self.mask & (cs <= m)) + self.lo]
        tot = cs[:, :, -1].ravel()
        tails = (np.cumsum(np.minimum(tot, m)) - 1)[tot > m]
        if self.c1 > self.c0:
            parts.append(self._above())
        return (np.vstack(parts) if len(parts) > 1 else parts[0]), tails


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


class OutOfTime(Exception):
    """a decode ran past its deadline (Packer.run deadline): the caller keeps the best layout it has (time mode)"""


# =========================================================================== P-NEST: cavities and detangling
# Smaller parts may lie in the open cavities of larger ones (bowls, boxes, tubes, frames) only when each of them can be
# taken out of its host after unpacking (USER 2026-10-19, L0): a straight path along which it leaves the host's
# bounding box without coming closer to the host than the pair's gap. The relation is symmetric (the inner part moving
# along d past the host is the host moving along -d past it), so it is a test of every PAIR of parts whose bounding
# boxes overlap (two boxes apart along an axis separate along it). Pairs whose boxes do not overlap separate along
# the axis between them.
#   cavity model (Packer.kernel): closed voids are solid (fill_holes); a cavity behind an opening narrower than
#     Settings.nest_min_cavity_mm counts as closed (seal_cavities); every other open cavity stays free. With
#     nest_cavities off, every region a part encloses along a straight line is closed (line_fill): no part in
#     another's cavity or recess.
#   while placing (Packer._try, _extraction): for every neighbour whose kernel box overlaps the new copy's, the 26
#     lattice directions on the voxel grid (ray_blocked: the copy moved voxel by voxel never meets the neighbour
#     dilated by the pair's gap radius). Free with NEST_MARGIN more voxels beyond packer_spacing 'safe': the path
#     keeps the gap exactly too, no further test; free at the gap radius: swept with FCL (sweep_clear) in check();
#     blocked everywhere: the copy
#     would be trapped (with a small pitch the voxel overlap itself proves that), unless an axis of a turned part
#     frees it in the FCL sweep. Every stage that moves parts (compaction, level merge and snap, cross-section pass,
#     settle) goes through _try / check. The optimizer's coarse decoder does not test the way out (NEST_COARSE): its
#     grid closes too many; every layout it proposes is decoded exactly before it counts.
#   large cavities (CAVITY_PREFER, knapsack 7, USER 2026-12-10): a copy that can lie in an open cavity of a placed
#     host (Packer.cavity_large: what the host encloses along a straight line, open, behind an opening of at least
#     max(nest_min_cavity_mm, CAVITY_MIN_OPENING_MM)) gets a bonus there, snug against the cavity's walls and floor, and
#     its positions there at the tight spacing as candidates beside the usual ones - every position is still confirmed
#     by _try (exact gap, way out); the coarse decoder keeps its own grid's cavities and tests their way out on it.
#   final check (nesting_check, also the audit's test): every pair with overlapping boxes is swept exactly with FCL;
#     a pair that cannot come apart is a broken L0 rule, and so is a set of parts that cannot be taken apart part by
#     part (take_apart: three rings linked as a set, no two of them linked). detangle_ok() is the pair test for two
#     meshes (the layout editor, the audit). summary.nesting lists every copy that lies in a larger part (nest_share).
NEST_MARGIN = 4          # voxels beyond the 'safe' radius (packer_spacing: the voxels alone keep the gap, not the
                         # packer's spacing) after which a voxel path keeps the gap exactly: surface point to
                         # cell centre <= 1.5 pitch on each body (samples p/3 apart, deduped at p/6), path between two
                         # lattice steps >= sqrt(R^2 - 0.75); valid while the meshes sit within 1 voxel of their kernels
NEST_SHARE = 0.5         # a copy is 'nested' in a larger part when this share of its surface lies in the host's convex hull
NEST_EXTRA = 48          # placement: further positions tried per orientation after positions rejected as trapped
NEST_BAN = 3             # ... after this many trapped positions in one neighbour, positions overlapping it are skipped
NEST_STEP = 2 * TESS_TOL # mm: sampled sweep - every sample >= gap + NEST_STEP, so the path in between keeps >= gap
NEST_SAMPLES = 1500      # most samples per swept direction (more: treated as blocked)
NEST_SWEEPS = 12         # most FCL sweeps per pair while placing (more: treated as trapped)
NEST_FACES = 4000        # nest_share: most triangles of a part that are tested (a fixed stride over the faces)
NEST_TIGHT = True        # precise cavities: a copy that fits nowhere at the packer's spacing tries the cavities of the
                         # placed parts at the tight spacing (Packer.tight_r; exact-checked decodes, locked orientations);
                         # a grouped copy always does (beside its family's level), and so does the level merge
NEST_TIGHT_VERIFY = 24   # ... its best positions there (the fallback: all orientations together; a grouped copy: per
                         # orientation) that are checked exactly
                         # ... the tight radius: packer_spacing 'tight', one voxel less than the packer's spacing
NEST_COARSE = False      # the way-out test in the coarse decoder too (Packer._try, exact=False): off - see _try
NEST_PROBES = 256        # ... voxels of the copy that first test whether it can lie in a host's box at all (_room_probe)
NEST_PROBE_ANCHORS = 200000  # ... most anchors for that test (more: the exact correlation right away)

_LFAM = {d: line_family(d)[0] for d in LATTICE_DIRS}                   # lattice direction -> its line family
_LNORM = {d: math.sqrt(abs(d[0]) + abs(d[1]) + abs(d[2])) for d in LATTICE_DIRS}
_LUNIT = {d: np.asarray(d, float) / _LNORM[d] for d in LATTICE_DIRS}


def _exit_length(lo, hi, lo_h, hi_h, d, c):
    """distance along the unit direction d after which the box (lo, hi) is at least c away from the box (lo_h, hi_h)
    along one axis: 0 when it already is, inf when it never gets there"""
    lo, hi, lo_h, hi_h = (np.asarray(x, float) for x in (lo, hi, lo_h, hi_h))
    if float(np.max(np.maximum(lo_h - hi, lo - hi_h))) >= c:
        return 0.0
    s = float("inf")
    for a in range(3):
        if d[a] > 1e-12:
            s = min(s, (hi_h[a] + c - lo[a]) / d[a])
        elif d[a] < -1e-12:
            s = min(s, (hi[a] - lo_h[a] + c) / -d[a])
    return max(0.0, s)


def sweep_clear(bvh, R, tr, lo, hi, obj_h, lo_h, hi_h, d, c):
    """P-NEST, the exact sampled sweep: a body (FCL BVH, rotation R, translation tr, bounds lo / hi) moved along the
    direction d past another one (FCL object obj_h, bounds lo_h / hi_h). Conservative advancement: every sample keeps
    at least c + NEST_STEP (FCL distance) and the next one lies distance - c + NEST_STEP further, so the distance along
    the whole path stays >= c (the distance changes by at most the step); the sweep ends where the body's box is c away
    from the other box along one axis (from there it only grows). Returns (ok, lower bound of the distance along the
    path, path length mm, samples)."""
    d = np.asarray(d, float)
    d = d / max(float(np.linalg.norm(d)), 1e-12)
    tr = np.asarray(tr, float)
    s_end = _exit_length(lo, hi, lo_h, hi_h, d, c)
    if s_end <= 0:
        return True, float("inf"), 0.0, 0
    if not math.isfinite(s_end):
        return False, 0.0, 0.0, 0
    o = fcl.CollisionObject(bvh, fcl.Transform(np.asarray(R, float), tr))
    s, lb, prev, n = 0.0, float("inf"), None, 0
    while True:
        o.setTranslation(tr + s * d)
        dk = float(dist(o, obj_h))
        n += 1
        if dk < c + NEST_STEP - 1e-9:
            return False, dk, s, n
        lb = min(lb, dk if prev is None else 0.5 * (prev[0] + dk - prev[1]))
        if s >= s_end - 1e-9:
            return True, lb, s, n
        if n >= NEST_SAMPLES:
            return False, lb, s, n
        step = min(dk - c + NEST_STEP, s_end - s)
        prev = (dk, step)
        s += step


def _is_lattice(R):
    """a rotation that maps the axes onto axes (its own axes are lattice directions already)"""
    R = np.asarray(R, float)
    return float(np.abs(np.abs(R) - np.round(np.abs(R))).max()) < 1e-6


def frame_dirs(frames):
    """the six axis directions (both signs of every column) of each rotation in frames that is not a lattice rotation:
    a turned part's own axes, along which its openings usually run"""
    out = []
    for F in frames:
        if F is None or _is_lattice(F):
            continue
        F = np.asarray(F, float)
        for k in range(3):
            for s in (1.0, -1.0):
                out.append(s * F[:, k] / max(float(np.linalg.norm(F[:, k])), 1e-12))
    return out


def extraction_dirs(c_mover, c_other, frames=()):
    """unit directions to try for taking a part out of another: the 26 lattice directions and the six axis directions
    of each turned frame (3 x 3 rotation, the columns are the axes: the parts' own axes), those pointing away from the
    other's centre c_other first"""
    L = np.asarray(LATTICE_DIRS, float)
    D = [L / np.linalg.norm(L, axis=1)[:, None]]
    fd = frame_dirs(frames)
    if fd:
        D.append(np.asarray(fd, float))
    D = np.vstack(D)
    keep = [0]
    for k in range(1, len(D)):
        if np.min(np.linalg.norm(D[keep] - D[k], axis=1)) > 1e-6:
            keep.append(k)
    D = D[keep]
    v = np.asarray(c_mover, float) - np.asarray(c_other, float)
    nv = float(np.linalg.norm(v))
    if nv > 1e-9:
        D = D[np.argsort(-(D @ (v / nv)), kind="stable")]
    return D


def _box_overlap(lo1, hi1, lo2, hi2, tol=1e-6):
    return bool(np.all(np.minimum(hi1, hi2) - np.maximum(lo1, lo2) > tol))


def pair_way(bvh_a, R_a, t_a, lo_a, hi_a, obj_b, lo_b, hi_b, c, frames=(), cache=None, limit=None):
    """P-NEST, exact: the first direction (unit vector) along which body a (moving) comes away from body b keeping the
    clearance c (sweep_clear over extraction_dirs, away from b first), as (direction, lower bound of the distance along
    the path, path length) - or None. Boxes that do not overlap: the axis between them. limit: most sweeps."""
    lo_a, hi_a, lo_b, hi_b = (np.asarray(x, float) for x in (lo_a, hi_a, lo_b, hi_b))
    if not _box_overlap(lo_a, hi_a, lo_b, hi_b):
        sep = np.maximum(lo_b - hi_a, lo_a - hi_b)
        a = int(np.argmax(sep))
        d = np.zeros(3)
        d[a] = 1.0 if lo_a[a] >= hi_b[a] else -1.0
        return d, float("inf"), 0.0
    for n, d in enumerate(extraction_dirs((lo_a + hi_a) / 2.0, (lo_b + hi_b) / 2.0, frames)):
        if limit is not None and n >= limit:
            break
        ok, lb, s, _ = sweep_clear(bvh_a, R_a, t_a, lo_a, hi_a, obj_b, lo_b, hi_b, d, c)
        if cache is not None:
            cache[0] += 1
        if ok:
            return d, lb, s
    return None


def detangle_ok(inner_mesh_world, host_mesh_world, clearance, frames=None):
    """P-NEST, the exact test of the final check (contract of knapsack 5): a unit direction [dx, dy, dz] along which
    the inner part, moved in a straight line, leaves the host's bounding box without coming closer than clearance (mm)
    to the host (sweep_clear: every sample at least clearance + NEST_STEP, steps short enough that the path in between
    keeps the clearance), or None when no direction frees it. Meshes in world coordinates (trimesh). Directions: the 26
    lattice directions and the axes of both parts' own frames, away from the host first. frames: the two placements'
    rotations [R_host, R_inner] (3 x 3, the columns are the part axes) - then the directions are exactly those of the
    final check (nesting_check) and of the audit; without them the principal axes of the two meshes stand in for the
    part axes. Bounding boxes that do not overlap: the axis that separates them."""
    lo, hi = np.asarray(inner_mesh_world.bounds, float)
    lo_h, hi_h = np.asarray(host_mesh_world.bounds, float)
    if frames is not None:
        frames = [np.asarray(F, float) for F in frames if F is not None]
    else:
        frames = []
        for m in (host_mesh_world, inner_mesh_world):
            try:
                frames.append(np.asarray(m.principal_inertia_vectors, float).T)
            except Exception:
                pass
    if not _box_overlap(lo, hi, lo_h, hi_h):
        d = pair_way(None, None, None, lo, hi, None, lo_h, hi_h, float(clearance))[0]
        return [float(x) for x in d]
    b_in, b_h = make_bvh(inner_mesh_world), make_bvh(host_mesh_world)
    obj_h = fcl.CollisionObject(b_h, fcl.Transform(np.eye(3), np.zeros(3)))
    w = pair_way(b_in, np.eye(3), np.zeros(3), lo, hi, obj_h, lo_h, hi_h, float(clearance), frames)
    return None if w is None else [round(float(x), 6) for x in w[0]]


def _nest_geom(t):
    """per template (cached on it): the convex hull's planes (A x <= b, part coordinates), its volume, and the
    centres and areas of up to NEST_FACES triangles (a fixed stride over the faces) for nest_share"""
    g = getattr(t, "_nest_geom", None)
    if g is None:
        m = t.mesh
        try:
            h = m.convex_hull
            A = np.asarray(h.face_normals, float)
            b = np.einsum("ij,ij->i", A, np.asarray(h.triangles[:, 0], float))
            hv = float(abs(h.volume))
        except Exception:                                  # degenerate hull: the bounding box
            lo, hi = np.asarray(m.bounds, float)
            A = np.vstack([np.eye(3), -np.eye(3)]); b = np.r_[hi, -lo]
            hv = float(np.prod(np.maximum(hi - lo, 1e-9)))
        F = np.asarray(m.faces)
        idx = np.arange(len(F)) if len(F) <= NEST_FACES else np.linspace(0, len(F) - 1, NEST_FACES).astype(int)
        C = np.asarray(m.triangles_center, float)[idx]
        W = np.asarray(m.area_faces, float)[idx]
        g = t._nest_geom = (A, b, hv, C, W / max(float(W.sum()), 1e-12))
    return g


def nest_share(t_in, R_in, t_tr, t_host, R_host, h_tr, tol=0.5):
    """P-NEST: the share of a copy's surface (area of the triangles whose centres lie inside, NEST_FACES at most) that
    lies inside the convex hull of another part (tol mm inside the planes): >= NEST_SHARE means the copy lies in a
    cavity or recess of that part ('nested')"""
    _, _, _, C, W = _nest_geom(t_in)
    A, b, _, _, _ = _nest_geom(t_host)
    P = (C @ np.asarray(R_in, float).T + np.asarray(t_tr, float) - np.asarray(h_tr, float)) @ np.asarray(R_host, float)
    inside = np.all(P @ A.T <= b + tol, axis=1)
    return float(W[inside].sum())


def hull_volume(t):
    return _nest_geom(t)[2]


def take_apart(idx, nb, vol, lo, hi, frames, free, seq=None, plan=None):
    """P-NEST for a set of parts (L0): the parts taken out one after the other, each with one straight move that keeps
    the gap to every part still there whose bounding box overlaps its own - so three parts locked together as a set
    (three frames linked like Borromean rings: every pair comes apart, the three never do) are caught, which a test of
    the pairs alone cannot see. idx: the parts; nb[i]: the parts whose boxes overlap part i's; vol[i]: its size (the
    smallest part goes first); lo / hi: the boxes; frames[i]: the part's rotation (3 x 3, its own axes); free(i, j, d):
    part i moved along the unit direction d comes away from part j keeping their gap (sweep_clear). The directions of
    part i: extraction_dirs - the 26 lattice directions and the axes of i and of the largest part around it, away from
    them first; with one neighbour exactly the directions of the pair test (pair_way), so a pair alone passes here when it
    passes there. Taking a part out never blocks another, so the greedy order decides. seq: a list that receives
    (part, direction) in the order the parts came out (direction None: nothing around it any more). plan: such a
    sequence of an earlier arrangement in which the planned parts stood as they stand now (the layout editor: the parts
    it did not move, in the order the engine's final check took them out) - a planned part goes first along its own
    direction, which is known to clear the planned parts that came out after it there, so only the other parts around
    it are swept; when the plan is stuck, every part is tried in every direction. Returns the parts left (smallest
    first): empty when the layout comes apart."""
    remaining = {i for i in idx if nb[i]}
    way = {i: np.asarray(d, float) for i, d in (plan or ()) if d is not None and i in remaining}
    pos = {i: n for n, (i, d) in enumerate(plan or ()) if i in way}

    def dirs(i, js):
        c_o = np.mean([(np.asarray(lo[j], float) + np.asarray(hi[j], float)) / 2.0 for j in js], axis=0)
        big = max(js, key=lambda j: (vol[j], -j))
        return extraction_dirs((np.asarray(lo[i], float) + np.asarray(hi[i], float)) / 2.0, c_o, [frames[big], frames[i]])

    def out(i, d):
        remaining.discard(i)
        if seq is not None:
            seq.append((i, d))

    while remaining:
        moved = False
        for s in sorted((k for k in remaining if k in pos), key=lambda k: pos[k]):
            if all(free(s, j, way[s]) for j in nb[s] if j in remaining and not (j in pos and pos[j] > pos[s])):
                out(s, way[s])
                moved = True
                break
        if moved:
            continue
        for i in sorted(remaining, key=lambda k: (vol[k], k)):
            if i in pos:
                continue
            js = [j for j in nb[i] if j in remaining]
            d_ok = next((d for d in dirs(i, js) if all(free(i, j, d) for j in js)), None) if js else None
            if js and d_ok is None:
                continue
            out(i, d_ok)
            moved = True
            if pos:                                  # back to the plan
                break
        if not moved:
            if not pos:
                break
            pos = {}                                 # the plan is stuck: every part, every direction
    return sorted(remaining, key=lambda k: (vol[k], k))


def nesting_check(placed, log=None, order=True):
    """P-NEST, the exact final check of a layout (L0): every pair of parts whose bounding boxes overlap must come apart
    along a straight path that keeps the pair's gap requirement (pair_way: sweep_clear, the 26 lattice directions and
    the axes of both parts; the smaller part moves), and the whole layout must come apart part by part, one straight
    move each (take_apart: parts locked together as a set). Returns dict(nested = the rows of summary.nesting: every
    copy with NEST_SHARE of its surface inside the convex hull of a larger part, with its host (the smallest such part),
    the direction it comes out of the host, the lower bound of the distance along the path, the requirement and the
    path length; pairs (boxes that overlap), trapped ([(copy, host)] pairs that cannot come apart: L0 broken), order_ok
    (the layout comes apart part by part), stuck (the parts that do not: locked together as a set, or trapped - L0
    broken too), ok (no part trapped or stuck), order ([name, direction] in the order the parts came out: the layout
    editor's plan), sweeps, runtime_s). order=False skips the set test (the pairs only)."""
    t0 = time.time()
    n = len(placed)
    lo = [np.asarray(p.lo, float) for p in placed]
    hi = [np.asarray(p.hi, float) for p in placed]
    vol = [hull_volume(p.template) for p in placed]
    for p in placed:
        if p.template.bvh is None:
            p.template.bvh = make_bvh(p.template.mesh)
        if p.obj is None:
            p.obj = fcl.CollisionObject(p.template.bvh, fcl.Transform(np.asarray(p.R, float), np.asarray(p.t, float)))
    gap = [float(getattr(p, "gap_req", 0.0) or 0.0) for p in placed]
    nb = [[] for _ in range(n)]
    pairs = []
    for i in range(n):
        for j in range(i + 1, n):
            if _box_overlap(lo[i], hi[i], lo[j], hi[j]):
                nb[i].append(j); nb[j].append(i); pairs.append((i, j))
    cnt = [0]
    memo = {}

    def sweep(i, j, d):
        key = (i, j, tuple(np.round(d, 6)))
        if key not in memo:
            p, q = placed[i], placed[j]
            memo[key] = sweep_clear(p.template.bvh, p.R, p.t, lo[i], hi[i], q.obj, lo[j], hi[j], d, max(gap[i], gap[j]))
            cnt[0] += 1
        return memo[key]

    def way(g, h):
        for d in extraction_dirs((lo[g] + hi[g]) / 2.0, (lo[h] + hi[h]) / 2.0, [placed[h].R, placed[g].R]):
            ok, lb, s, _ = sweep(g, h, d)
            if ok:
                return d, lb, s
        return None

    ways, trapped = {}, []
    for i, j in pairs:
        g, h = (i, j) if (vol[i], i) <= (vol[j], j) else (j, i)
        w = way(g, h)
        if w is None:
            trapped.append((g, h))
        else:
            ways[(g, h)] = w
    stuck, seq = [], []
    if order:                                           # the layout taken apart part by part (sets locked together)
        stuck = take_apart(range(n), nb, vol, lo, hi, [placed[i].R for i in range(n)],
                           lambda i, j, d: sweep(i, j, d)[0], seq=seq)
    nested = []
    for g in range(n):
        hosts = []
        for h in nb[g]:
            if vol[h] <= vol[g]:
                continue
            p, q = placed[g], placed[h]
            if nest_share(p.template, p.R, p.t, q.template, q.R, q.t) >= NEST_SHARE:
                hosts.append(h)
        if not hosts:
            continue
        h = min(hosts, key=lambda k: (vol[k], k))
        w = ways.get((g, h))
        row = dict(copy=placed[g].name, host=placed[h].name, direction=None, clearance_mm=None,
                   required_mm=round(max(gap[g], gap[h]), 2), path_mm=None)
        if w is not None:
            d, lb, s = w
            row.update(direction=[round(float(x), 4) for x in d],
                       clearance_mm=round(float(lb), 2) if math.isfinite(lb) else None, path_mm=round(float(s), 1))
        nested.append(row)
    res = dict(nested=nested, pairs=len(pairs), trapped=[(placed[g].name, placed[h].name) for g, h in trapped],
               order_ok=not stuck, stuck=[placed[i].name for i in stuck], ok=not trapped and not stuck,
               order=[[placed[i].name, None if d is None else [round(float(x), 6) for x in d]] for i, d in seq],
               sweeps=cnt[0],
               runtime_s=round(time.time() - t0, 2))
    if log:
        log(f"  detangling: {len(pairs)} pairs of overlapping boxes, {len(nested)} nested copies, {cnt[0]} sweeps in "
            f"{res['runtime_s']} s" + (" - cannot come apart: " + ", ".join(f"{a} / {b}" for a, b in res["trapped"])
                                       if trapped else "")
            + ("" if not stuck else f" - cannot be taken apart part by part: {', '.join(res['stuck'])}"))
    return res


# =========================================================================== job context and holistic objective
from knapsack_rules import CAGE_SRC, v7_order   # v7: CAGE_SRC lives in the rule book; the v7 turn order (E8)
CS_DZ = 1.0          # mm, resolution of the build profile (≈ 12 MJF layers)
CS_FINE = 0.25       # mm, resolution of the per-part profile
BAND_MM = 15.0       # P-EDGE: soft border band of the bed (K15: 10 mm hard limit, band to ~15 mm)
TALL_MM = 100.0      # P-CENTER: "tall in Z" in the Balanced profile (HP56 p14-15)
ALIGN_MM = 3.0       # P-NOARRAY: centres of grouped copies closer than this in x or y are "aligned" (HP56 p17)
HOMOG_GRID = (4, 3)  # P-HOMOG: XY cells of the usable floor (X x Y)
HOMOG_Y = 1.5        # P-HOMOG: variation along Y counts 1.5x (HP56 p5: more noticeable in Y)
# thermal quality of the fused-area profile (jump_terms). HP56 p5 / p6 Fig 2 ask for a homogeneous fused area over
# the height and no large changes of the cross-section, without numbers: these limits are knapsack defaults.
JUMP_5MM = 0.25      # default of Settings.jump_5mm: largest relative change of the fused area within 5 mm
PEAK_X = 1.5         # default of Settings.peak_x: a slice above 1.5 x the reference area is a peak
PEAK_W = 0.25        # weight of the squared peak excess (per mm) in the jump cost
REL_FLOOR = 1.0      # jumps are relative to max(area before, area after, REL_FLOOR x the reference area): a change
                     # counts as it looks on the fused-area chart, not relative to a small area
ONSET_MM = 3.0       # the start and the end of the build ...
ONSET_X = 1.0        # ... should not carry more than the reference area (start and finish small, HP56 p6, HP17)
ONSET_W = 0.25
LOW_TIE = 0.5        # every part: tiny tie-break towards low (volume-weighted mean height, 0..1)
DENSE_ARRAY_W = 1.0                # P-NOARRAY: cost of two copies of a dense part lined up as neighbours (same pose; a
#                                    turned copy half), in the greedy placement and in J's group term (HP56 p15)
FLOOR_LONG = 10.0                  # P-LOW / U-CRIT: cost of the bottom of a thin & long or a critical part per FLOOR_REF
FLOOR_REF = 100.0                  # mm above the floor (HP56 p18 'bottom of the bucket'; U-CRIT 'as low as possible'): per
#                                    100 mm, not per box height - in a build of a third of the box the pull keeps its weight
FLOOR_LONG_OUT = 30.0              # ... of a thin & long part above LONG_BAND: off the bottom of the bucket (HP56 p18)
LONG_BAND = 15.0                   # mm: thin & long parts lie free of cost up to this far above the floor clearance - room
#                                    for a staircase (USER 2026-12-02); a critical part has no band
STAGGER_MM = 2.5                   # mm: two thin & long parts whose bottoms are closer than this start on the same layers
STAGGER_W = 1.0                    # cost of such a pair (J: per thin & long copy; placement: per placed copy it meets), so
#                                    they start one above the other - a staircase - and the build's area per layer ramps
# weights of the terms of J (DESIGN_v3 3.4). knapsack_optimizer.OBJECTIVE_DOC documents them for the rule-weights page.
# J is tiered by the rule hierarchy (knapsack_rules.LEVELS): J = J0 + J1 + Js (objective())
#   J0  OBJ_W unplaced per part that did not fit (L0: fitting every requested part)
#   J1  the discrete units of the user's per-part requirements (L1, L1_UNIT): every base level of a grouped family
#       beyond the levels it needs (level_quota) 500, every grouped copy outside the family's majority up axis
#       (family_ref) 200, every copy in a relaxed orientation (not in_lock, the orientation lock D5) 200 + RELAX_J x
#       its penalty above the lock
#   Js  SOFT_CAP x r / (SOFT_CAP + r), r = the sum of every continuous term (height, quality q x penalty, jumps,
#       homog, center, low and the soft group terms GROUP_W), with the learned multipliers applied inside r
# Js < SOFT_CAP < min(L1_UNIT) <= max(L1_UNIT) < OBJ_W unplaced: no continuous term (L2 .. L5, at any learned
# multiplier) can pay for an L1 unit, and no single L1 unit for a part. Js rises strictly with r, so every trade-off
# between continuous terms is the one of their plain sum. Every selection of a layout compares (unplaced copies, J),
# so fitting comes first even where several L1 units add up to more than a part.
OBJ_W = dict(unplaced=1000.0, height=100.0, quality=1.0, jumps=20.0, homog=5.0, center=2.0, low=2.0, group=2.0)
SOFT_CAP = 150.0                    # Js < SOFT_CAP, whatever the continuous terms and the learned multipliers
L1_UNIT = dict(level=500.0, orient=200.0, relaxed=200.0)     # J1 units (see above)
# the continuous group terms (x OBJ_W group, inside r): spread around the family centre, copies above a level's grid
# quota (the quota is conservative: a level holding more copies means fewer levels), uneven numbers of copies per
# level, centres on common x / y lines, stacked copies without XY offset
GROUP_W = dict(spread=1.0, over=100.0, balance=0.5, align=0.25, stack=0.5)
LEVEL_TOL = 1.0                     # mm: grouped copies whose bottoms differ by less share one level (plane)
STAGGER_MAX = 50.0                  # mm: the largest stagger band (Settings.group_stagger) taken
GROUP_SPLIT = False                 # True: split grouped families into levels of a similar number of copies so that
                                    # no level makes a fused-area peak (HP56 p17 Fig 13: 10 plates, 2 per level).
                                    # Off: grouping is an explicit part requirement (L1) and outranks the thermal
                                    # profile (L4) - grouped copies share one plane while it has room (USER 2026-10-17)
LEVEL_FILL = 1.0                    # GROUP_SPLIT: one level's largest cross-sections may reach LEVEL_FILL x peak_x x A_ref


@dataclass
class JobContext:
    """What every stage of a job needs besides the settings: scarcity (P-FLOOR, DESIGN 3.3) and the rule classes of
    each part (cached by template name). Plain data, so it can be sent to the optimizer's worker processes."""
    settings: Settings
    sc: float = 1.0                   # scarcity: 0 = relaxed ... 1 = scarce
    s: float = 1.0                    # H_min / H_usable (1 if the pre-pack left parts out)
    H_min: float = 0.0                # mm above the floor clearance needed by a compact pre-pack
    pre_unplaced: int = 0
    floor_weight: float = 6.0         # effective weight of growing the build (floor_mode x scarcity)
    allowance: float = 0.0            # mm the cross-section optimizer may add to the height
    A_ref: float = 0.0                # mm² per mm: the parts' volume over the compact height (jump_terms reference)
    sc_h: float = None                # the height's scarcity (sch): sc, or more when the build is below the density
                                      # target even at its compact height (USER 2026-12-07)
    A_pk: float = 0.0                 # mm² per mm: peaks / start / finish reference floor (the density target's middle)
    effort: tuple = (1.0, 1.0, 1.0)   # (size, need, effort) of job_effort: the automatic budgets scale with it
    classes: dict = field(default_factory=dict)

    @staticmethod
    def default(settings):
        """no pre-pack (cage, v2 callers): treat the volume as scarce, i.e. pack compactly"""
        s = settings
        fw = 0.0 if s.floor_mode == "off" else float(s.floor_weight)
        return JobContext(s, floor_weight=fw, allowance=float(s.cs_extra_height or 0))

    @property
    def H_usable(self):
        s = self.settings
        return max(1.0, float(s.box[2]) - s.wall_z - s.wall_top)

    @property
    def H_cap(self):
        """mm above the floor clearance a relaxed build may use: the compact height + the allowance (DESIGN 3.3:
        'a bit more height to protect part quality'); above it the height costs as much as in a scarce build"""
        return self.H_min + self.allowance if self.H_min > 0 else float("inf")

    @property
    def L1(self):
        """jump limit within 1 mm: Settings.jump_1mm, +0.10 in the Fast profile (knapsack defaults, K24)"""
        return float(self.settings.jump_1mm) + (0.10 if self.settings.print_profile == "fast" else 0.0)

    @property
    def jt_kw(self):
        """the job's jump_terms limits besides L1"""
        return dict(A_ref=self.A_ref, L5=float(self.settings.jump_5mm), PX=float(self.settings.peak_x),
                    A_pk=float(self.A_pk or 0.0) or None)

    @property
    def sch(self):
        """the scarcity the height terms read: the volume's (sc), or more for a build below the density target"""
        return self.sc if self.sc_h is None else max(float(self.sc), float(self.sc_h))

    @property
    def nz(self):
        return int(math.ceil(float(self.settings.box[2]) / CS_DZ))

    def gravity(self, t):
        """weight of 'low' in the placement score: P-LOW parts keep it, the others only when the volume is scarce"""
        return 1.0 if self.part(t)["low"] else max(self.sch, 0.05)

    def part(self, t):
        c = self.classes.get(t.name)
        if c is None:
            s, info = self.settings, t.info or {}
            sh = part_shares(t, s)
            crit = bool((t.rules or {}).get("critical"))
            dense = bool(info.get("dense")) and s.material != "PA12FR"                     # K11
            pull = 3.0 if crit else (1.0 if (info.get("warp_prone") or dense or info.get("thin_share", 0) >= 0.05) else 0.0)
            if info.get("volume_cm3"):
                vol = 1000.0 * float(info["volume_cm3"])
            else:
                vol = float(t.mesh.convex_hull.volume) if len(t.mesh.faces) else 1.0
            c = dict(q=part_quality(t, s), prio={k: float(v) for k, v in part_weights(t, s).items() if not k.startswith("_")},
                     low=bool(info.get("warp_prone") or crit or sh["accuracy"] >= 0.5),       # P-LOW
                     plate=bool(info.get("plate")), pull=pull, crit=crit, vol=max(vol, 1e-6),
                     grouped=part_grouping(t, s) == "grouped" and t.source != CAGE_SRC,
                     long_warp=bool(info.get("long_thin") or (info.get("plate") and info.get("big"))),
                     floor=bool(info.get("long_thin") or crit),                        # P-LOW / U-CRIT: low
                     long=bool(info.get("long_thin")) and not crit,                   # P-LOW: a staircase near the floor
                     dense=dense,                                                      # P-NOARRAY: not in arrays
                     count=int(info.get("cage_contents") or 1))
            self.classes[t.name] = c
        return c

    def pull(self, t, i):
        """P-CENTER multiplier of orientation i: the part's class, or tall in Z in the Balanced profile"""
        c = self.part(t)["pull"]
        if c < 1.0 and self.settings.print_profile == "balanced" and t.orients is not None:
            lo, hi = orient_ext(t, i)
            ext = hi - lo
            if ext[2] > TALL_MM and ext[2] > max(ext[0], ext[1]):
                c = 1.0
        return c


def orient_ext(t, i):
    """(min, max) of the part's vertices in orientation i (relative to the rotation, before translation)"""
    e = t.ext.get(i)
    if e is None:
        hv = t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices
        V = np.asarray(hv, float) @ t.orients[i].T
        e = t.ext[i] = (V.min(0), V.max(0))
    return e


def orient_profile(t, i):
    """fused-area profile (mm² per CS_FINE from the part's bottom) of orientation i. It only depends on the z row
    of the rotation, so Z spins share one profile."""
    p = t.profiles.get(i)
    if p is None:
        key = ("z",) + tuple(np.round(t.orients[i][2], 4).tolist())
        p = t.profiles.get(key)
        if p is None:
            p = t.profiles[key] = area_profile(t.mesh, t.orients[i], CS_FINE)
        t.profiles[i] = p
    return p


def profile_at(prof, zb, nz):
    """part profile (CS_FINE steps from its bottom) sampled on the build grid (CS_DZ slices), part bottom at zb"""
    zs = (np.arange(nz) + 0.5) * CS_DZ - zb
    j = np.floor(zs / CS_FINE).astype(int)
    ok = (j >= 0) & (j < len(prof))
    out = np.zeros(nz)
    out[ok] = prof[j[ok]]
    return out


def build_profile(placed, nz):
    """fused area of the build per CS_DZ slice (mm²)"""
    A = np.zeros(nz)
    for p in placed:
        A += profile_at(orient_profile(p.template, p.orient_index), float(p.lo[2]), nz)
    return A


def jump_terms(A, L1=0.40, A_ref=None, L5=JUMP_5MM, PX=PEAK_X, A_pk=None):
    """P-JUMPS / P-HOMOG in Z (HP56 p5, p6 Fig 2: homogeneous fused area over the height, no large changes of the
    cross-section): the thermal quality of the build's fused-area profile A (mm² per CS_DZ slice).
      * jumps: relative change within 1 mm and within 5 mm inside the build,
            rel_k(z) = |A(z+k) - A(z)| / max(A(z), A(z+k), REL_FLOOR * A_ref),
        over the limits L1 (per 1 mm) and L5 (per 5 mm) - knapsack defaults, HP gives no number;
      * peaks: slices with more than PX x the reference area (many big cross-sections in the same layers);
      * onset / finish: the first / last ONSET_MM of the build carrying more than ONSET_X x the reference area
        (start and finish small, HP56 p6 Fig 2c, HP17);
      * gaps: more than 5 mm of near-zero area between parts.
    A_ref is the reference area per slice: the parts' volume over the compact height of the pre-pack (the same for
    every layout of a job), else the mean of the profile. Peaks, onset and finish are measured against
    max(A_ref, A_pk): A_pk is the area per slice at the middle of the owner's density target (SPREAD; USER 2026-12-07:
    "a good cross-section isn't about the lowest possible fused area but the most continuous z-diagram without
    jumps") - a sparse build is not pushed up to make its layers smaller than a layer of a normally filled build; the
    jumps (continuity) stay relative to A_ref.
    cost = sum(max(0, rel1 - L1)^2) + sum(max(0, rel5 - L5)^2) + PEAK_W x peak + ONSET_W x (onset + finish) + gaps.
    The windows that reach into the empty powder below / above the build (taper windows, in1 / in5 = False) are no
    jumps: the onset term judges the start instead. worst_in = largest interior violation, peak_max = largest
    A / A_ref (the 'never raise' guards of the cross-section pass); worst_end is kept for the taper windows."""
    A = np.asarray(A, float)
    nzs = np.flatnonzero(A > 1e-6)
    if not len(nzs):                                  # no fused area (zero-volume parts): every key, all zero
        e = np.zeros(0)
        return dict(cost=0.0, rss=0.0, jumps=0.0, peak=0.0, onset=0.0, finish=0.0, peak_max=0.0, onset_max=0.0,
                    finish_max=0.0, L5=L5, PX=PX, worst=0.0, worst_in=0.0, worst_end=0.0, max1=0.0, max5=0.0, max1_in=0.0,
                    max5_in=0.0, r1=e, r5=e, in1=e.astype(bool), in5=e.astype(bool), gaps=[], z0=0, n=0, L1=L1,
                    A_ref=float(A_ref) if A_ref else 0.0, A_pk=max(float(A_ref or 0.0), float(A_pk or 0.0)))
    z0, z1 = int(nzs[0]), int(nzs[-1]) + 1
    a = A[z0:z1]
    m = float(A_ref) if A_ref else float(a.mean())
    m_pk = max(m, float(A_pk)) if A_pk else m

    def rel(k):
        p = np.r_[np.zeros(k), a, np.zeros(k)]
        x0, x1 = p[:-k], p[k:]
        return np.abs(x1 - x0) / np.maximum(np.maximum(x0, x1), REL_FLOOR * m)
    r1, r5 = rel(1), rel(5)
    v1, v5 = np.maximum(r1 - L1, 0.0), np.maximum(r5 - L5, 0.0)
    n = len(a)
    in1, in5 = np.zeros(len(r1), bool), np.zeros(len(r5), bool)       # window j compares a[j - k] and a[j]
    in1[1:n] = True
    in5[5:n] = True
    mx = lambda x, m: float(x[m].max()) if m.any() else 0.0
    low = np.r_[False, a < 0.02 * m, False]
    d = np.diff(low.astype(int))
    starts, ends = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
    gaps = [(z0 + int(s0), int(e0 - s0)) for s0, e0 in zip(starts, ends) if (e0 - s0) * CS_DZ > 5.0]
    ratio = a / max(m_pk, 1e-9)
    peak = float((np.maximum(ratio - PX, 0.0) ** 2).sum() * CS_DZ)
    k_on = max(1, int(round(ONSET_MM / CS_DZ)))
    onset = float((np.maximum(ratio[:k_on] - ONSET_X, 0.0) ** 2).sum() * CS_DZ)
    finish = float((np.maximum(ratio[-k_on:] - ONSET_X, 0.0) ** 2).sum() * CS_DZ)
    vi1, vi5 = v1[in1], v5[in5]
    cost = float((vi1 * vi1).sum() + (vi5 * vi5).sum() + PEAK_W * peak + ONSET_W * (onset + finish) + len(gaps))
    return dict(cost=cost, rss=float(np.sqrt((r1[in1] ** 2).sum())), jumps=float((vi1 * vi1).sum() + (vi5 * vi5).sum()),
                peak=peak, onset=onset, finish=finish, peak_max=float(ratio.max()), onset_max=float(ratio[:k_on].max()),
                finish_max=float(ratio[-k_on:].max()), L5=L5, PX=PX,
                worst=float(max(v1.max(), v5.max())), worst_in=max(mx(v1, in1), mx(v5, in5)),
                worst_end=max(mx(v1, ~in1), mx(v5, ~in5)), max1=float(r1.max()), max5=float(r5.max()),
                max1_in=mx(r1, in1), max5_in=mx(r5, in5), r1=r1, r5=r5, in1=in1, in5=in5, gaps=gaps, z0=z0, n=n, L1=L1,
                A_ref=m, A_pk=m_pk)


def jumps_summary(A, L1, A_ref=None, L5=JUMP_5MM, PX=PEAK_X, A_pk=None):
    """summary key 'jumps': the limits of jump_terms and every run of slices that breaks them - kind '1mm' / '5mm'
    (interior jumps), 'peak' (more than PX x the reference area), 'onset' / 'finish' (the first / last ONSET_MM above
    ONSET_X x the reference area), 'gap'. Runs of windows that reach into the empty powder below or above the build are kind 'taper'
    (window '1mm' / '5mm') and no violation: the onset run judges the start. ok and max_rel_*_interior describe the
    interior; max_rel_1mm / 5mm include the taper windows, as before."""
    jt = jump_terms(A, L1, A_ref, L5, PX, A_pk)
    viol = []
    zlo, zhi = jt["z0"] * CS_DZ, (jt["z0"] + jt["n"]) * CS_DZ
    for kind, r, k, lim, inner in (("1mm", jt["r1"], 1, L1, jt["in1"]), ("5mm", jt["r5"], 5, L5, jt["in5"])):
        for tag, sel in ((kind, inner), ("taper", ~inner)):
            bad = np.r_[False, (r > lim + 1e-9) & sel, False]
            d = np.diff(bad.astype(int))
            for s0, e0 in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
                j = s0 + int(np.argmax(r[s0:e0]))
                z = (jt["z0"] + j - k / 2.0) * CS_DZ              # centre of the worst window of the run, in the build
                v = dict(z_mm=round(float(np.clip(z, zlo, zhi)), 1), kind=tag, value=round(float(r[j]), 3), limit=lim,
                         length_mm=round((e0 - s0) * CS_DZ, 1))
                if tag == "taper":
                    v["window"] = kind
                viol.append(v)
    for z, n in jt["gaps"]:
        viol.append(dict(z_mm=round(z * CS_DZ, 1), kind="gap", value=round(n * CS_DZ, 1), limit=5.0, length_mm=round(n * CS_DZ, 1)))
    if jt["n"]:
        a = np.asarray(A, float)[jt["z0"]:jt["z0"] + jt["n"]] / max(jt["A_pk"], 1e-9)   # peaks, start, finish
        k_on = max(1, int(round(ONSET_MM / CS_DZ)))
        end = np.zeros(len(a), bool)
        end[-k_on:] = a[-k_on:] > ONSET_X + 1e-9
        for kind, sel, lim in (("peak", a > PX + 1e-9, PX),
                               ("onset", np.r_[a[:k_on] > ONSET_X + 1e-9, np.zeros(max(0, len(a) - k_on), bool)], ONSET_X),
                               ("finish", end, ONSET_X)):
            d = np.diff(np.r_[False, sel, False].astype(int))
            for s0, e0 in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
                j = s0 + int(np.argmax(a[s0:e0]))
                viol.append(dict(z_mm=round((jt["z0"] + j + 0.5) * CS_DZ, 1), kind=kind, value=round(float(a[j]), 3),
                                 limit=lim, length_mm=round((e0 - s0) * CS_DZ, 1)))
    viol.sort(key=lambda v: v["z_mm"])
    return dict(limit_1mm=L1, limit_5mm=L5, limit_peak=PX, limit_onset=ONSET_X, limit_finish=ONSET_X,
                area_ref_cm2=round(jt.get("A_ref", 0.0) / 100.0, 2) if jt["n"] else None,
                area_peak_cm2=round(jt.get("A_pk", 0.0) / 100.0, 2) if jt["n"] else None,
                max_rel_1mm=round(jt["max1"], 3), max_rel_5mm=round(jt["max5"], 3),
                max_rel_1mm_interior=round(jt["max1_in"], 3), max_rel_5mm_interior=round(jt["max5_in"], 3),
                peak_max=round(jt.get("peak_max", 0.0), 3), onset_max=round(jt.get("onset_max", 0.0), 3),
                finish_max=round(jt.get("finish_max", 0.0), 3),
                cost=round(jt["cost"], 4), violations=viol, ok=not any(v["kind"] != "taper" for v in viol))


def jump_cost_rows(X, L1=0.40, A_ref=None, L5=JUMP_5MM, PX=PEAK_X, A_pk=None, top=None):
    """jump_terms(row, ...)['cost'] of every row of X (profiles on the build's CS_DZ grid), vectorised: the same
    windows, peaks, start / finish and gaps (test_research_place checks the equality). top (slice index, optional):
    the hull is held open up to top - windows into the empty slices below it count as jumps and the finish is judged
    there (the decoder's expected build top H_ref: empty layers below it will be filled; a forced proxy while the
    final top is unknown); gaps stay those of the profile's own hull. Research item 2b (sparrow's pattern: a
    cheap proxy for many candidates, the exact measure for the few best)."""
    X = np.atleast_2d(np.asarray(X, float))
    n, Z = X.shape
    nzm = X > 1e-6
    has = nzm.any(1)
    z0 = np.where(has, nzm.argmax(1), 0)
    z1 = np.where(has, Z - nzm[:, ::-1].argmax(1), 0)
    zz = np.arange(Z)[None, :]
    hull = (zz >= z0[:, None]) & (zz < z1[:, None])
    if A_ref:
        m = np.full(n, float(A_ref))
    else:
        m = (X * hull).sum(1) / np.maximum(z1 - z0, 1)
    m = np.maximum(m, 1e-12)
    m_pk = np.maximum(m, float(A_pk)) if A_pk else m
    e1 = np.maximum(z1, int(top)) if top is not None else z1
    cost = np.zeros(n)
    for k, lim in ((1, L1), (5, L5)):
        if Z <= k:
            continue
        x0, x1 = X[:, :-k], X[:, k:]
        r = np.abs(x1 - x0) / np.maximum(np.maximum(x0, x1), REL_FLOOR * m[:, None])
        zw = zz[:, k:]                                           # window (z - k, z), interior: both ends in the hull
        v = np.maximum(r - lim, 0.0) * ((zw - k >= z0[:, None]) & (zw < e1[:, None]))
        cost += (v * v).sum(1)
    ratio = X / np.maximum(m_pk, 1e-9)[:, None]
    cost += PEAK_W * (np.maximum(ratio - PX, 0.0) ** 2 * hull).sum(1) * CS_DZ
    k_on = max(1, int(round(ONSET_MM / CS_DZ)))
    ends = (hull & (zz < z0[:, None] + k_on)).astype(float) + \
        ((zz >= z0[:, None]) & (zz < e1[:, None]) & (zz >= e1[:, None] - k_on))
    cost += ONSET_W * (np.maximum(ratio - ONSET_X, 0.0) ** 2 * ends).sum(1) * CS_DZ
    low = (X < 0.02 * m[:, None]) & hull                         # gaps: > 5 mm of near-zero area inside the hull
    d = np.diff(np.pad(low, ((0, 0), (1, 1))).astype(np.int8), axis=1)
    rs, cs = np.nonzero(d == 1)
    _, ce = np.nonzero(d == -1)
    long_ = (ce - cs) * CS_DZ > 5.0
    cost += np.bincount(rs[long_], minlength=n)
    cost[~has] = 0.0
    return cost


class ProfileCost:
    """P-JUMPS while placing and moving (research items 2 and 4): the change of the build's fused-area profile
    cost when a copy's area profile is added to it (or taken out of it) at a bottom z. One model for the decoder
    (Packer.run) and the compaction, pulled out of Packer.run's thermal() closure (6.3).
      layer model (ProfileCost.layers): the build's fused area per voxel layer (Packer.layer_area units), windows of 1
        and k5 layers (about 1 mm / 5 mm), peaks and the start / end against the density target's reference area; below
        the expected build top `end` every window counts (empty layers there will be filled), above it a window into
        empty powder is the build's end, not a jump - sweep() gives the change for every bottom layer at once
      J model (ProfileCost.j): the build's 1 mm profile (build_profile) and J's own cost, jump_terms exactly
        (jump_cost_rows), optionally with the hull held open up to an expected top (top_mm) - change() / rows()
    peak_w / onset_w: J's PEAK_W / ONSET_W (DEC_J_WEIGHTS; 6.3's decoder weighed them 1, 4x J's)."""

    def __init__(self, kind, **kw):
        self.kind = kind
        self.__dict__.update(kw)

    @classmethod
    def layers(cls, ctx, pitch, floor, end, Z, j_weights=None, settings=None):
        """the decoder's layer model on a grid of pitch (mm) with Z layers: floor = first layer above the floor
        clearance, end = the expected build top (layers, float); settings: the limits' source (default ctx's)"""
        jw = DEC_J_WEIGHTS if j_weights is None else j_weights
        s = settings or ctx.settings
        ref = float(ctx.A_ref) / pitch ** 2 if ctx.A_ref else 0.0
        return cls("layers", pitch=float(pitch), ref=ref,
                   ref_pk=max(ref, float(ctx.A_pk or 0.0) / pitch ** 2) if ref else 0.0,
                   k_on=max(1, int(round(ONSET_MM / pitch))), k5=max(2, int(round(5.0 / pitch))), floor=int(floor),
                   end=float(end), Z=int(Z), L1=float(ctx.L1), L5=float(s.jump_5mm), PX=float(s.peak_x),
                   peak_w=PEAK_W if jw else 1.0, onset_w=ONSET_W if jw else 1.0)

    @classmethod
    def j(cls, ctx, top_mm=None):
        """J's model: the build profile per CS_DZ (ctx.nz slices), the job's limits (ctx.L1, ctx.jt_kw)"""
        return cls("j", nz=int(ctx.nz), L1=float(ctx.L1), kw=dict(ctx.jt_kw),
                   top=None if top_mm is None else int(math.ceil(float(top_mm) / CS_DZ - 1e-9)))

    @property
    def active(self):
        return self.kind == "j" or self.ref > 0

    # ---- layer model
    def _f(self, x, idx):
        """peaks everywhere, and the start (first k_on layers above the floor) and the end (from the expected top on)
        against the reference area - a big flat part is no cheaper on top of the build"""
        ends = ((idx >= self.floor) & (idx < self.floor + self.k_on)) | (idx >= self.end - self.k_on)
        return (self.peak_w * np.maximum(x / self.ref_pk - self.PX, 0.0) ** 2
                + ends * (self.onset_w * np.maximum(x / self.ref_pk - ONSET_X, 0.0) ** 2))

    def _jc(self, x, idx, k, lim):
        """windows of k layers, as jump_terms' 1 mm / 5 mm"""
        x0, x1, e = x[:, :-k], x[:, k:], idx[:, k:]
        r = np.abs(x1 - x0) / np.maximum(np.maximum(x0, x1), REL_FLOOR * self.ref)
        return (np.maximum(r - lim, 0.0) ** 2 * (((x0 > 1e-6) & (x1 > 1e-6)) | (e < self.end)) * (e > self.floor)).sum(1)

    def _window(self, base, add, zs):
        """the cost change of adding profile add (sign included) with its bottom at each layer of zs"""
        L, k5 = len(add), self.k5
        idx = np.asarray(zs, int)[:, None] + np.arange(-k5, L + k5)[None, :]
        b = np.where(idx >= 0, np.r_[base, np.zeros(L + k5)][np.maximum(idx, 0)], 0.0)
        new = b + np.r_[np.zeros(k5), add, np.zeros(k5)][None, :]
        return ((self._f(new, idx) - self._f(b, idx)).sum(1) * self.pitch + self._jc(new, idx, 1, self.L1)
                - self._jc(b, idx, 1, self.L1) + self._jc(new, idx, k5, self.L5) - self._jc(b, idx, k5, self.L5))

    def sweep(self, base, prof):
        """layer model: the increase of the cost for every bottom layer z in [0, Z) of a part with layer areas prof
        (6.3's thermal(); with peak_w = onset_w = 1 the very same numbers)"""
        return self._window(base, prof, np.arange(self.Z))

    # ---- both models
    def change(self, base, prof, z, sign=1.0):
        """the cost change of adding (sign +1) or removing (sign -1, base holding the copy) a copy at bottom z: layer
        model - prof its layer areas, z its bottom layer(s); J model - prof its CS_FINE area profile (orient_profile),
        z its bottom(s) in mm. z scalar: a float, else an array"""
        zs = np.atleast_1d(z)
        if self.kind == "layers":
            out = self._window(np.asarray(base, float), sign * np.asarray(prof, float), zs)
        else:
            P = np.stack([profile_at(prof, float(zb), self.nz) for zb in zs])
            out = self.rows(base, sign * P)
        return float(out[0]) if np.ndim(z) == 0 else out

    def cost(self, A):
        """J model: the cost of the profile(s) A (jump_terms' cost, with the hull held open up to top)"""
        return jump_cost_rows(np.maximum(np.atleast_2d(A), 0.0), self.L1, top=self.top, **self.kw)

    def rows(self, base, P, base_cost=None):
        """J model: the cost change of each added (or, negative, removed) full-length profile row of P (base_cost: the
        cost of base, when the caller keeps it)"""
        base = np.asarray(base, float)
        c0 = float(self.cost(base)[0]) if base_cost is None else float(base_cost)
        return self.cost(base[None, :] + np.atleast_2d(P)) - c0


def _colmap(p, vol):
    """(volume per XY column, column centres x, column centres y) of a placed part, from its voxel kernel; a part
    without a kernel spreads its volume evenly over its bounding box"""
    t = p.template
    c = t.kernels.get(("col", p.orient_index))
    if c is None:
        xs = np.linspace(p.lo[0], p.hi[0], 5)[1:-1]; ys = np.linspace(p.lo[1], p.hi[1], 5)[1:-1]
        return np.full((3, 3), vol / 9.0), xs, ys
    W, o, pitch = c
    return W * vol, o[0] + p.t[0] + (np.arange(W.shape[0]) + 0.5) * pitch, o[1] + p.t[1] + (np.arange(W.shape[1]) + 0.5) * pitch


def xy_inhomogeneity(placed, ctx):
    """P-HOMOG (HP56 p5, p6): coefficient of variation of the part volume over a 4 x 3 grid of the usable floor;
    the variation along Y is weighted 1.5"""
    s = ctx.settings
    nx, ny = HOMOG_GRID
    w = s.wall_xy
    cw, ch = (float(s.box[0]) - 2 * w) / nx, (float(s.box[1]) - 2 * w) / ny
    V = np.zeros((nx, ny))
    for p in placed:
        W, xs, ys = _colmap(p, ctx.part(p.template)["vol"])
        ix = np.clip(((xs - w) // cw).astype(int), 0, nx - 1)
        iy = np.clip(((ys - w) // ch).astype(int), 0, ny - 1)
        rows = np.zeros((nx, W.shape[1]))
        np.add.at(rows, ix, W)
        for j in range(ny):
            V[:, j] += rows[:, iy == j].sum(1)
    m = float(V.mean())
    if m <= 0:
        return 0.0
    mx, my = V.mean(1), V.mean(0)
    res = V - mx[:, None] - my[None, :] + m
    return float(math.sqrt((mx.std() / m) ** 2 + (HOMOG_Y * my.std() / m) ** 2 + (res.std() / m) ** 2))


def placement_terms(placed, ctx):
    """(center, low) of J: P-CENTER centre pull of the sensitive classes, P-EDGE border band for every part, P-LOW
    heights (flat & thin parts: lowest quarter of the build), and a tiny tie-break towards low for everything"""
    s = ctx.settings
    box = np.asarray(s.box, float)
    Hu = ctx.H_usable
    H = max(1.0, max(float(p.hi[2]) for p in placed) - s.wall_z)
    half = np.maximum((box[:2] - 2 * s.wall_xy) / 2.0, 1.0)
    center = low = 0.0
    zv = vv = 0.0
    for p in placed:
        c = ctx.part(p.template)
        mid = (p.lo + p.hi) / 2.0
        dxy = math.hypot((mid[0] - box[0] / 2) / half[0], (mid[1] - box[1] / 2) / half[1]) / math.sqrt(2.0)
        dw = min(p.lo[0], p.lo[1], box[0] - p.hi[0], box[1] - p.hi[1])
        band = float(np.clip((BAND_MM - dw) / max(BAND_MM - s.wall_xy, 1.0), 0.0, 1.0))
        center += c["q"] * c["prio"]["center"] * (ctx.pull(p.template, p.orient_index) * dxy + 0.5 * band)
        zc = (mid[2] - s.wall_z) / Hu
        if c["low"]:
            low += c["q"] * c["prio"]["low"] * zc
            if c["plate"]:                                       # HP56 p17: flat parts in the lowest quarter
                low += c["q"] * c["prio"]["low"] * 2.0 * max(0.0, p.hi[2] - s.wall_z - 0.25 * H) / Hu
        if c["floor"]:                     # HP56 p18: thin & long parts at the bottom of the bucket; U-CRIT: critical low
            # the band (room for the staircase) shrinks as the volume gets scarce: then the floor comes first (P-FLOOR)
            band, w_f = (LONG_BAND * (1.0 - ctx.sch), FLOOR_LONG_OUT) if c["long"] else (0.0, FLOOR_LONG)
            low += c["q"] * max(c["prio"]["low"], 0.3) * w_f * max(0.0, p.lo[2] - s.wall_z - band) / FLOOR_REF
        zv += c["vol"] * zc; vv += c["vol"]
    low += LOW_TIE * zv / max(vv, 1e-9)
    low += stagger_cost(placed, ctx)
    return center, low


def stagger_cost(placed, ctx):
    """P-LOW / P-JUMPS for thin & long parts near the floor (USER 2026-12-02): pairs of them whose bottoms are closer than
    STAGGER_MM start (and, of one part, end) on the same layers - the build's area per layer jumps there. STAGGER_W per
    pair, per thin & long copy (q-weighted): a staircase of bottoms costs nothing"""
    zb, q = [], []
    for p in placed:
        c = ctx.part(p.template)
        if c.get("long") and p.template.source != CAGE_SRC:
            zb.append(float(p.lo[2])); q.append(c["q"])
    if len(zb) < 2:
        return 0.0
    zb, q = np.array(zb), np.array(q)
    close = np.abs(zb[:, None] - zb[None, :]) < STAGGER_MM
    iu = np.triu_indices(len(zb), 1)
    w = np.sqrt(q[:, None] * q[None, :])
    # a scarce volume puts the floor first (P-FLOOR): the staircase gives way
    return float((1.0 - ctx.sch) * STAGGER_W * (w * close)[iu].sum() / len(zb))


def family_levels(zb, tol=LEVEL_TOL):
    """base levels of a grouped family. tol up to LEVEL_TOL (one plane, USER 2026-10-17): the copies' bottoms sorted
    and split where they differ by more than tol; level heights the medians. A wider tol is a stagger band
    (stagger_band, USER 2026-12-07): a level starts at its lowest bottom and holds every bottom up to tol above it, the
    next level starts at the next bottom; level heights the lowest bottoms. Returns the level index of every copy and
    the level heights (mm)."""
    zb = np.asarray(zb, float)
    o = np.argsort(zb)
    lab = np.zeros(len(zb), int)
    if tol <= LEVEL_TOL + 1e-9:
        lab[o] = np.r_[0, np.cumsum(np.diff(zb[o]) > tol)] if len(zb) else []
        return lab, [float(np.median(zb[lab == k])) for k in range(int(lab.max()) + 1 if len(zb) else 0)]
    k, base = -1, None
    for j in o:
        if base is None or zb[j] > base + tol + 1e-6:
            k, base = k + 1, float(zb[j])
        lab[j] = k
    return lab, [float(zb[lab == m].min()) for m in range(k + 1)]


def stagger_band(s, h=None):
    """mm: what a grouped family's level spans (Settings.group_stagger; at least LEVEL_TOL, one plane) - at most the
    copies' own height h, so a copy can never sit above another copy of its own level (a level of 4 mm plates with a
    10 mm band would have held two layers of them: review of 2026-12-07)"""
    b = max(LEVEL_TOL, float(getattr(s, "group_stagger", 0.0) or 0.0))
    return max(LEVEL_TOL, min(b, float(h))) if h is not None else b


def family_band(s, ps):
    """stagger_band of a family (placements ps): bounded by the lowest height of the copies in the family's up axis
    (family_ref; its Z spins share it) - a relaxed copy in another orientation does not shrink it; the audit reads
    the same"""
    if not len(ps):
        return stagger_band(s)
    z0 = np.asarray(family_ref(ps).R, float)[2]
    hs = [float(p.hi[2] - p.lo[2]) for p in ps if np.abs(np.asarray(p.R, float)[2] - z0).max() <= 1e-3]
    return stagger_band(s, min(hs) if hs else min(float(p.hi[2] - p.lo[2]) for p in ps))



def grid_pitch(s):
    """voxel pitch of the exact packer (mm): Settings.pitch, else the box's longest side / 150 (0.5 .. 5 mm)"""
    return float(s.pitch) if s.pitch else float(np.clip(max(float(b) for b in s.box) / 150.0, 0.5, 5.0))


SPACING_SLACK = 0.5      # the packer's voxel spacing: ceil(gap / pitch - SPACING_SLACK) voxels (packer_spacing)
SAFE_AFTER = 2           # positions of an orientation refused by the exact gap check before a copy also gets the
                         # positions at the safe spacing (Packer.run, FloorCompactor._place)
CS_SAFE_AFTER = 1        # ... in the cross-section pass, which tries only the few spots that lower its cost (often one)
COMPACT_STALL = 0.25     # compaction (FloorCompactor.run) stops when nothing really gained for this share of its
COMPACT_STALL_S = 30.0   # budget, at least COMPACT_STALL_S s and COMPACT_STALL_N tries; real: the build height down by
COMPACT_STALL_N = 8      # a voxel layer, J down by COMPACT_REAL raw units of the continuous terms, or a copy placed
COMPACT_REAL = 1.0
CS_TRIES = 6             # cross-section pass: spots exact-checked per move (the best by its cost, as v6)
CS_RAISE_GAIN = 2.0      # ... a move that raises the build top by a share x of its height must lower the pass's cost
                         # by at least CS_RAISE_GAIN x x (CrossSectionOptimizer.raise_price, USER 2026-12-07)
CS_TRIES_J = 24          # ... and with J per move at most this many spots refused by J first (cheaper than the check)


def packer_spacing(gap, pitch, kind="pack"):
    """the voxel packer's spacing for a gap (mm) at a voxel pitch (mm): the dilation r (voxels) around a placed part's
    kernel. Two kernels r empty voxels apart along an axis hold surfaces between r and r + 2 pitches apart, (r + 1) x
    pitch expected - the one definition the engine (Packer.dil_of / tight_r, level_quota, the NEST_MARGIN shortcut),
    the audit (level_need, the 'levels vs needed' joint test) and the testbench use.
      'pack': the packer's, ceil(gap / pitch - SPACING_SLACK): about the gap, (r + 1) x pitch = gap + 0.5 .. 1.5
              pitches expected; the exact (FCL) check confirms every pose (gap + 2 TESS_TOL) and refuses the closer
              ones. v5 kept ceil(gap / pitch + 0.75) ('safe'): 1.7 - 2.3 x a 5 mm gap between the parts.
      'tight': the precise-cavity search (P-NEST), one voxel less than 'pack' - strictly tighter for every gap >= 3 mm
              at a pitch <= 5 mm: it finds the room a cavity has at the exact gap (a pin D16 in a tube with 13 mm round
              it at a 10 mm gap)
      'safe': the radius at which the voxels alone keep the gap, ceil(gap / pitch + 0.75): the NEST_MARGIN shortcut of
              the way-out test needs it (surface to cell centre <= 1.5 pitch on each body)"""
    g, p = float(gap), float(pitch)
    if kind == "safe":
        return int(math.ceil((g + 0.75 * p) / p))
    r = int(math.ceil(g / p - SPACING_SLACK))
    return max(0, r - 1 if kind == "tight" else r)


def part_parallel(t, s):
    """C-PARALLEL (HP56 p19): many identical flat parts with parallel main faces are treated as dense"""
    return bool((t.info or {}).get("plate")) and t.qty >= 4 and part_shares(t, s)["mechanical"] >= 0.5


def part_gap(t, s):
    """the gap a part keeps to its neighbours (mm): its own or the job's gap, never below GAP_MIN (L0 C-GAP, K13), at
    least dense_gap for dense parts and C-PARALLEL plates (HP56 p5, p7, p15: massive parts >= 10 mm apart)"""
    g = max(float((t.rules or {}).get("gap") or s.gap), GAP_MIN)
    if ((t.info or {}).get("dense") or part_parallel(t, s)) and s.dense_gap:
        g = max(g, float(s.dense_gap))
    return g


def family_ref(ps):
    """the reference copy of a grouped family (a list of placements): the first copy whose up axis (the z row of its
    rotation, tolerance 1e-3) the most copies share. The family's orientation, its level quota and the copies counted
    'outside the family orientation' all refer to it, so one odd copy placed first does not count the others as odd."""
    best, nb = ps[0], 0
    for p in ps:
        n = sum(1 for q in ps if np.abs(np.asarray(q.R[2]) - np.asarray(p.R[2])).max() <= 1e-3)
        if n > nb:
            best, nb = p, n
    return best


def level_quota(t, i, ctx, n):
    """(copies per level, levels) of a grouped family of n copies whose up axis is that of orientation i: as many side
    by side in one plane as the usable floor holds in a grid (footprint + the spacing the voxel packer keeps, either
    way round) in the best of the family's Z rotations - every locked orientation with the same z row, and i itself
    with its Z spins (a relaxed family orientation, whose spins are not locked) -
    so a Z spin with a larger bounding box (45 deg) never lowers the quota and with it the cost of an extra level.
    With GROUP_SPLIT also no more than the level's fused area allows (LEVEL_FILL x peak_x x reference area over the
    copy's largest cross-section); the levels are then filled evenly (HP56 p17: a similar number at each level) - 7
    copies at 3 per level: 3 / 2 / 2. The spacing is the part's gap (part_gap: dense parts 10 mm) as the exact packer
    keeps it - r = packer_spacing(gap) empty voxels, (r + 1) x pitch between the parts - not the bare gap: a quota the
    packer cannot reach charges J for levels no layout avoids. The quota stays the bounding-box grid (not the real
    capacity of round or nested parts): its margin is one the packer reaches."""
    if n <= 1:
        return max(n, 1), 1
    s = ctx.settings
    pf = grid_pitch(s)
    g = (packer_spacing(part_gap(t, s), pf) + 1) * pf
    W = np.array(s.box[:2], float) - 2 * s.wall_xy + g
    if t.orients is not None and i < len(t.orients):
        zi = np.asarray(t.orients[i][2], float)
        # i's own Z spins (family_set) count whether or not they are locked: a relaxed family uses them too
        own = set((t.spins or {}).get((t.spin_base or {}).get(i, i), [i])) | {i}
        js = [j for j in range(len(t.orients)) if (j in own or in_lock(t, j))
              and np.abs(np.asarray(t.orients[j][2], float) - zi).max() < 1e-3]
    else:
        js = [i]
    q = 1
    for j in js:
        lo, hi = orient_ext(t, j)
        f = hi[:2] - lo[:2]
        q = max(q, max(int(W[0] // (a + g)) * int(W[1] // (b + g)) for a, b in ((f[0], f[1]), (f[1], f[0]))))
    if GROUP_SPLIT and ctx.A_ref:
        a = float(np.max(orient_profile(t, i)))
        q = min(q, max(1, int(LEVEL_FILL * float(s.peak_x) * float(ctx.A_ref) / max(a, 1e-9))))
    if q >= n:
        return n, 1
    lv = -(-n // q)
    return -(-n // lv), lv


def group_terms(placed, ctx):
    """the grouped families' part of J (U-GROUP, P-NOARRAY; HP56 p17: a similar number of identical parts at each
    level, shuffled so they do not line up along the same XY coordinates; p11: same orientation). The L1 units (J1,
    L1_UNIT): every base level beyond the levels needed (level_quota of the family's reference copy, family_ref;
    copies whose bottoms differ by less than LEVEL_TOL share a level) and every copy outside the family's majority up
    axis. The continuous rest (GROUP_W, x OBJ_W group inside r): spread around the family centre, copies above a
    level's quota, uneven numbers of copies per level, aligned centres, stacked copies without XY offset.
    Returns (hard, soft, {template: detail}): hard in J units, soft before OBJ_W group."""
    fams = {}
    for p in placed:
        if ctx.part(p.template)["grouped"]:
            fams.setdefault(p.template.name, []).append(p)
    hard_t, soft_t, out = 0.0, 0.0, {}
    for name, ps in fams.items():
        if len(ps) < 2:
            continue
        lo = np.array([p.lo for p in ps]); hi = np.array([p.hi for p in ps])
        mid = (lo + hi) / 2.0
        fp = hi[:, :2] - lo[:, :2]
        n = len(ps)
        r = float(np.linalg.norm(mid[:, :2] - mid[:, :2].mean(0), axis=1).mean())
        r0 = 0.5 * math.sqrt(n * float((fp[:, 0] * fp[:, 1]).mean()))
        spread = max(0.0, r / max(r0, 1.0) - 1.0)
        lab, lv = family_levels(lo[:, 2], family_band(ctx.settings, ps))
        ref = family_ref(ps)
        quota, need = level_quota(ref.template, ref.orient_index, ctx, n)
        cnt = np.bincount(lab)
        level = float(max(0, len(lv) - need))
        over = float(np.maximum(cnt - quota, 0).sum())
        balance = float(max(0, cnt.max() - cnt.min() - 1)) if len(cnt) > 1 else 0.0
        gxy, dz, neigh = family_pairs(lo, hi)
        iu = np.triu_indices(n, 1)
        dm = np.abs(mid[:, None, :2] - mid[None, :, :2])
        align = float((dm[iu][:, 0] < ALIGN_MM).sum() + (dm[iu][:, 1] < ALIGN_MM).sum())
        zdis = (lo[:, None, 2] >= hi[None, :, 2] - 1e-6) | (lo[None, :, 2] >= hi[:, None, 2] - 1e-6)
        off = np.linalg.norm(mid[:, None, :2] - mid[None, :, :2], axis=2)
        st_off = max(5.0, 0.1 * float(fp.min()))
        stack = float((np.clip(1.0 - off / st_off, 0.0, 1.0) * ((gxy < 0) & zdis))[iu].sum())
        z0 = ref.R[2]
        ori = sum(1 for p in ps if np.abs(p.R[2] - z0).max() > 1e-3)      # copies outside the majority up axis
        hard = L1_UNIT["level"] * level + L1_UNIT["orient"] * ori
        soft = (GROUP_W["spread"] * spread + GROUP_W["over"] * over + GROUP_W["balance"] * balance
                + GROUP_W["align"] * align + GROUP_W["stack"] * stack)
        hard_t += hard; soft_t += soft
        out[name] = dict(members=n, orientation_same=ori == 0, base_mm=round(lv[0], 1) if lv else None,
                         levels=len(lv), levels_needed=need, per_level_quota=quota, levels_mm=[round(z, 1) for z in lv],
                         per_level=cnt.tolist(), aligned=int(align), outside_orientation=int(ori),
                         spread=round(spread, 3), j1=round(hard, 3), soft=round(OBJ_W["group"] * soft, 3),
                         cost=round(hard + OBJ_W["group"] * soft, 3))
    return hard_t, soft_t, out


def dense_array_terms(placed, ctx):
    """P-NOARRAY for dense parts (HP56 p15: dense parts at an angle, not along clear array patterns): every pair of
    copies of one dense part that are neighbours (footprints closer than their own size), overlap in Z and have their
    centres on one X or Y line (ALIGN_MM) - an array row - costs 1, a pair in different orientations 0.5 (a turned
    copy breaks the pattern). Returns (soft cost before OBJ_W group, {part: dict(copies, links)})."""
    by_t = {}
    for p in placed:
        if ctx.part(p.template).get("dense") and not (p.template.info or {}).get("in_cage") and p.template.source != CAGE_SRC:
            by_t.setdefault(p.template.name, []).append(p)
    tot, out = 0.0, {}
    for name, ps in by_t.items():
        if len(ps) < 2:
            continue
        lo = np.array([p.lo for p in ps]); hi = np.array([p.hi for p in ps])
        mid = (lo + hi) / 2.0
        gxy, _, neigh = family_pairs(lo, hi)
        dm = np.abs(mid[:, None, :2] - mid[None, :, :2])
        al = (dm[:, :, 0] < ALIGN_MM) | (dm[:, :, 1] < ALIGN_MM)
        zo = (lo[:, None, 2] < hi[None, :, 2]) & (lo[None, :, 2] < hi[:, None, 2])
        oi = np.array([p.orient_index for p in ps])
        w = np.where(oi[:, None] == oi[None, :], 1.0, 0.5)
        iu = np.triu_indices(len(ps), 1)
        links = (w * (al & zo & neigh))[iu]
        cost = DENSE_ARRAY_W * ctx.part(ps[0].template)["q"] * float(links.sum())
        tot += cost
        out[name] = dict(copies=len(ps), links=round(float(links.sum()), 2), cost=round(OBJ_W["group"] * cost, 3))
    return tot, out


def family_pairs(lo, hi):
    """pairwise XY gap of the bounding boxes (< 0: footprints overlap), |bottom difference| and the neighbour matrix
    (UNDEFINED_TERMS 'neighbour': footprints closer than their own size)"""
    gx = np.maximum(lo[None, :, 0] - hi[:, None, 0], lo[:, None, 0] - hi[None, :, 0])
    gy = np.maximum(lo[None, :, 1] - hi[:, None, 1], lo[:, None, 1] - hi[None, :, 1])
    gxy = np.maximum(gx, gy)
    size = np.min(hi[:, :2] - lo[:, :2], axis=1)
    neigh = gxy < np.minimum(size[:, None], size[None, :])
    np.fill_diagonal(neigh, False)
    return gxy, np.abs(lo[:, None, 2] - lo[None, :, 2]), neigh


def objective(placed, unplaced, ctx, learned=True, detail=False):
    """the holistic objective J of a layout (DESIGN_v3 3.4), lower is better: J = J0 + J1 + Js (the tiers above OBJ_W).
      J0  unplaced  1000 per part that did not fit (a cage counts its contents)
      J1  L1 units (L1_UNIT): 500 per base level of a grouped family beyond the levels it needs, 200 per grouped copy
          outside the family's majority up axis (group_terms), 200 + RELAX_J x its penalty above the lock per copy
          in a relaxed orientation (not in_lock)
      Js  SOFT_CAP x r / (SOFT_CAP + r), r = the sum of the continuous terms (each >= 0):
          height    100 x H / H_usable x (0.2 + 0.8 sc)  - the build height only binds when the volume is scarce -
                    + 100 x 0.8 (1 - sc) x (H - H_cap) / H_usable above the compact height + allowance (DESIGN 3.3);
                    sc = 1 with floor_mode "always"
          quality   sum over parts of quality x orientation penalty (+ RELAX_J x the small excess of a locked Z spin)
          jumps     20 x jump cost of the fused-area profile (P-JUMPS)
          homog     5 x XY inhomogeneity (P-HOMOG)
          center    2 x centre pull and border band (P-CENTER, P-EDGE)
          low       2 x heights of the P-LOW parts (+ tie-break)
          group     2 x the continuous group terms (GROUP_W: spread, over the quota, balance, align, stack)
    With learned build multipliers (Settings.learned_weights["build"], knapsack_learn) the terms of LEARN_BUILD are
    scaled by their multiplier (bounded to LEARN_BOUNDS) inside r; J0 and J1, 'quality' (holds the L1 face / load /
    hole terms) and 'group' never are. learned=False: the rule-book J without multipliers - the build multipliers
    off, and the orientation penalties and the quality filter's lock as the rule book scores them (rulebook_penalties;
    which copies count as relaxed stays the packer's); what a learning record stores.
    Returns (J, terms): terms are the contributions to J (they sum to J): 'unplaced' = J0, the continuous terms
    their share of Js (x Js / r), 'quality' and 'group' plus their J1 units. detail=True returns (J, terms, d) with
    d = dict(U=J0, J1, J1_terms={quality, group}, r, Js, slope = dJs / dr = (SOFT_CAP / (SOFT_CAP + r))^2, raw): raw
    are the terms uncompressed - the continuous ones as they enter r, 'unplaced' = J0 and the J1 units added to
    'quality' and 'group' (sum(raw) = J0 + J1 + r; with learned=False what a learning record stores)."""
    s = ctx.settings
    lo = (s.learned_weights or {}).get("orient") if s.learned_weights and not learned else None
    rb = {}                                                      # template -> its rule-book penalties and lock
    raw = dict.fromkeys(OBJ_W, 0.0)                              # the continuous terms (r)
    U = OBJ_W["unplaced"] * sum(ctx.part(t)["count"] for t, _ in unplaced)
    hq = hg = 0.0                                                # J1: relaxed copies, grouped families
    if placed:
        H = max(float(p.hi[2]) for p in placed) - s.wall_z
        sc = 1.0 if s.floor_mode == "always" else ctx.sch        # floor first always: the height counts as scarce
        raw["height"] = OBJ_W["height"] * (H * (0.2 + 0.8 * sc) + 0.8 * (1 - sc) * max(0.0, H - ctx.H_cap)) / ctx.H_usable
        for p in placed:
            t, i = p.template, p.orient_index
            if t.penalty is None or i >= len(t.penalty):
                continue
            pen, lock = float(t.penalty[i]), t.pen_lock
            if lo:                                               # learned=False: the penalties hold the model's
                pens, lock = rb.get(id(t)) or rb.setdefault(id(t), rulebook_penalties(t, ctx, lo))   # multipliers
                pen = float(pens[i])
            ex = max(0.0, pen - lock)
            raw["quality"] += OBJ_W["quality"] * ctx.part(t)["q"] * pen
            # loosened or relaxed: the packer's own excess decides (add_loose keeps it within the band); with the
            # rule book's penalties (learned=False) the excess there only prices it
            ex_pk = max(0.0, float(t.penalty[i]) - float(t.pen_lock))
            if in_lock(t, i):                                    # a Z spin of a locked candidate: its small excess
                raw["quality"] += OBJ_W["quality"] * RELAX_J * ex
            elif is_loose(p) and ex_pk <= ctx_band(ctx, t) + 1e-6:   # loosened for the build (LOOSEN): a soft price
                raw["quality"] += OBJ_W["quality"] * loose_price(s) * loose_mult(t, i) * max(ctx.part(t)["q"], LOOSE_QMIN) * ex
            else:                                                # D5: a relaxed copy is an L1 unit
                hq += L1_UNIT["relaxed"] + RELAX_J * ex
        raw["jumps"] = OBJ_W["jumps"] * jump_terms(build_profile(placed, ctx.nz), ctx.L1, **ctx.jt_kw)["cost"]
        raw["homog"] = OBJ_W["homog"] * xy_inhomogeneity(placed, ctx)
        c, lw = placement_terms(placed, ctx)
        raw["center"], raw["low"] = OBJ_W["center"] * c, OBJ_W["low"] * lw
        hg, gs, _ = group_terms(placed, ctx)
        ds, _ = dense_array_terms(placed, ctx)                   # P-NOARRAY: dense parts not in array rows
        raw["group"] = OBJ_W["group"] * (gs + ds)
    lw = (s.learned_weights or {}).get("build") if s.learned_weights and learned else None
    if lw:
        for k, m in lw.items():
            if k in LEARN_BUILD:                                 # L0 / L1 terms are never learned
                raw[k] *= float(np.clip(float(m), *LEARN_BOUNDS))
    r = float(sum(raw.values()))
    f = SOFT_CAP / (SOFT_CAP + r)                                # Js / r
    Js = r * f                                                   # < SOFT_CAP whatever r and the multipliers
    terms = {k: v * f for k, v in raw.items()}                   # each continuous term's share of Js
    terms["unplaced"] = U
    terms["quality"] += hq
    terms["group"] += hg
    J = float(U + hq + hg + Js)
    terms = {k: round(float(v), 4) for k, v in terms.items()}
    if not detail:
        return J, terms
    full = dict(raw, unplaced=U, quality=raw["quality"] + hq, group=raw["group"] + hg)
    return J, terms, dict(U=float(U), J1=float(hq + hg), J1_terms=dict(quality=float(hq), group=float(hg)), r=r,
                          Js=float(Js), slope=float(f * f), raw={k: round(float(v), 4) for k, v in full.items()})


def ctx_band(ctx, t):
    """loose_band of t, cached in the job context"""
    c = ctx.part(t)
    if "loose_band" not in c:
        c["loose_band"] = loose_band(t, ctx.settings)
    return c["loose_band"]


def rulebook_penalties(t, ctx, lo):
    """(the penalties of t's orientations, the quality filter's lock) as the rule book scores them, for a job packed
    with learned orientation multipliers lo: part_weights scaled each goal weight w_k by m_k, so the rule book's
    penalty is pen - sum_k w_k (1 - 1 / m_k) term_k (the correction knapsack_learn.job_record applies to the logged
    candidates), and the lock (best penalty + the filter's tolerance) moves with the best penalty"""
    w = ctx.part(t)["prio"]                                      # the job's weights: the multipliers in
    dw = {k: float(w[k]) * (1.0 - 1.0 / float(np.clip(float(m), *LEARN_BOUNDS))) for k, m in lo.items() if k in w}
    pen = np.asarray(t.penalty, float).copy()
    for j in range(len(pen)):
        tm = t.terms[j] if t.terms and j < len(t.terms) else None
        if tm:
            pen[j] -= sum(d * float(tm.get(k, 0.0)) for k, d in dw.items())
    lock = t.pen_lock
    if math.isfinite(lock) and len(pen):
        lock = lock - float(np.min(t.penalty)) + float(np.min(pen))
    return pen, lock


# =========================================================================== packer
PLACE_GROUP_W = dict(near=1.5, level=3.0, align=0.04, stack=0.1)   # grouped copies while placing
# U-GROUP look-ahead while placing (Packer._room_score): a grouped copy whose level still needs further copies (its
# quota, level_quota) costs ROOM_W at a position that leaves that level's layer no room for the next copy in any Z spin
# of the family - the level step it forces (3 x 'level'): a centred first ring blocks its level, one beside the middle
# does not. Checked on at most ROOM_LAYERS layers per copy and orientation; scaled by the strategy gene's 'room' field.
ROOM_W = 3.0 * PLACE_GROUP_W["level"]
ROOM_LAYERS = 8
HOMOG_PLACE_W = 0.1                 # P-HOMOG while placing: crowding of the XY cell
TH_PLACE_W = 0.3                    # P-JUMPS while placing: weight of the peak / onset increase (thermal())
LEVEL_TH = True                     # ... a grouped copy that opens a level judged with the copies that will join it
LEVEL_ROOM = True                   # U-GROUP: a copy opens no level whose layer cannot hold the family's share (_room_score)
TH_GROW_MM = 10.0                   # ... buys at most this much height above the relaxed cap H_cap (Packer.run)
TH_CAP = 2.5                        # ... saturated below TH_CAP (after every coefficient): the thermal pull (L4) can
                                    # never outweigh a grouped copy's level step (3 x PLACE_GROUP_W level, U-GROUP L1)
# knapsack 7, the research of 2026-12-10 (USER 2026-12-10: "go with the research. Implement the research. I want it to be
# especially more aware of part placement in large cavities"): the placement decoder (Packer.run). Every switch is a
# module attribute, so a bench can turn it off (knapsack_core.DEC_J_WEIGHTS = False).
DEC_J_WEIGHTS = False               # the decoder's profile cost (ProfileCost) weighs peaks and start / end as J does
                                    # (PEAK_W, ONSET_W = 0.25) instead of 1, 4x J's (research item 2a). Off: the data
                                    # does not decide. Knapsack 7 mode, 150 evaluations: the final J was lower on 3 of
                                    # 5 seeds of the roomy cavity job (mean 38.2 against 39.5, per seed -6.5 to +6.6)
                                    # and on 1 of 3 of the mix job (45.0 against 45.5), the scarce cavity job did not
                                    # change; the first layout's J rose on the cavity job (45.0 -> 50.0) and fell on
                                    # mix (52.8 -> 51.2). With it the cavity job was lower (89 against 98 mm) and held
                                    # 2 - 4 more nests on every seed (NOTES.md, cavity-aware placement)
DEC_EXACT_RERANK = True             # the best RERANK_N positions of an orientation re-ranked by J's own cost change on
                                    # the 1 mm profile (jump_cost_rows), while the thermal term is on (item 2b; sparrow).
                                    # On for the first layout, which does not depend on the seed: its J is 45.0 with
                                    # it against 52.7 without on the roomy cavity job and 52.8 against 55.5 on mix
                                    # (the same on the scarce cavity job), for about 1 % of a decode. The final J
                                    # does not decide: without it higher on 5 of 7 seed pairs (roomy +1.6, +2.6;
                                    # scarce +0.6, +1.3; mix +1.5) and lower on two of mix (-1.1, -8.4) - in sum 2.8 J
                                    # for 'off', far inside the spread between seeds (up to 10 J)
RERANK_N = 12
RERANK_TOP = True                   # ... the hull held open up to the expected build top H_ref (the decoder's proxy)
DEC_ABOVE_TOP = True                # free anchors up to TH_GROW_MM + one full-resolution layer above the dilated top while
                                    # the score is not monotone in z (thermal, group, room), never above H_cap +
                                    # TH_GROW_MM; 2 layers for a monotone score (item 3; Magics 'distribute in height').
                                    # On: without it the mix job's final J was higher on 3 of 3 seeds (+4.8, +3.5,
                                    # +6.7; 1 mm jump 74 against 67 %), the roomy cavity job's on 1 of 2 (-0.1, +6.1);
                                    # the scarce cavity job did not change
# P-NEST large cavities (USER 2026-12-10; Cui et al. 2023 spectral packing fills concavities, Magics / Netfabb nest
# small parts in hollow ones): a copy that can lie in an open cavity of a placed part (a host at least as large on every
# axis, the cavity's opening at least CAVITY_MIN_OPENING_MM) gets those positions as candidates - at the packer's
# spacing (the normal free space) and at the tight one (tight_r, exact-checked) - and a bonus there, so it takes no new
# floor area and raises nothing while a host has room. Never strong enough for an L0 / L1 term (bonus <= CAVITY_W).
CAVITY_PREFER = True
CAVITY_MIN_OPENING_MM = 30.0        # 'large cavity': an opening of at least max(nest_min_cavity_mm, this)
CAVITY_SHARE = 0.5                  # ... a position is in a cavity when this share of the copy's voxels lies in it
CAVITY_W = 0.6                      # ... bonus (placement score units; gravity spans gw over the box height), and the
                                    # copy's gravity above its host's bottom is waived there (it raises nothing) ...
                                    # (0.3, measured: one of four 46 mm cups goes into the open box of a roomy build
                                    # instead of three; on the roomy cavity job as many nests, the first layout's J
                                    # 44.0 against 45.0, the final J lower on 2 of 3 seeds - not a decision)
CAVITY_ROOMY = 0.3                  # ... x (CAVITY_ROOMY + (1 - CAVITY_ROOMY) x the height's scarcity) ...
CAVITY_REF_MM = 40.0                # ... x min(1, cube root of the copy's box volume / CAVITY_REF_MM): a big guest saves more
CAVITY_VERIFY = 12                  # ... tight-spacing cavity positions per orientation added to the candidates
CAVITY_SNUG = 0.5                   # ... the bonus falls by up to this share away from the cavity's walls and floor (a
CAVITY_SNUG_MM = 10.0               # ... full step CAVITY_SNUG_MM from them): guests go to its corners, the middle stays
                                    # free for the next one (DBLF inside the host; Cui 2023's proximity, local)
CAVITY_SNUG_AT = "pack"             # ... the spacing whose room the walls and floor are read from: 'pack' (the packer's
                                    # own, about the gap: a guest 5 - 9 mm from the walls at a 5 mm gap), 'safe' (the
                                    # voxels alone keep the gap: 9 - 13 mm, a 112 mm box then holds one 46 mm cup per
                                    # axis instead of two) or 'tight' (most of its best positions fail the exact gap)
CAVITY_SAFE = True                  # ... and as many positions there at the safe spacing (the exact check accepts them)
CAVITY_TRIES = 60                   # ... a copy whose positions in cavities failed the exact gap check this often takes
                                    # no further one there (its best positions outside the cavities are candidates too)
CAVITY_FLOOR = True                 # a guest's gravity is waived only up to its cavity's floor (the lowest position the
                                    # host has for it): above that it counts as in the open, so guests fill a cavity
                                    # from its floor (False: all of it waived - guests hung anywhere in the cavity,
                                    # under them room no other copy can reach)
CAVITY_COARSE_WAYOUT = True         # the coarse decoder (no way-out test, NEST_COARSE) tests a cavity position's way out
                                    # of its hosts on its grid, so it proposes no nest the exact decode must refuse
                                    # (the bench's cavity jobs have open hosts only: the same layouts with it off)
CAVITY_J_TOL = 0.03                 # the optimizer's choice: of the layouts within this share of the lowest J (and with
                                    # as few copies left out) the one with the most copies in large cavities - J has
                                    # no term for a nest, and a roomy build's J moves by a percent with where one small
                                    # part lies (the block of a two-part build: 65.6 beside its host, 66.1 in it)
CAVITY_J_TOL_H = 0.06               # ... and within this larger share a layout that is not higher than the one with
                                    # the lowest J (a nest that does not raise the build; 0: no second bound). Review
                                    # of 2026-12-11: with 3 % alone a whole run left a 46 mm cup beside the open box
                                    # of a two-part build - the nest costs 3.6 % of J there, and the build with it is
                                    # 2 mm lower. 0.06 is the smallest round bound that takes that nest; larger ones
                                    # were not measured. Bench (knapsack 7 mode, 150 evaluations; the roomy cavity job
                                    # seeds 0-4, the scarce one 0-2): the same layout as with 0 in 7 of 8 runs, on
                                    # roomy seed 1 18 nests against 17 and 86 against 112 mm for J 34.6 against 32.0
CAVITY_KEEP = True                  # the passes after the decoder (compaction, cross-section) leave a copy that lies
                                    # in a large cavity in a large cavity, and move a host only where its guests stay
                                    # in it: their own costs know nothing of the nest (the cross-section pass took the
                                    # one guest of a roomy build out of its host for 0.5 J)
DEC_CONTACT = False                 # contact term for scarce builds (Cui 2023's proximity, item 15): one more correlation
                                    # of the copy with a one-voxel shell around the placed parts and the walls. Off:
                                    # on the scarce cavity job J fell on 3 of 3 seeds, by 0.3 - 0.7 (under 1 %), for
                                    # about 40 % more run time (the optimizer's 160 decodes 60 - 66 s against 34 - 47 s)
CONTACT_W = 0.3                     # ... bonus x the share of the copy's surface voxels touching the shell ...
CONTACT_SCH = 0.7                   # ... ramping in above this height scarcity (floor mode 'always': full); off in roomy
                                    # builds (HP56: space parts out)
ORIENT_TIE = 0.05                   # orientations within this penalty of the best count as equally good
ORIENT_RELAX = 1.5                  # quality 0: tolerance above the best orientation (falls to 0 at quality 0.5)
RELAX_STEPS = (0.35, 0.9)           # tolerances of the relaxed searches (copies that fit in no allowed orientation)
# Loosened orientations (knapsack 6.1, USER 2026-12-02: "check how bad a small change in orientation is in order to
# satisfy the global optimization and compression; loosen rules when it gives enough benefit for global packing - it
# may lead to elephant skin etc - and also if the cross-section is massively optimized"). After the searches a part
# the rule book orients by itself (orientation 'auto', not grouped, not critical) may leave its lock by a band
# (LOOSEN band: a + b (1 - quality)) for one of its best rejected candidates or a small tilt (LOOSE_TILTS, about X and
# Y) of a locked orientation - rated by the rule book like any candidate, never worse in the L1 terms (face roles,
# load axis, holes) than its best locked one. Only the compaction ('loosen' moves) and the cross-section pass use
# them, each move judged by J, which charges the excess over the lock at LOOSEN price x quality (soft, in Js): a move
# is kept only when the build gains more - mostly the build height when the volume is scarce, or a much smoother
# fused area per layer (with auto, a part of quality 0.5 loosened by 0.1 costs what 4-5 mm of a scarce build's
# height do). Relaxed copies (L0: fit first) stay relaxed; summary 'loosened' lists every loosened copy with what
# its orientation risks (LOOSE_RISK) and what the moves bought.
LOOSEN = dict(auto=dict(band=(0.15, 0.25), price=25.0), more=dict(band=(0.3, 0.5), price=10.0))
LOOSE_TILTS = (2.0, 5.0, 10.0)      # deg: tilts of a part's two best locked orientations (different up directions);
                                    # one the rule book rates within the lock is free (an equally good small change)
LOOSE_N = 6                         # loosened orientations per part (the lowest penalties)
# flat parts (USER 2026-12-03: "flat parts may be upright for global optimization or angled at either 30 or 60 deg to
# avoid stair-stepping - only tilted if it drastically improves the cross-section"): no small tilts (a face a few
# degrees off flat stair-steps); upright (90 deg) or 30 / 60 deg instead, in a band LOOSE_FLAT_BAND x as wide, the
# 30 / 60 deg tilts at LOOSE_FLAT_TILT x the price
LOOSE_FLAT_TILTS = (30.0, 60.0, 90.0)
LOOSE_FLAT_BAND = 4.0
LOOSE_FLAT_TILT = 2.0
LOOSE_QMIN = 0.2                    # the price's quality factor is at least this
LOOSE_MOVE = 0.25                   # compaction: share of the failed moves after which the top copy tries a loosened
                                    # orientation
LOOSE_CS_MIN = 4                    # cross-section pass: at least this many (a quarter of the copies) second tries in a
                                    # loosened orientation per run
# what a term that rose risks in print (the defects of knapsack_learn.DEFECTS, read the other way)
LOOSE_RISK = dict(stair="stair-stepping", top="rough top surfaces", last="rough last layers / sink marks",
                  first="rough first layers / down-skin", bleed="thermal bleed", warp="warpage", long="warpage (long part)",
                  longy="warpage (long axis across the recoater)", cyl="holes out of round", smallup="small features lost",
                  thinwall="porosity of thin walls", ribs="warpage (ribs)", hollow="trapped powder, uneven cooling",
                  dense="sink marks", tiger="tiger stripes", matsurf="surface colour", height="dimensions (taller part)",
                  xsec="thermal lines (big cross-section)", ramp="thermal lines (big first / last layers)")
RELAX_W = 3.0                       # placement cost per unit of penalty above the quality filter's limit (pen_lock) ...
RELAX_J = 10.0                      # ... and in J1 on top of L1_UNIT relaxed: a relaxed orientation only where it makes
                                    # a copy fit
LEARN_BOUNDS = (0.5, 2.0)           # learned multipliers (knapsack_learn) are clipped to this range
LEARN_BUILD = ("height", "jumps", "homog", "center", "low")   # the J terms a learned build multiplier may scale
ORIENT_STATE = ("orients", "penalty", "terms", "n_free", "spins", "spin_base", "kernels", "ext", "profiles", "reserve",
                "pen_lock")


def orient_cost(t, i, q, w=RELAX_W):
    """orientation cost of copy orientation i: q x penalty, plus w per unit above the quality filter's limit (only
    orientations of a relaxed search are above it)"""
    if t.penalty is None or i >= len(t.penalty):
        return 0.0
    p = float(t.penalty[i])
    return q * p + w * max(0.0, p - t.pen_lock)


def loose_band(t, s):
    """how far above its lock (pen_lock) a copy of t may be loosened for the build (LOOSEN); 0: never - loosening off,
    an orientation rule of the user (fixed / upright), a grouped family (U-GROUP keeps one orientation), a critical
    part, the small-parts cage and its contents"""
    m = LOOSEN.get(str(getattr(s, "loosen", "off")))
    if not m or t.penalty is None or not math.isfinite(t.pen_lock) or t.source == CAGE_SRC or (t.info or {}).get("in_cage"):
        return 0.0
    r = t.rules or {}
    if r.get("orientation", r.get("orientations", "auto")) != "auto" or r.get("critical") or part_grouping(t, s) == "grouped":
        return 0.0
    b = float(m["band"][0] + m["band"][1] * (1.0 - float(part_quality(t, s))))
    return b * (LOOSE_FLAT_BAND if (t.info or {}).get("plate") else 1.0)


def loose_price(s):
    """J's price per unit of penalty above the lock of a loosened copy (x its quality, at least LOOSE_QMIN)"""
    return float((LOOSEN.get(str(getattr(s, "loosen", "off"))) or {}).get("price", 0.0))


def loose_mult(t, i):
    """the price factor of t's loosened orientation i: LOOSE_FLAT_TILT for a flat part tilted 30 / 60 deg, else 1"""
    return float((getattr(t, "loose_mult", None) or {}).get(i, 1.0))


def is_loose(p):
    """copy p is loosened for the build: it holds one of its part's loosened orientations (Packer.add_loose) and is
    no relaxed copy (a copy that fit in no locked orientation stays relaxed: L0)"""
    li = getattr(p.template, "loose_idx", None)
    return (bool(li) and p.orient_index in li and getattr(p, "turn", None) is None
            and not in_lock(p.template, p.orient_index))


def loose_terms(t, i, s, n=3):
    """the rule-book terms of t's orientation i that rose over its best locked orientation: [(term, rule id, weighted
    increase, risk)] - the largest n"""
    if not t.terms or i >= len(t.terms) or t.penalty is None:
        return []
    m = t.n_free or len(t.orients)
    lock_i = [j for j in range(min(m, len(t.penalty))) if in_lock(t, j)] or list(range(min(m, len(t.penalty))))
    b = min(lock_i, key=lambda j: float(t.penalty[j]))
    w, tb, ti = part_weights(t, s), t.terms[b] or {}, t.terms[i] or {}
    up = sorted(((float(w.get(k, 0.0)) * (float(ti.get(k, 0.0)) - float(tb.get(k, 0.0))), k) for k in ti), reverse=True)
    return [(k, TERM_RULE.get(k, ""), round(d, 3), LOOSE_RISK.get(k, "")) for d, k in up[:n] if d > 1e-3]


def in_lock(t, i):
    """orientation i is within the quality filter's lock (penalty <= pen_lock; a Z spin of a grouped family counts by
    its candidate). Outside a relaxed search every orientation is; in one, the others are only a fallback for a copy
    that fits in none of these (Packer.run, the optimizer's genes, compaction, the cross-section pass)."""
    if t.penalty is None or not math.isfinite(t.pen_lock):
        return True
    b = t.spin_base.get(i, i) if t.spin_base else i
    return b >= len(t.penalty) or float(t.penalty[b]) <= t.pen_lock + 1e-6


def swap_limit(t, i0, slack):
    """the largest penalty of an orientation that may replace orientation i0 of a placed copy: i0's + slack, never a
    relaxed one for a copy within the lock (a later stage does not relax a copy that fits locked)"""
    lim = float(t.penalty[i0]) + slack
    return min(lim, t.pen_lock + 1e-6) if in_lock(t, i0) else lim


def cage_turn_cost(t, Rc, s):
    """the small-parts cage block t at rotation Rc (its contents keep their orientations Rq in the cage frame, so in the
    box they are Rc @ Rq): the largest excess of a content's penalty over its orientation lock (<= 0: every content
    stays within its lock or at its own penalty) and the names of the contents that leave their lock. O-XSEC depends on
    the up axis only, which a turn about Z keeps, so the change is that of the fast penalty. Used by
    Packer._cage_turns, the summary's relaxed_orientation and the layout editor."""
    worst, out = -np.inf, set()
    for tm, oi, Rq in getattr(t, "cage_members", None) or ():
        if tm.penalty is None or not 0 <= oi < len(tm.penalty):
            continue
        prio = part_weights(tm, s)
        d = hp_penalty(tm, np.asarray(Rc, float) @ Rq, prio)[0] - hp_penalty(tm, Rq, prio)[0]
        pen = float(tm.penalty[oi])
        c = pen + d - max(pen, float(tm.pen_lock))
        worst = max(worst, c)
        if c > 1e-9:
            out.add(tm.name)
    return worst, sorted(out)


def orient_state(t, state=None):
    """save (state None) or restore the orientation list of t and everything indexed by it"""
    if state is None:
        return {k: getattr(t, k) for k in ORIENT_STATE}
    for k, v in state.items():
        setattr(t, k, v)


def orient_delta(q):
    """quality filter: how much worse than the rule-book best an orientation may be (O-*, HP56 p11-18)"""
    return ORIENT_TIE + ORIENT_RELAX * max(0.0, 1.0 - 2.0 * float(q)) ** 2
# placement policies of the decoder, one optimizer gene per copy: (multiplier of the P-CENTER pull and the P-EDGE band,
# anchor corner of the free floor as (sign x, sign y) or None). A policy only changes where the decoder puts a copy - J
# always charges the full centre / band cost. Without it identical copies are degenerate: every decode puts the first
# critical copy in the middle, and a second one that only fits beside a corner copy is never found (DESIGN 3.5).
PLACE_POLICIES = ((1.0, None), (0.0, None), (0.0, (-1, -1)), (0.0, (1, -1)), (0.0, (-1, 1)), (0.0, (1, 1)), (0.4, None))
ANCHOR_W = 0.5                      # weight of the distance to the anchor corner (mean of x and y, per the free span)


def strategy_fields(strategy):
    """(floor-weight multiplier, corner bias x, corner bias y, thermal multiplier, room) of a strategy gene
    (knapsack_optimizer.STRATEGIES; Packer.run): a tuple of 3 to 5 fields, the missing ones padded - thermal None (the
    greedy default), room 1.0 (the look-ahead of grouped copies on, x ROOM_W)"""
    sv = tuple(strategy)
    tmul = sv[3] if len(sv) > 3 else None
    room = 1.0 if len(sv) < 5 or sv[4] is None else float(sv[4])
    return float(sv[0]), float(sv[1]), float(sv[2]), tmul, room


class Packer:
    def __init__(self, settings: Settings, log=print, progress=None, cancel=None, ctx=None):
        s = self.s = settings
        self.box = np.array(s.box, float)
        self.pitch = grid_pitch(s)
        self.N = np.floor(self.box / self.pitch).astype(int)
        wxy = math.ceil(s.wall_xy / self.pitch)
        self.w_lo = np.array([wxy, wxy, math.ceil(s.wall_z / self.pitch)])          # floor clearance
        self.w_hi = np.array([wxy, wxy, math.ceil(s.wall_top / self.pitch)])        # ceiling clearance
        self.in_lo, self.in_hi = self.w_lo, self.N - self.w_hi                       # free interior [in_lo, in_hi)
        self.lim_lo = np.array([s.wall_xy, s.wall_xy, s.wall_z]) + TESS_TOL          # exact limits of the mesh
        self.lim_hi = self.box - np.array([s.wall_xy, s.wall_xy, s.wall_top]) - TESS_TOL
        self.ctx = ctx or JobContext.default(s)
        self.log = log or (lambda *a, **k: None)
        self.progress = progress or (lambda d: None)
        self.cancel = cancel or (lambda: False)
        self.q = float(s.quality)
        self.timing = {}
        self.loose_log = []                              # LOOSEN: the moves that loosened a copy (summary)
        self.done_offset, self.total_all, self.estimate_s = 0, 0, None
        self.approx = 0.0                 # decoder grids (optimizer, scarcity pre-pack): pitch of the packer they imitate
        # P-NEST: a cavity whose opening is closed by walls thickened by seal_r voxels counts as closed (an opening up
        # to 2 seal_r voxels wide, at least nest_min_cavity_mm)
        m = float(getattr(s, "nest_min_cavity_mm", 0.0) or 0.0)
        self.seal_r = int(math.ceil(m / (2.0 * self.pitch) - 1e-9)) if m > 0 else 0
        self.fail = self.fail_by = None   # why the last _try / check refused a position (box, gap, trap) and the part
        self.kspec = kspec_cache()        # FreeSpace kernel spectra: one bound for the process (every Packer in it)

    def walls(self, arr, v=True):
        """mark the clearances to the side walls, the floor and the ceiling in a grid"""
        a, c, d = int(self.w_lo[0]), int(self.w_lo[2]), int(self.w_hi[2])
        if a:
            arr[:a] = arr[-a:] = v; arr[:, :a] = arr[:, -a:] = v
        if c:
            arr[:, :, :c] = v
        if d:
            arr[:, :, arr.shape[2] - d:] = v
        return arr

    def empty_state(self):
        occ = self.walls(np.zeros(self.N, bool))                  # walls only in the gap-checked grid
        return PackState(0, occ, np.zeros(self.N, bool), np.zeros(self.N[2], np.float32), np.zeros(HOMOG_GRID),
                         [], [], {}, 0, 0)

    # ---- per template
    def part_gap(self, t: Template):
        return part_gap(t, self.s)

    def parallel(self, t: Template):
        return part_parallel(t, self.s)

    def dil_of(self, gap):
        """voxels of dilation for a gap: the packer's spacing (packer_spacing 'pack'), the exact check confirms it. A
        decoder grid (approx = pitch of the exact packer it stands for) keeps the distance that packer keeps in a full
        box, (r + 1) x pitch for two voxel sets r empty voxels apart - with a radius of its own a 2x coarser grid fills
        a scarce box much worse (or much better, r = 0) than the exact packer and ranks layouts wrongly. That distance
        is the 'safe' spacing's (v5's packer, rounded up): the packer's own is about the gap, but its exact check
        refuses the closest poses and an orientation whose positions fail it takes the safe ones. With the 'pack'
        spacing the decoder promised copies the full-resolution decode could not place (rounded to the nearest voxel:
        r = 0 at 5 mm on the bench box, fleet40's 20 big copies coarse 16 -> full 14; rounded up: the testbench's 9
        plates in 90 x 110 x 87 at 0.73 mm voxels, 7 of 9 placed against v5's 8)"""
        if self.approx:
            pf = float(self.approx)
            rf = packer_spacing(gap, pf, "safe")
            return max(0, int(math.ceil((rf + 1) * pf / self.pitch - 1.0 - 1e-9)))
        return packer_spacing(gap, self.pitch)

    def tight_r(self, gap):
        """P-NEST, precise cavities: the dilation (voxels) of the tight search in the cavities of placed parts -
        packer_spacing 'tight', one voxel less than dil_of: two voxel sets r empty voxels apart along an axis hold
        surfaces between r and r + 2 pitches apart, so the exact check accepts many of these poses, and the search
        finds room the packer's own spacing closes (a pin D16 with 13 mm of room in a tube, 10 mm gap)"""
        return packer_spacing(gap, self.pitch, "tight")

    def nest_room(self, t, i, th, ih, r):
        """P-NEST precise cavities: the anchors, relative to the host kernel's anchor, where kernel i of t lies inside
        the kernel box of the host (template th, orientation ih) without touching the host dilated by r - the room in
        the host's cavities alone, whatever else is placed. Cached on t per host kernel (its content hash), so a part
        that never fits in a host costs one small correlation per pack, not one per decode."""
        Kh, _, _, hh, _ = self.kernel(th, ih)
        key = ("room", hh, int(r), i)
        if key not in t.kernels:
            K = self.kernel(t, i)[0]
            if np.any(np.array(K.shape) > np.array(Kh.shape)):
                t.kernels[key] = np.zeros((0, 3), int)
            else:
                D = self.dilated(th, ih, r)[r:r + Kh.shape[0], r:r + Kh.shape[1], r:r + Kh.shape[2]]
                t.kernels[key] = np.argwhere(corr_valid(D, K) < 0.5) if _room_probe(D, K) else np.zeros((0, 3), int)
        return t.kernels[key]

    def above_layers(self):
        """DEC_ABOVE_TOP: the layers above the dilated top that Packer.run lists while its score is not monotone in z -
        TH_GROW_MM + one full-resolution layer, the same height in mm on a decoder grid (approx) as at full resolution"""
        return max(2, int(math.ceil((TH_GROW_MM + float(self.approx or self.pitch)) / self.pitch - 1e-9)))

    def cavity_opening(self):
        """mm: the smallest opening of a 'large' cavity (CAVITY_PREFER)"""
        return max(float(getattr(self.s, "nest_min_cavity_mm", 0.0) or 0.0), CAVITY_MIN_OPENING_MM)

    def cavity_large(self, t, i):
        """P-NEST large cavities (CAVITY_PREFER, USER 2026-12-10): the voxels of kernel i's box that the part encloses
        along a straight line (line_fill: its cavities and concavities, Cui 2023) and that are open - not the part's
        kernel (narrow openings already sealed, closed voids filled) and not behind an opening narrower than
        cavity_opening() (seal_cavities at that radius). Cached per orientation (Z spins: their own kernels)."""
        op = self.cavity_opening()
        key = ("cavL", i, round(op, 3))
        if key not in t.kernels:
            Ke = self.kernel(t, i)[0]
            C = line_fill(Ke) & ~Ke
            if C.any():
                rho = int(math.ceil(op / (2.0 * self.pitch) - 1e-9))
                if rho > 0:
                    C &= ~seal_cavities(Ke, rho)
            t.kernels[key] = C
            t.kernels[("cavLn",) + key[1:]] = int(np.count_nonzero(C))
        return t.kernels[key]

    def cavity_count(self, t, i):
        """the voxels of cavity_large(t, i) (cached with it)"""
        self.cavity_large(t, i)
        return t.kernels[("cavLn", i, round(self.cavity_opening(), 3))]

    def cavity_room(self, t, i, th, ih, r):
        """P-NEST large cavities: the anchors, relative to the host kernel's anchor (template th, orientation ih), where
        kernel i of t lies in a large cavity of the host (cavity_large: at least CAVITY_SHARE of its voxels) without
        touching the host dilated by r. Cached on t per host kernel and copy kernel (orientations with the same kernel
        share it), so a copy that fits in no cavity costs at most the counts once per pack."""
        Kh, _, _, hh, _ = self.kernel(th, ih)
        K, _, _, hk, _ = self.kernel(t, i)
        op = self.cavity_opening()
        key = ("cavroom", hh, int(r), hk, round(op, 3))
        if key not in t.kernels:
            out = np.zeros((0, 3), int)
            # one correlation for the share (cavity_share) and, where it holds, one for the room (host-sized grids: a
            # few ms - _room_probe's probing costs more where a copy fits, the usual case here, and the count already
            # says no for most pairs)
            sh = self.cavity_share(t, i, th, ih)
            if sh is not None:
                D = self.dilated(th, ih, r)[r:r + Kh.shape[0], r:r + Kh.shape[1], r:r + Kh.shape[2]]
                out = np.argwhere(sh & (corr_valid(D, K) < 0.5))
            t.kernels[key] = out
        return t.kernels[key]

    def cavity_share(self, t, i, th, ih):
        """P-NEST large cavities: the anchors, as a grid relative to the host kernel's anchor (template th, orientation
        ih), where at least CAVITY_SHARE of kernel i's voxels lie in a large cavity of the host (cavity_large); None:
        nowhere. The share alone, no spacing: what 'this copy lies in a large cavity' means for a copy that is placed
        (cavity_guest, CAVITY_KEEP - the settle pass may have moved it off the voxel anchor it was searched at).
        Cached on t per host kernel and copy kernel. Quick 'no': a host smaller on an axis, or a cavity that holds
        fewer voxels than the share needs."""
        Kh, _, _, hh, _ = self.kernel(th, ih)
        K, _, _, hk, _ = self.kernel(t, i)
        key = ("cavshare", hh, hk, round(self.cavity_opening(), 3))
        if key not in t.kernels:
            sh = None
            need = CAVITY_SHARE * float(np.count_nonzero(K))
            if np.all(np.array(K.shape) <= np.array(Kh.shape)) and self.cavity_count(th, ih) >= need:
                sh = corr_valid(self.cavity_large(th, ih), K) >= need - 0.5
                if not sh.any():
                    sh = None
            t.kernels[key] = sh
        return t.kernels[key]

    def cavity_hosts(self, placed):
        """the placed copies with a large cavity (cavity_count, cached per kernel): most parts have none"""
        return [p for p in placed if p.abc is not None and self.cavity_count(p.template, p.orient_index) > 0]

    def in_cavity_of(self, t, i, feas, hosts):
        """which of the anchors feas (rows a, b, c) of orientation i of t lie in a large cavity of one of the placed
        copies hosts (cavity_share)"""
        feas = np.asarray(feas, int).reshape(-1, 3)
        out = np.zeros(len(feas), bool)
        for p in hosts:
            if p.abc is None or self.cavity_count(p.template, p.orient_index) <= 0:
                continue
            S = self.cavity_share(t, i, p.template, p.orient_index)
            if S is None:
                continue
            rel = feas - np.asarray(p.abc, int)
            k = np.flatnonzero(np.all((rel >= 0) & (rel < np.array(S.shape)), axis=1))
            if len(k):
                out[k] |= S[rel[k, 0], rel[k, 1], rel[k, 2]]
        return out

    def cavity_guest(self, p, placed):
        """a placed copy p lies in a large cavity of another placed copy (CAVITY_PREFER; its anchor, cavity_share)"""
        if p.abc is None:
            return False
        return bool(self.in_cavity_of(p.template, p.orient_index, [p.abc], [q for q in placed if q is not p])[0])

    def cavity_guests(self, placed):
        """the copies of a layout that lie in a large cavity of another copy (cavity_guest); none with CAVITY_PREFER
        or nest_cavities off"""
        if not (CAVITY_PREFER and getattr(self.s, "nest_cavities", True)):
            return []
        hosts = self.cavity_hosts(placed)
        return [p for p in placed if p.abc is not None and hosts
                and self.in_cavity_of(p.template, p.orient_index, [p.abc], [q for q in hosts if q is not p])[0]]

    def cavity_snug(self, t, i, th, ih, r):
        """CAVITY_PREFER: the bonus factor of each anchor of cavity_room(t, i, th, ih, r) (_snug), cached with it"""
        hh, hk = self.kernel(th, ih)[3], self.kernel(t, i)[3]
        key = ("cavsnug", hh, int(r), hk, round(self.cavity_opening(), 3), CAVITY_SNUG, CAVITY_SNUG_MM)
        if key not in t.kernels:
            rel = self.cavity_room(t, i, th, ih, r)
            t.kernels[key] = self._snug(rel) if len(rel) else np.zeros(0)
        return t.kernels[key]

    def cavity_grid(self, t, i, th, ih, r, rs=None):
        """CAVITY_PREFER: cavity_room(t, i, th, ih, r) as a grid over the anchors relative to the host kernel's (the
        valid correlation's shape): the bonus factor where the copy lies in a large cavity with room, 0 elsewhere;
        None: nowhere. The factor is cavity_snug's of the room at the safe radius rs (> r; the voxels alone keep the
        gap there): snug against the walls at the spacing the exact check accepts - at the packer's spacing the
        positions closest to a wall fail it one after the other (the cavity job: 954 of 967 verified positions in a
        host refused, 13 placed) - and 1 - CAVITY_SNUG where only the tighter spacing has room. Cached with them -
        Packer.run looks anchors up host by host, nothing merged per copy"""
        Kh, _, _, hh, _ = self.kernel(th, ih)
        rs = int(rs) if rs is not None and int(rs) > int(r) else None
        key = ("cavgrid", hh, int(r), rs, self.kernel(t, i)[3], round(self.cavity_opening(), 3), CAVITY_SNUG,
               CAVITY_SNUG_MM)
        if key not in t.kernels:
            rel = self.cavity_room(t, i, th, ih, r)
            S = None
            if len(rel):
                S = np.zeros(np.array(Kh.shape) - np.array(self.kernel(t, i)[0].shape) + 1, np.float32)
                if rs is None:
                    S[rel[:, 0], rel[:, 1], rel[:, 2]] = np.maximum(self.cavity_snug(t, i, th, ih, r), 1e-6)
                else:
                    S[rel[:, 0], rel[:, 1], rel[:, 2]] = max(1.0 - CAVITY_SNUG, 1e-6)
                    rr = self.cavity_room(t, i, th, ih, rs)         # a subset: the host dilated further
                    if len(rr):
                        S[rr[:, 0], rr[:, 1], rr[:, 2]] = np.maximum(self.cavity_snug(t, i, th, ih, rs), 1e-6)
            t.kernels[key] = S
        return t.kernels[key]

    def _snug(self, A):
        """CAVITY_PREFER: per anchor of A (rows a, b, c: the anchors of a copy in the large cavities of one host) the
        bonus factor 1 - CAVITY_SNUG x f, f = how far it lies from the edges of A along x and y and above the edge
        below it (the cavity's walls and floor at the tight spacing), each capped at CAVITY_SNUG_MM, mean of the three:
        1 in a corner on the floor, 1 - CAVITY_SNUG in the middle"""
        lo = A.min(0)
        L = np.zeros(A.max(0) - lo + 1, bool)
        L[A[:, 0] - lo[0], A[:, 1] - lo[1], A[:, 2] - lo[2]] = True
        cap = max(1.0, CAVITY_SNUG_MM / self.pitch)

        def run(ax, both=True):
            """distance (voxels, 1 = at the edge) of each member to the nearest non-member along axis ax"""
            M = np.moveaxis(L, ax, 0)
            n = M.shape[0]
            ar = np.arange(n).reshape((-1,) + (1,) * (M.ndim - 1))
            d = ar - np.maximum.accumulate(np.where(~M, ar, -1), axis=0)
            if both:
                d = np.minimum(d, np.minimum.accumulate(np.where(~M, ar, n)[::-1], axis=0)[::-1] - ar)
            return np.moveaxis(d, 0, ax)
        f = sum(np.minimum(run(ax, ax < 2) - 1, cap) for ax in range(3)) / (3.0 * cap)
        return (1.0 - CAVITY_SNUG * f[A[:, 0] - lo[0], A[:, 1] - lo[1], A[:, 2] - lo[2]]).astype(float)

    def prepare(self, t: Template):
        """surface samples at this pitch, FCL model and orientation candidates of a template (each only once)"""
        if t.pts is None:
            pts = surface_points(np.asarray(t.mesh.vertices, float), np.asarray(t.mesh.faces), self.pitch / 3)
            q = np.round(pts / (self.pitch / 6)).astype(np.int64)        # dedupe finer than the voxel (fewer missed slivers)
            q -= q.min(0)
            key = (q[:, 0] * (q[:, 1].max() + 1) + q[:, 1]) * (q[:, 2].max() + 1) + q[:, 2]   # 1-D key: much faster unique
            _, keep = np.unique(key, return_index=True)
            t.pts = pts[keep]
        if t.bvh is None:
            t.bvh = make_bvh(t.mesh)
        if t.orients is None:
            self.orientations(t)

    def best_orientation(self, t: Template):
        """the orientation the Parts step shows: the best one of the packer's own pipeline (refinement, box fit, real
        O-XSEC), so the preview and the build agree. Returns (R, penalty, terms); t is not changed."""
        Rs, pen, terms, prio, mode = self.rulebook_candidates(t, 0.0)
        if mode != "auto":                    # upright / fixed: as imported or as the user turned it (base_rotation)
            p, tm = hp_penalty(t, Rs[0], prio, with_xsec=True)
            return Rs[0], float(p), tm
        i = int(np.argmin(pen))
        return Rs[i], float(pen[i]), terms[i]

    def rulebook_candidates(self, t: Template, delta):
        """candidate orientations and their rule-book penalties (orientation_penalties: the slow cross-section term
        for the best 24 only), Monte Carlo refinement, box fit and the real cross-section term of every candidate
        within delta of the best - once per shape and tolerance (RATE_CACHE: the Parts step's preview and the packer
        read the same entry, so every copy of a body shows and gets the rating of the first one rated)"""
        key = rating_key(t, self.s)
        if key is not None:
            key = key + (round(float(delta), 9),)
            with _RATE_LOCK:
                hit = _RATE_CACHE.pop(key, None)
                if hit is not None:
                    _RATE_CACHE[key] = hit                            # the newest last (least recently used first out)
            if hit is not None:
                self.timing["rating_cache_hit_n"] = self.timing.get("rating_cache_hit_n", 0) + 1
                Rs, pen, terms, mode = _rating_copy(hit)
                return Rs, pen, terms, part_weights(t, self.s), mode
        Rs, pen, terms, prio, mode = self._rulebook_candidates(t, delta)
        if key is not None:
            with _RATE_LOCK:
                _RATE_CACHE[key] = _rating_copy((Rs, pen, terms, mode))
                while len(_RATE_CACHE) > RATE_CACHE_N:
                    _RATE_CACHE.pop(next(iter(_RATE_CACHE)))
        return Rs, pen, terms, prio, mode

    def _rulebook_candidates(self, t: Template, delta):
        s = self.s
        mode = t.rules.get("orientation", "auto")
        Rs = allowed_candidates(t, s.orient_level)
        prio = part_weights(t, s)
        if mode in ("upright", "z-spin") and t.source != CAGE_SRC:      # v7: smallest footprint first, HP's spin
            Rs = v7_order(t, Rs, prio)                                    # terms break the ties (E1b)
        if mode == "auto":
            pen, terms = orientation_penalties(t, Rs, prio)
            Rs, pen, terms = self._refine_orientations(t, Rs, pen, terms, prio)
        else:
            pen, terms = np.zeros(len(Rs)), [None] * len(Rs)
        # orientations that cannot fit the empty box (inside the wall clearances) are useless
        fits = np.array([self._fits(t, R) for R in Rs])
        if fits.any() and not fits.all():
            if mode == "auto" and pen[~fits].min() < pen[fits].min() - 1e-9:
                self.log(f"knapsack:   {t.name}: HP-best orientation does not fit the box - using the best one that fits")
            keep_i = np.flatnonzero(fits)
            Rs, pen, terms = [Rs[i] for i in keep_i], pen[keep_i], [terms[i] for i in keep_i]
        if mode == "auto":
            pen, terms = self._real_xsec(t, Rs, pen, terms, prio, delta)
        return Rs, np.asarray(pen, float), terms, prio, mode

    def orientations(self, t: Template, delta=None):
        """the candidates of rulebook_candidates, the quality filter (tolerance delta, default orient_delta) and the
        Z spins"""
        s = self.s
        # quality filter: from quality 0.5 up a part keeps the rule-book best orientation (the one the Parts step
        # shows) and its near-ties; the packer then varies only its Z spins. Below 0.5 worse orientations may help
        # the packing. t.reserve: the best rejected ones that fit the empty box (a relaxed search is worth trying only
        # if there are any; when no candidate fits, rulebook_candidates keeps them all).
        d0 = orient_delta(part_quality(t, s))
        delta = d0 if delta is None else max(d0, float(delta))
        Rs, pen, terms, prio, mode = self.rulebook_candidates(t, delta)
        t.pen_lock = float(np.min(pen)) + d0 if mode == "auto" and len(pen) else float("inf")
        t.reserve = []
        if mode == "auto" and len(Rs) > 1:
            keep_i = [i for i in range(len(Rs)) if pen[i] <= pen.min() + delta]
            # K32: the lock holds the best orientations without O-RAMP too (a low part with a flat start): whether a
            # small start and end or a low part serves the build better is the build's objective's call (J: height,
            # the fused area per layer), not the part's alone. The lock reaches up to them, so they are no relaxed copies.
            w_r = float(prio.get("ramp", 0.0))
            if w_r > 0:                       # the lock's own tolerance d0, never a relaxed step's delta
                p0 = pen - w_r * np.array([float((tm or {}).get("ramp", 0.0)) for tm in terms])
                low = [i for i in range(len(Rs)) if p0[i] <= p0.min() + d0]
                hi = float(max(pen[i] for i in low))
                if hi > t.pen_lock:
                    t.pen_lock = hi + 1e-9
                    # every orientation the lock now holds is searched (in_lock reads pen_lock): none counts as locked
                    # without having been a candidate, and a relaxed step still begins where the lock ends
                    keep_i = sorted(set(keep_i) | {i for i in range(len(Rs)) if pen[i] <= t.pen_lock})
            t.reserve = [(Rs[i], float(pen[i]), terms[i]) for i in np.argsort(pen, kind="stable")
                         if i not in keep_i and self._fits(t, Rs[i])][:8]
            Rs, pen, terms = [Rs[i] for i in keep_i], pen[keep_i], [terms[i] for i in keep_i]
        t.orients, t.penalty, t.terms, t.n_free = list(Rs), np.asarray(pen, float), list(terms), len(Rs)
        t.spins, t.spin_base, t.ext, t.profiles = {}, {}, {}, {}
        if t.source == CAGE_SRC:
            self._cage_turns(t)
            return
        if mode == "fixed":
            return
        if part_grouping(t, s) == "grouped":
            self._add_spins(t, prio, mode)
        else:                                       # free copies: the Z spins of the kept orientations are candidates
            self._add_spins(t, prio, mode)
            keep_i = [i for i in range(len(t.orients)) if mode != "auto"       # v7: no "within delta" filter for the
                      or t.penalty[i] <= float(t.penalty.min()) + delta]       # operator's orientations (E2)
            t.orients, t.terms = [t.orients[i] for i in keep_i], [t.terms[i] for i in keep_i]
            t.penalty, t.n_free, t.spins, t.spin_base = t.penalty[keep_i], len(keep_i), {}, {}

    def _cage_turns(self, t):
        """the small-parts cage turns about Z only (orientation 'upright'), and its contents with it: they keep the
        orientations the cage packing gave them in the cage frame, but a content part whose penalty depends on its Z
        spin (O-LONGY, sideways warpage, ...) can leave its lock by the turn - the testbench's robust_tiny: 1.343 in
        the cage, 1.481 with the cage turned by 90 deg, the lock 1.393 (ORI-optimal FAIL). The turns that keep every
        content within its lock (or at its own penalty; cage_turn_cost) are the cage's lock (pen_lock). The others stay candidates outside it, as a relaxed orientation of
        a free part does: a fallback only where no turn in the lock fits (L0 before O-*: a cage that fits only turned
        never costs a part), charged by J1 and the placement cost through a penalty raised by the content's excess
        over its lock; the summary lists those contents as relaxed. With relax_orientation off they are dropped."""
        members = getattr(t, "cage_members", None)
        if not members or not t.orients:
            return
        cost = [cage_turn_cost(t, Rc, self.s)[0] for Rc in t.orients]
        keep = [i for i, c in enumerate(cost) if c <= 1e-9] or [int(np.argmin(cost))]
        if not self.s.relax_orientation:
            if len(keep) < len(t.orients):
                t.orients, t.terms = [t.orients[i] for i in keep], [t.terms[i] for i in keep]
                t.penalty, t.n_free = t.penalty[keep], len(keep)
            t.pen_lock = float(np.max(np.asarray(t.penalty, float)))
            return
        pen = np.asarray(t.penalty, float).copy()
        t.pen_lock = float(np.max(pen[keep]))
        for i, c in enumerate(cost):
            if i not in keep:
                pen[i] = max(float(pen[i]), t.pen_lock) + max(float(c), 1e-6)
        t.penalty = pen

    def add_loose(self, t):
        """the loosened orientations of t (LOOSEN), once per part: its best rejected candidates (t.reserve) and the
        tilts LOOSE_TILTS about X and Y of its two best locked orientations with different up directions, rated by
        the rule book (O-XSEC included), at most loose_band above the lock (a tilt within it is an equally good small
        change: no price), fitting the empty box and no worse in the L1 terms (face roles, load axis, holes) than its
        best locked orientation; the LOOSE_N with the lowest penalty are appended to t.orients (the indices before
        them keep theirs) and listed in t.loose_idx"""
        if getattr(t, "loose_idx", None) is not None:
            return t.loose_idx
        t.loose_idx = set()
        band = loose_band(t, self.s)
        if band <= 0 or not t.orients or not t.terms:
            return t.loose_idx
        n = t.n_free or len(t.orients)
        lock_i = [int(i) for i in np.argsort(t.penalty[:n], kind="stable") if in_lock(t, int(i))]
        if not lock_i:
            return t.loose_idx
        prio = part_weights(t, self.s)
        l1 = lambda tm: sum(float((tm or {}).get(k, 0.0)) for k in L1_TERMS)
        l1_best = min(l1(t.terms[i]) for i in lock_i)
        Rs = [self._box_spin(t, np.asarray(R, float)) for R, _, _ in (t.reserve or [])]
        flat = bool((t.info or {}).get("plate"))
        tilts = LOOSE_FLAT_TILTS if flat else LOOSE_TILTS
        n_res = len(Rs)
        ups = []
        for i in lock_i:                                       # the two best locked up directions
            z = np.asarray(t.orients[i][2], float)
            if any(float(np.abs(z - u).max()) < 1e-3 for u in ups):
                continue
            ups.append(z)
            R0 = np.asarray(t.orients[i], float)
            Rs += [self._box_spin(t, Rot.from_euler(ax, sg * a, degrees=True).as_matrix() @ R0)
                   for ax in ("x", "y") for a in tilts for sg in (1, -1)]
            if len(ups) >= 2:
                break
        hi = t.pen_lock + band
        out = []
        for j, R in enumerate(Rs):
            if not allowed_orientation(R, t.rules) or not self._fits(t, R):
                continue
            pen, tm = hp_penalty(t, R, prio, with_xsec=True)
            if pen <= hi and l1(tm) <= l1_best + 1e-6:
                # a flat part tilted - its thin axis neither vertical (flat) nor horizontal (upright): only for a
                # drastic gain (LOOSE_FLAT_TILT x the price)
                tilted = False
                if flat and (t.info or {}).get("_thin_axis") is not None:
                    z = abs(float(np.asarray(R, float)[2] @ np.asarray(t.info["_thin_axis"], float)))
                    tilted = 0.02 < z < 0.98
                out.append((float(pen), R, tm, tilted))
        # the free ones (within the lock) take at most half of the places: the others are the real loosening
        out.sort(key=lambda c: c[0])
        seen = [np.asarray(R, float) for R in t.orients]          # one place per pose (within 1 deg): an X and a Y
        uniq = []                                                  # tilt of a square plate turn into the same pose
        for c in out:
            if min(float(np.abs(q - c[1]).max()) for q in seen) >= 0.02:
                uniq.append(c); seen.append(np.asarray(c[1], float))
        out = uniq
        per_up, varied = {}, []                          # at most two per up direction (the rest are turns about Z)
        for c in out:
            key = tuple(np.round(np.asarray(c[1], float)[2], 2).tolist())
            if per_up.get(key, 0) < 2:
                per_up[key] = per_up.get(key, 0) + 1
                varied.append(c)
        out = varied
        if flat and (t.info or {}).get("_thin_axis") is not None:
            # a flat part: the best of each kind (flat, 30, 60 deg, upright) first, then the second best of each - the
            # cheapest kind alone would fill every place (the 30 deg tilts of the user's 188 x 182 mm base plate left no
            # place for its 60 deg ones, 2026-12-03)
            ta = np.asarray(t.info["_thin_axis"], float)
            kind = lambda c: min((0, 30, 60, 90), key=lambda a: abs(a - math.degrees(math.acos(
                min(1.0, abs(float(np.asarray(c[1], float)[2] @ ta)))))))
            groups = {}
            for c in out:
                groups.setdefault(kind(c), []).append(c)
            ranked = sorted(groups.values(), key=lambda g: g[0][0])
            out = [g[r] for r in range(max(len(g) for g in ranked)) for g in ranked if r < len(g)] if ranked else []
        free = [c for c in out if c[0] <= t.pen_lock + 1e-6][:LOOSE_N // 2]
        above = [c for c in out if c[0] > t.pen_lock + 1e-6]
        pick = free + above[:LOOSE_N - len(free)]
        have = np.asarray(t.orients, float)
        t.loose_mult = {}
        for pen, R, tm, tilted in pick:
            if float(np.abs(have - R).max(axis=(1, 2)).min()) < 0.02:     # the same pose as one it has (1 deg)
                continue
            t.orients.append(R); t.penalty = np.r_[np.asarray(t.penalty, float), pen]; t.terms.append(tm)
            have = np.asarray(t.orients, float)
            t.loose_idx.add(len(t.orients) - 1)
            if tilted:
                t.loose_mult[len(t.orients) - 1] = LOOSE_FLAT_TILT
        return t.loose_idx

    def _box_spin(self, t, R):
        """R turned about Z to the smallest footprint (15 deg steps) that fits the box: a tilt of a locked orientation
        keeps that orientation's turn, which can be 45 deg off the part's own axes (a 188 x 182 mm plate tilted by 30
        deg took a 259 x 227 mm footprint instead of 188 x 166)"""
        hv = np.asarray(t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices, float)
        best, area = np.asarray(R, float), float("inf")
        for a in range(0, 180, 15):
            Ra = Rot.from_euler("z", a, degrees=True).as_matrix() @ np.asarray(R, float)
            e = np.ptp(hv @ Ra.T, axis=0)
            if e[0] * e[1] < area - 1e-6 and self._fits(t, Ra):
                best, area = Ra, float(e[0] * e[1])
        return best

    def reorient(self, t, delta):
        """the orientation list of t again with the quality tolerance delta (the relaxed search); caches reset"""
        t.orients, t.kernels, t.ext, t.profiles, t.loose_idx = None, {}, {}, {}, None
        self.orientations(t, delta)

    def _real_xsec(self, t, Rs, pen, terms, prio, delta):
        """the real O-XSEC term of every candidate that can pass the quality filter: orientation_penalties computes it
        for its best 24 by the other terms, over all candidates (in a short box maybe none of them fits), and gives the
        others an estimate, which then decides the decoder's choice, J's quality term and the report. The other terms
        are a lower bound of a total, so the candidates are re-scored in that order until the bound exceeds the best
        total + delta. O-XSEC only depends on the z row of the rotation (Z spins share it)."""
        w = float(prio.get("xsec", 0.0))
        if w <= 0 or not len(Rs):
            return pen, terms
        pen, terms = np.array(pen, float), list(terms)
        fast = pen - w * np.array([float((tm or {}).get("xsec", 0.0)) for tm in terms])
        cache, best = {}, float("inf")
        for i in np.argsort(fast, kind="stable"):
            if fast[i] > best + delta + 1e-3:
                break
            key = tuple(np.round(Rs[i][2], 4).tolist())
            if key not in cache:
                cache[key] = xsec_term(t, Rs[i], prio)
            p, tm = hp_penalty(t, Rs[i], prio)
            pen[i], terms[i] = p + w * cache[key], dict(tm, xsec=round(float(cache[key]), 3))
            best = min(best, pen[i])
        return pen, terms

    def _fits(self, t, R):
        s = self.s
        inner = np.array([s.box[0] - 2 * s.wall_xy, s.box[1] - 2 * s.wall_xy, s.box[2] - s.wall_z - s.wall_top]) + 1e-3
        hv = t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices
        return bool(np.all(np.ptp(hv @ R.T, axis=0) <= inner))

    def _add_spins(self, t, prio, mode):
        """Grouped copies share one orientation up to a rotation about Z (K19: HP56 p11 repeatability, p9 varied Z
        rotation for the printheads). Long warpage-prone parts keep the direction of their long axis (HP56 p14): half
        turns only. Spins that are not candidates yet are appended after orients[:n_free]; O-XSEC only depends on the
        z row of the rotation, so a spin's penalty is its fast penalty plus the candidate's cross-section term."""
        long_warp = bool(t.info.get("long_thin") or (t.info.get("plate") and t.info.get("big")))
        angles = (180,) if long_warp else (90, 180, 270)
        for i in range(t.n_free):
            out = [i]
            for a in angles:
                Rz = Rot.from_euler("z", a, degrees=True).as_matrix() @ t.orients[i]
                d = np.abs(np.asarray(t.orients) - Rz).max(axis=(1, 2))
                j = int(np.argmin(d))
                if d[j] < 1e-3:
                    if j not in out:
                        out.append(j)
                    continue
                if not allowed_orientation(Rz, t.rules) or not self._fits(t, Rz):
                    continue
                if mode == "auto":
                    p, tm = hp_penalty(t, Rz, prio)
                    xs = float((t.terms[i] or {}).get("xsec", 0.0))
                    p, tm = p + float(prio.get("xsec", 0.0)) * xs, dict(tm, xsec=xs)
                else:
                    p, tm = 0.0, None
                t.orients.append(Rz); t.penalty = np.r_[t.penalty, p]; t.terms.append(tm)
                out.append(len(t.orients) - 1)
            t.spins[i] = out
            for j in out:
                t.spin_base.setdefault(j, i)

    def family_set(self, t, i):
        """the orientations a grouped copy may use when its family orientation is i (i and its Z spins)"""
        if not t.spins:
            return [i]
        return t.spins.get(t.spin_base.get(i, i), [i])

    def _refine_orientations(self, t, Rs, pen, terms, prio):
        """Monte Carlo refinement of the orientation: random rotations around the best candidates with a shrinking
        step, scored with the fast penalty (no O-XSEC); a better orientation is re-scored with the cross-section term
        and added as a new candidate. Deterministic per part geometry (not its name: pack() renames duplicates), so
        parallel processes, a renamed copy and the Parts step see identical lists."""
        n_it = dict(fast=0, normal=24, thorough=48).get(self.s.orient_level, 24)
        if n_it == 0 or len(Rs) == 0:
            return Rs, pen, terms
        rng = np.random.default_rng(geometry_seed(t.mesh))
        Rs, pen, terms, new = list(Rs), np.asarray(pen, float), list(terms), []
        for k in np.argsort(pen)[:4]:
            Rb, step = Rs[k], 20.0
            pb = p0 = hp_penalty(t, Rb, prio)[0]
            for _ in range(n_it):
                ax = rng.normal(size=3); ax /= np.linalg.norm(ax) + 1e-12
                Rc = Rot.from_rotvec(ax * math.radians(step * rng.uniform(0.3, 1.0))).as_matrix() @ Rb
                pc = hp_penalty(t, Rc, prio)[0]
                if pc < pb - 1e-6:
                    Rb, pb = Rc, pc
                else:
                    step = max(3.0, step * 0.92)
            if pb < p0 - 1e-6:
                tot, tm = hp_penalty(t, Rb, prio, with_xsec=True)
                if tot < pen[k] - 0.01 and not any(np.abs(Rb - X).max() < 1e-3 for X, _, _ in new):
                    new.append((Rb, tot, tm))
        if new:
            Rs += [X for X, _, _ in new]; pen = np.r_[pen, [v for _, v, _ in new]]; terms += [tm for _, _, tm in new]
        return Rs, pen, terms

    def kernel(self, t: Template, i: int):
        """(voxel kernel, origin, centre, hash, voxels per layer) of orientation i. The kernel is the part as other
        parts see it (P-NEST cavity model): its surface voxels with the closed voids filled, and the cavities behind an
        opening narrower than nest_min_cavity_mm (seal_cavities) or, with nest_cavities off, everything it encloses
        along a straight line (line_fill) closed; the other open cavities stay free. Centre, layer counts and the XY
        columns of P-HOMOG are those of the part itself (closed voids filled)."""
        if i not in t.kernels:
            R = t.orients[i]
            q = t.pts @ R.T
            o = q.min(0)
            idx = np.floor((q - o) / self.pitch).astype(int)
            K0 = np.zeros(idx.max(0) + 1, bool)
            K0[idx[:, 0], idx[:, 1], idx[:, 2]] = True
            K = fill_holes(K0)
            Ke = K
            tc = time.time()
            if not getattr(self.s, "nest_cavities", True):
                Ke = line_fill(K)
            elif self.seal_r:
                sp = self.seal_points(t)
                if len(sp):                                       # the plugs of t's narrow openings, in this orientation
                    j = np.floor((sp @ R.T - o) / self.pitch).astype(int)
                    j = j[np.all((j >= 0) & (j < np.array(K0.shape)), axis=1)]
                    K1 = K0.copy()
                    K1[j[:, 0], j[:, 1], j[:, 2]] = True
                    Ke = fill_holes(K1) | K
            self.timing["cavities"] = self.timing.get("cavities", 0.0) + time.time() - tc
            self.timing["cavities_n"] = self.timing.get("cavities_n", 0) + 1
            prof = K.sum(axis=(0, 1)).astype(np.float32)          # voxels per layer (the thermal term: layer_area)
            t.kernels[i] = (Ke, o, np.argwhere(K).mean(0), hash((Ke.shape, np.packbits(Ke).tobytes())), prof)
            W = K.sum(axis=2).astype(np.float32)                   # XY columns (P-HOMOG of the objective)
            t.kernels[("col", i)] = (W / max(float(W.sum()), 1.0), o[:2].copy(), self.pitch)
        return t.kernels[i]

    def seal_points(self, t: Template):
        """P-NEST minimum cavity: points (part coordinates) that plug the openings of t's cavities narrower than
        nest_min_cavity_mm - found once per part on a grid in its own frame (seal_cavities: the holes that walls
        thickened by seal_r voxels enclose, grown back to the walls), the plug being the part of that region next to
        the outside, sampled 8 times per voxel. Every orientation's kernel adds them and fill_holes closes the cavity
        behind. Empty for a part without such a cavity (a look on the 2x coarser grid decides that first)."""
        key = ("seal", self.pitch, self.seal_r)
        if key not in t.kernels:
            out = np.zeros((0, 3))
            o = t.pts.min(0)
            idx = np.floor((t.pts - o) / self.pitch).astype(int)
            K = np.zeros(idx.max(0) + 1, bool)
            K[idx[:, 0], idx[:, 1], idx[:, 2]] = True
            K = fill_holes(K)
            Dc = dilate(pool2(K), -(-self.seal_r // 2) + 1)
            if (fill_holes(Dc) & ~Dc).any():
                S = seal_cavities(K, self.seal_r)
                if S.any():
                    lab, _ = label(np.pad(~(K | S), 1, constant_values=True))
                    outside = (lab == lab[0, 0, 0])[1:-1, 1:-1, 1:-1]
                    plug = S & binary_dilation(outside, iterations=2)
                    c = np.argwhere(plug).astype(float)
                    sub = np.array([(x, y, z) for x in (0.25, 0.75) for y in (0.25, 0.75) for z in (0.25, 0.75)])
                    out = ((c[:, None, :] + sub[None]).reshape(-1, 3)) * self.pitch + o
            t.kernels[key] = out
        return t.kernels[key]

    def lines(self, t: Template, i: int, r: int, f):
        """line_maps of kernel i dilated by r (r = 0: the kernel itself; anchored r voxels lower) for the line family f
        (P-NEST extraction; dilate_line_maps: the extremes over the ball, no 3-d dilation)"""
        key = ("lm", i, r, f)
        if key not in t.kernels:
            t.kernels[key] = line_maps(self.kernel(t, i)[0], f) if r <= 0 else dilate_line_maps(self.lines(t, i, 0, f), f, r)
        return t.kernels[key]

    def layer_area(self, t: Template, i: int):
        """fused area of orientation i per layer of its voxel kernel, in voxel cells (mm² / pitch²), for the
        placement's thermal term: the exact profile J uses (orient_profile, cached per Z row, so Z spins share it)
        averaged over each layer. Not the kernel's own voxels: they count every voxel the surface samples touch plus
        the filled interior, 1.3 - 2x the real area of a thin-walled part (a thin plate also in one layer more), which
        would put the placement's peak / onset / finish thresholds below J's. Only computed where that term is on."""
        key = ("area", i)
        if key not in t.kernels:
            K, o = self.kernel(t, i)[:2]
            ex = np.maximum(np.asarray(orient_profile(t, i), float), 0.0)
            zb = float((np.asarray(t.mesh.vertices) @ t.orients[i][2]).min())   # the profile starts at the lowest point
            vol = np.r_[0.0, np.cumsum(ex) * CS_FINE]             # volume below each CS_FINE step of the profile
            edges = np.arange(K.shape[2] + 1) * self.pitch + float(o[2]) - zb     # the kernel's layers
            t.kernels[key] = (np.diff(np.interp(edges, np.arange(len(vol)) * CS_FINE, vol)) / self.pitch ** 3).astype(np.float32)
        return t.kernels[key]

    def dilated(self, t: Template, i: int, r: int):
        """kernel i padded by r and dilated by its gap ball (cached: used for every stamp and larger-gap check)"""
        key = ("d", i, r)
        if key not in t.kernels:
            t.kernels[key] = dilate(self.kernel(t, i)[0], r)
        return t.kernels[key]

    def _family(self, t, same):
        """what the placement score needs about the copies of a grouped family that are already placed"""
        lo = np.array([p.lo for p in same]); hi = np.array([p.hi for p in same])
        mid = (lo + hi) / 2.0
        size = np.min(hi[:, :2] - lo[:, :2], axis=1)
        band = family_band(self.s, same)
        lab, lv = family_levels(lo[:, 2], band)
        ref = family_ref(same)
        return dict(c=mid.mean(0)[:2] / self.pitch, base=float(np.median(lo[:, 2])), levels=lv,
                    counts=np.bincount(lab, minlength=len(lv)), quota=level_quota(t, ref.orient_index, self.ctx, t.qty)[0],
                    lo=lo, hi=hi, mid=mid, size=size, ref=ref.orient_index, band=band,
                    lv_lo=np.array([lo[lab == k, 2].min() for k in range(len(lv))]),
                    lv_hi=np.array([lo[lab == k, 2].max() for k in range(len(lv))]))

    def _level_of(self, fam, zb):
        """(level index, on a level) of bottoms zb (mm) for a grouped family's next copy: one plane - within
        max(LEVEL_TOL, half a voxel) of a level's height; a stagger band - the level's bottoms with this one still span
        at most the band (0.1 mm margin: J counts the copies' exact bottoms), the level family_levels gives it"""
        zb = np.asarray(zb, float)
        if fam["band"] <= LEVEL_TOL + 1e-9:
            D = np.abs(zb[:, None] - np.asarray(fam["levels"])[None, :])
            return np.argmin(D, axis=1), np.min(D, axis=1) < max(LEVEL_TOL, 0.5 * self.pitch)
        # as family_levels assigns (J, the audit): the level whose lowest bottom is at or below zb, when zb is within the
        # band above it; else the next level, when zb becomes its lowest bottom and its copies stay within the band
        lo_l, hi_l, b = np.asarray(fam["lv_lo"]), np.asarray(fam["lv_hi"]), float(fam["band"])
        L = len(lo_l)
        k = np.searchsorted(lo_l, zb, side="right") - 1
        kc = np.clip(k, 0, L - 1)
        on_k = (k >= 0) & (zb <= lo_l[kc] + b - 0.1)
        k1 = np.clip(k + 1, 0, L - 1)
        on_k1 = (~on_k & (k + 1 < L) & ((k < 0) | (zb > lo_l[kc] + b + 1e-6)) & (hi_l[k1] - zb <= b - 0.1))
        far = np.argmin(np.abs(zb[:, None] - np.asarray(fam["levels"])[None, :]), axis=1)
        return np.where(on_k, kc, np.where(on_k1, k1, far)), on_k | on_k1

    # ---- main loop
    def run(self, templates, order, seed=0, max_verify=300, topk=12, forced=None, state=None, snapshots=None,
            exact=True, strategy=None, policy=None, on_place=None, deadline=None, hints=None, follow=False):
        """Greedy placement of the copies in `order` (template indices), floor first; returns (placed, unplaced).
        The global optimizer uses it as its decoder:
          forced     orientation index per position (an optimizer gene) instead of the search over all candidates;
                     a grouped copy tries the Z spins of its family orientation; the others are only a fallback
          state      PackState to resume from (the first state.n positions are taken from it)
          snapshots  dict that receives the PackState after every position (prefix cache)
          exact      False: voxel check only (coarse decoder); every final layout is decoded with the exact check
          strategy   (floor-weight multiplier, corner bias x, corner bias y[, thermal multiplier[, room]]) instead
                     of the seed's (strategy_fields; room scales the look-ahead of grouped copies, ROOM_W; 1 without a
                     strategy)
          policy     index into PLACE_POLICIES per position (an optimizer gene); None = the full pull, no anchor
          on_place   callback(placement) after each placed copy (live frames)
          deadline   time.time() after which the run stops with OutOfTime (checked per copy, orientation and
                     verified position: a full-resolution decode can take far longer than the greedy run when many
                     copies find no place); None = no limit
          hints      {(template index, copy): (orientation index, R, t)}: the pose of each copy in the coarse decode of
                     the same solution (knapsack_optimizer.OPT_COARSE_POSE, research item 10c). An exact decode
                     whose copy finds no place - before its relaxed fallback (a locked pose) or before it is left out -
                     tries that pose mapped to the fine grid and the anchors within COARSE_POSE_R voxels, each checked
                     exactly by _try (limits, way-out, FCL gap): the voxel spacing of the fine grid is a conservative
                     filter, the exact check decides (sparrow / jagua-rs accept what the exact check accepts)
          follow     with hints: every copy tries its coarse pose first (a locked one; a relaxed one only after the
                     locked orientations), the search only where the exact check refuses it - the coarse layout
                     reproduced at full resolution wherever it is exact (the optimizer's rescue decode of a candidate
                     that lost copies)"""
        s, N, q, ctx = self.s, self.N, self.q, self.ctx
        rnd = random.Random(seed)
        if strategy is None:
            wx, wy = (0.04, 0.02) if seed == 0 else (rnd.uniform(0, 0.08), rnd.uniform(0, 0.08))
            wmul = rnd.choice([0.4, 0.7, 1.0, 1.5]) if seed >= 2 and ctx.floor_weight else 1.0
            # thermal strength: weaker while the volume is scarce (fitting every part comes first, L0 / J)
            tmul = (1.0 - 0.7 * ctx.sch, 0.3, 0.0)[seed] if seed < 3 else rnd.choice([0.0, 0.3, 1.0, 2.0])
            room = 1.0
        else:
            wmul, wx, wy, tmul, room = strategy_fields(strategy)
            if tmul is None:
                tmul = 1.0 - 0.7 * ctx.sch
        room_w = ROOM_W * room                                    # U-GROUP look-ahead (_room_score)
        wx, wy = wx * (1 - q), wy * (1 - q)                       # quality: less corner bias
        W_RAISE = float(ctx.floor_weight) * wmul                 # growing the build costs W x gravity (P-FLOOR)
        # a relaxed build may grow up to H_cap; above it growing costs the full floor weight, as in a scarce build
        W_CAP = max(0.0, float(s.floor_weight) * wmul - W_RAISE) if s.floor_mode != "off" else 0.0
        if W_RAISE:                                                # keep parts together: one free floor area, not slivers
            wx, wy = max(wx, 0.012), max(wy, 0.006)
        st = state.copy() if state is not None else self.empty_state()
        occ, raw, layer, cells = st.occ, st.raw, st.layer, st.cells
        placed, unplaced, copies = st.placed, st.unplaced, st.copies
        top_cur, top_occ = st.top_cur, st.top_occ                 # build top / top of the dilated occupancy (voxels)
        lim_lo, lim_hi = self.lim_lo, self.lim_hi
        base_gap = min(self.part_gap(t) for t in templates)
        failed = set()                                            # (part, orientation set) that found no place
        t0 = time.time()
        cen_box = (N - 1) / 2.0
        wz = int(self.w_lo[2])
        span = np.maximum(self.in_hi - self.in_lo, 1)
        band_w = max(BAND_MM - s.wall_xy, 1.0)
        H_ref = wz + ctx.H_min / self.pitch                       # expected build top (voxels): P-LOW lowest quarter
        # thermal term (jump_terms in the voxel grid, ProfileCost.layers - 6.3's thermal() closure): reference area per
        # layer in voxel cells, onset layers; peaks, start and finish against the larger of it and the density target's
        # middle (A_pk), as J (USER 2026-12-07); their weights J's (DEC_J_WEIGHTS)
        pcost = ProfileCost.layers(ctx, self.pitch, wz, H_ref, int(N[2]), settings=s)
        T_vox, k_on = pcost.ref, pcost.k_on

        def thermal(prof):
            """increase of the thermal cost of the layer profile for every bottom layer z of a part: peak / onset
            (mm units) and the jumps over L1 between neighbouring layers and over jump_5mm across k5 layers (about
            5 mm), from below the part to above it. Below the expected build top H_ref every window counts (empty
            layers there will be filled); above it a window into empty powder is the build's end, not a jump."""
            return pcost.sweep(layer, prof)
        # DEC_EXACT_RERANK: J's own cost on the build's 1 mm profile (A1, built when first needed, then kept up to date)
        pj = ProfileCost.j(ctx, top_mm=H_ref * self.pitch if RERANK_TOP else None) \
            if DEC_EXACT_RERANK and T_vox > 0 else None
        A1 = [None, None]                                         # the 1 mm profile and its cost (pj)

        def prof1():
            if A1[0] is None:
                A1[0] = build_profile(placed, ctx.nz)
            if A1[1] is None:
                A1[1] = float(pj.cost(A1[0])[0])
            return A1[0]
        H_cap = wz + ctx.H_cap / self.pitch if math.isfinite(ctx.H_cap) else float("inf")
        if not math.isfinite(H_cap):
            W_CAP = 0.0
        # spectra of occ / raw (and of the coarse grid) while no copy is stamped: a copy that found no place, the
        # relaxed fallback or a larger kernel correlate the same grids again (grid version = copies placed)
        gsp = SpectrumCache(n=4)
        tgrid = {}                                                # gap -> [copies stamped, grid] (tight_occ)

        def tight_occ(g):
            """P-NEST precise cavities: the walls and every placed part dilated by the pair's tight radius (tight_r) for
            a copy of gap g - kept from copy to copy, each placed part stamped once (the grid tight_positions built for
            every copy anew; the same content)"""
            e = tgrid.get(g)
            if e is None:
                e = tgrid[g] = [0, self.walls(np.zeros(self.N, bool))]
            for p in placed[e[0]:]:
                if p.abc is not None:
                    rp = self.tight_r(max(g, float(p.gap_req)))
                    self._stamp(e[1], self.dilated(p.template, p.orient_index, rp), np.array(p.abc) - rp)
            e[0] = len(placed)
            return e[1]

        def tick():
            if self.cancel():
                raise Cancelled()
            if deadline is not None and time.time() > deadline:
                raise OutOfTime()
        for n in range(st.n, len(order)):
            tick()
            ti = order[n]
            t = templates[ti]
            copies[ti] = copies.get(ti, 0) + 1
            self.progress(dict(stage="placing", index=n, total=len(order), part=f"{t.name}_{copies[ti]}",
                               done=self.done_offset + n, total_all=self.total_all or len(order), estimate_s=self.estimate_s))
            self.prepare(t)
            g_t = self.part_gap(t)
            r_t = self.dil_of(g_t)
            pc_ = ctx.part(t)
            prio, q_t = pc_["prio"], pc_["q"]
            gw = (1.0 + q * prio.get("jobh", 0.0) * ctx.sch) * ctx.gravity(t)   # HP56 p19: short builds (scaled by scarcity)
            same = [p for p in placed if p.template is t]
            fam = self._family(t, same) if pc_["grouped"] and same else None
            # P-NOARRAY: the placed copies of a dense part (HP56 p15: not along clear array patterns)
            lpeers = np.array([float(p.lo[2]) for p in placed if ctx.part(p.template).get("long")]) \
                if pc_.get("long") and q_t > 0 else np.zeros(0)               # P-LOW: thin & long parts' bottoms
            dpeers = [((p.lo[0] + p.hi[0]) / 2, (p.lo[1] + p.hi[1]) / 2, float(p.lo[2]), float(p.hi[2]),
                       float(p.hi[0] - p.lo[0]), float(p.hi[1] - p.lo[1]), p.orient_index)
                      for p in same if p.lo is not None] if pc_.get("dense") and q_t > 0 else []
            vol_t = pc_["vol"]
            # P-JUMPS while placing (thermal): the build's fused area per layer is a build property (L4) that J counts
            # whatever the parts' quality - so every copy steers by it, a quality-0 part too while the volume is not
            # scarce (the owner's build of 2026-12-07 at quality 0: no copy looked at the profile, 30 clips started on
            # one layer); a scarce volume (sc 1) keeps quality-0 parts dense (quality: part quality vs quantity). The
            # volume's scarcity, not the height's (sch): a sparse build counts its height as scarce, and there the term
            # still turns and staggers parts - the height it may buy is bounded below (TH_GROW_MM; the allowance is 0)
            th_w = max(q_t, 1.0 - ctx.sc) * prio["layer"] * TH_PLACE_W * tmul if T_vox > 0 else 0.0
            th_cache = {}
            z_low = None                                  # voxel layer of the bottom above which a P-LOW part is out
            if th_w and (pc_["low"] or pc_["floor"]):
                if pc_["floor"]:
                    z_low = wz + (LONG_BAND * (1.0 - ctx.sch) if pc_["long"] else 0.0) / self.pitch
                else:
                    z_low = wz + (0.25 if pc_["plate"] else 0.5) * (max(H_ref, top_cur) - wz)

            def level_thermal(i, feas):
                """the thermal increase of the copy at each position (thermal() of orientation i at the position's
                bottom layer). A grouped copy that opens a level - the family's first copy, or one off the family's
                levels - brings the copies that will join it there (U-GROUP: their bottoms in one plane, or within the
                stagger band): its level is judged by min(quota, copies left) x its profile (LEVEL_TH), so a family
                does not put 30 bottoms on the layer where one copy's own step looked harmless; joining a level adds its
                own profile - in a band at the height that smooths the build most"""
                zi = np.clip(feas[:, 2], 0, int(N[2]) - 1)
                if i not in th_cache:
                    prof = self.layer_area(t, i)
                    m = 1
                    if LEVEL_TH and pc_["grouped"] and t.qty > copies[ti]:
                        quota = fam["quota"] if fam is not None else level_quota(t, i, ctx, t.qty)[0]
                        m = min(int(quota), t.qty - copies[ti] + 1)
                    # judged as one plane also with a stagger band (a ramp over the band looked less crowded and put
                    # levels where the family had no room: a stand-in split 7 levels instead of 4, 0 with this and
                    # the room check of _room_score)
                    th_cache[i] = (thermal(prof), thermal(m * prof) if m > 1 else None)
                    th_m[i] = m
                g1, gm = th_cache[i]
                out = g1[np.minimum(zi, len(g1) - 1)]
                if gm is not None:
                    if fam is None:
                        return gm[np.minimum(zi, len(gm) - 1)]
                    elo = orient_ext(t, i)[0]
                    zb = feas[:, 2] * self.pitch + (elo - self.kernel(t, i)[1])[2]
                    out = np.where(self._level_of(fam, zb)[1], out, gm[np.minimum(zi, len(gm) - 1)])
                return out
            th_m = {}                                     # orientation -> the level multiplier of level_thermal

            def th_bound(i):
                """the thermal term's lower bound of orientation i (entry's): its best layer, saturated"""
                level_thermal(i, np.zeros((1, 3), int))
                gmin = th_w * min(float(x.min()) for x in th_cache[i] if x is not None)
                return min(0.0, TH_CAP * gmin / (TH_CAP + abs(gmin)))

            def rerank(i, feas, sc):
                """DEC_EXACT_RERANK (research item 2b): the voxel thermal term of these few positions replaced by
                J's own cost change on the build's 1 mm profile (orient_profile at each position's exact bottom, x the
                level multiplier of level_thermal; jump_cost_rows with the hull held open up to the expected top),
                weighed and saturated alike and never below the orientation's bound (the search order stays exact)"""
                if pj is None or not th_w or not len(feas):
                    return sc
                tr_ = time.time()
                th_v = th_w * level_thermal(i, feas)
                m = th_m.get(i, 1)
                mult = np.ones(len(feas))
                if m > 1:
                    if fam is None:
                        mult[:] = m
                    else:
                        zb0 = feas[:, 2] * self.pitch + (orient_ext(t, i)[0] - self.kernel(t, i)[1])[2]
                        mult = np.where(self._level_of(fam, zb0)[1], 1.0, float(m))
                _, _, tr0, vlo_, _ = self.pose(t, i, np.zeros(3), lim_lo, lim_hi)
                elo, ehi = orient_ext(t, i)
                z0 = feas[:, 2] * self.pitch + float(tr0[2])          # the pose's clamp along z, vectorised
                zb = elo[2] + z0 + np.maximum(lim_lo[2] - (elo[2] + z0), 0.0) - np.maximum(ehi[2] + z0 - lim_hi[2], 0.0)
                key = np.round(zb, 6) + 1e6 * mult
                uk, first, inv = np.unique(key, return_index=True, return_inverse=True)
                prof = orient_profile(t, i)
                P = np.stack([mult[b] * profile_at(prof, float(zb[b]), ctx.nz) for b in first])
                th_x = th_w * pj.rows(prof1(), P, A1[1])[inv]
                sat = lambda x: TH_CAP * x / (TH_CAP + np.abs(x))
                out = sc - sat(th_v) + np.maximum(sat(th_x), th_bound(i))
                self.timing["rerank"] = self.timing.get("rerank", 0.0) + time.time() - tr_
                self.timing["rerank_n"] = self.timing.get("rerank_n", 0) + len(feas)
                return out

            def push(i, F, S):
                """candidates F of orientation i with their scores S onto the heap (re-ranked: DEC_EXACT_RERANK)"""
                S = rerank(i, F, S)
                for v, b in zip(S, F):
                    heapq.heappush(heap, (float(v), i, tuple(int(x) for x in b)))
            # P-NEST large cavities (CAVITY_PREFER): the bonus of a position in an open cavity of a placed host - not
            # for a thin & long or critical part (P-LOW / U-CRIT, L2: its floor walls decide)
            cav_w = 0.0
            if CAVITY_PREFER and placed and getattr(s, "nest_cavities", True) and not pc_["floor"]:
                cav_w = CAVITY_W * (CAVITY_ROOMY + (1.0 - CAVITY_ROOMY) * (1.0 if s.floor_mode == "always" else ctx.sch))
            cav, cav_last, cav_fail = {}, [None, None, None, None], 0
            # the placed parts with a large cavity (cavity_count, cached per host kernel): the only hosts cav_info and
            # cav_maybe look at - most parts have none, so a copy pays one cached lookup per placed part
            cav_hosts = self.cavity_hosts(placed) if cav_w else []
            # the run's height target before this copy (voxels): the relaxed cap - the compact height plus the
            # allowance, which holds the spreading height of a roomy build - or the build's top when that is higher
            cav_top = max(top_cur, H_cap if math.isfinite(H_cap) else H_ref)

            def cav_size(i):
                """CAVITY_PREFER: the bonus' size factor of orientation i - min(1, cube root of its box volume /
                CAVITY_REF_MM), at least 0.1"""
                e0, e1 = orient_ext(t, i)
                v = float(np.prod(np.maximum(e1 - e0, 1e-3))) ** (1.0 / 3.0)
                return min(1.0, max(0.1, v / CAVITY_REF_MM))

            def cav_info(i):
                """CAVITY_PREFER: the placed hosts at least as large on every axis with a large cavity that holds
                orientation i (cavity_grid at the pair's tight radius: (host, its anchor, grid)) and the bonus there
                (cav_w x the copy's size factor, cav_size); None: no such host"""
                if i not in cav:
                    ks = np.array(self.kernel(t, i)[0].shape)
                    hs = []
                    for p in cav_hosts:
                        if np.any(np.array(self.kernel(p.template, p.orient_index)[0].shape) < ks):
                            continue
                        gp = max(g_t, float(p.gap_req))
                        rs = {"safe": packer_spacing(gp, self.pitch, "safe"), "pack": self.dil_of(gp)}.get(CAVITY_SNUG_AT)
                        S = self.cavity_grid(t, i, p.template, p.orient_index, self.tight_r(gp), rs)
                        if S is not None:
                            # with the cavity's floor for this copy: the lowest anchor the host has for it
                            hs.append((p, np.asarray(p.abc, int), S, int(np.argmax(S.any(axis=(0, 1))))))
                    cols = None
                    if hs:                                    # the (a, b) columns of the hosts' anchor boxes: one gather
                        cols = np.zeros((int(N[0]), int(N[1])), bool)    # picks the few anchors worth a lookup
                        for _, b, S, _ in hs:
                            cols[max(b[0], 0):b[0] + S.shape[0], max(b[1], 0):b[1] + S.shape[1]] = True
                    cav[i] = dict(hosts=[h[0] for h in hs], grids=hs, cols=cols, w=cav_w * cav_size(i)) if hs else None
                return cav[i]

            def cav_eval(i, feas):
                """per anchor of orientation i: in a large cavity of a placed host (cav_info), and the bonus there - snug
                against its walls and floor (cavity_grid's factor) - with the gravity of the cavity's floor above its
                host's bottom: on that floor a copy is as low as on the host's own (in a scarce build gravity would
                otherwise send it to any free floor); above it gravity counts as in the open, so a cavity fills from
                its floor (CAVITY_FLOOR; off: all of the height above the host's bottom waived - the cups of a roomy
                build hung 10 - 20 mm above the floor of their box, the room under them lost); an anchor in two
                hosts: the better one"""
                if cav_last[0] is feas and cav_last[1] == i:       # the array score() just looked at (the open candidates)
                    return cav_last[2], cav_last[3].copy()
                inn, bon = np.zeros(len(feas), bool), np.zeros(len(feas))
                c = cav_info(i) if cav_hosts else None
                if c is None or not len(feas):
                    return inn, bon
                if len(feas) > 64:
                    cav_last[:] = [feas, i, inn, bon]
                near = np.flatnonzero(c["cols"][feas[:, 0], feas[:, 1]])
                if not len(near):
                    return inn, bon
                fn = feas[near]
                for p, b, S, zf in c["grids"]:
                    rel = fn - b
                    k = np.flatnonzero(np.all((rel >= 0) & (rel < np.array(S.shape)), axis=1))
                    if not len(k):
                        continue
                    f = S[rel[k, 0], rel[k, 1], rel[k, 2]]
                    k, f = k[f > 0], f[f > 0]
                    idx = near[k]
                    inn[idx] = True
                    up = np.maximum(fn[k, 2] - b[2], 0)
                    bon[idx] = np.maximum(bon[idx], c["w"] * f + gw * (np.minimum(up, zf) if CAVITY_FLOOR else up) / N[2])
                return inn, (bon.copy() if cav_last[0] is feas else bon)

            def in_cavity(i, feas):
                """which anchors of orientation i lie in a large cavity of a placed host (cav_eval)"""
                return cav_eval(i, feas)[0]

            def cav_bonus(i, feas):
                """CAVITY_PREFER: the bonus of each anchor (cav_eval) - none above a P-LOW part's band (z_low, L2: the
                wall of score() stays whole), and none where the copy's top would be above the run's height target
                (cav_top: a nest is preferred only where it does not raise the build)"""
                bon = cav_eval(i, feas)[1]
                if z_low is not None:
                    bon[feas[:, 2] > z_low] = 0.0
                bon[feas[:, 2] + self.kernel(t, i)[0].shape[2] > cav_top] = 0.0
                return bon

            def cav_maybe(i):
                """a cheap 'maybe' of cav_info(i) (mono): a placed host at least as large on every axis whose large
                cavities hold the share of the copy's voxels"""
                K = self.kernel(t, i)[0]
                need = CAVITY_SHARE * float(np.count_nonzero(K))
                for p in cav_hosts:
                    if np.all(np.array(self.kernel(p.template, p.orient_index)[0].shape) >= np.array(K.shape)) and \
                            self.cavity_count(p.template, p.orient_index) >= need:
                        return True
                return False
            # DEC_CONTACT (Cui 2023's proximity, research item 15): only while the height is scarce
            ct_w = 0.0
            if DEC_CONTACT and placed:
                sch_c = 1.0 if s.floor_mode == "always" else ctx.sch
                ct_w = CONTACT_W * float(np.clip((sch_c - CONTACT_SCH) / max(1e-9, 1.0 - CONTACT_SCH), 0.0, 1.0))
            ct = {}

            def contact(i, feas):
                """DEC_CONTACT: the share of kernel i's surface voxels that touch a one-voxel shell around the placed
                parts (dilated by their gaps) and the walls - one more correlation per orientation (its spectrum cached)"""
                out = np.zeros(len(feas))
                if not len(feas):
                    return out
                if "S" not in ct:
                    tc_ = time.time()
                    zc = min(int(N[2]), max(top_occ, int(self.w_lo[2])) + 1)
                    O = occ[:, :, :zc] > 0.5
                    ct["S"] = (binary_dilation(O) & ~O, zc)
                    self.timing["contact"] = self.timing.get("contact", 0.0) + time.time() - tc_
                Sg, zc = ct["S"]
                if i not in ct:
                    tc_ = time.time()
                    K = self.kernel(t, i)[0]
                    key = ("surf", i)
                    if key not in t.kernels:
                        t.kernels[key] = float(max(1, np.count_nonzero(K & ~binary_erosion(K, border_value=0))))
                    fs = [scipy.fft.next_fast_len(int(N[0]), real=True), scipy.fft.next_fast_len(int(N[1]), real=True),
                          zfast(zc + K.shape[2] - 1)]
                    FS = ct.get(("F", tuple(fs)))
                    if FS is None:
                        FS = ct[("F", tuple(fs))] = _rfftn(Sg.astype(np.float32), fs)
                    C = _irfftn(FS * self.kspec.kernel(K, fs), fs)
                    ct[i] = (C, np.array(K.shape) - 1, t.kernels[key], zc)
                    self.timing["contact"] = self.timing.get("contact", 0.0) + time.time() - tc_
                C, o, ns, zc = ct[i]
                sel = np.flatnonzero(feas[:, 2] <= zc)
                if len(sel):
                    q_ = feas[sel] + o
                    ok_ = np.all(q_ < np.array(C.shape), axis=1)
                    v = np.zeros(len(sel))
                    v[ok_] = np.maximum(C[q_[ok_, 0], q_[ok_, 1], q_[ok_, 2]], 0.0)
                    out[sel] = np.minimum(v / ns, 1.0)
                return out
            hint = hints.get((ti, copies[ti])) if hints and exact and not self.approx else None
            if hint is not None:                             # OPT_COARSE_POSE: its orientation by the rotation
                hi_, hR = int(hint[0]), np.asarray(hint[1], float)              # (a stale index is looked up)
                if not (0 <= hi_ < len(t.orients) and np.allclose(t.orients[hi_], hR, atol=1e-6)):
                    hi_ = next((j for j, Rj in enumerate(t.orients) if np.allclose(Rj, hR, atol=1e-6)), None)
                hint = None if hi_ is None else (hi_, np.asarray(hint[2], float))
            hint_pos, hint_back = set(), None                # OPT_COARSE_POSE: its anchors; the search's state
            pm, anc = PLACE_POLICIES[policy[n]] if policy is not None else (1.0, None)
            if anc is not None:                              # anchor corner of the free floor (voxels)
                anc = (self.in_lo[0] if anc[0] < 0 else self.in_hi[0], self.in_lo[1] if anc[1] < 0 else self.in_hi[1])
            ok = False
            # orientations as (lower bound of the score, index): the group orientation (with its Z spins) or the
            # forced gene first; the others are a fallback, tried only if none of those fits
            primary = None
            if pc_["grouped"] and same:
                primary = self.family_set(t, fam["ref"])
            elif forced is not None:
                primary = self.family_set(t, forced[n]) if pc_["grouped"] else [forced[n]]
            seen, todo = set(), []

            def entry(i):
                K, o, cen, h, prof = self.kernel(t, i)
                if h in seen or np.any(np.array(K.shape) > self.in_hi - self.in_lo):
                    return None
                seen.add(h)
                lb = gw * (cen[2] + wx * cen[0] + wy * cen[1]) / N[2] + orient_cost(t, i, q_t)
                if th_w:                                     # the thermal can lower a score: its best layer bounds it
                    level_thermal(i, np.zeros((1, 3), int))
                    gmin = th_w * min(float(x.min()) for x in th_cache[i] if x is not None)
                    lb = lb + min(0.0, TH_CAP * gmin / (TH_CAP + abs(gmin)))
                lb = lb + W_RAISE * max(0, wz + K.shape[2] - top_cur) / N[2]         # lower bound of the raise term
                if cav_hosts and cav_maybe(i):               # CAVITY_PREFER: its bonus lowers a score in a cavity (its
                    lb = lb - cav_w * cav_size(i)            # gravity waiver keeps it above the host's bottom: no less)
                return lb + W_CAP * max(0, wz + K.shape[2] - max(top_cur, H_cap)) / N[2] if W_CAP else lb
            # a relaxed search (orientations above the lock, pen_lock): a copy takes a relaxed orientation only as a
            # fallback, when none of the locked ones (with their Z spins) fits anywhere - so only the copies that
            # need it change. The locked ones are looked at first, so the kernel dedupe keeps them. The relaxed ones
            # (lazy) are ids only until every locked one has failed for this copy: their kernels and entries are
            # built then (a relaxed step has hundreds of them, and most copies fit locked).
            cands = sorted(range(t.n_free), key=lambda i: not in_lock(t, i))
            if primary is not None:
                for i in primary:
                    if i < len(t.orients) and entry(i) is not None:
                        todo.append((-1.0, i))
                cand = [i for i in cands if i not in primary]
                if forced is not None:
                    # decoder: the relaxed fallback the best few; the locked ones the best few in the coarse decoder
                    # (speed), but every one (deduped by kernel in entry) in a full-resolution decode - a copy is
                    # left out, or takes a relaxed orientation, only when no locked one fits at its turn (L0, D5)
                    best_few = lambda c: sorted(c, key=lambda i: float(t.penalty[i]))[:max(6, s.fine_k)]
                    lk = [i for i in cand if in_lock(t, i)]
                    cand = (lk if exact else best_few(lk)) + best_few([i for i in cand if not in_lock(t, i)])
                rest = sorted((lb, i) for i in cand if in_lock(t, i) for lb in [entry(i)] if lb is not None)
                todo += [(float("inf"), i) for _, i in rest]
            else:
                todo = sorted((lb, i) for i in cands if in_lock(t, i) for lb in [entry(i)] if lb is not None)
            lazy = [i for i in (cand if primary is not None else cands) if not in_lock(t, i)]

            pos_cache, lay_cache = {}, {}                     # this copy's free space per orientation / layer
            tight = dict(occ=None, done=set(), feas={})       # P-NEST precise cavities (tight_positions)

            def tight_positions(i):
                """P-NEST, precise cavities: the anchors of orientation i whose kernel box lies inside the kernel box of
                a placed part (in a cavity of it: a host at least as large on every axis) and that are free when every
                placed part is dilated by the pair's tight radius (tight_r: about the gap, instead of the packer's
                conservative radius) but were not free at the packer's own spacing (searched already). One small
                correlation per host box; _try confirms the exact gap and P-NEST."""
                K = self.kernel(t, i)[0]
                ks = np.array(K.shape)
                boxes = []
                for p in placed:
                    if p.abc is None:
                        continue
                    b = np.asarray(p.abc, int)
                    lo_ = np.maximum(b, self.in_lo)
                    hi_ = np.minimum(b + np.array(self.kernel(p.template, p.orient_index)[0].shape), self.in_hi)
                    if np.all(hi_ - lo_ >= ks) and len(self.nest_room(t, i, p.template, p.orient_index,
                                                                      self.tight_r(max(g_t, float(p.gap_req))))):
                        boxes.append((lo_, hi_))
                if not boxes:
                    return np.zeros((0, 3), int)
                if tight["occ"] is None:
                    tight["occ"] = tight_occ(g_t)
                out = []
                for lo_, hi_ in boxes:
                    sub = tight["occ"][lo_[0]:hi_[0], lo_[1]:hi_[1], lo_[2]:hi_[2]]
                    if sub.all():
                        continue
                    out.append(np.argwhere(corr_valid(sub, K) < 0.5) + lo_)
                f = np.unique(np.vstack(out), axis=0) if out else np.zeros((0, 3), int)
                old = positions(i) if i in pos_cache else None
                if len(f) and old is not None and len(old):
                    M = np.zeros(self.N, bool)
                    M[old[:, 0], old[:, 1], old[:, 2]] = True
                    f = f[~M[f[:, 0], f[:, 1], f[:, 2]]]
                return f

            cav_done, cav_safe = set(), set()
            cav_open = bool(cav_hosts) and exact and not self.approx     # the exact decode's cavity candidates

            def cav_room_safe(i, c):
                """CAVITY_PREFER: orientation i's anchors in the large cavities of the placed hosts (cav_info) that
                keep the pair's safe spacing to their host (cavity_room at packer_spacing 'safe', cached per pair of
                kernels: no correlation) and are free at the packer's spacing: the exact check accepts most of them -
                the host's walls and floor are what it measures in a cavity, three surfaces at once"""
                out = []
                for p in c["hosts"]:
                    rr = self.cavity_room(t, i, p.template, p.orient_index,
                                          packer_spacing(max(g_t, float(p.gap_req)), self.pitch, "safe"))
                    if len(rr):
                        out.append(rr + np.asarray(p.abc, int))
                if not out:
                    return np.zeros((0, 3), int)
                f = np.vstack(out)
                return f[free(i).contains(f)]

            def cav_tight(i, c):
                """CAVITY_PREFER: orientation i's anchors in the large cavities of the placed hosts (cav_info) that are
                free when every placed part is dilated by the pair's tight radius (tight_occ, one small correlation per
                host box) and not free at the packer's spacing (those are candidates already)"""
                K = self.kernel(t, i)[0]
                occ_t = tight_occ(g_t)
                out = []
                for p in c["hosts"]:
                    b = np.asarray(p.abc, int)
                    lo_ = np.maximum(b, self.in_lo)
                    hi_ = np.minimum(b + np.array(self.kernel(p.template, p.orient_index)[0].shape), self.in_hi)
                    if np.any(hi_ - lo_ < np.array(K.shape)):
                        continue
                    sub = occ_t[lo_[0]:hi_[0], lo_[1]:hi_[1], lo_[2]:hi_[2]]
                    if sub.all():
                        continue
                    out.append(np.argwhere(corr_valid(sub, K) < 0.5) + lo_)
                if not out:
                    return np.zeros((0, 3), int)
                f = np.unique(np.vstack(out), axis=0)
                f = f[in_cavity(i, f)]
                return f[~free(i).contains(f)] if len(f) else f

            def free(i):
                """the free voxel positions of orientation i for this copy (FreeSet; the main search and the room
                look-ahead share them); a kernel larger than the FFT size of space (a Z spin of the first copy's
                candidate) gets its own FreeSpace"""
                if i not in pos_cache:
                    K = self.kernel(t, i)[0]
                    sp = space
                    if np.any(np.array(K.shape) > self.in_hi - self.in_lo):
                        pos_cache[i] = FreeSet(np.zeros(3, int), -np.ones(3, int))
                        return pos_cache[i]
                    if not space.fits(K.shape):
                        sp = FreeSpace(occ, self.in_lo, self.in_hi, K.shape, space.raw, r_t, n_above=n_up,
                                       timing=self.timing, zcut=space.zcut, kspec=self.kspec, gspec=gsp, gver=len(placed),
                                       top_max=top_max)
                    pos_cache[i] = sp.free(K, self.dilated(t, i, r_t) if sp.Fraw is not None else None)
                return pos_cache[i]

            def positions(i):
                return free(i).all()

            def hint_anchors(h):
                """OPT_COARSE_POSE: the copy's coarse pose h = (i, t) on the fine grid - the anchor of orientation i
                nearest to t and those within COARSE_POSE_R voxels, in the free interior, without a voxel of a placed
                part under the kernel where the gap is wider than a voxel's diagonal (two surface voxels sharing a cell
                are closer than that) - as heap entries scored like the others (_try checks them exactly)"""
                i, tr = h
                K, o, cen = self.kernel(t, i)[:3]
                ks = np.array(K.shape)
                if np.any(ks > self.in_hi - self.in_lo):
                    return []
                c = np.rint((np.asarray(tr, float) + o) / self.pitch).astype(int)
                r_ = int(COARSE_POSE_R)
                d_ = np.arange(-r_, r_ + 1)
                offs = np.stack(np.meshgrid(d_, d_, d_, indexing="ij"), -1).reshape(-1, 3)
                feas = c + offs[np.argsort(np.abs(offs).sum(1), kind="stable")]
                # the anchors of the free interior, as the free-space search's (a pose clamped at a wall would not
                # match its voxels)
                feas = feas[np.all(feas >= self.in_lo, 1) & np.all(feas + ks <= self.in_hi, 1)]
                if g_t >= math.sqrt(3.0) * self.pitch:
                    feas = np.array([a for a in feas if not (raw[a[0]:a[0] + ks[0], a[1]:a[1] + ks[1],
                                                                 a[2]:a[2] + ks[2]] & K).any()], int).reshape(-1, 3)
                if not len(feas):
                    return []
                sc = score(feas, i, cen, ahead=False)
                return [(float(v), i, tuple(int(x) for x in a)) for v, a in zip(sc, feas)]

            def layer_map(i, z):
                """XY grid of the anchors of orientation i that are feasible on voxel layer z"""
                if (i, z) not in lay_cache:
                    f = positions(i)
                    f = f[f[:, 2] == z]
                    M = np.zeros((int(N[0]), int(N[1])), bool)
                    M[f[:, 0], f[:, 1]] = True
                    lay_cache[(i, z)] = M
                return lay_cache[(i, z)]

            def score(feas, i, cen, ahead=True):
                K = self.kernel(t, i)[0]
                cx, cy, cz = (feas[:, 0] + cen[0]), (feas[:, 1] + cen[1]), (feas[:, 2] + cen[2])
                sc = gw * (cz + wx * cx + wy * cy) / N[2] + orient_cost(t, i, q_t)
                if W_RAISE:                                  # floor first: do not grow the build while there is room
                    sc = sc + W_RAISE * np.maximum(0, feas[:, 2] + K.shape[2] - top_cur) / N[2]
                if W_CAP:
                    sc = sc + W_CAP * np.maximum(0, feas[:, 2] + K.shape[2] - max(top_cur, H_cap)) / N[2]
                if anc is not None:                          # placement policy: towards the anchor corner
                    sc = sc + ANCHOR_W * 0.5 * (np.abs(cx - anc[0]) / span[0] + np.abs(cy - anc[1]) / span[1])
                if q_t > 0:
                    # P-CENTER: sensitive classes pulled to the centre (critical x3); P-EDGE: border band, every part
                    # (scaled by the copy's placement policy)
                    pull = ctx.pull(t, i) * pm
                    if pull:
                        dxy = np.hypot((cx - cen_box[0]) / N[0], (cy - cen_box[1]) / N[1]) / 0.7071
                        sc = sc + q_t * prio["center"] * pull * 0.5 * dxy
                    if pm:
                        dw = np.minimum(np.minimum(feas[:, 0], feas[:, 1]),
                                        np.minimum(N[0] - feas[:, 0] - K.shape[0], N[1] - feas[:, 1] - K.shape[1])) * self.pitch
                        sc = sc + q_t * prio["center"] * pm * 0.5 * np.clip((BAND_MM - dw) / band_w, 0, 1)
                    if pc_["low"]:                           # P-LOW: extra gravity; flat parts in the lowest quarter
                        sc = sc + q_t * prio["low"] * 0.5 * cz / N[2]
                        if pc_["plate"]:
                            ref = max(H_ref, top_cur)
                            sc = sc + q_t * prio["low"] * np.maximum(0, feas[:, 2] + K.shape[2] - wz - 0.25 * (ref - wz)) / N[2]
                    if pc_["floor"]:                         # P-LOW / U-CRIT: thin & long and critical parts low
                        band, w_f = (LONG_BAND * (1.0 - ctx.sch), FLOOR_LONG_OUT) if pc_["long"] else (0.0, FLOOR_LONG)
                        sc = sc + q_t * max(prio["low"], 0.3) * w_f * np.maximum(0, (feas[:, 2] - wz) * self.pitch - band) / FLOOR_REF
                    if len(lpeers) and ctx.sch < 1.0:        # a staircase: not on the layer of another thin & long part
                        zb = feas[:, 2] * self.pitch
                        sc = sc + q_t * (1.0 - ctx.sch) * STAGGER_W * 0.5 * (np.abs(zb[:, None] - lpeers[None, :]) < STAGGER_MM).sum(1)
                    if dpeers:                               # P-NOARRAY: no row of copies of a dense part (HP56 p15)
                        ax, ay = cx * self.pitch, cy * self.pitch
                        zl = feas[:, 2] * self.pitch
                        zh = zl + K.shape[2] * self.pitch
                        sx, sy = K.shape[0] * self.pitch, K.shape[1] * self.pitch
                        tol = ALIGN_MM + 0.5 * self.pitch    # the voxel anchor's centre is within half a voxel
                        links = 0.0
                        for mx, my, lz, hz, ex, ey, oi in dpeers:
                            dx, dy = np.abs(ax - mx), np.abs(ay - my)
                            gap = np.maximum(dx - (sx + ex) / 2.0, dy - (sy + ey) / 2.0)
                            hit = ((dx < tol) | (dy < tol)) & (zl < hz) & (zh > lz) & (gap < min(sx, sy, ex, ey))
                            links = links + (1.0 if oi == i else 0.5) * hit
                        sc = sc + q_t * DENSE_ARRAY_W * 0.5 * links
                    if cells.any():                          # P-HOMOG: do not crowd one zone of the floor
                        ix = np.clip(((cx - self.in_lo[0]) * HOMOG_GRID[0] / span[0]).astype(int), 0, HOMOG_GRID[0] - 1)
                        iy = np.clip(((cy - self.in_lo[1]) * HOMOG_GRID[1] / span[1]).astype(int), 0, HOMOG_GRID[1] - 1)
                        sc = sc + q_t * prio["homog"] * HOMOG_PLACE_W * np.minimum(cells[ix, iy] / (cells.mean() + 1e-9), 3.0)
                if th_w:                                     # P-JUMPS / P-HOMOG in Z: no jumps, no peaks, start small
                    th = th_w * level_thermal(i, feas)
                    sc = sc + TH_CAP * th / (TH_CAP + np.abs(th))           # |thermal| < TH_CAP
                    # ... never at the cost of the rules above it: a position that raises the build top above the
                    # relaxed cap (H_cap) costs twice the term's largest swing for this orientation (swing) per TH_GROW_MM
                    # above the cap, so it buys at most that much height; a P-LOW / U-CRIT part (L2) gets a wall of twice the swing above its
                    # band (the audit's lowest quarter / half by the bottom; thin & long: LONG_BAND; critical: the floor)
                    # - inside it the term turns and staggers. Bounded by the swing, so a weak term changes little
                    # one swing for the copy, over every orientation it is compared across (a weak orientation's
                    # own swing would let a strong one's term pull it past the wall: review of 2026-12-07)
                    gx = th_w * max(float(np.abs(x).max()) for v in th_cache.values() for x in v if x is not None)
                    swing = TH_CAP * gx / (TH_CAP + gx)
                    # a position that raises the top pays per layer it adds above max(top, cap), plus - once the build is
                    # above the cap - a step for the excess, capped at TH_GROW_MM (copy after copy the build does not
                    # creep up, and the step never outweighs a level step: twice the swing at most)
                    top_new = feas[:, 2] + K.shape[2]
                    step = min(max(top_cur - H_cap, 0.0), TH_GROW_MM / self.pitch) if math.isfinite(H_cap) else 0.0
                    over = np.where(top_new > top_cur, np.maximum(top_new - max(top_cur, H_cap), 0) + step, 0)
                    sc = sc + 2.0 * swing * self.pitch / TH_GROW_MM * over
                    if z_low is not None:
                        sc = sc + 2.0 * swing * np.clip((feas[:, 2] - z_low) / k_on, 0.0, 1.0)
                if cav_hosts:                                # CAVITY_PREFER: in a large cavity of a placed host
                    if cav_info(i) is not None:
                        sc = sc - cav_bonus(i, feas)
                if ct_w:                                     # DEC_CONTACT: touching the placed parts / walls
                    sc = sc - ct_w * contact(i, feas)
                if fam is not None:                          # grouped family: neighbourhood, one level, no array
                    sc = sc + self._group_score(t, i, fam, feas, cx, cy)
                if ahead and room_w and pc_["grouped"] and t.qty > copies[ti]:  # leave the level room for the next
                    sc = sc + self._room_score(t, i, fam, feas, sc, r_t, t.qty - copies[ti], room_w, layer_map)
                return sc

            # score() is monotone in c without the thermal, group and room terms (and with non-negative weights): only
            # the lowest free anchors of each (a, b) column can rank best (Packer._lowest_top, exact). mono_c: without
            # the room look-ahead (score(..., ahead=False): the coarse ranking)
            # (a cavity bonus or the contact term: neither - CAVITY_PREFER, DEC_CONTACT; the coarse orientation ranking
            # keeps the lowest anchors with a cavity bonus: a column through a host's open cavity has its lowest free
            # anchor in the cavity)
            mono_c = (MONO_ANCHORS and fam is None and gw > 0 and W_RAISE >= 0
                      and not th_w
                      and not (q_t > 0 and pc_["low"] and q_t * prio["low"] < 0)
                      and not ct_w)
            cav_on = bool(cav_hosts) and mono_c and any(cav_maybe(i) for _, i in todo)
            mono = mono_c and not cav_on and not (room_w and pc_["grouped"] and t.qty > copies[ti])
            # DEC_ABOVE_TOP (research item 3): the score is not monotone in z with the thermal, group or room term -
            # the free anchors up to TH_GROW_MM + one full-resolution layer above the dilated top (the same height in mm
            # on the coarse grid), their tops never above H_cap + TH_GROW_MM (the growth guard's reach); 2 layers else
            n_up, top_max = 2, None
            if DEC_ABOVE_TOP and (th_w or fam is not None or (room_w and pc_["grouped"] and t.qty > copies[ti])):
                n_up = self.above_layers()
                top_max = H_cap + TH_GROW_MM / self.pitch if math.isfinite(H_cap) else None
            # an earlier copy of this part found no place with the same orientations, and the box only fills up
            # during one run: no search again (keeps the run time bounded when copies do not fit). With a family /
            # gene orientation (primary) one key covers all of the copy's orientations, its relaxed fallback ids
            # included; otherwise the locked ones (fkey) and the relaxed fallback (rkey) fail separately. The lazy
            # ids are not deduped by kernel like the entries, so an equal key still means the same orientations.
            fkey = (id(t), frozenset(i for _, i in todo) | (frozenset(lazy) if primary is not None else frozenset()))
            rkey = (id(t), frozenset(lazy)) if lazy and primary is None else None
            searched = set()                                  # orientations this copy's search looked at (_turn)
            if fkey in failed:
                searched = set(fkey[1])                       # ids: an earlier copy searched them in vain
                todo = []
                if primary is not None:
                    lazy = []
            if s.search == "fast" and primary is None and len(todo) > max(1, s.fine_k) and placed:
                # (the coarse grid ranks orientations only; the room look-ahead needs the full grid's positions)
                todo = self._coarse_rank(t, todo, occ, lambda f, i, c: score(f, i, c, ahead=False), max(1, s.fine_k),
                                         top_occ, gspec=gsp, gver=len(placed), mono=mono_c)
            if rkey is not None and rkey in failed:
                lazy = []

            def free_space(ent):
                big_gap = g_t > base_gap + 1e-9 and placed          # this part needs a larger gap than its neighbours
                return FreeSpace(occ, self.in_lo, self.in_hi, np.max([self.kernel(t, i)[0].shape for _, i in ent], axis=0),
                                 raw if big_gap else None, r_t, n_above=n_up, timing=self.timing,
                                 zcut=min(int(N[2]), max(top_occ, top_cur + r_t if big_gap else 0)), kspec=self.kspec,
                                 gspec=gsp, gver=len(placed), top_max=top_max)
            space = free_space(todo) if todo else None
            heap, verified, oi = [], 0, -1
            pages = {}                                        # orientation -> its scored positions beyond the top k
            bans, n_trap = {}, {}                             # P-NEST: orientation -> kernel boxes of trapping parts
            safe = dict(occ=None, done=set(), n={})           # the safe spacing after gap failures (safe_positions)

            def safe_positions(i):
                """the anchors of orientation i at the spacing that keeps the gaps by the voxels alone (packer_spacing
                'safe', v5's): every placed part dilated by its safe radius, this copy's own against raw when it needs a
                larger gap. The packer's spacing is about the gap itself, so the exact check refuses many of its best
                (closest) positions; a copy whose positions in an orientation fail the gap check SAFE_AFTER times gets
                these too, ranked by the same score - it is never left out where v5's spacing has room."""
                if safe["occ"] is None:
                    occ_s = self.walls(np.zeros(self.N, bool))
                    for p in placed:
                        if p.abc is not None:
                            rp = packer_spacing(float(p.gap_req), self.pitch, "safe")
                            self._stamp(occ_s, self.dilated(p.template, p.orient_index, rp), np.array(p.abc) - rp)
                    safe["occ"] = occ_s
                rs = packer_spacing(g_t, self.pitch, "safe")
                K = self.kernel(t, i)[0]
                sp = FreeSpace(safe["occ"], self.in_lo, self.in_hi, K.shape, raw if g_t > base_gap + 1e-9 else None, rs,
                               n_above=n_up, timing=self.timing, kspec=self.kspec, top_max=top_max)
                return sp.free(K, self.dilated(t, i, rs) if sp.Fraw is not None else None).all()

            def banned(i, abc):
                """a position of orientation i whose kernel box overlaps a part that trapped this copy NEST_BAN times
                (the positions in such a cavity score alike: the search moves on instead of trying them all)"""
                ks = self.kernel(t, i)[0].shape
                return any(all(abc[j] < hi_[j] and lo_[j] < abc[j] + ks[j] for j in range(3)) for lo_, hi_ in bans[i])

            def more(i):
                """P-NEST: a position of orientation i rejected as trapped (or skipped, banned) is replaced by the next
                best one, NEST_EXTRA at most per orientation"""
                pg = pages.get(i)
                if pg is None or pg["left"] <= 0:
                    return
                if pg["feas"] is None:                         # listed from the lowest anchors: every one now
                    feas = positions(i)
                    pg["sc"] = score(feas, i, pg["cen"])
                    key = lambda a: (a[:, 0] * int(N[1]) + a[:, 1]) * int(N[2]) + a[:, 2]
                    pg["used"] = {int(b) for b in np.flatnonzero(np.isin(key(feas), key(np.asarray(pg["used"]))))}
                    pg["feas"] = feas
                if pg["order"] is None:
                    pg["order"] = np.argsort(pg["sc"], kind="stable")
                o_ = pg["order"]
                while pg["ptr"] < len(o_):
                    b = int(o_[pg["ptr"]]); pg["ptr"] += 1
                    if b in pg["used"]:
                        continue
                    pos = tuple(int(x) for x in pg["feas"][b])
                    if i in bans and banned(i, pos):
                        continue
                    pg["used"].add(b); pg["left"] -= 1
                    push(i, pg["feas"][b:b + 1], pg["sc"][b:b + 1])
                    return
            while True:                                      # over todo, which the relaxed fallback may extend
                oi += 1
                tick()
                lb_next = todo[oi][0] if oi < len(todo) else float("inf")
                while heap and heap[0][0] <= lb_next and verified < max_verify:
                    if deadline is not None:
                        tick()
                    sc_, i, abc = heapq.heappop(heap)
                    if i in bans and banned(i, abc):
                        if hint_back is None:                # (OPT_COARSE_POSE: no search positions among the hint's)
                            more(i)
                        continue
                    inc = bool(cav_hosts) and bool(in_cavity(i, np.asarray([abc], int))[0])
                    if inc and cav_fail >= CAVITY_TRIES:     # this copy's positions in cavities failed too often
                        continue
                    verified += 1
                    tv = time.time()
                    res = self._try(t, i, abc, placed, lim_lo, lim_hi, g_t, exact)
                    if res is not None and not exact and cav_w and CAVITY_COARSE_WAYOUT and inc:
                        # the coarse decoder tests no way out (NEST_COARSE): a nest in a large cavity is tested
                        # against its hosts on this grid, so it proposes none the exact decode must refuse
                        hs = self._neighbours(t, i, abc, cav_info(i)["hosts"])
                        by = self._extraction(t, i, abc, hs, g_t, exact=False)[1] if hs else None
                        if by is not None:
                            self.fail, self.fail_by, res = "trap", by, None
                    self.timing["verify"] = self.timing.get("verify", 0.0) + time.time() - tv
                    if res is None:
                        if hint_back is not None:            # OPT_COARSE_POSE: the hint's anchors only, no more
                            continue
                        if self.fail == "trap":
                            fb = self.fail_by
                            if fb is not None and fb.abc is not None:
                                kq = (i, id(fb))
                                n_trap[kq] = n_trap.get(kq, 0) + 1
                                if n_trap[kq] == NEST_BAN:
                                    qa = np.asarray(fb.abc, int)
                                    bans.setdefault(i, []).append((qa, qa + np.array(self.kernel(fb.template, fb.orient_index)[0].shape)))
                            self.timing["nest_trapped_n"] = self.timing.get("nest_trapped_n", 0) + 1
                            more(i)
                        elif self.fail == "gap" and inc and cav_open:
                            # a position in a large cavity (the snug bonus ranks the ones against the walls first, and
                            # the exact check refuses most of those): it does not ask for the safe search of the
                            # whole box - the orientation's best positions outside the cavities and its safe ones
                            # inside are on the heap (cav_open, cav_room_safe) - and after CAVITY_TRIES of them the copy
                            # takes no further position in a cavity (max_verify stays for the open ones)
                            cav_fail += 1
                            self.timing["cavity_gap_n"] = self.timing.get("cavity_gap_n", 0) + 1
                        elif self.fail == "gap" and exact and not self.approx and i not in safe["done"]:
                            safe["n"][i] = safe["n"].get(i, 0) + 1
                            if safe["n"][i] >= SAFE_AFTER:
                                safe["done"].add(i)
                                tt = time.time()
                                f = safe_positions(i)
                                if len(f):
                                    sc = score(f, i, self.kernel(t, i)[2])
                                    k = min(topk, len(sc))
                                    b = np.argpartition(sc, k - 1)[:k]
                                    push(i, f[b], sc[b])
                                self.timing["safe"] = self.timing.get("safe", 0.0) + time.time() - tt
                                self.timing["safe_n"] = self.timing.get("safe_n", 0) + 1
                        continue
                    R, tr, d, obj, vlo, vhi, K = res
                    self._stamp(occ, self.dilated(t, i, r_t), np.array(abc) - r_t)
                    self._stamp(raw, K, np.array(abc))
                    if T_vox > 0:                            # the thermal term's fused area per layer
                        prof = self.layer_area(t, i)
                        layer[abc[2]:abc[2] + len(prof)] += prof[:max(0, min(len(prof), N[2] - abc[2]))]
                    cen = self.kernel(t, i)[2]
                    ix = int(np.clip((abc[0] + cen[0] - self.in_lo[0]) * HOMOG_GRID[0] / span[0], 0, HOMOG_GRID[0] - 1))
                    iy = int(np.clip((abc[1] + cen[1] - self.in_lo[1]) * HOMOG_GRID[1] / span[1], 0, HOMOG_GRID[1] - 1))
                    cells[ix, iy] += vol_t
                    if pc_["grouped"] and same and i not in primary:
                        self.log(f"    {t.name}_{copies[ti]}: no room in the group orientation - placed in another orientation")
                    if not in_lock(t, i) and (primary is None or i not in primary):
                        self.log(f"    {t.name}_{copies[ti]}: fits in no locked orientation - placed in a relaxed one")
                        if primary is None:                  # the box only fills up: later copies skip the locked ones
                            failed.add(fkey)
                    pl = Placement(t, copies[ti], R, tr, d, obj, i, vlo, vhi, g_t, tuple(int(x) for x in abc), r_t)
                    if exact and not in_lock(t, i):
                        pl.turn = self._turn(t, searched, placed, "decode", vlo)
                    placed.append(pl); ok = True
                    if A1[0] is not None:                    # DEC_EXACT_RERANK: the build's 1 mm profile
                        A1[0] += profile_at(orient_profile(t, i), float(vlo[2]), ctx.nz)
                        A1[1] = None
                    if i in tight["feas"] and bool((tight["feas"][i] == np.asarray(abc)).all(axis=1).any()):
                        self.timing["nest_tight_placed_n"] = self.timing.get("nest_tight_placed_n", 0) + 1
                    if cav_w and in_cavity(i, np.asarray([abc], int))[0]:
                        self.timing["cavity_placed_n"] = self.timing.get("cavity_placed_n", 0) + 1
                    if n_up > 2 and space is not None and int(abc[2]) >= max(space.zcut, int(self.in_lo[2])) + 2:
                        # DEC_ABOVE_TOP: a bottom only the longer list reaches (6.3: two layers above the dilated top)
                        self.timing["above_top_placed_n"] = self.timing.get("above_top_placed_n", 0) + 1
                    if (i, tuple(abc)) in hint_pos:
                        self.timing["coarse_pose_placed_n"] = self.timing.get("coarse_pose_placed_n", 0) + 1
                    top_cur = max(top_cur, int(abc[2]) + K.shape[2])
                    top_occ = max(top_occ, int(abc[2]) + K.shape[2] + r_t)
                    self.log(f"    [{time.time()-t0:6.1f}s] {n+1:3d}/{len(order)} {pl.name:28s} gap {min(d, 9999):6.1f} mm"
                             f"  top {vhi[2]:6.1f}  HP penalty {t.penalty[i]:.2f}  ({oi}/{len(todo)} orientations)")
                    if on_place is not None:
                        on_place(pl)
                    break
                if hint_back is not None:                    # the coarse pose did not fit: back to the search
                    if not ok:
                        heap, verified, oi = hint_back
                        hint_back = None
                        oi -= 1
                        continue
                    hint_back = None
                if (not ok and oi == len(todo) and verified < max_verify and exact and not self.approx and placed
                        and NEST_TIGHT and getattr(s, "nest_cavities", True)):
                    # P-NEST, precise cavities: every orientation searched so far failed at the packer's conservative
                    # spacing - its positions in the cavities and recesses of the placed parts at the tight spacing
                    # (exact gap and detangling confirmed by _try), before the relaxed fallback; once per orientation
                    # (locked orientations only: a relaxed one is the fallback after them; the NEST_TIGHT_VERIFY best
                    # positions over all of them, so a copy that fits in no cavity costs a bounded number of checks)
                    new = [i for _, i in todo if i in pos_cache and i not in tight["done"] and in_lock(t, i)]
                    tt = time.time()
                    best = []
                    for i in new:
                        tight["done"].add(i)
                        feas = tight_positions(i)
                        if not len(feas):
                            continue
                        tight["feas"][i] = feas
                        sc = score(feas, i, self.kernel(t, i)[2], ahead=False)
                        k = min(NEST_TIGHT_VERIFY, len(sc))
                        best += [(float(sc[b]), i, tuple(int(x) for x in feas[b])) for b in np.argpartition(sc, k - 1)[:k]]
                        pages.pop(i, None)                       # no further positions of i after a trapped one
                    for e in sorted(best)[:NEST_TIGHT_VERIFY]:
                        heapq.heappush(heap, e)
                    if new:
                        self.timing["nest_tight"] = self.timing.get("nest_tight", 0.0) + time.time() - tt
                        self.timing["nest_tight_n"] = self.timing.get("nest_tight_n", 0) + len(new)
                    if heap:
                        oi -= 1                                  # verify them in this same turn (lb_next = inf)
                        continue
                if (not ok and hint is not None and ((follow and in_lock(t, hint[0]))
                                                     or ((oi == len(todo) or verified >= max_verify)
                                                         and (in_lock(t, hint[0]) or not lazy)))):
                    # OPT_COARSE_POSE (research item 10c): no place at full resolution - the copy's pose in the
                    # coarse decode of this solution and its neighbours on the fine grid, checked exactly (_try), before
                    # the relaxed fallback (a locked pose) or before the copy is left out (also when the search ran
                    # out of max_verify); a relaxed pose only once the relaxed fallback is reached (the orientation
                    # lock: relaxed only where no locked orientation fits) - with follow, a locked pose before the
                    # search: only they are verified, with their own budget; if none fits, the search goes on from
                    # where it was (hint_back)
                    hp, hint = hint_anchors(hint), None
                    if hp:
                        hint_back = (heap, verified, oi)
                        heap = sorted(hp)
                        hint_pos.update((e[1], e[2]) for e in hp)
                        verified = max_verify - len(hp)
                        self.timing["coarse_pose_n"] = self.timing.get("coarse_pose_n", 0) + 1
                        oi = len(todo) - 1                       # verify them next (lb_next = inf)
                        continue
                if not ok and oi == len(todo) and lazy and verified < max_verify:
                    # every locked orientation failed: the relaxed fallback after them, its kernels only now (a new
                    # FreeSpace only when one of them is larger than the FFT size of the current one)
                    fb = [(float("inf"), i) for _, i in sorted((lb, i) for i in lazy for lb in [entry(i)] if lb is not None)]
                    lazy = []
                    if fb:
                        todo = todo + fb
                        if space is None or not space.fits(np.max([self.kernel(t, i)[0].shape for _, i in fb], axis=0)):
                            space = free_space(todo)
                if ok or oi == len(todo) or verified >= max_verify:
                    break
                _, i = todo[oi]
                K, o, cen, h, prof = self.kernel(t, i)
                searched.add(i)
                sel = self._lowest_top(free(i), lambda f: score(f, i, cen), topk) if mono else None
                if mono:
                    kn = "anchors_low_n" if sel is not None else "anchors_low_miss_n"
                    self.timing[kn] = self.timing.get(kn, 0) + 1
                if sel is not None:                          # the same top k as below, from the lowest anchors only
                    sc_k, pos_k, n_all = sel
                    for v, b in zip(sc_k, pos_k):
                        heapq.heappush(heap, (float(v), i, tuple(int(x) for x in b)))
                    if n_all > len(sc_k):                     # the rest only if a trapped position asks for more
                        pages[i] = dict(feas=None, sc=None, order=None, ptr=0, used=pos_k, left=NEST_EXTRA, cen=cen)
                feas = positions(i) if sel is None else ()
                if len(feas):
                    sc = score(feas, i, cen)
                    k = min(topk, len(sc))
                    top = np.argpartition(sc, k - 1)[:k]
                    push(i, feas[top], sc[top])
                    used = {int(b) for b in top}
                    if cav_open and cav_info(i) is not None:
                        # CAVITY_PREFER: the best positions outside the large cavities too, when the bonus put some
                        # of the top k into one (a nest the exact check refuses must not cost the copy its place)
                        inn = in_cavity(i, feas)
                        if inn[top].any() and not inn.all():
                            sc_o = np.where(inn, np.inf, sc)
                            ko = min(topk, int(len(sc) - np.count_nonzero(inn)))
                            more_ = [int(b) for b in np.argpartition(sc_o, ko - 1)[:ko] if int(b) not in used]
                            if more_:
                                push(i, feas[more_], sc[more_])
                                used.update(more_)
                    if len(sc) > k:
                        pages[i] = dict(feas=feas, sc=sc, order=None, ptr=0, used=used, left=NEST_EXTRA)
                if (fam is not None and exact and not self.approx and NEST_TIGHT and getattr(s, "nest_cavities", True)
                        and in_lock(t, i) and i not in tight["done"]):
                    # P-NEST, precise cavities for a grouped copy: its positions in the cavities of the placed parts at
                    # the tight spacing compete with the others by the same score (a copy beside its family's level in
                    # a box beats a new level above it: an L1 unit), the best NEST_TIGHT_VERIFY of them besides the
                    # usual ones, so they never crowd those out; exact gap and detangling confirmed by _try
                    tight["done"].add(i)
                    tt = time.time()
                    tf = tight_positions(i)
                    if len(tf):
                        tight["feas"][i] = tf
                        sct = score(tf, i, cen)
                        kt = min(NEST_TIGHT_VERIFY, len(sct))
                        b = np.argpartition(sct, kt - 1)[:kt]
                        push(i, tf[b], sct[b])
                    self.timing["nest_tight"] = self.timing.get("nest_tight", 0.0) + time.time() - tt
                    self.timing["nest_tight_n"] = self.timing.get("nest_tight_n", 0) + 1
                if (cav_w and exact and not self.approx and fam is None and NEST_TIGHT and i not in tight["done"]
                        and i not in cav_done):
                    # CAVITY_PREFER: the copy's positions in the large cavities of the placed hosts at the tight
                    # spacing (tight_r: the packer's own spacing closes many of them) compete with the others by the
                    # same score, the CAVITY_VERIFY best besides the usual ones - not only after every orientation
                    # failed; exact gap and way out confirmed by _try. The coarse decoder keeps its own grid's
                    # cavities (its spacing, the bonus and its way-out test of the hosts): a tight position there
                    # has no exact check to confirm it
                    cav_done.add(i)
                    c_ = cav_info(i)
                    if c_ is not None:
                        tt = time.time()
                        tf = cav_tight(i, c_)
                        if len(tf):
                            tight["feas"][i] = tf
                            sct = score(tf, i, cen)
                            kt = min(CAVITY_VERIFY, len(sct))
                            b = np.argpartition(sct, kt - 1)[:kt]
                            push(i, tf[b], sct[b])
                        # ... and its best positions there at the safe spacing to the host: the snug bonus ranks the
                        # positions against the walls first, at the packer's spacing and the tight one, and the exact
                        # check refuses most of them (the roomy cavity job: 747 of 761 checks in a host) - each
                        # orientation then asked for the safe positions of the whole box (safe_positions, 55 searches,
                        # a fifth of the decode). These are among the usual candidates, but below the top k by score
                        if CAVITY_SAFE:
                            sf = cav_room_safe(i, c_)
                            if len(sf):
                                cav_safe.add(i)
                                self.timing["cavity_safe_n"] = self.timing.get("cavity_safe_n", 0) + 1
                                scs = score(sf, i, cen)
                                ks_ = min(CAVITY_VERIFY, len(scs))
                                b = np.argpartition(scs, ks_ - 1)[:ks_]
                                push(i, sf[b], scs[b])
                        self.timing["cavity_tight"] = self.timing.get("cavity_tight", 0.0) + time.time() - tt
                        self.timing["cavity_tight_n"] = self.timing.get("cavity_tight_n", 0) + 1
            if not ok:
                unplaced.append((t, copies[ti]))
                failed.add(fkey)
                if rkey is not None:
                    failed.add(rkey)
                self.log(f"    [{time.time()-t0:6.1f}s] {n+1:3d}/{len(order)} {t.name}_{copies[ti]:<3d} DOES NOT FIT")
            if snapshots is not None:
                snapshots[n + 1] = PackState(n + 1, occ.copy(), raw.copy(), layer.copy(), cells.copy(), list(placed),
                                             list(unplaced), dict(copies), top_cur, top_occ)
        return placed, unplaced

    def _turn(self, t, searched, before, stage, lo):
        """the record of a copy that takes a relaxed orientation (strict D5; summary relaxed_search turns, the audit's
        ORI-lock): of the part's locked candidates (one per kernel, those that fit the box) how many its search at this
        turn tried (searched: orientation ids), and where it and the copies placed before it were"""
        def h(j):
            K, _, _, hj, _ = self.kernel(t, j)
            return None if np.any(np.array(K.shape) > self.in_hi - self.in_lo) else hj
        lk = {h(j) for j in range(t.n_free or len(t.orients)) if in_lock(t, j)} - {None}
        return dict(stage=stage, locked_tried=len(lk & {h(j) for j in searched}), locked_n=len(lk),
                    lo=np.array(lo, float), before=[(q.name, np.array(q.lo, float)) for q in before])

    def _pair_mask(self, t, i, j, r):
        """(D, u0): a copy in orientation j on the same voxel layer as a copy in orientation i comes closer than the
        gap (r voxels) to it where D[v - u + u0] (u, v: the two anchors) - the per-layer correlations of i's dilated
        kernel with j's kernel over j's layers, summed (cached per template)"""
        key = ("pair", i, j, r)
        if key not in t.kernels:
            Kd, Kj = self.dilated(t, i, r), self.kernel(t, j)[0]
            kz = Kj.shape[2]
            A = Kd[:, :, r:r + kz]                                 # i's dilated kernel over the layers of j
            if A.shape[2] < kz:
                A = np.concatenate([A, np.zeros(A.shape[:2] + (kz - A.shape[2],), A.dtype)], axis=2)
            C = scipy.signal.fftconvolve(A.astype(np.float32), Kj[::-1, ::-1, :].astype(np.float32), mode="full",
                                         axes=(0, 1))
            t.kernels[key] = (C.sum(axis=2) > 0.5, (Kj.shape[0] - 1 + r, Kj.shape[1] - 1 + r))
        return t.kernels[key]

    def _room_layer(self, t, i, js, r, Mi, maps):
        """the anchors of Mi (XY grid of orientation i's feasible anchors on one voxel layer) after which a second
        copy still fits on that layer in one of the orientations js (maps(j): j's feasible anchors on the layer)"""
        R = np.zeros_like(Mi)
        if not Mi.any():
            return R
        for j in js:
            Mj = maps(j)
            nj = float(Mj.sum())
            if nj < 0.5:
                continue
            D, u0 = self._pair_mask(t, i, j, r)
            # C[u] = the anchors of Mj a copy at u blocks
            C = scipy.signal.fftconvolve(Mj.astype(np.float32), D[::-1, ::-1].astype(np.float32), mode="full")
            ox, oy = D.shape[0] - 1 - u0[0], D.shape[1] - 1 - u0[1]
            R |= Mi & (nj - C[ox:ox + Mi.shape[0], oy:oy + Mi.shape[1]] > 0.5)
            if np.array_equal(R, Mi):
                break
        return R

    def _room_score(self, t, i, fam, feas, sc, r, remaining, w, layer_map):
        """U-GROUP look-ahead (ROOM_W): w at a position after which the copy's level - a new one, or one below its
        quota (level_quota over the family's locked Z spins, also for the first copy) that the remaining copies would
        fill further - has no XY room left for the next copy in any Z spin of the family (family_set), on a layer that
        can hold two side by side. So the copy that opens a level does not take its middle. Only the layers of the
        best positions are checked (the layer of the current best, until the best lies on a checked layer, at most
        ROOM_LAYERS); a layer where no position leaves room gets no penalty, so neither the height choice nor fitting
        changes. A copy that opens a level also pays w where the level cannot hold the copies that will join it
        (_level_room: a greedy fill of the layer - over the stagger band's layers - in its orientation, LEVEL_ROOM): a
        stand-in of the owner's build of 2026-12-07 opened a 30-clip level at a crowded height and split it (25 + 5),
        an L1 unit; the level goes where the family has room."""
        out = np.zeros(len(feas))
        if not len(feas):
            return out
        quota = fam["quota"] if fam is not None else level_quota(t, i, self.ctx, t.qty)[0]
        if quota <= 1:
            return out
        if fam is not None:
            elo = orient_ext(t, i)[0]
            o = self.kernel(t, i)[1]
            zb = feas[:, 2] * self.pitch + (elo - o)[2]
            j, on = self._level_of(fam, zb)
            after = np.where(on, fam["counts"][j] + 1, 1)          # copies on the level with this one
        else:
            after = np.ones(len(feas), int)
        need = np.minimum(quota, after + remaining) > after
        if not need.any():
            return out
        fs = list(self.family_set(t, fam["ref"] if fam is not None else i))
        js, seen = [], set()                         # the next copy's orientations, one per distinct kernel (i first)
        for j in ([i] if i in fs else []) + fs:
            h = self.kernel(t, j)[3]
            if h not in seen:
                seen.add(h); js.append(j)
        share = np.minimum(quota, after + remaining)                 # the copies of the level when it is full
        fit_cache = {}

        def level_fits(z, n):
            """the family's share n fits on layer z and the band's layers above it (the full share: a share capped at
            what the greedy fill puts on an empty layer opened levels where the family split - 4 extra levels on a
            stand-in instead of 0; where even an empty layer's fill stays below the share, the checked layers all fail
            and the copy opens its level a few layers higher, a less crowded one - review of 2026-12-07)"""
            if z not in fit_cache:
                M = np.zeros((int(self.N[0]), int(self.N[1])), bool)
                for dz in range(nb + 1):
                    M |= layer_map(i, z + dz)
                fit_cache[z] = self._level_room(t, i, r, M, n)
            return fit_cache[z] >= n
        e0, e1 = orient_ext(t, i)
        band = fam["band"] if fam is not None else stagger_band(self.s, float(e1[2] - e0[2]))
        nb = int(math.floor((band - 0.1) / self.pitch + 1e-9)) if band > LEVEL_TOL + 1e-9 else 0
        checked = set()
        for _ in range(ROOM_LAYERS):
            b = int(np.argmin(sc + out))
            z = int(feas[b, 2])
            if z in checked or not need[b]:
                break
            checked.add(z)
            on_z = (feas[:, 2] == z) & need
            if LEVEL_ROOM and after[b] == 1 and share[b] >= 2:
                # an opening copy: a level the family's share does not fit on splits (an L1 unit) - no copy opens it
                if not level_fits(z, int(share[b])):
                    out[np.flatnonzero(on_z & (after == 1))] = w
                    continue
            R = self._room_layer(t, i, js, r, layer_map(i, z), lambda j: layer_map(j, z))
            if not R.any():
                continue                                     # the layer holds no two copies: no penalty there
            sel = np.flatnonzero(on_z)
            out[sel[~R[feas[sel, 0], feas[sel, 1]]]] = w
        # (no checked layer holds the share: the checked layers keep their penalty and the copy opens the level on the
        # next one - the decoder's free space lists the lowest anchors of each column and a few above, so the room of a
        # layer further up is not known here; a search over the other layers found none and put a family back on a
        # crowded floor, a reset of the penalty split a stand-in's family again: review of 2026-12-07)
        return out

    def _level_room(self, t, i, r, M, need):
        """how many copies of t in orientation i fit side by side on the anchor grid M (feasible anchors on a layer),
        up to need: a greedy fill from the corner, each copy blocking the anchors its pair mask covers (as the level
        merge) - a lower bound of the level's room (the other Z spins and the positions between are not tried)"""
        M = M.copy()
        D, u0 = self._pair_mask(t, i, i, r)
        n = 0
        while n < need:
            a = np.argwhere(M)
            if not len(a):
                break
            n += 1
            _apply_conflict(M, a[0], D, u0)
            M[a[0][0], a[0][1]] = False
        return n

    def _group_score(self, t, i, fam, feas, cx, cy):
        """placement cost of a grouped copy (U-GROUP, P-NOARRAY; HP56 p17): attraction to the family centre, its
        bottom on a family level that is not full (level_quota): a full level, or any position off the levels (a new
        level) while one still has room, costs the full step 3 x W level (9 points, not graded by the distance: more
        than the thermal term's 2 x TH_CAP swing and the other placement terms between two positions); a new level
        once every level is full costs 0.5 x W level; no common x / y lines, stacked copies offset"""
        W, p = PLACE_GROUP_W, self.pitch
        elo, ehi = orient_ext(t, i)
        K, o = self.kernel(t, i)[:2]
        lo = feas * p + (elo - o)                                  # mm, bounding box of the candidate
        size = ehi - elo
        hi = lo + size
        mx, my = (lo[:, 0] + hi[:, 0]) / 2, (lo[:, 1] + hi[:, 1]) / 2
        sc = W["near"] * np.hypot(cx - fam["c"][0], cy - fam["c"][1]) / float(np.hypot(self.N[0], self.N[1]))
        zb = lo[:, 2]
        j, on = self._level_of(fam, zb)
        full = fam["counts"] >= fam["quota"]
        lv_cost = np.where(on, np.where(full[j], 3.0, 0.0), 0.5 if full.all() else 3.0)
        sc = sc + W["level"] * lv_cost
        own = min(size[0], size[1])
        st_off = max(5.0, 0.1 * min(own, float(fam["size"].min())))
        for j in range(len(fam["lo"])):
            ljo, ljh, mj = fam["lo"][j], fam["hi"][j], fam["mid"][j]
            g = np.maximum(np.maximum(ljo[0] - hi[:, 0], lo[:, 0] - ljh[0]), np.maximum(ljo[1] - hi[:, 1], lo[:, 1] - ljh[1]))
            sc = sc + W["align"] * ((np.abs(mx - mj[0]) < ALIGN_MM).astype(float) + (np.abs(my - mj[1]) < ALIGN_MM))
            stacked = (g < 0) & ((zb >= ljh[2] - 1e-6) | (hi[:, 2] <= ljo[2] + 1e-6))
            sc = sc + W["stack"] * stacked * np.clip(1.0 - np.hypot(mx - mj[0], my - mj[1]) / st_off, 0, 1)
        return sc

    @staticmethod
    def _lowest_top(fs, score, topk):
        """the k = min(topk, free anchors) best anchors of a FreeSet by a score that is monotone in c - (scores,
        anchors, number of free anchors) - from the lowest topk of each (a, b) column only; None when that cannot be
        sure to give the same set as scoring every anchor (np.argpartition): ties at the k-th score, or a column whose
        unlisted anchors could tie it. Exact: an anchor beyond the topk lowest of its column has topk anchors that
        score no more below it, so it can only rank behind the k-th or tie with it, and both are checked."""
        n_all = fs.count()
        if not n_all:
            return np.zeros(0), np.zeros((0, 3), int), 0
        pos, tails = fs.lowest(topk)
        sc = score(pos)
        k = min(topk, n_all)
        vk = np.partition(sc, k - 1)[k - 1]
        sel = np.flatnonzero(sc <= vk)
        if len(sel) != k or (len(tails) and float(sc[tails].min()) <= vk):
            return None
        return sc[sel], pos[sel], n_all

    def _coarse_rank(self, t, todo, occ, score, k_fine, top_occ=None, gspec=None, gver=None, mono=False):
        """Fast search: correlate every orientation on a 2x coarser grid (8x fewer voxels, conservative),
        keep the k_fine orientations with the best coarse score for the exact full-resolution search; the rest
        stay as fallback, evaluated only if none of the selected ones can be verified. gspec / gver: the caller's grid
        spectrum cache and occ's version (the pooled grid and its spectrum are made once per version); mono: score is
        monotone in c, so its minimum is that of the lowest free anchor of each (a, b) column (FreeSet.lowest)."""
        t0 = time.time()
        occ_c = pool2(occ > 0.5) if gspec is None or gver is None else gspec.get((gver, "pool2"), lambda: pool2(occ > 0.5))
        kc = {}
        for _, i in todo:
            key = ("c", i)
            if key not in t.kernels:
                t.kernels[key] = pool2(self.kernel(t, i)[0])
            kc[i] = t.kernels[key]
        # a coarse cell is wall-free if both of its fine voxels are inside the interior
        space = FreeSpace(occ_c, -(-self.in_lo // 2), self.in_hi // 2, np.max([kc[i].shape for _, i in todo], axis=0),
                          zcut=None if top_occ is None else min(occ_c.shape[2], -(-top_occ // 2)), kspec=self.kspec,
                          gspec=gspec, gver=None if gver is None else (gver, "coarse"))
        ranked, best = [], []                              # best: max-heap (negated) of the k_fine best coarse scores
        todo = sorted(todo)
        for n, (lb, i) in enumerate(todo):
            # lb is a lower bound of every score of orientation i (see run); once it cannot beat the k_fine-th best
            # coarse score, neither can any later orientation (todo is sorted by lb): the selection is complete
            if len(best) == k_fine and lb >= -best[0]:
                ranked += [(float("inf"), lb_, i_) for lb_, i_ in todo[n:]]
                break
            fs = space.free(kc[i])
            feas = fs.lowest(1)[0] if mono else fs.all()
            if len(feas) == 0:
                ranked.append((float("inf"), lb, i)); continue
            Kf, o, cen, h, prof = self.kernel(t, i)
            sc = float(score(feas * 2, i, cen).min())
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

    def pose(self, t, i, abc, lim_lo, lim_hi):
        """the mesh pose of orientation i at voxel position abc, clamped into the limits by less than a voxel where the
        kernel reaches past them: (R, t, t unclamped, lo, hi) - _try's pose, without any check"""
        o = self.kernel(t, i)[1]
        elo, ehi = orient_ext(t, i)
        tr0 = np.array(abc) * self.pitch - o
        tr = tr0 + np.maximum(lim_lo - (elo + tr0), 0) - np.maximum((ehi + tr0) - lim_hi, 0)
        return t.orients[i], tr, tr0, elo + tr, ehi + tr

    def _try(self, t, i, abc, placed, lim_lo, lim_hi, g_t, exact=True):
        """placement of orientation i at voxel position abc: (R, t, nearest distance, FCL object, lo, hi, kernel), or
        None if it breaks a limit or a gap, or a part around it would trap it (P-NEST; self.fail says which: box, gap,
        trap, and self.fail_by names the trapping part). exact=False (the coarse decoder, the scarcity pre-pack): the
        limits only, the voxels did the rest - no way-out test (NEST_COARSE): on the coarse grid the pooled kernels at
        the decoder's expected gaps close the ways out of a dense layout (even without the gap), and the optimizer
        steered away from layouts the exact test accepts (the example job, Quick, 24 evaluations, seeds 0 / 1 / 2:
        14 / 14 / 14 of 16 placed with the test, 14 / 15 / 15 without, v4 15 / 15 / 15 - its 15 on seed 0 with an
        F_upper trapped in an F_lower_leg). Every layout that counts is decoded exactly: there the full test decides."""
        self.fail = self.fail_by = None
        K = self.kernel(t, i)[0]
        R, tr, tr0, vlo, vhi = self.pose(t, i, abc, lim_lo, lim_hi)
        if np.any(vlo < lim_lo - 1e-9) or np.any(vhi > lim_hi + 1e-9):
            self.fail = "box"
            return None
        nest = None
        nb = self._neighbours(t, i, abc, placed) if exact or NEST_COARSE else None
        if nb:
            tv = time.time()
            nest, by = self._extraction(t, i, abc, nb, g_t, exact, float(np.abs(tr - tr0).max()))
            self.timing["nest_voxel"] = self.timing.get("nest_voxel", 0.0) + time.time() - tv
            self.timing["nest_voxel_n"] = self.timing.get("nest_voxel_n", 0) + 1
            if by is not None:
                self.fail, self.fail_by = "trap", by
                return None
        if not exact:
            return R, tr, float("inf"), None, vlo, vhi, K
        res = self.check(t, R, tr, vlo, vhi, placed, g_t, nest=nest)
        if res is None:
            return None
        d, obj = res
        return R, tr, d, obj, vlo, vhi, K

    def check(self, t, R, tr, vlo, vhi, placed, g_t, nest=None):
        """exact check of a pose against placed parts (FCL): (nearest distance, FCL object) or None (self.fail: gap or
        trap, self.fail_by: the part). Gaps: every pair keeps max(g_t, its gap) + the tessellation tolerance. P-NEST:
        every part whose bounding box overlaps the pose's must come apart from it along a straight path that keeps the
        pair's gap - nest (from _try, per part id): None = the voxel path keeps it with a margin (no sweep), else the
        directions to sweep with FCL (sweep_clear); a part without voxel test: extraction_dirs."""
        self.fail = self.fail_by = None
        if t.bvh is None:
            t.bvh = make_bvh(t.mesh)
        obj = fcl.CollisionObject(t.bvh, fcl.Transform(R, tr))
        d = float("inf")
        for p in placed:
            need = max(g_t, p.gap_req) + 2 * TESS_TOL
            agap = max(np.max(p.lo - vhi), np.max(vlo - p.hi))
            if agap >= need:
                d = min(d, agap); continue
            dd = dist(obj, self._obj(p))
            d = min(d, dd)
            if dd < need:
                self.fail, self.fail_by = "gap", p
                return None
        ts, nsw = time.time(), 0
        try:
            for p in placed:
                if not _box_overlap(vlo, vhi, p.lo, p.hi):
                    continue
                if nest is not None and id(p) in nest:
                    dirs = nest[id(p)]
                    if dirs is None:                            # the voxel path keeps the gap with a margin
                        continue
                else:
                    dirs = extraction_dirs((np.asarray(vlo) + np.asarray(vhi)) / 2.0,
                                           (np.asarray(p.lo) + np.asarray(p.hi)) / 2.0, [p.R, R])
                c = max(g_t, p.gap_req)
                free = False
                for u in dirs:
                    nsw += 1
                    if sweep_clear(t.bvh, R, tr, vlo, vhi, self._obj(p), p.lo, p.hi, u, c)[0]:
                        free = True
                        break
                if not free:
                    self.fail, self.fail_by = "trap", p
                    return None
        finally:
            if nsw:
                self.timing["nest_sweep"] = self.timing.get("nest_sweep", 0.0) + time.time() - ts
                self.timing["nest_sweep_n"] = self.timing.get("nest_sweep_n", 0) + nsw
        return d, obj

    @staticmethod
    def _obj(p):
        """the FCL object of a placement (made when a decoder placed it without one)"""
        if p.obj is None:
            if p.template.bvh is None:
                p.template.bvh = make_bvh(p.template.mesh)
            p.obj = fcl.CollisionObject(p.template.bvh, fcl.Transform(np.asarray(p.R, float), np.asarray(p.t, float)))
        return p.obj

    def _neighbours(self, t, i, abc, placed):
        """P-NEST: the placed parts with a voxel position whose kernel boxes overlap the kernel box of orientation i at
        abc - only a part whose box overlaps can trap it (two boxes apart along an axis separate along it). A part
        without voxel position is left to check()'s sweeps."""
        ks = np.array(self.kernel(t, i)[0].shape)
        a = np.asarray(abc, int)
        out = []
        for p in placed:
            if p.abc is None:
                continue
            b = np.asarray(p.abc, int)
            kq = np.array(self.kernel(p.template, p.orient_index)[0].shape)
            if np.all(a < b + kq) and np.all(b < a + ks):
                out.append(p)
        return out

    def _extraction(self, t, i, abc, nb, g_t, exact=True, d_p=0.0):
        """P-NEST while placing, per neighbour q of nb (pairwise: q comes out of the copy or the copy out of q along the
        same path, reversed): the 26 lattice directions, away from q first, on the voxel grid - the copy (kernel i at
        abc) moved voxel by voxel against q dilated by the pair's gap radius (ray_blocked). Returns (nest, trapping
        part or None); nest[id(q)] = None when a direction is free with NEST_MARGIN more voxels as well (the path keeps
        the gap exactly: no sweep; only while the meshes sit within one voxel of their kernels, d_p + q's offset), else
        the unit directions for check()'s FCL sweep: the free ones; if none is free, those whose voxels do not meet q
        at all (a voxel overlap proves a blocked path when sqrt(3) pitch + the offsets < the gap) and the axes of a
        turned copy or q (frame_dirs). exact=False (a coarse grid, only with NEST_COARSE): a direction free at the gap
        radius suffices."""
        r0 = self.dil_of(g_t)
        a = tuple(int(x) for x in abc)
        ks = np.array(self.kernel(t, i)[0].shape)
        c_p = np.asarray(abc, float) + ks / 2.0
        pitch = self.pitch
        out = {}
        for q in nb:
            tq, iq = q.template, q.orient_index
            Kq, oq = self.kernel(tq, iq)[:2]
            rq = max(r0, int(q.r))
            # the shortcut's radius: NEST_MARGIN beyond the radius at which the voxels alone keep the pair's gap (its
            # proof needs it), not beyond the packer's spacing, which is about the gap itself (packer_spacing)
            rm = max(rq, packer_spacing(max(g_t, float(q.gap_req)), pitch, "safe")) + NEST_MARGIN
            v = c_p - (np.asarray(q.abc, float) + np.array(Kq.shape) / 2.0)
            order = sorted(LATTICE_DIRS, key=lambda d: -float(np.dot(d, v)) / _LNORM[d])
            d_q = float(np.abs(np.asarray(q.t, float) - (np.asarray(q.abc, float) * pitch - oq)).max())
            margin_ok = d_p + d_q <= pitch + 1e-9
            B = tuple(int(x) - rq for x in q.abc)
            Bm = tuple(int(x) - rm for x in q.abc)
            cands, blocked, safe = [], [], False
            for d in order:
                f = _LFAM[d]
                G = self.lines(t, i, 0, f)
                if ray_blocked(G, a, self.lines(tq, iq, rq, f), B, d):
                    blocked.append(d)
                    continue
                if not exact:
                    safe = True
                    break
                if margin_ok and not ray_blocked(G, a, self.lines(tq, iq, rm, f), Bm, d):
                    safe = True
                    break
                cands.append(_LUNIT[d])
            if safe:
                out[id(q)] = None
                continue
            if cands:
                out[id(q)] = cands[:NEST_SWEEPS]
                continue
            if not exact:
                return out, q
            if math.sqrt(3.0) * pitch + d_p + d_q < max(g_t, float(q.gap_req)) - NEST_STEP:
                B0 = tuple(int(x) for x in q.abc)
                maybe = [_LUNIT[d] for d in blocked
                         if not ray_blocked(self.lines(t, i, 0, _LFAM[d]), a, self.lines(tq, iq, 0, _LFAM[d]), B0, d)]
            else:
                maybe = [_LUNIT[d] for d in blocked]
            # the axes of the two parts' own frames (all of them: a turned part often comes out only along one) and
            # the lattice directions that are not proven blocked, away from q first
            vn = v / max(float(np.linalg.norm(v)), 1e-9)
            fr = frame_dirs([q.R, t.orients[i]])
            dirs = sorted(fr + maybe[:max(0, NEST_SWEEPS - len(fr))], key=lambda u: -float(np.dot(u, vn)))
            if not dirs:
                return out, q
            out[id(q)] = dirs
        return out, None


_COUNTER = None


def _init_worker(counter):
    global _COUNTER
    _COUNTER = counter


def _count(_d):
    if _COUNTER is not None:
        with _COUNTER.get_lock():
            _COUNTER.value += 1


def template_data(t, pts=True):
    """what a worker process needs of a prepared template (no CAD shape, no FCL model)"""
    return dict(name=t.name, source=t.source, mesh=t.mesh, qty=t.qty, rules=t.rules, info=t.info, uid=t.uid,
                pts=t.pts if pts else None, orients=t.orients, penalty=t.penalty, terms=t.terms, n_free=t.n_free,
                spins=t.spins, spin_base=t.spin_base, pen_lock=t.pen_lock)


def template_from_data(d):
    t = Template(name=d["name"], source=d["source"], mesh=d["mesh"], qty=d["qty"], rules=d["rules"], info=d["info"],
                 pts=d["pts"], orients=d["orients"], penalty=d["penalty"], uid=d.get("uid", ""))
    t.terms, t.n_free, t.spins, t.spin_base = d.get("terms"), d.get("n_free") or len(d["orients"]), d.get("spins"), d.get("spin_base")
    t.pen_lock = d.get("pen_lock", float("inf"))
    return t


def _attempt_worker(args):
    """one packing attempt in a separate process (templates without CAD / FCL objects)"""
    global FFT_WORKERS
    tdata, sdict, ctx, order, seed, fftw = args
    FFT_WORKERS = fftw
    ts = [template_from_data(d) for d in tdata]
    pk = Packer(Settings.from_dict(sdict), log=None, progress=_count, ctx=ctx)
    placed, unplaced = pk.run(ts, order, seed)
    idx = {id(t): k for k, t in enumerate(ts)}
    return ([(idx[id(p.template)], p.copy, p.R, p.t, p.orient_index, p.abc, p.r, p.gap, p.gap_req, p.turn)
             for p in placed], [(idx[id(t)], c) for t, c in unplaced], pk.timing)


def _rebuild(pk, templates, res):
    pl_data, un_data, _ = res
    placed = []
    for k, c, R, tr, oi, abc, r, gap, greq, turn in pl_data:
        t = templates[k]
        pk.prepare(t)
        pk.kernel(t, oi)                                   # the objective reads the kernel's XY columns
        V = t.mesh.vertices @ R.T + tr
        obj = fcl.CollisionObject(t.bvh, fcl.Transform(R, tr))
        placed.append(Placement(t, c, R, tr, gap, obj, oi, V.min(0), V.max(0), greq, abc, r, turn))
    return placed, [(templates[k], c) for k, c in un_data]


def estimate_time(pk, templates, settings, orders, nproc, optimizer_s=0.0, effort=(1.0, 1.0, 1.0)):
    """rough a-priori run time: one timed FFT pair on this box x expected orientations per part (effort: job_effort's,
    the automatic budgets scale with it)"""
    try:
        shp = [scipy.fft.next_fast_len(int(n + 40), real=True) for n in pk.N]
        a = np.zeros(pk.N, np.float32); t0 = time.time()
        F = _rfftn(a, shp); _irfftn(F * F, shp)
        t_pair = (time.time() - t0) * 1.6                      # kernel FFT + product + crop
    except Exception:
        t_pair = 0.2
    n_or = dict(fast=24, normal=100, thorough=200).get(settings.orient_level, 100)
    keep = min(1.0, 0.25 + 0.75 * max(0.0, 1 - 2 * settings.quality) ** 2)   # quality filter (orient_delta) + Z spins
    n_or = max(1.0, n_or * keep)
    per_part = (n_or * t_pair / 8 + min(settings.fine_k, n_or) * t_pair) if settings.search == "fast" else n_or * t_pair * 0.6
    parts = sum(len(o) for o in orders)
    place = parts * per_part / max(1, min(nproc, len(orders)))
    prep = 1.5 * len(templates)
    cs = cs_budget(place, effort[0]) if settings.cross_section else 0.0
    comp = auto_budget("compaction", place, settings, effort[2]) if settings.compact and not settings.compact_time else \
        float(settings.compact_time or 0) if settings.compact else 0.0
    return round(place + prep + cs + comp + optimizer_s + 3, 1)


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
    tdata = [template_data(t) for t in templates]
    sdict = asdict(settings)
    log(f"  {len(orders)} attempts in {nproc} parallel processes ({fftw} FFT thread{'s' if fftw > 1 else ''} each)")
    results = [None] * len(orders)
    ctx = mp.get_context("spawn")
    counter = ctx.Value("i", 0)
    ex = cf.ProcessPoolExecutor(max_workers=nproc, mp_context=ctx, initializer=_init_worker, initargs=(counter,))
    try:
        futs = {ex.submit(_attempt_worker, (tdata, sdict, pk.ctx, o, a, fftw)): a for a, o in enumerate(orders)}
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
    grouped = [part_grouping(t, settings) == "grouped" for t in templates]
    while len(orders) < attempts:
        idx = list(range(len(templates))); rnd.shuffle(idx)
        # a grouped family stays one block (its copies one after the other), scattered copies are shuffled singly
        blocks = [[i] * templates[i].qty if grouped[i] else [i] for i in idx for _ in range(1 if grouped[i] else templates[i].qty)]
        rnd.shuffle(blocks)
        orders.append([i for b in blocks for i in b])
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
def cs_cost(A, ref, top=None, H0=None):
    """v2 profile score, kept for the reported metrics: in units of the build's mean fused area `ref`: largest
    layer-to-layer jump (HP's 'critical layer') + 0.5 × root-sum-square of all jumps + 0.5 × peak fused area, plus a
    small cost for extra height. The optimizer itself uses jump_terms (P-JUMPS)."""
    d = np.diff(np.r_[0.0, A, 0.0])
    ad = np.abs(d)
    c = (ad.max() + 0.5 * np.sqrt((d * d).sum()) + 0.5 * A.max()) / (ref + 1e-9)
    if top is not None and H0:
        c += 0.5 * max(0.0, top - H0) / H0
    return float(c)


def cs_peaks(A):
    """(largest layer-to-layer jump, peak fused area)"""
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


class CountGrids:
    """occupancy as counts, so that single parts can be removed again (walls = a large constant): the grids of
    CrossSectionOptimizer and FloorCompactor. Besides occ / raw it keeps per layer how many stamped voxels lie in the
    interior (occ) or anywhere (raw), so a FreeSpace gets the build top (zcut) without scanning the grids, and the
    multiset of stamps, which fixes the grids' content: the grid spectra of a content seen before (a move that was
    undone) are taken from gspec."""

    def _grids(self, pk):
        N = self.N
        self.occ = pk.walls(np.zeros(N, np.int16), 1000)
        self.raw = np.zeros(N, np.int16)
        self.lay_occ = np.zeros(int(N[2]), np.int64)
        self.lay_raw = np.zeros(int(N[2]), np.int64)
        self._stamps = {}
        self.gspec = SpectrumCache(n=GSPEC_N)

    def kd(self, t, i, r):
        return self.pk.dilated(t, i, r)

    def _add(self, arr, K, a, v, lay=None, xy=None):
        lo = np.maximum(a, 0); hi = np.minimum(np.array(a) + K.shape, self.N)
        if np.any(hi <= lo):
            return
        ks = tuple(slice(lo[j] - a[j], hi[j] - a[j]) for j in range(3))
        sl = tuple(slice(lo[j], hi[j]) for j in range(3))
        sub = K[ks]
        arr[sl] += (v * sub).astype(np.int16)
        if lay is not None:                              # voxels per layer (inside the interior's x / y for occ)
            if xy is not None:
                xa, ya = max(int(lo[0]), int(xy[0][0])), max(int(lo[1]), int(xy[0][1]))
                xb, yb = min(int(hi[0]), int(xy[1][0])), min(int(hi[1]), int(xy[1][1]))
                if xb <= xa or yb <= ya:
                    return
                sub = sub[xa - lo[0]:xb - lo[0], ya - lo[1]:yb - lo[1]]
            lay[lo[2]:hi[2]] += v * sub.sum(axis=(0, 1), dtype=np.int64)

    def stamp(self, p, v):
        t, i = p.template, p.orient_index
        self._add(self.raw, self.pk.kernel(t, i)[0], np.array(p.abc), v, self.lay_raw)
        self._add(self.occ, self.kd(t, i, p.r), np.array(p.abc) - p.r, v, self.lay_occ, (self.pk.in_lo, self.pk.in_hi))
        key = (id(t), int(i), tuple(int(x) for x in p.abc), int(p.r))
        c = self._stamps.get(key, 0) + v
        if c:
            self._stamps[key] = c
        else:
            self._stamps.pop(key, None)

    def cavity_guests_of(self, k):
        """the indices of the copies that lie in a large cavity of copy k (Packer.in_cavity_of); [] with CAVITY_KEEP,
        CAVITY_PREFER or nest_cavities off"""
        pk, p = self.pk, self.placed[k]
        if not (CAVITY_KEEP and CAVITY_PREFER and getattr(pk.s, "nest_cavities", True)) or p.abc is None \
                or pk.cavity_count(p.template, p.orient_index) <= 0:
            return []
        return [j for j, q in enumerate(self.placed) if j != k and q.abc is not None
                and pk.in_cavity_of(q.template, q.orient_index, [q.abc], [p])[0]]

    def nest_group(self, k):
        """CAVITY_KEEP: copy k with its guests and theirs (indices, k first); None when it has none"""
        grp, todo = [k], [k]
        while todo:
            for j in self.cavity_guests_of(todo.pop()):
                if j not in grp:
                    grp.append(j); todo.append(j)
        return grp if len(grp) > 1 else None

    def cavity_keep(self, k, out=()):
        """CAVITY_KEEP (P-NEST large cavities): what a pass must keep when it moves copy k - None (nothing: the copy
        neither lies in a large cavity nor has a guest in one of its own), else f(i, feas, hosts) -> which anchors
        feas of orientation i keep it: copy k in a large cavity of one of hosts (the copies placed at that moment)
        when it lies in one now, and every copy that lies in a cavity of k now (its guests; not the copies out, taken
        out with it) still in a cavity of k. The decoder puts a copy into a host by its bonus; the costs of the
        passes (jump cost, floor first) do not know it."""
        pk = self.pk
        p = self.placed[k]
        if not (CAVITY_KEEP and CAVITY_PREFER and getattr(pk.s, "nest_cavities", True)) or p.abc is None:
            return None
        nested = pk.cavity_guest(p, self.placed)
        guests = [self.placed[j] for j in self.cavity_guests_of(k) if j not in out]
        if not nested and not guests:
            return None
        t = p.template

        def keep(i, feas, hosts):
            feas = np.asarray(feas, int).reshape(-1, 3)
            m = pk.in_cavity_of(t, i, feas, hosts) if nested else np.ones(len(feas), bool)
            for g in guests:
                S = pk.cavity_share(g.template, g.orient_index, t, i)
                if S is None:
                    return np.zeros(len(feas), bool)
                rel = np.asarray(g.abc, int) - feas
                inb = np.all((rel >= 0) & (rel < np.array(S.shape)), axis=1)
                mg = np.zeros(len(feas), bool)
                mg[inb] = S[rel[inb, 0], rel[inb, 1], rel[inb, 2]]
                m &= mg
            return m
        return keep

    def zcut(self, r, big_gap):
        """the zcut FreeSpace would find by scanning occ (and raw, for the larger-gap check) in the interior"""
        lo2, hi2 = int(self.pk.in_lo[2]), int(self.pk.in_hi[2])
        zs = np.flatnonzero(self.lay_occ[lo2:hi2] > 0)
        z = int(lo2 + zs[-1] + 1) if len(zs) else 0
        if big_gap:
            zr = np.flatnonzero(self.lay_raw > 0)
            z = max(z, int(zr[-1] + 1 + r) if len(zr) else 0)
        return z

    def free_space(self, kmax, big_gap, r, n_above=2):
        """FreeSpace of the interior on the current grids (tracked zcut, cached kernel and grid spectra)"""
        return FreeSpace(self.occ, self.pk.in_lo, self.pk.in_hi, kmax, self.raw if big_gap else None, r, n_above=n_above,
                         timing=self.pk.timing, zcut=self.zcut(r, big_gap), kspec=self.pk.kspec, gspec=self.gspec,
                         gver=frozenset(self._stamps.items()))


def loosened_summary(placed, ctx, pk, density_used=None, templates=()):
    """summary 'loosened' (LOOSEN): the setting, its price and band per part, every loosened copy (penalty, lock, the
    excess, its price in J, the rule-book terms that rose and what they risk in print), the moves that loosened the
    copies still loosened (stage, J / build height / raw jump term before and after) and their sums, and the build's
    print risks: those of the terms, plus elephant skin and thermal bleed when the build is denser than HP's 8-12 %
    (HP17: dense parts and elephant skin) - loosened orientations pack tighter"""
    s = ctx.settings
    out = dict(mode=s.loosen, price=loose_price(s), copies=[], moves=[], risks=[])
    if s.loosen == "off":
        return out
    out["band"] = {t.name: round(ctx_band(ctx, t), 3) for t in templates if t.source != CAGE_SRC and ctx_band(ctx, t) > 0}
    for p in placed:
        if not is_loose(p):
            continue
        t, i = p.template, p.orient_index
        ex = float(t.penalty[i]) - float(t.pen_lock)
        q = max(float(ctx.part(t)["q"]), LOOSE_QMIN)
        out["copies"].append(dict(copy=p.name, part=t.name, penalty=round(float(t.penalty[i]), 3),
                                  lock=round(float(t.pen_lock), 3), excess=round(ex, 3),
                                  price=round(OBJ_W["quality"] * loose_price(s) * loose_mult(t, i) * q * ex, 3),
                                  terms=[dict(term=k, rule=r, increase=d, risk=rk) for k, r, d, rk in loose_terms(t, i, s)]))
    names = {c["copy"] for c in out["copies"]}
    out["moves"] = [e for e in pk.loose_log if e["copy"] in names]
    if out["moves"]:
        tot = lambda key: [sum(e[key][0] for e in out["moves"] if key in e), sum(e[key][1] for e in out["moves"] if key in e)]
        dJ = tot("J")
        out["gain"] = dict(J=round(dJ[0] - dJ[1], 3),
                           height_mm=round(sum(e["height_mm"][0] - e["height_mm"][1] for e in out["moves"] if "height_mm" in e), 1),
                           jumps_raw=round(sum(e["jumps_raw"][0] - e["jumps_raw"][1] for e in out["moves"] if "jumps_raw" in e), 4))
    risks = sorted({tm["risk"] for c in out["copies"] for tm in c["terms"] if tm["risk"]})
    if out["copies"] and density_used is not None and float(density_used) > 0.12:
        risks.append("elephant skin and thermal bleed (packing density above HP's 8-12 %)")
    out["risks"] = risks
    return out


def loose_state(placed, unplaced, ctx):
    """(J, build height, raw jump term) of a layout: what a loosening move is judged by (LOOSEN ledger)"""
    if unplaced is None:
        unplaced = []
    J, _, d = objective(placed, unplaced, ctx, detail=True)
    return float(J), max((float(q.hi[2]) for q in placed), default=0.0), float(d["raw"].get("jumps", 0.0))


def loose_entry(stage, p, before, after, s):
    """a ledger entry of pk.loose_log: the copy loosened by a move and what the move changed (J, height, jumps)"""
    t = p.template
    ex = float(t.penalty[p.orient_index]) - float(t.pen_lock)
    e = dict(stage=stage, copy=p.name, excess=round(ex, 3), terms=[k for k, *_ in loose_terms(t, p.orient_index, s)])
    if before is not None and after is not None:
        e.update(J=[round(before[0], 3), round(after[0], 3)], height_mm=[round(before[1], 1), round(after[1], 1)],
                 jumps_raw=[round(before[2], 4), round(after[2], 4)])
    return e


class CrossSectionOptimizer(CountGrids):
    """P-JUMPS (requirement 7): local search after packing whose only objective is the thermal cost of the build's
    fused-area profile (jump_terms: interior jumps, peaks, onset, gaps; HP56 p5, p6) plus 0.1 x the root-sum-square of
    the relative 1 mm jumps as a tie-breaker. No height term: the height is only a limit, H0 + the scarcity allowance.
      * vertical shift: same XY and orientation, any free height
      * relocate: anywhere in the box, current orientation or an equally good one (not for grouped/critical parts)
      * family: a level of a grouped family only as a whole, every copy by the same number of layers (U-GROUP)
    A move is kept only if it lowers the cost, does not raise the largest violation, passes the exact mesh-distance
    check, stays below the height limit and does not worsen the part's HP orientation penalty. Warpage-prone parts
    move up only within the lowest quarter of the build (P-LOW, HP56 p11, p14). The grids hold the packer's spacing
    (about the gap): a part whose best spots fail the exact gap check (CS_SAFE_AFTER) is searched again at the safe
    spacing (its kernel dilated by packer_spacing 'safe' against the parts themselves), as the packer and the
    compaction do - without it two thirds of the pass's exact checks failed at v6's spacing and it moved almost
    nothing (long36).
    unplaced given: every move is also judged by J (objective) and kept only when J does not rise - the pass's cost
    has no height term, so its cheapest spots can lift a part above the build and raise J; pack()'s guard then undid
    the whole pass (all-or-nothing), now only those moves are refused and the next spot is tried. J reads only the
    poses, so it is tested before the exact check (as in slide_pass). per_move=False (unplaced given): the pass
    without J per move, as v6's, but it ends at the layout with the lowest J along its path (J after every move) -
    pack() runs both from the same start and keeps the lower J: J per move refuses a move that pays off only with
    the next ones."""

    def __init__(self, pk, templates, placed, log=None, progress=None, cancel=None, ctx=None, unplaced=None,
                 per_move=True):
        self.pk, self.s, self.placed = pk, pk.s, placed
        self.ctx = ctx or pk.ctx
        self.log = log or (lambda *a: None)
        self.progress = progress or (lambda d: None)
        self.cancel = cancel or (lambda: False)
        s, N = self.s, pk.N
        self.N = N
        self.H0 = max(float(p.hi[2]) for p in placed)
        self.low_top = s.wall_z + 0.25 * (self.H0 - s.wall_z)            # P-LOW: top of the lowest quarter
        # the allowance is over the compact height (DESIGN 3.3: H_cap = H_min + allowance), not over the layout's own
        # top: a layout the level merge had raised already gave the pass a second allowance on top (a stand-in of the
        # owner's build of 2026-12-07 16:46: limit 325 mm, families moved up to 268 mm, build 199 -> 309 mm). Never
        # more than the old H0 + allowance (a floor-first build, allowance 0, keeps its top: the pre-pack's H_min can
        # be taller than the finished layout), never below the layout's top, and the owner's own extra height for this
        # pass (cs_extra_height) over the top as before - a move that uses it pays for it (raise_price)
        cap = float(self.ctx.H_cap)
        auto = self.H0 + float(self.ctx.allowance)
        if math.isfinite(cap):
            auto = min(auto, float(s.wall_z) + cap)
        self.Hlim = min(float(pk.lim_hi[2]), max(self.H0, auto, self.H0 + float(s.cs_extra_height or 0.0)))
        self.nz = int(math.ceil(pk.box[2] / CS_DZ))
        self.n_use = int(math.ceil(self.Hlim / CS_DZ))
        self.L1 = self.ctx.L1
        self.lim_lo = pk.lim_lo.copy()
        self.lim_hi = pk.lim_hi.copy()
        self.lim_hi[2] = min(self.lim_hi[2], self.Hlim)
        self.vext = {}
        self.C = np.array([self.contrib(p, float(p.lo[2])) for p in placed])
        self.A = self.C.sum(0)
        self.tops = np.array([float(p.hi[2]) for p in placed])
        self._grids(pk)                                  # occupancy as counts (CountGrids)
        for p in placed:
            self.stamp(p, +1)
        self.unplaced, self.per_move = unplaced, bool(per_move)
        self.loose_tries = max(LOOSE_CS_MIN, len(placed) // 4)   # LOOSEN: second tries of relocate per run
        self.J = objective(placed, unplaced, self.ctx)[0] if unplaced is not None else None
        self.refused_J = 0
        # per_move False: the lowest J along the path (J, poses, contributions, tops); the start to begin with
        self.best = (self.J, _states(placed), self.C.copy(), self.tops.copy(), len(pk.loose_log)) \
            if self.J is not None and not self.per_move else None

    def _moved(self):
        """after a committed move without J per move: J, and the lowest J along the path kept"""
        if self.best is None:
            return
        self.J = objective(self.placed, self.unplaced, self.ctx)[0]
        if self.J < self.best[0] - 1e-9:
            self.best = (self.J, _states(self.placed), self.C.copy(), self.tops.copy(), len(self.pk.loose_log))

    def _J_with(self, moves):
        """J with the parts moved to the given poses {k: (R, t, lo, hi, orientation)} (unplaced given; J reads only the
        poses), the parts left as they were; None without J per move"""
        if self.J is None:
            return None
        keep = {k: (self.placed[k].R, self.placed[k].t, self.placed[k].lo, self.placed[k].hi, self.placed[k].orient_index)
                for k in moves}
        try:
            for k, (R, tr, lo, hi, i) in moves.items():
                q = self.placed[k]
                q.R, q.t, q.lo, q.hi, q.orient_index = R, tr, lo, hi, i
            return objective(self.placed, self.unplaced, self.ctx)[0]
        finally:
            for k, (R, tr, lo, hi, i) in keep.items():
                q = self.placed[k]
                q.R, q.t, q.lo, q.hi, q.orient_index = R, tr, lo, hi, i

    # ---- helpers
    def prof(self, t, i):
        return orient_profile(t, i)

    def contrib(self, p, zb, i=None):
        return profile_at(self.prof(p.template, p.orient_index if i is None else i), zb, self.nz)

    def ext(self, t, i):
        """z of the lowest / highest mesh point relative to the kernel origin (voxel abc * pitch)"""
        key = (id(t), i)
        if key not in self.vext:
            K, o, *_ = self.pk.kernel(t, i)
            elo, ehi = orient_ext(t, i)
            self.vext[key] = (float(elo[2] - o[2]), float(ehi[2] - o[2]))
        return self.vext[key]

    def cost(self, A):
        """(thermal cost + 0.1 x rss of the relative 1 mm jumps, (largest interior jump violation, largest peak))"""
        jt = jump_terms(A, self.L1, **self.ctx.jt_kw)
        return jt["cost"] + 0.1 * jt["rss"], (jt["worst_in"], jt["peak_max"])

    def raise_price(self, cur, top_wo, top_new):
        """what a move that raises the build top pays in the pass's cost (USER 2026-12-07: "it used extra z axis
        space for not much benefit but huge damage"): CS_RAISE_GAIN x the current cost x the share of the build's
        height it adds - a move that makes the build 10 % taller must cut the cost by at least 20 %. The jump cost
        alone never charges a thin tail on top of the build (its windows reach into empty powder and count as the
        finish): the owner's build of 2026-12-07 16:46 grew 27 mm for three part tips of 5 cm2. top_wo: the build top
        without the moved copies"""
        now = float(self.tops.max())
        rise = max(0.0, max(float(top_wo), float(top_new)) - now)
        return CS_RAISE_GAIN * float(cur) * rise / max(now - float(self.s.wall_z), 1.0) if rise > 0 else 0.0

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
        """cands: list of (i, abc). Returns [(cost, i, abc)] sorted, only moves that raise neither the largest interior
        jump violation nor the largest peak of the fused area, so the reported numbers can only improve."""
        p = self.placed[k]
        keep = self.cavity_keep(k)
        if keep is not None and cands:                   # CAVITY_KEEP: a nest stays a nest
            hosts = [q for j, q in enumerate(self.placed) if j != k]
            by_i = {}
            for n_, (i, abc) in enumerate(cands):
                by_i.setdefault(i, []).append(n_)
            ok_ = np.zeros(len(cands), bool)
            for i, ns in by_i.items():
                ok_[ns] = keep(i, np.array([cands[n_][1] for n_ in ns], int), hosts)
            cands = [c for c, o_ in zip(cands, ok_) if o_]
        A_wo = self.A - self.C[k]
        c_now, w0 = self.cost(self.A)
        top_wo = float(np.delete(self.tops, k).max()) if len(self.tops) > 1 else 0.0
        out, memo = [], {}
        low = p.template.info.get("long_thin") or p.template.info.get("plate")
        z_now = float(p.lo[2])
        for i, abc in cands:
            zmin, zmax = self.ext(p.template, i)
            zb = abc[2] * self.pk.pitch + zmin
            zb = max(zb, self.lim_lo[2])
            top = zb + (zmax - zmin)
            # HP56 p11, p14, p17: a flat or long thin part rises only while its bottom stays in the lowest quarter (the
            # audit's P-LOW reads the bottom too; by its top, a plate tilted or stood up - 95 mm high and more - could
            # never move: the user's 238 cm2 base plate stayed flat on the floor, 2026-12-03)
            if low and zb > z_now + 1e-6 and zb > self.low_top + 1e-6:
                continue
            if top > self.lim_hi[2] + 1e-6:
                continue
            key = (i, round(zb / (CS_DZ / 4)))
            if key not in memo:
                c, w = self.cost(A_wo + profile_at(self.prof(p.template, i), zb, self.nz))
                c += self.raise_price(c_now, top_wo, top)           # a higher build top pays for its height
                memo[key] = c if w[0] <= w0[0] + 1e-9 and w[1] <= w0[1] + 1e-9 else None
            if memo[key] is not None:
                out.append((memo[key], i, abc))
        out.sort(key=lambda x: x[0])
        return out

    def _commit(self, k, cands, cur, tries=CS_TRIES):
        p = self.placed[k]
        others = [q for j, q in enumerate(self.placed) if j != k]
        t = p.template
        self.n_gap, self.gap_need = 0, 0.0              # this commit's spots refused by the exact gap check, the
        n, n_J = 0, 0                                   # largest gap of the parts that refused them
        for c, i, abc in cands:
            if c >= cur - 1e-4 or n >= tries or n_J >= CS_TRIES_J:
                break
            J = None
            if self.J is not None and self.per_move:     # J first: it reads only the pose (no exact check needed)
                R, tr, _, vlo, vhi = self.pk.pose(t, i, abc, self.lim_lo, self.lim_hi)
                if not (np.any(vlo < self.lim_lo - 1e-9) or np.any(vhi > self.lim_hi + 1e-9)):
                    J = self._J_with({k: (R, tr, vlo, vhi, i)})
                    if J > self.J + 1e-9:
                        n_J += 1
                        self.refused_J += 1
                        continue
            n += 1
            res = self.pk._try(t, i, abc, others, self.lim_lo, self.lim_hi, p.gap_req)
            if res is None:
                if self.pk.fail == "gap":
                    self.n_gap += 1
                    fb = self.pk.fail_by
                    self.gap_need = max(self.gap_need, float(fb.gap_req) if fb is not None else 0.0)
                continue
            R, tr, d, obj, vlo, vhi, K = res
            was = is_loose(p) or i not in (getattr(t, "loose_idx", None) or ())
            d0 = None if was else loose_state(self.placed, self.unplaced, self.ctx)
            p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc = R, tr, obj, vlo, vhi, i, tuple(int(x) for x in abc)
            p.gap = d
            if not was and is_loose(p):                  # LOOSEN: what loosening this copy bought
                self.pk.loose_log.append(loose_entry("cross-section", p, d0, loose_state(self.placed, self.unplaced, self.ctx), self.s))
            self.C[k] = self.contrib(p, float(vlo[2]))
            self.A = self.C.sum(0)
            self.tops[k] = float(vhi[2])
            if J is not None:
                self.J = J
            self._moved()
            return True
        return False

    def _safe_r(self, k):
        """the safe radius for part k after its last commit failed the exact gap check (CS_SAFE_AFTER): of its own
        gap or the larger one of the parts that refused it (a 5 mm tube next to a dense 10 mm rod). None: no second
        search - no gap failure, or the packer's radius is the safe one already"""
        p = self.placed[k]
        rs = packer_spacing(max(float(p.gap_req), getattr(self, "gap_need", 0.0)), self.pk.pitch, "safe")
        return rs if getattr(self, "n_gap", 0) >= CS_SAFE_AFTER and rs > p.r else None

    def vertical(self, k, cur, r=None):
        p = self.placed[k]
        ax, ay, _ = p.abc
        cands = [(p.orient_index, (ax, ay, int(az))) for az in np.nonzero(self._free_z(k, r))[0] if az != p.abc[2]]
        if self._commit(k, self._evaluate(k, cands), cur):
            return True
        rs = self._safe_r(k) if r is None else None
        return rs is not None and self.vertical(k, cur, rs)

    def _free_z(self, k, r=None):
        """layers az at which part k (removed from the grids) fits in its XY column; r: its kernel dilated by r checked
        against the parts themselves too (the safe spacing)"""
        p = self.placed[k]; t, i = p.template, p.orient_index
        K = self.pk.kernel(t, i)[0]
        ax, ay, _ = p.abc
        S = self._slab(self.occ, ax, ay, K.shape[0], K.shape[1], 0)
        ok = scipy.signal.fftconvolve(S, K[::-1, ::-1, ::-1].astype(np.float32), mode="valid")[0, 0, :] < 0.5
        r = p.r if r is None else r
        if r > self._other_r_min(k):                        # this part needs more gap than (some of) its neighbours
            Kd = self.kd(t, i, r)
            S2 = self._slab(self.raw, ax - r, ay - r, Kd.shape[0], Kd.shape[1], r)
            ov2 = scipy.signal.fftconvolve(S2, Kd[::-1, ::-1, ::-1].astype(np.float32), mode="valid")[0, 0, :]
            n = min(len(ok), len(ov2)); ok = ok[:n] & (ov2[:n] < 0.5)
        return ok

    def family_vertical(self, ks, cur, safe=False, rigid=False):
        """U-GROUP: one level of a grouped family moves only as a whole - every copy by the same number of layers, so
        the copies keep their common plane and their neighbourhood. The copies are removed from the grids by the
        caller. safe: the shifts at the safe spacing (after CS_SAFE_AFTER exact gap failures at the packer's).
        rigid (a host with its guests, CAVITY_KEEP): every copy keeps its own mesh pose and moves by the same
        translation, d layers, instead of being posed again at its voxel anchor. The slide pass leaves a free copy up
        to half a voxel off its anchor, each by its own amount, so posing the members again moved them against each
        other by up to a voxel: a cup 5.2 mm from its host's floor ended 4.5 mm from it at a 5 mm gap (review of
        2026-12-11). Either way the gaps inside the group are checked before the shift is taken: the exact check of
        a member sees only the copies outside the group."""
        P = self.pk.pitch
        rs = {k: packer_spacing(float(self.placed[k].gap_req), P, "safe") for k in ks}
        dz = None
        for k in ks:
            d = set((np.flatnonzero(self._free_z(k, rs[k] if safe else None)) - int(self.placed[k].abc[2])).tolist())
            dz = d if dz is None else dz & d
        dz = sorted(d for d in (dz or ()) if d != 0)
        if not dz:
            return False
        A_wo = self.A - self.C[ks].sum(0)
        c_now, w0 = self.cost(self.A)
        rest = np.delete(self.tops, ks)
        top_wo = float(rest.max()) if len(rest) else 0.0
        low = any(self.placed[k].template.info.get("long_thin") or self.placed[k].template.info.get("plate") for k in ks)
        cands = []
        for d in dz:
            A, ok, top_k = A_wo.copy(), True, 0.0
            for k in ks:
                p = self.placed[k]
                zmin, zmax = self.ext(p.template, p.orient_index)
                zb = max((p.abc[2] + d) * P + zmin, self.lim_lo[2]); top = zb + zmax - zmin
                if rigid:                                # its own pose moved, not clamped: inside the limits or not at all
                    zb, top = float(p.lo[2]) + d * P, float(p.hi[2]) + d * P
                    if zb < self.lim_lo[2] - 1e-9:
                        ok = False; break
                if top > self.lim_hi[2] + 1e-6 or (low and d > 0 and top > self.low_top + 1e-6):
                    ok = False; break
                A += profile_at(self.prof(p.template, p.orient_index), zb, self.nz)
                top_k = max(top_k, top)
            if ok:
                c, w = self.cost(A)
                c += self.raise_price(c_now, top_wo, top_k)         # a higher build top pays for its height
                if w[0] <= w0[0] + 1e-9 and w[1] <= w0[1] + 1e-9 and c < cur - 1e-4:
                    cands.append((c, d))
        others = [q for j, q in enumerate(self.placed) if j not in ks]
        n_gap, n_try, n_J = 0, 0, 0

        def moved(p, d):
            """rigid: copy p moved up by d layers as it lies - (R, t, lo, hi)"""
            off = np.array([0.0, 0.0, d * P])
            return p.R, np.asarray(p.t, float) + off, np.asarray(p.lo, float) + off, np.asarray(p.hi, float) + off

        def try_moved(p, d, abc):
            """rigid: Packer._try for that pose - the voxel way-out test at the anchor abc with the pose's offset from
            it, then the exact gaps and sweeps against the copies outside the group; None when refused"""
            pk = self.pk
            R, tr, vlo, vhi = moved(p, d)
            if np.any(vlo < self.lim_lo - 1e-9) or np.any(vhi > self.lim_hi + 1e-9):
                pk.fail, pk.fail_by = "box", None
                return None
            K, o = pk.kernel(p.template, p.orient_index)[:2]
            nest = None
            nb = pk._neighbours(p.template, p.orient_index, abc, others)
            if nb:
                nest, by = pk._extraction(p.template, p.orient_index, abc, nb, float(p.gap_req), True,
                                          float(np.abs(tr - (np.array(abc) * P - o)).max()))
                if by is not None:
                    pk.fail, pk.fail_by = "trap", by
                    return None
            chk = pk.check(p.template, np.asarray(R, float), tr, vlo, vhi, others, float(p.gap_req), nest=nest)
            return None if chk is None else (R, tr, chk[0], chk[1], vlo, vhi, K)

        def group_gap(res):
            """the smallest exact distance of each member to the other members at the new poses ({k: mm}), or None
            when a pair is closer than its gap"""
            near = {k: float("inf") for k, _, _ in res}
            for a in range(len(res)):
                ka, _, (_, _, _, oa, loa, hia, _) = res[a]
                for b in range(a + 1, len(res)):
                    kb, _, (_, _, _, ob, lob, hib, _) = res[b]
                    need = max(float(self.placed[ka].gap_req), float(self.placed[kb].gap_req)) + 2 * TESS_TOL
                    dd = float(max(np.max(lob - hia), np.max(loa - hib)))
                    if dd < need:                        # (boxes further apart than the gap: no exact distance needed)
                        dd = dist(oa, ob)
                        if dd < need:
                            return None
                    near[ka], near[kb] = min(near[ka], dd), min(near[kb], dd)
            return near

        for c, d in sorted(cands):
            if n_try >= 4 or n_J >= CS_TRIES_J:
                break
            J = None
            if self.J is not None and self.per_move:     # J first: the shifted poses only
                mv = {}
                for k in ks:
                    p = self.placed[k]
                    if rigid:
                        R, tr, vlo, vhi = moved(p, d)
                    else:
                        R, tr, _, vlo, vhi = self.pk.pose(p.template, p.orient_index,
                                                          (p.abc[0], p.abc[1], int(p.abc[2]) + d), self.lim_lo, self.lim_hi)
                    mv[k] = (R, tr, vlo, vhi, p.orient_index)
                J = self._J_with(mv)
                if J > self.J + 1e-9:
                    n_J += 1
                    self.refused_J += 1
                    continue
            n_try += 1
            res = []
            for k in ks:
                p = self.placed[k]
                abc = (p.abc[0], p.abc[1], int(p.abc[2]) + d)
                r = try_moved(p, d, abc) if rigid else \
                    self.pk._try(p.template, p.orient_index, abc, others, self.lim_lo, self.lim_hi, p.gap_req)
                if r is None:
                    n_gap += self.pk.fail == "gap"
                    break
                res.append((k, abc, r))
            if len(res) < len(ks):
                continue
            near = group_gap(res)
            if near is None:                             # two members closer than their gap at the new poses
                continue
            for k, abc, (R, tr, dd, obj, vlo, vhi, K) in res:
                p = self.placed[k]
                dd = min(float(dd), near[k])
                p.R, p.t, p.obj, p.lo, p.hi, p.abc, p.gap = R, tr, obj, vlo, vhi, tuple(int(x) for x in abc), dd
                self.C[k] = self.contrib(p, float(vlo[2]))
                self.tops[k] = float(vhi[2])
            self.A = self.C.sum(0)
            if J is not None:
                self.J = J
            self._moved()
            return True
        if not safe and n_gap >= CS_SAFE_AFTER and any(rs[k] > self.placed[k].r for k in ks):
            return self.family_vertical(ks, cur, safe=True, rigid=rigid)
        return False

    def pk_lock_alts(self, t, i0, per_up=1):
        """the best orientation of each other up direction of t's lock (FloorCompactor.lock_alternatives' rule)"""
        n = t.n_free or len(t.orients)
        z0 = tuple(np.round(np.asarray(t.orients[i0], float)[2], 2).tolist())
        seen, out = {z0}, []
        for i in sorted((i for i in range(n) if in_lock(t, i)), key=lambda i: float(t.penalty[i])):
            key = tuple(np.round(np.asarray(t.orients[i], float)[2], 2).tolist())
            if key not in seen:
                seen.add(key); out.append(i)
        return out[:CS_ORIENTS]

    def relocate(self, k, cur, r=None, loose=False):
        """part k anywhere in the box, in its orientation or an equally good one (loose: in one of its loosened ones,
        LOOSEN - tried only when no locked spot lowers the cost; J per move charges their price)"""
        p = self.placed[k]; t = p.template
        lim = swap_limit(t, p.orient_index, 0.02)
        wall = self.pk.in_hi - self.pk.in_lo
        free = [i for i in np.argsort(t.penalty[:t.n_free or len(t.penalty)]) if i != p.orient_index and t.penalty[i] <= lim]
        if in_lock(t, p.orient_index) and t.rules.get("orientation", "auto") == "auto" and t.source != CAGE_SRC:
            # the other up directions of its lock too (the quality setting's freedom; J per move charges the quality
            # difference): with a wide lock (low quality) a flat part may stand up here - the owner's build of
            # 2026-12-07 kept a flat frame on the floor, its start 2.1x the reference
            alts = [i for i in self.pk_lock_alts(t, p.orient_index) if i not in free]
            free = free[:2] + alts + free[2:]
        if t.source == CAGE_SRC or t.rules.get("orientation") == "fixed":
            free = []                                    # the cage keeps its contents' orientations (as compaction)
        idx = [p.orient_index] + free
        if loose:                                        # LOOSEN: the part's loosened orientations only (second try)
            idx = sorted((i for i in self.pk.add_loose(t) if i != p.orient_index), key=lambda i: float(t.penalty[i]))
        seen, ois = set(), []
        for i in idx:
            K, o, cen, h, prof = self.pk.kernel(t, int(i))
            if h in seen or np.any(np.array(K.shape) > wall):
                continue
            seen.add(h); ois.append(int(i))
            if len(ois) >= (LOOSE_N if loose else CS_ORIENTS):
                break
        if not ois:
            return False
        # the radius of this search in its own name: r stays None for the first search, so the safe-spacing retry and
        # the loosened second try below can run (with r overwritten neither ever did - 6.0 to 6.2)
        rr = p.r if r is None else r
        big_gap = rr > self._other_r_min(k)
        lo, hi = self.pk.in_lo, self.pk.in_hi
        space = self.free_space(np.max([self.pk.kernel(t, i)[0].shape for i in ois], axis=0), big_gap, rr, n_above=0)
        cen0 = (np.array(p.lo) + np.array(p.hi)) / 2 / self.pk.pitch
        cands = []
        for i in ois:
            K, o, cen, h, prof = self.pk.kernel(t, i)
            feas = space.positions(K, self.kd(t, i, rr) if big_gap else None)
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
        if self._commit(k, self._evaluate(k, cands), cur):
            return True
        rs = self._safe_r(k) if r is None else None
        if rs is not None and self.relocate(k, cur, rs, loose):
            return True
        if (not loose and r is None and self.s.loosen != "off" and p.turn is None and self.loose_tries > 0
                and (in_lock(t, p.orient_index) or is_loose(p)) and self.pk.add_loose(t)):
            self.loose_tries -= 1                        # a few per run: each searches the box in several orientations
            return self.relocate(k, cur, None, loose=True)
        return False

    # ---- main loop
    def run(self, budget, on_move=None):
        t0 = time.time()
        n = len(self.placed)
        c0 = cur = self.cost(self.A)[0]
        moves = dict(vertical=0, relocate=0, family=0, nest=0)
        best_seen, best_moves = self.best, dict(moves)      # without J per move: the moves up to the lowest J
        for pas in range(8):
            improved, fam_done = False, set()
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
                if self.ctx.part(p.template)["grouped"]:
                    fam = [j for j, q in enumerate(self.placed) if q.template is p.template]
                    lab = family_levels([float(self.placed[j].lo[2]) for j in fam],
                                        family_band(self.s, [self.placed[j] for j in fam]))[0]
                    ks = [j for j, l in zip(fam, lab) if l == lab[fam.index(k)]]     # k's level of the family
                    key = (p.template.name, min(ks))
                    if key in fam_done:
                        continue
                    fam_done.add(key)
                    for j in ks:
                        self.stamp(self.placed[j], -1)
                    ok = self.family_vertical(ks, cur); kind = "family"
                    for j in ks:
                        self.stamp(self.placed[j], +1)
                elif self.nest_group(k) is not None:
                    # CAVITY_KEEP: a host moves with its guests, all by the same number of layers (as a level of a
                    # family) - alone it could only move where they stay in it, a few mm, and the largest fused
                    # areas of a build with nests, its hosts' floors, stayed where the decoder put them
                    # (not with a grouped or critical guest: its family's level or the floor holds it)
                    ks = self.nest_group(k)
                    ok, kind = False, "nest"
                    if not any(self.ctx.part(self.placed[j].template)["grouped"]
                               or self.placed[j].template.rules.get("critical") for j in ks):
                        for j in ks:
                            self.stamp(self.placed[j], -1)
                        ok = self.family_vertical(ks, cur, rigid=True)   # as they lie: the slide pass moved them
                        for j in ks:
                            self.stamp(self.placed[j], +1)
                else:
                    self.stamp(p, -1)
                    ok = self.vertical(k, cur)
                    kind = "vertical"
                    if not ok and not p.template.rules.get("critical"):
                        ok = self.relocate(k, cur); kind = "relocate"
                    self.stamp(p, +1)
                if ok:
                    new = self.cost(self.A)[0]
                    moves[kind] += 1; improved = True
                    if self.best is not best_seen:              # this move reached a new lowest J (_moved)
                        best_seen, best_moves = self.best, dict(moves)
                    self.log(f"    cross-section: {p.name:28s} {kind:8s} -> bottom {p.lo[2]:6.1f} mm   jump cost {cur:.3f} -> {new:.3f}")
                    cur = new
                    if on_move is not None:
                        on_move(self.placed)
            if not improved or time.time() - t0 > budget:
                break
        stopped = "time" if time.time() - t0 > budget else ("converged" if not improved else "passes")
        back = 0
        if self.best is not None and self.J > self.best[0] + 1e-9:     # without J per move: back to its lowest J
            self.J, st, C, tops, n_lz = self.best
            del self.pk.loose_log[n_lz:]                             # the ledger of the moves undone goes too
            back = sum(1 for p, x in zip(self.placed, st) if p.t is not x[1])
            moves = best_moves                                      # the moves undone are not counted
            _restore_states(self.placed, st)
            self.C, self.tops = C.copy(), tops.copy()
            self.A = self.C.sum(0)
            self._grids(self.pk)
            for p in self.placed:
                self.stamp(p, +1)
            cur = self.cost(self.A)[0]
        return dict(score_before=round(c0, 4), score_after=round(cur, 4), moves=moves,
                    runtime_s=round(time.time() - t0, 1), passes=pas + 1, stopped_by=stopped, refused_J=self.refused_J,
                    J_per_move=self.per_move, back_to_lowest_J=back)


class FloorCompactor(CountGrids):
    """Large neighbourhood search after the global optimizer (netfabb-style ruin & recreate), judged by the holistic
    objective J (objective()).
    Moves, each kept only if J goes down by more than 0.05 raw units of the continuous terms (J_tol: 0.05 x the slope
    of Js; a J1 or J0 gain always counts) and the exact gap / wall check passes; no move takes a part out:
      * drop:  a part at the top of the build is re-placed as low as possible (its orientation or an equally
               good one within +0.05 HP penalty)
      * shake: 1-3 random parts low in the box are pushed towards a random corner ("move the parts by a bit"),
               then the top part is dropped into the room that opened; the whole move is undone if J does not improve
      * ruin & recreate: the top parts and some random neighbours are taken out and put back one by one in a
               random order, floor first (any orientation the quality slider allows)
      * refill: parts that did not fit are tried again after every gain
    Grouped families keep their orientation up to a Z spin, cage parts keep theirs, critical parts are not moved,
    thin & long parts and plates never move up (HP56 p11, p14)."""

    def __init__(self, pk, templates, placed, unplaced, log=None, progress=None, cancel=None, seed=0, ctx=None,
                 on_move=None):
        self.pk, self.s, self.N = pk, pk.s, pk.N
        self.ctx = ctx or pk.ctx
        self.placed, self.unplaced = list(placed), list(unplaced)
        self.log = log or (lambda *a: None)
        self.progress = progress or (lambda d: None)
        self.cancel = cancel or (lambda: False)
        self.on_move = on_move
        self.rng = random.Random(seed)
        self.rng_lz = random.Random(seed + 7919)        # LOOSEN's own: the other moves draw as without it
        s, N = self.s, self.N
        self.lim_lo, self.lim_hi = pk.lim_lo, pk.lim_hi
        self._grids(pk)                                  # occupancy as counts (CountGrids)
        for p in self.placed:
            self.stamp(p, +1)
        self.vol = {}

    # ---- objective
    def _v(self, t):
        if id(t) not in self.vol:
            self.vol[id(t)] = max(abs(float(t.mesh.volume)), 1e-6) if t.mesh.is_watertight else float(t.mesh.convex_hull.volume)
        return self.vol[id(t)]

    def J(self):
        return objective(self.placed, self.unplaced, self.ctx)[0]

    def loose_detail(self):
        return loose_state(self.placed, self.unplaced, self.ctx)

    def J_tol(self, eps=0.05):
        """(J, the margin a move must gain): eps raw units of the continuous terms as a J difference - Js compresses
        them by its slope (SOFT_CAP / (SOFT_CAP + r))^2, so a height or thermal gain of eps keeps counting"""
        J, _, d = objective(self.placed, self.unplaced, self.ctx, detail=True)
        return J, eps * d["slope"]

    def height(self):
        return max((float(p.hi[2]) for p in self.placed), default=0.0)

    # ---- search
    def _orients(self, t, i0, free=True):
        if self.ctx.part(t)["grouped"]:
            return self.pk.family_set(t, i0) if free else [i0]
        if not free or t.rules.get("orientation") == "fixed" or t.source == CAGE_SRC:
            return [i0]
        lim = swap_limit(t, i0, 0.05)
        out, seen = [i0], {self.pk.kernel(t, i0)[3]}
        for i in np.argsort(t.penalty[:t.n_free or len(t.penalty)]):
            i = int(i)
            if i == i0 or t.penalty[i] > lim:
                continue
            h = self.pk.kernel(t, i)[3]
            if h in seen:
                continue
            seen.add(h); out.append(i)
            if len(out) >= 4:
                break
        return out

    def _feasible(self, t, ois, r):
        wall = self.pk.in_hi - self.pk.in_lo
        ois = [i for i in ois if not np.any(np.array(self.pk.kernel(t, i)[0].shape) > wall)]
        if not ois:
            return []
        rmin = min([q.r for q in self.placed] or [r])
        big_gap = r > rmin and bool(self.placed)
        space = self.free_space(np.max([self.pk.kernel(t, i)[0].shape for i in ois], axis=0), big_gap, r)
        out = []
        for i in ois:
            feas = space.positions(self.pk.kernel(t, i)[0], self.kd(t, i, r) if big_gap else None)
            if len(feas):
                out.append((i, feas))
        return out

    def _place(self, t, ois, r, gap_req, others, score_fn, zmax_vox=None, tries=8, keep=None):
        """best verified position over the orientations ois; returns the _try result + (i, abc) or None. keep: only
        the anchors that keep the copy's nest (cavity_keep)"""
        cands = []
        for i, feas in self._feasible(t, ois, r):
            K = self.pk.kernel(t, i)[0]
            if zmax_vox is not None:
                feas = feas[feas[:, 2] <= zmax_vox]
                if not len(feas):
                    continue
            if keep is not None:
                feas = feas[keep(i, feas, others)]
                if not len(feas):
                    continue
            sc = score_fn(t, i, feas, K)
            k = min(tries, len(sc))
            for b in np.argpartition(sc, k - 1)[:k]:
                cands.append((float(sc[b]), i, tuple(int(x) for x in feas[b])))
        cands.sort()
        n_gap = 0
        for _, i, abc in cands[:tries]:
            res = self.pk._try(t, i, abc, others, self.lim_lo, self.lim_hi, gap_req)
            if res is not None:
                return res, i, abc
            n_gap += self.pk.fail == "gap"
        rs = packer_spacing(gap_req, self.pk.pitch, "safe")
        if n_gap >= SAFE_AFTER and rs > r:
            # the packer's spacing is about the gap: its closest positions failed the exact check - the same search
            # with this copy dilated by the safe radius (packer_spacing) against the parts themselves (raw)
            return self._place(t, ois, rs, gap_req, others, score_fn, zmax_vox, tries, keep)
        return None

    def _group_term(self, t, k):
        if not self.ctx.part(t)["grouped"]:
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

    def _move(self, k, score_fn, free=True, lower_only=False, ois=None):
        """re-place part k (already removed from the grids by the caller) in its orientations (ois: these); True if
        moved"""
        p = self.placed[k]; t = p.template
        others = [q for j, q in enumerate(self.placed) if j != k]
        low = lower_only or t.info.get("long_thin") or t.info.get("plate")
        zmax = p.abc[2] if low else None
        r = self._place(t, ois or self._orients(t, p.orient_index, free), p.r, p.gap_req, others, score_fn, zmax,
                        keep=self.cavity_keep(k))
        if r is None:
            return False
        (R, tr, d, obj, vlo, vhi, K), i, abc = r
        if i == p.orient_index and tuple(abc) == tuple(p.abc):
            return False
        p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc, p.gap = R, tr, obj, vlo, vhi, i, tuple(abc), d
        return True

    def _score_insert(self, t, H):
        q_t, Nz = part_quality(t, self.s), self.N[2]
        W = float(self.ctx.floor_weight)
        grav = self.ctx.gravity(t)
        same = [q for q in self.placed if q.template is t]
        fam = self.pk._family(t, same) if self.ctx.part(t)["grouped"] and same else None

        def f(t_, i, feas, K):
            cen = self.pk.kernel(t_, i)[2]
            top = feas[:, 2] + K.shape[2]
            sc = grav * (feas[:, 2] + cen[2]) / Nz + W * np.maximum(0, top - H) / Nz + orient_cost(t_, i, q_t)
            if fam is not None:                              # U-GROUP: next to the family, on its level
                sc = sc + self.pk._group_score(t_, i, fam, feas, feas[:, 0] + cen[0], feas[:, 1] + cen[1])
            return sc
        return f

    def _insert_orients(self, t, p=None):
        if p is not None and self.ctx.part(t)["grouped"]:
            return self.pk.family_set(t, p.orient_index)
        if p is not None and (t.rules.get("orientation") == "fixed" or t.source == CAGE_SRC):
            return [p.orient_index]
        # the locked orientations (a relaxed one only for a copy that has one already, or as refill's fallback): a
        # move the best few, the refill of a leftover copy every one (one per kernel) - as a full-resolution decode,
        # it takes a relaxed orientation only when no locked one fits (L0, D5)
        idx = [int(i) for i in np.argsort(t.penalty[:t.n_free or len(t.penalty)], kind="stable")]
        ois = [i for i in idx if in_lock(t, i)]
        if p is None:
            seen = set()
            ois = [i for i in ois if not (self.pk.kernel(t, i)[3] in seen or seen.add(self.pk.kernel(t, i)[3]))]
        else:
            ois = ois[:max(1, self.s.fine_k)]
        if p is not None and p.orient_index not in ois:
            ois = [p.orient_index] + ois[:-1]
        if p is None:                                    # leftover copies: relaxed, then the rejected orientations last
            ois = ois + [i for i in idx if not in_lock(t, i)][:max(1, self.s.fine_k)]
            ois = ois + list(getattr(self, "extra", {}).get(id(t), []))
        return ois

    def try_loosen(self, k, cur, tol, H, moves, rdl):
        """LOOSEN, after a move of the top copy k failed (the layout as before it): k re-placed as low as possible in
        its own or one of its part's loosened orientations (LOOSE_MOVE of the times); kept when J falls by more than
        tol - the price of a loosened orientation included. So a run in which no loosening pays off is the run without
        it. True when kept"""
        if self.s.loosen == "off" or self.rng_lz.random() >= LOOSE_MOVE:
            return False
        p = self.placed[k]
        ois = self.loose_orients(p)
        if len(ois) < 2:
            return False
        was = is_loose(p)
        st = self._state(p)
        d0 = self.loose_detail() if not was else None
        self.stamp(p, -1)
        moved = self._move(k, self._score_drop(k), ois=ois)
        self.stamp(p, +1)
        if not (moved and self.J() < cur - tol):
            self.stamp(p, -1); self._restore(p, st); self.stamp(p, +1)
            return False
        moves["loosen"] += 1
        if is_loose(p) and not was:
            self.pk.loose_log.append(loose_entry("compaction", p, d0, self.loose_detail(), self.s))
        self.log(f"    compaction: loosen {p.name:27s} -> bottom {p.lo[2]:6.1f} mm, penalty "
                 f"{float(p.template.penalty[p.orient_index]):.2f}   build height {H:.1f} -> {self.height():.1f} mm")
        if self.unplaced:
            moves["refill"] += self.refill(rdl)
        if self.on_move is not None:
            self.on_move(self.placed)
        return True

    def loose_orients(self, p):
        """the orientations a 'loosen' move tries for copy p: its own and its part's loosened ones (LOOSEN; none for a
        relaxed copy or a part that may not loosen)"""
        t = p.template
        if p.turn is not None or not (in_lock(t, p.orient_index) or is_loose(p)):
            return []
        li = self.pk.add_loose(t)
        return [p.orient_index] + sorted((i for i in li if i != p.orient_index), key=lambda i: float(t.penalty[i])) if li else []

    def ruin_recreate(self, k):
        """take out the top part k plus 1-4 random neighbours, put them back floor first in random order.
        Returns the saved states (for undo) and whether every part found a place."""
        p0 = self.placed[k]
        c0 = (p0.lo + p0.hi) / 2
        others = [j for j, q in enumerate(self.placed) if j != k and not q.template.rules.get("critical")]
        others.sort(key=lambda j: np.linalg.norm((self.placed[j].lo + self.placed[j].hi) / 2 - c0) + self.rng.uniform(0, 80))
        ks = [k] + others[:self.rng.randint(1, 4)]
        saved = {j: self._state(self.placed[j]) for j in ks}
        keeps = {j: self.cavity_keep(j, ks) for j in ks}     # CAVITY_KEEP: a nest stays a nest
        for j in ks:
            self.stamp(self.placed[j], -1)
        out = set(ks)
        H = max((float(q.hi[2]) for j, q in enumerate(self.placed) if j not in out), default=0.0) / self.pk.pitch
        order = sorted(ks, key=lambda j: -self._v(self.placed[j].template) * self.rng.uniform(0.6, 1.4))
        ok = True
        for j in order:
            p = self.placed[j]; t = p.template
            fixed = [q for jj, q in enumerate(self.placed) if jj not in out]
            res = self._place(t, self._insert_orients(t, p), p.r, p.gap_req, fixed, self._score_insert(t, H),
                              keep=keeps[j])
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

    def refill(self, deadline=None):
        """try the parts that did not fit again (until the deadline, time.time(): each copy that finds no place has
        searched all its orientations, seconds on a big job). A copy whose part had a copy find no place since the
        last one placed is skipped: the same grids, orientations and scores give the same search (exact)"""
        added = 0
        failed = {}                                          # part -> copies added when one of its copies found none
        for t, c in list(self.unplaced):
            if self.cancel():
                raise Cancelled()
            if deadline is not None and time.time() > deadline:
                break
            if REFILL_SKIP and failed.get(id(t)) == added:
                continue
            self.pk.prepare(t)
            g = self.pk.part_gap(t); r = self.pk.dil_of(g)
            ois = self._insert_orients(t)
            # as Packer.run: a grouped copy in its family orientation (with its Z spins) first, a relaxed orientation
            # only if no locked one fits anywhere
            tiers = [[i for i in ois if in_lock(t, i)], [i for i in ois if not in_lock(t, i)]]
            same = [q for q in self.placed if q.template is t]
            if self.ctx.part(t)["grouped"] and same:
                fam = self.pk.family_set(t, family_ref(same).orient_index)
                tiers = [fam] + [[i for i in tr if i not in fam] for tr in tiers]
            res, searched = None, set()
            for tier in tiers:
                if tier and res is None:
                    res = self._place(t, tier, r, g, self.placed, self._score_insert(t, self.height() / self.pk.pitch))
                    searched |= set(tier)
            if res is None:
                failed[id(t)] = added
                continue
            (R, tr, d, obj, vlo, vhi, K), i, abc = res
            pl = Placement(t, c, R, tr, d, obj, i, vlo, vhi, g, tuple(abc), r)
            if not in_lock(t, i):
                pl.turn = self.pk._turn(t, searched, self.placed, "refill", vlo)
            self.placed.append(pl); self.stamp(pl, +1)
            self.unplaced.remove((t, c)); added += 1
            self.log(f"    compaction: {pl.name} now fits (bottom {vlo[2]:.1f} mm)")
        return added

    def _score_corner(self, t, H, corner):
        """make room: the insertion score (floor first) plus a pull towards a corner of the floor (corner: (sx, sy)
        in -1 / 1), so the copies taken out and the new one pack together and leave the room in one piece"""
        base = self._score_insert(t, H)
        lo, hi = np.asarray(self.pk.in_lo, float), np.asarray(self.pk.in_hi, float)
        span = np.maximum(hi[:2] - lo[:2], 1.0)

        def f(t_, i, feas, K):
            cen = self.pk.kernel(t_, i)[2]
            u = [((feas[:, a] + cen[a] - lo[a]) / span[a]) if corner[a] < 0 else ((hi[a] - feas[:, a] - cen[a]) / span[a])
                 for a in (0, 1)]
            return base(t_, i, feas, K) + ROOM_CORNER_W * (u[0] + u[1])
        return f

    def _reinsert(self, t, c_or_p, others, H, stage, corner=None):
        """put part t in (a placed copy p taken out, or a new copy number c): its locked orientations first, a relaxed
        one only where no locked one fits (L0, D5 as Packer.run and refill); (result of _place, searched) or (None, _)"""
        p = c_or_p if isinstance(c_or_p, Placement) else None
        if p is not None and (self.ctx.part(t)["grouped"] or t.rules.get("orientation") == "fixed" or t.source == CAGE_SRC):
            tiers = [self._insert_orients(t, p)]
        else:
            # locked first, then its loosened orientations (LOOSEN: a soft price), then relaxed ones - those only with
            # relax_orientation on (with it off the lock holds, as everywhere else)
            ois = self._insert_orients(t)
            lz = sorted((i for i in (getattr(t, "loose_idx", None) or ()) if not in_lock(t, i)),
                        key=lambda i: float(t.penalty[i])) if loose_band(t, self.s) > 0 else []
            locked = [i for i in ois if in_lock(t, i)]
            relaxed = [i for i in ois if not in_lock(t, i) and i not in lz] if self.s.relax_orientation else []
            if p is not None and is_loose(p):            # a loosened copy taken out goes back loosened first (a reshaped
                tiers = [[p.orient_index] + [i for i in lz if i != p.orient_index], locked, relaxed]   # plate stays so)
            elif p is not None:
                # a placed copy: its own orientation and the best few first - a wide lock (low quality) holds dozens,
                # and searching all of them for every part put back took 3-5 s each (reshape ran out of time)
                quick = [i for i in self._insert_orients(t, p) if in_lock(t, i)]
                tiers = [quick, [i for i in locked if i not in quick], lz, relaxed]
            else:
                tiers = [locked, lz, relaxed]
        g = self.pk.part_gap(t); r = self.pk.dil_of(g)
        searched = set()
        score = self._score_corner(t, H, corner) if corner is not None else self._score_insert(t, H)
        for tier in tiers:
            if not tier:
                continue
            res = self._place(t, tier, r, g, others, score)
            searched |= set(tier)
            if res is not None:
                return res, searched, r, g
        return None, searched, r, g

    def room_left(self):
        """the left-over copies make room can help: their part fits the empty box in one of its orientations (an
        oversize part fits no layout)"""
        fits = {}
        for t, _ in self.unplaced:
            if id(t) not in fits:
                fits[id(t)] = bool(t.orients) and any(self.pk._fits(t, np.asarray(R, float)) for R in t.orients)
        return [(t, c) for t, c in self.unplaced if fits[id(t)]]

    def _set_turn(self, q, i, searched, fixed, stage, vlo):
        """the turn record of copy q put into orientation i: none in the lock or in one of its loosened orientations
        (a loosened copy has none: is_loose), a record of the locked search when it takes a relaxed one (D5; kept
        when it has one already)"""
        t = q.template
        if in_lock(t, i) or (i in (getattr(t, "loose_idx", None) or ()) and loose_band(t, self.s) > 0):
            q.turn = None
        elif q.turn is None:
            q.turn = self.pk._turn(t, searched, fixed, stage, vlo)

    def make_room(self, budget=None, max_tries=None):
        """L0 (USER 2026-12-03: "not placing all parts is the absolute last resort"): for a copy that fits nowhere in
        the layout, take out a placed part and 0-4 of its nearest neighbours (not critical, not the cage), put the
        copy in first - in every orientation it has (locked, relaxed, its best rejected ones: the leftover stage's) -
        then the parts taken out back in, floor first (locked orientations first); kept when every part has a place
        again and J falls (a copy placed is worth 1000 of J0, a relaxed copy costs an L1 unit), else undone. Until
        no copy is left over, the budget (s) or max_tries (evaluation mode: reproducible) is used up. Returns the
        copies placed and the tries"""
        t0, added, tries = time.time(), 0, 0
        movable = [j for j, q in enumerate(self.placed) if not q.template.rules.get("critical") and q.template.source != CAGE_SRC]
        while movable:
            left = self.room_left()
            if not left:
                break
            if self.cancel():
                raise Cancelled()
            if (budget is not None and time.time() - t0 >= budget) or (max_tries is not None and tries >= max_tries):
                break
            tries += 1
            t, c = left[self.rng.randrange(len(left))]
            self.pk.prepare(t)
            J0 = self.J()
            k = self.rng.choice(movable)
            c0 = (self.placed[k].lo + self.placed[k].hi) / 2
            near = sorted((j for j in movable if j != k),
                          key=lambda j: np.linalg.norm((self.placed[j].lo + self.placed[j].hi) / 2 - c0) + self.rng.uniform(0, 60))
            ks = [k] + near[:self.rng.randint(0, 4)]
            saved = {j: (self._state(self.placed[j]), self.placed[j].turn) for j in ks}
            for j in ks:
                self.stamp(self.placed[j], -1)
            out = set(ks)
            fixed = [q for j, q in enumerate(self.placed) if j not in out]
            H = max((float(q.hi[2]) for q in fixed), default=0.0) / self.pk.pitch
            corner = self.rng.choice(((-1, -1), (1, -1), (-1, 1), (1, 1)))
            res, searched, r, g = self._reinsert(t, c, fixed, H, "make room", corner)
            new = None
            if res is not None:
                (R, tr, d, obj, vlo, vhi, K), i, abc = res
                new = Placement(t, c, R, tr, d, obj, i, vlo, vhi, g, tuple(abc), r)
                self._set_turn(new, i, searched, fixed, "make room", vlo)
                self.stamp(new, +1)
                fixed = fixed + [new]
                for j in sorted(ks, key=lambda j: -self._v(self.placed[j].template) * self.rng.uniform(0.7, 1.3)):
                    q = self.placed[j]
                    res_q, srch, _, _ = self._reinsert(q.template, q, fixed, H, "make room", corner)
                    if res_q is None:
                        break
                    (R, tr, d, obj, vlo, vhi, K), i, abc = res_q
                    self._set_turn(q, i, srch, fixed, "make room", vlo)
                    q.R, q.t, q.obj, q.lo, q.hi, q.orient_index, q.abc, q.gap = R, tr, obj, vlo, vhi, i, tuple(abc), d
                    self.stamp(q, +1); out.discard(j); fixed.append(q)
            if new is not None and not out:
                self.placed.append(new)
                self.unplaced.remove((t, c))
                if self.J() < J0 - 1e-9:
                    added += 1
                    movable = [j for j, q in enumerate(self.placed) if not q.template.rules.get("critical")
                               and q.template.source != CAGE_SRC]
                    self.log(f"    make room: {new.name} placed (bottom {new.lo[2]:.1f} mm) after moving {len(ks)} part(s)")
                    if self.on_move is not None:
                        self.on_move(self.placed)
                    continue
                self.placed.pop(); self.unplaced.append((t, c))
                out = set(ks)
                for j in ks:
                    self.stamp(self.placed[j], -1)
            elif new is not None:
                for j in ks:
                    if j not in out:
                        self.stamp(self.placed[j], -1)
            if new is not None:
                self.stamp(new, -1)
            for j in ks:                                     # undo: every part back where it was, as it was
                q = self.placed[j]
                self._restore(q, saved[j][0])
                q.turn = saved[j][1]
                self.stamp(q, +1)
        return added, tries

    def own_peak(self, t, i):
        """mm2: the largest fused area of one layer of part t alone in orientation i (its voxels per layer)"""
        prof = self.pk.kernel(t, i)[4]
        return float(np.max(prof)) * self.pk.pitch ** 2 if len(prof) else 0.0

    def reshape_candidates(self):
        """[(own peak mm2, index, orientations)] of the copies that alone make a layer above the peak limit (peak_x x
        the reference area A_ref, P-JUMPS) and have other orientations whose own peak is at most the limit or half of
        theirs: first the other up directions of the part's own lock (free but for J's quality term - a low quality
        setting makes it wide: 0.78 at quality 0.15, where a flat frame copy on the floor stayed flat because the
        passes that smooth the fused area only took equally good orientations, owner's build of 2026-12-07), then its
        loosened ones (LOOSEN, priced); by penalty. Largest peak first."""
        # the peak reference: the larger of the reference area and the density target's middle per layer (a sparse
        # build's frame on the floor is no overloaded layer: its jumps are the cross-section pass's business)
        lim = max(float(self.ctx.A_ref or 0.0), float(self.ctx.A_pk or 0.0)) * float(self.s.peak_x)
        out = []
        if lim <= 0:
            return out
        for j, q in enumerate(self.placed):
            t = q.template
            if t.rules.get("critical") or t.source == CAGE_SRC or q.turn is not None:
                continue
            if t.rules.get("orientation", "auto") != "auto" or self.ctx.part(t)["grouped"]:
                continue
            if not (in_lock(t, q.orient_index) or is_loose(q)):
                continue
            a = self.own_peak(t, q.orient_index)
            if a <= lim:
                continue
            ok = lambda i: i != q.orient_index and self.own_peak(t, i) <= max(lim, 0.5 * a)
            alts = [i for i in self.lock_alternatives(t, q.orient_index) if ok(i)]
            lz = [i for i in (self.pk.add_loose(t) if self.s.loosen != "off" and loose_band(t, self.s) > 0 else ())
                  if ok(i)]
            ois = sorted(alts, key=lambda i: float(t.penalty[i])) + sorted(lz, key=lambda i: float(t.penalty[i]))
            if ois:
                out.append((a, j, ois))
        out.sort(key=lambda c: -c[0])
        return out

    def lock_alternatives(self, t, i0, per_up=2):
        """the orientations of t's lock with another up direction than i0's (the Z spins of one share its profile):
        the best per_up of each, by penalty"""
        n = t.n_free or len(t.orients)
        z0 = np.round(np.asarray(t.orients[i0], float)[2], 2)
        groups = {}
        for i in sorted((i for i in range(n) if in_lock(t, i)), key=lambda i: float(t.penalty[i])):
            key = tuple(np.round(np.asarray(t.orients[i], float)[2], 2).tolist())
            if key == tuple(z0.tolist()) or len(groups.setdefault(key, [])) >= per_up:
                continue
            groups[key].append(i)
        return [i for g in groups.values() for i in g]

    def reshape(self, budget=None, max_tries=None):
        """LOOSEN for the fused area (USER 2026-12-03: "the parts were all pushed to the floor and the global optimizer
        failed to make a smooth fade" - a 188 x 182 mm base plate flat on the floor made a 238 cm2 layer, 4.5 x the
        reference): a copy that alone makes a layer above the peak limit is put back in a loosened orientation (a flat
        part stood up or tilted 30 / 60 deg, its own peak at most the limit or half of its own), with the parts around
        and above it taken out first (up to RESHAPE_N, lowest first) and put back after it, locked orientations first.
        First with its bottom in the lowest quarter of the build (P-LOW, HP56 p17: flat parts low), then anywhere. The
        cross-section pass cannot do this: it moves one part into free space, and with the floor full a tilted plate
        fits only high up. Kept when every part has a place again and J falls by its tolerance - the loosening price,
        the height and P-LOW included; else undone. Returns (moves kept, tries, the names of the copies loosened)"""
        t0, tries, kept, names = time.time(), 0, 0, []
        done, taken = set(), {}
        self._rs_deadline = None if budget is None else t0 + budget
        while True:
            if self.cancel():
                raise Cancelled()
            if (budget is not None and time.time() - t0 >= budget) or (max_tries is not None and tries >= max_tries):
                break
            cands = [c for c in self.reshape_candidates() if id(self.placed[c[1]]) not in done]
            if not cands:
                break
            a, k, ois = cands[0]
            p = self.placed[k]
            ok = False
            H = self.height()
            low_top = self.s.wall_z + 0.25 * (H - self.s.wall_z)
            for zmax in (int(math.floor(low_top / self.pk.pitch)), None):
                tries += 1
                if self._reshape_try(k, ois, a, zmax):
                    ok = True
                    break
                if (budget is not None and time.time() - t0 >= budget) or (max_tries is not None and tries >= max_tries):
                    break
            if ok:
                kept += 1; names.append(p.name)
                taken[p.name] = set(ois)
                if self.on_move is not None:
                    self.on_move(self.placed)
            else:
                done.add(id(p))                              # tried: the next candidate
        # still reshaped at the end (a later move can take a copy out and put it back otherwise)
        names = [q.name for q in self.placed if q.name in taken and q.orient_index in taken[q.name]]
        self._rs_deadline = None
        return len(names), tries, names

    def _reshape_try(self, k, ois, a, zmax):
        """one reshape move of copy k into one of ois (its bottom at most zmax voxels when given); True when kept"""
        p = self.placed[k]; t = p.template
        J0, tol = self.J_tol()
        # the parts around and above it: XY boxes within RESHAPE_XY mm of its own, below the top of its tallest
        # loosened orientation (the cage too, as one part); the lowest first
        zt = float(p.lo[2]) + max(float(np.ptp(t.mesh.vertices @ np.asarray(t.orients[i], float).T, axis=0)[2])
                                  for i in ois[:LOOSE_N])
        lo_xy, hi_xy = p.lo[:2] - RESHAPE_XY, p.hi[:2] + RESHAPE_XY
        near = [j for j, q in enumerate(self.placed) if j != k and not q.template.rules.get("critical")
                and np.all(q.lo[:2] < hi_xy) and np.all(q.hi[:2] > lo_xy) and float(q.lo[2]) < zt]
        near.sort(key=lambda j: float(self.placed[j].lo[2]))
        ks = [k] + near[:RESHAPE_N]
        saved = {j: (self._state(self.placed[j]), self.placed[j].turn) for j in ks}
        d0 = self.loose_detail() if not is_loose(p) else None
        for j in ks:
            self.stamp(self.placed[j], -1)
        out = set(ks)
        fixed = [q for j, q in enumerate(self.placed) if j not in out]
        H = max((float(q.hi[2]) for q in self.placed), default=0.0) / self.pk.pitch
        g = self.pk.part_gap(t); r = self.pk.dil_of(g)
        late = getattr(self, "_rs_deadline", None) is not None and time.time() > self._rs_deadline
        res = None if late else self._place(t, ois, r, g, fixed, self._score_insert(t, H), zmax)
        if res is not None:
            (R, tr, d, obj, vlo, vhi, K), i, abc = res
            p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc, p.gap = R, tr, obj, vlo, vhi, i, tuple(abc), d
            self.stamp(p, +1); out.discard(k); fixed.append(p)
            for j in ks[1:]:
                if getattr(self, "_rs_deadline", None) is not None and time.time() > self._rs_deadline:
                    break                                   # out of time: undone below (parts still out)
                q = self.placed[j]
                res_q, srch, _, _ = self._reinsert(q.template, q, fixed, H, "reshape")
                if res_q is None:
                    break
                (R, tr, d, obj, vlo, vhi, K), i_q, abc = res_q
                self._set_turn(q, i_q, srch, fixed, "reshape", vlo)
                q.R, q.t, q.obj, q.lo, q.hi, q.orient_index, q.abc, q.gap = R, tr, obj, vlo, vhi, i_q, tuple(abc), d
                self.stamp(q, +1); out.discard(j); fixed.append(q)
        J1 = self.J() if not out else None
        if J1 is not None and J1 < J0 - tol:
            if d0 is not None and is_loose(p):
                self.pk.loose_log.append(loose_entry("reshape", p, d0, self.loose_detail(), self.s))
            self.log(f"    reshape: {p.name:27s} {'loosened' if is_loose(p) else 'turned within its lock'} (own layer peak {a / 100:.0f} -> "
                     f"{self.own_peak(t, p.orient_index) / 100:.0f} cm2, penalty {float(t.penalty[p.orient_index]):.2f}) "
                     f"-> bottom {p.lo[2]:6.1f} mm{'' if zmax is None else ' (lowest quarter)'}, {len(ks) - 1} part(s) "
                     f"put back around it   J {J0:.2f} -> {J1:.2f}")
            return True
        for j in ks:                                         # undo: every part back where it was, as it was
            if j not in out:
                self.stamp(self.placed[j], -1)
        for j in ks:
            q = self.placed[j]
            self._restore(q, saved[j][0])
            q.turn = saved[j][1]
            self.stamp(q, +1)
        return False

    def run(self, budget, refill_budget=True):
        """the search for budget s; refill_budget: the refills of left-over copies end with it too"""
        t0 = time.time()
        J0, H0, n0 = self.J(), self.height(), len(self.placed)
        rdl = t0 + budget if refill_budget else None
        moves = dict(drop=0, shake=0, rr=0, refill=0, loosen=0)
        tried = fails = 0
        if self.unplaced:
            moves["refill"] += self.refill(rdl)
        movable = lambda q: not q.template.rules.get("critical")
        limit = max(8, 2 * len(self.placed))
        # stagnation: no real gain (the height down by a voxel layer, J down by COMPACT_REAL raw units, a copy back)
        # for COMPACT_STALL of the budget (at least COMPACT_STALL_S s and COMPACT_STALL_N tries) ends the search - the
        # owner's 150-part build of 2026-12-07 16:46 spent 300 s on moves worth 0.5 J in all
        real = dict(t=t0, n=0, H=H0, J=J0, u=len(self.unplaced))
        stall = max(COMPACT_STALL_S, COMPACT_STALL * budget)
        stopped_stall = False
        while self.placed and time.time() - t0 < budget and fails < limit:
            if self.cancel():
                raise Cancelled()
            cur, tol = self.J_tol(); H = self.height()
            if H < real["H"] - self.pk.pitch + 1e-9 or cur < real["J"] - COMPACT_REAL * tol / 0.05 or len(self.unplaced) < real["u"]:
                real.update(t=time.time(), n=tried, H=H, J=cur, u=len(self.unplaced))
            elif refill_budget and time.time() - real["t"] > stall and tried - real["n"] >= COMPACT_STALL_N:
                # (time mode only: in evaluation mode - reproducible - the stop by the clock would differ by machine)
                stopped_stall = True
                break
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
                if ok and new < cur - tol:
                    moves["rr"] += 1; fails = 0
                    self.log(f"    compaction: ruin & recreate around {self.placed[k].name:20s}  {len(saved)} parts"
                             f"   build height {H:.1f} -> {self.height():.1f} mm")
                    if self.unplaced:
                        moves["refill"] += self.refill(rdl)
                    if self.on_move is not None:
                        self.on_move(self.placed)
                else:
                    fails += 1
                    for j, st in saved.items():
                        q = self.placed[j]
                        self.stamp(q, -1); self._restore(q, st); self.stamp(q, +1)
                    if self.try_loosen(k, cur, tol, H, moves, rdl):
                        fails = 0; tried += 1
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
            if (moved or shaken) and new < cur - tol:
                moves[kind] += 1; fails = 0
                self.log(f"    compaction: {kind:5s} {self.placed[k].name:28s} -> bottom {self.placed[k].lo[2]:6.1f} mm"
                         f"   build height {H:.1f} -> {self.height():.1f} mm")
                if self.unplaced:
                    moves["refill"] += self.refill(rdl)
                if self.on_move is not None:
                    self.on_move(self.placed)
            else:
                fails += 1
                for j, st in saved.items():          # undo everything of this move
                    q = self.placed[j]
                    self.stamp(q, -1); self._restore(q, st); self.stamp(q, +1)
                if self.try_loosen(k, cur, tol, H, moves, rdl):
                    fails = 0; tried += 1
        stopped = "converged" if fails >= limit else ("stagnation" if stopped_stall else (
            "time" if time.time() - t0 >= budget else "nothing to move"))
        return dict(enabled=True, height_before_mm=round(H0, 1), height_after_mm=round(self.height(), 1),
                    placed_before=n0, placed_after=len(self.placed), moves=moves, tried=tried,
                    score_before=round(J0, 3), score_after=round(self.J(), 3), runtime_s=round(time.time() - t0, 1),
                    stopped_by=stopped)


# =========================================================================== settle pass, scarcity, job summary helpers
SNAP_MM = 15.0                      # a grouped copy this close to another level of its family tries to move onto it


def snap_levels(pk, placed, unplaced, ctx, log=None, cancel=None):
    """U-GROUP: a level of a grouped family whose copies' bottoms all lie within SNAP_MM of a level with at least as
    many copies moves straight up or down onto that level - as one move: every copy of the level is shifted and exact
    checked, then J is compared once, and the move is undone unless every copy fits and J does not rise (moving one
    copy of a level of several only makes the levels uneven, so copy by copy a level of 2+ would never merge). So the
    copies of a level share one plane (bottoms within LEVEL_TOL), not a few mm apart - or, with a stagger band
    (stagger_band, USER 2026-12-07), the level moves as a whole by the fewest whole voxel layers that bring it into the
    target level's band, keeping its copies' stagger and their grid positions."""
    log = log or (lambda *a: None)
    res = dict(moves=0)
    fams = {}
    for p in placed:
        if ctx.part(p.template)["grouped"]:
            fams.setdefault(id(p.template), []).append(p)

    def shift(p, dz):
        """move copy p by dz (mm) if the exact check allows; returns the saved state or None"""
        off = np.array([0.0, 0.0, dz])
        if p.lo[2] + dz < pk.lim_lo[2] - 1e-6 or p.hi[2] + dz > pk.lim_hi[2] + 1e-6:
            return None
        chk = pk.check(p.template, p.R, p.t + off, p.lo + off, p.hi + off, [q for q in placed if q is not p], p.gap_req)
        if chk is None:
            return None
        saved = (p.t, p.lo, p.hi, p.gap, p.obj, p.abc)
        p.t, p.lo, p.hi, p.gap, p.obj = p.t + off, p.lo + off, p.hi + off, chk[0], chk[1]
        p.abc = (p.abc[0], p.abc[1], p.abc[2] + int(round(dz / pk.pitch))) if p.abc else p.abc
        return saved

    for ps in fams.values():
        if len(ps) < 2:
            continue
        band = family_band(ctx.settings, ps)
        for _ in range(len(ps)):                    # every move merges a level: at most one per copy
            moved = False
            lab, lv = family_levels([float(p.lo[2]) for p in ps], band)
            cnt = np.bincount(lab, minlength=len(lv))
            for own in sorted(range(len(lv)), key=lambda j: (cnt[j], j)):          # the smallest level first
                mem = [p for k, p in enumerate(ps) if lab[k] == own]
                targets = sorted((j for j in range(len(lv)) if j != own and cnt[j] >= cnt[own]
                                  and all(abs(lv[j] - float(p.lo[2])) <= SNAP_MM for p in mem)),
                                 key=lambda j: (-cnt[j], abs(lv[j] - lv[own])))
                for j in targets:
                    if cancel and cancel():
                        raise Cancelled()
                    J0 = objective(placed, unplaced, ctx)[0]
                    done = []
                    kk = 0
                    if band > LEVEL_TOL + 1e-9:          # the level as a whole by whole voxel layers into the band
                        T = np.array([float(q.lo[2]) for k, q in enumerate(ps) if lab[k] == j])
                        B = np.array([float(q.lo[2]) for q in mem])
                        K = int(math.ceil(SNAP_MM / pk.pitch))
                        kk = next((k for k in sorted(range(-K, K + 1), key=abs) if k != 0
                                   and max(T.max(), B.max() + k * pk.pitch) - min(T.min(), B.min() + k * pk.pitch)
                                   <= band - 0.1), None)
                        if kk is None:
                            continue
                    for p in mem:
                        dz = lv[j] - float(p.lo[2]) if band <= LEVEL_TOL + 1e-9 else kk * pk.pitch
                        saved = shift(p, dz)
                        if saved is None:
                            break
                        done.append((p, dz, saved))
                    if len(done) == len(mem) and objective(placed, unplaced, ctx)[0] <= J0 + 1e-6:
                        res["moves"] += len(done); moved = True
                        for p, dz, _ in done:
                            log(f"    level snap: {p.name:28s} {dz:+6.1f} mm -> bottom {p.lo[2]:6.1f} mm")
                        break
                    for p, _, saved in reversed(done):
                        p.t, p.lo, p.hi, p.gap, p.obj, p.abc = saved
                if moved:
                    break
            if not moved:
                break
    return res


def restagger(pk, placed, unplaced, ctx, mov, over=None, ok=None):
    """a level a merge re-placed on one voxel layer (mov: its copies, all on that layer) staggered within the band
    (stagger_band, USER 2026-12-07): copy by copy, straight up by 1 .. nb whole layers where the exact check allows and
    J falls - the merge rebuilt the one-layer step the band avoids (review of 2026-12-07). The level's span stays
    within the band (nb = what it holds); ok(p, k): whether copy p may rise by k layers (the merge's P-LOW limit for a
    plate or long thin part). Returns the copies moved."""
    band = family_band(ctx.settings, mov)
    nb = int(math.floor((band - 0.1) / pk.pitch + 1e-9)) if band > LEVEL_TOL + 1e-9 else 0
    moved = 0
    if nb < 1 or len(mov) < 2:
        return 0
    J = objective(placed, unplaced, ctx)[0]
    for p in mov:
        if over is not None and over():
            break
        others = [q for q in placed if q is not p]
        best = None
        for k in range(1, nb + 1):
            off = np.array([0.0, 0.0, k * pk.pitch])
            if p.hi[2] + off[2] > pk.lim_hi[2] + 1e-6 or (ok is not None and not ok(p, k)):
                break
            chk = pk.check(p.template, p.R, p.t + off, p.lo + off, p.hi + off, others, p.gap_req)
            if chk is None:
                continue
            saved = (p.t, p.lo, p.hi, p.gap, p.obj, p.abc)
            p.t, p.lo, p.hi, p.gap, p.obj = p.t + off, p.lo + off, p.hi + off, chk[0], chk[1]
            p.abc = (p.abc[0], p.abc[1], p.abc[2] + k) if p.abc else p.abc
            Jk = objective(placed, unplaced, ctx)[0]
            p.t, p.lo, p.hi, p.gap, p.obj, p.abc = saved
            if Jk < J - 1e-6 and (best is None or Jk < best[0]):
                best = (Jk, k, off, chk)
        if best is not None:
            Jk, k, off, chk = best
            p.t, p.lo, p.hi, p.gap, p.obj = p.t + off, p.lo + off, p.hi + off, chk[0], chk[1]
            p.abc = (p.abc[0], p.abc[1], p.abc[2] + k) if p.abc else p.abc
            J, moved = Jk, moved + 1
    return moved


MERGE_SPAN = 2                      # voxel layers beyond the two levels' own that a level merge tries
MERGE_LAYERS = 24                   # at most this many near layers per merge (more: the layers around each level)
MERGE_GLOBAL = 16                   # then up to this many far layers whose room map holds two copies side by side
MERGE_FLOOR = 10.0                  # s: least budget of the level merge when a grouped family has 3 or more copies


def _apply_conflict(M, ab, mask, u0):
    """M[ab + d - u0] = False wherever mask[d]: the anchors a copy at ab blocks on its layer (Packer._pair_mask)"""
    ax, ay = int(ab[0]) - u0[0], int(ab[1]) - u0[1]
    x0, y0 = max(0, ax), max(0, ay)
    x1, y1 = min(M.shape[0], ax + mask.shape[0]), min(M.shape[1], ay + mask.shape[1])
    if x1 > x0 and y1 > y0:
        M[x0:x1, y0:y1] &= ~mask[x0 - ax:x1 - ax, y0 - ay:y1 - ay]


def merge_levels(pk, placed, unplaced, ctx, log=None, cancel=None, budget=10.0):
    """U-GROUP (HP56 p17: copies side by side in one plane, a further level only when one is full): a grouped family
    with more base levels than it needs (level_quota of its reference copy, family_ref) gets two of its levels whose
    copies together fit one level's quota re-placed jointly on one voxel layer, anywhere in XY - copy by copy from an
    anchor corner (4 corners) or near the copy's own place, in the Z spins of the family, each copy exact checked
    (Packer._try); the copies placed before block their room on the layer (pair masks). Placement, the optimizer and
    compaction leave such splits behind: they place or move one copy at a time, and the copy that opened a level often
    leaves the room for a second one only a few mm short.
    Layers: the two levels' own, those between them and MERGE_SPAN beyond (at most MERGE_LAYERS, else the layers
    around each level); the one with the lowest J wins if J falls. Only when none of them helps, the nearest
    MERGE_GLOBAL far layers whose room map holds two copies side by side, the lowest J again. Only when that finds
    nothing either, the near layers once more in the cavities of the placed parts at the tight spacing (P-NEST precise
    cavities: inside a placed part's kernel box, every part dilated by the pair's tight radius). A plate or long thin part
    goes no higher than the higher of the two levels unless it stays in the lowest quarter of the build (P-LOW, as
    compaction and the cross-section pass; HP56 p11, p14, p17). Nothing is unplaced, so plain J judges a merge: one
    level fewer saves an L1 level unit. Bounded by budget (s). Returns dict(families = families with more levels
    than needed, moves = copies re-placed, merges, tried = joint placements tried, runtime_s)."""
    log = log or (lambda *a: None)
    t0 = time.time()
    res = dict(families=0, moves=0, merges=0, tried=0, runtime_s=0.0)
    fams = {}
    for p in placed:
        if ctx.part(p.template)["grouped"] and p.template.source != CAGE_SRC:
            fams.setdefault(id(p.template), []).append(p)
    nlv = lambda ps: len(family_levels([float(p.lo[2]) for p in ps], family_band(ctx.settings, ps))[1])
    need_of = lambda ps: level_quota(ps[0].template, family_ref(ps).orient_index, ctx, len(ps))[1]
    fams = [ps for ps in fams.values() if len(ps) > 1 and all(p.abc is not None for p in ps) and nlv(ps) > need_of(ps)]
    res["families"] = len(fams)
    if not fams:
        return res
    fc = FloorCompactor(pk, [], placed, unplaced, ctx=ctx)
    N0, N1 = int(pk.N[0]), int(pk.N[1])
    st = lambda p: (p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc, p.gap)

    def put(p, s_):
        p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc, p.gap = s_

    def over():
        if cancel and cancel():
            raise Cancelled()
        return time.time() - t0 > budget

    def free_map(t, i, z):
        """(N0, N1) grid of the anchors where kernel i fits on voxel layer z in fc's grid (walls included), None
        where the kernel does not fit the interior at that layer"""
        K = pk.kernel(t, i)[0]
        kx, ky, kz = K.shape
        if z < pk.in_lo[2] or z + kz > pk.in_hi[2] or kx > pk.in_hi[0] - pk.in_lo[0] or ky > pk.in_hi[1] - pk.in_lo[1]:
            return None
        slab = (fc.occ[:, :, z:z + kz] > 0).astype(np.float32)
        V = scipy.signal.fftconvolve(slab, K[::-1, ::-1, ::-1].astype(np.float32), mode="valid")[:, :, 0] < 0.5
        M = np.zeros((N0, N1), bool)
        M[:V.shape[0], :V.shape[1]] = V
        M[:pk.in_lo[0]] = False; M[max(0, pk.in_hi[0] - kx + 1):] = False
        M[:, :pk.in_lo[1]] = False; M[:, max(0, pk.in_hi[1] - ky + 1):] = False
        return M

    for ps in fams:
        t = ps[0].template
        for _ in range(len(ps)):                             # every merge removes a level
            if over():
                break
            lab, lv = family_levels([float(p.lo[2]) for p in ps], family_band(ctx.settings, ps))
            quota, need = level_quota(t, family_ref(ps).orient_index, ctx, len(ps))
            if len(lv) <= need:
                break
            cnt = np.bincount(lab, minlength=len(lv))
            layer = [int(np.median([p.abc[2] for p, l in zip(ps, lab) if l == j])) for j in range(len(lv))]
            # the most copies merged first, then the nearest levels
            pairs = sorted(((a, b) for a in range(len(lv)) for b in range(a + 1, len(lv)) if cnt[a] + cnt[b] <= quota),
                           key=lambda ab: (-(cnt[ab[0]] + cnt[ab[1]]), abs(lv[ab[0]] - lv[ab[1]])))
            merged = False
            for a, b in pairs:
                if over():
                    break
                mov = [p for p, l in zip(ps, lab) if l in (a, b)]
                za, zb = sorted((layer[a], layer[b]))
                if t.info.get("long_thin") or t.info.get("plate"):
                    # P-LOW: not above the higher of the two levels, unless the copies stay in the lowest quarter
                    H0 = max(float(q.hi[2]) for q in placed)
                    low_top = pk.s.wall_z + 0.25 * (H0 - pk.s.wall_z)
                    hz = max(float(p.hi[2] - p.lo[2]) for p in mov)
                    ok_z = lambda z: z <= zb or z * pk.pitch + hz <= low_top
                else:
                    ok_z = lambda z: True
                near = list(range(za - MERGE_SPAN, zb + MERGE_SPAN + 1))
                if len(near) > MERGE_LAYERS:
                    near = sorted(set(range(za - MERGE_SPAN, za + MERGE_SPAN + 1))
                                  | set(range(zb - MERGE_SPAN, zb + MERGE_SPAN + 1)))
                # the two levels' own layers first, then the nearest (the order only matters when the budget ends)
                near = sorted((z for z in near if ok_z(z)),
                              key=lambda z: (z not in (za, zb), min(abs(z - za), abs(z - zb))))
                J0 = objective(placed, unplaced, ctx)[0]
                saved = [st(p) for p in mov]
                for p in mov:
                    fc.stamp(p, -1)
                fixed0 = [q for q in placed if all(q is not m for m in mov)]
                maps, seen = {}, set()

                def fmap(i, z):
                    if (i, z) not in maps:
                        maps[(i, z)] = free_map(t, i, z)
                    return maps[(i, z)]

                tight_ = {}

                def fmap_tight(i, z):
                    """P-NEST precise cavities: the anchors on layer z where kernel i lies inside the kernel box of a
                    placed part (in its cavity) and is free when every placed part is dilated by the pair's tight
                    radius (Packer.tight_r, as the placement's tight search); _try confirms the exact gap"""
                    if "occ" not in tight_:
                        occ_t = pk.walls(np.zeros(pk.N, bool))
                        for q in fixed0:
                            if q.abc is not None:
                                rq = pk.tight_r(max(float(mov[0].gap_req), float(q.gap_req)))
                                pk._stamp(occ_t, pk.dilated(q.template, q.orient_index, rq), np.array(q.abc) - rq)
                        tight_["occ"] = occ_t
                    if ("m", i, z) not in tight_:
                        K = pk.kernel(t, i)[0]
                        kx, ky, kz = K.shape
                        host = np.zeros((N0, N1), bool)
                        for q in fixed0:
                            if q.abc is None:
                                continue
                            qa = np.asarray(q.abc, int)
                            qb = np.minimum(qa + np.array(pk.kernel(q.template, q.orient_index)[0].shape), pk.in_hi)
                            qa = np.maximum(qa, pk.in_lo)
                            if qa[2] <= z and z + kz <= qb[2] and qb[0] - qa[0] >= kx and qb[1] - qa[1] >= ky:
                                host[qa[0]:qb[0] - kx + 1, qa[1]:qb[1] - ky + 1] = True
                        M = None
                        if host.any() and pk.in_lo[2] <= z and z + kz <= pk.in_hi[2]:
                            slab = tight_["occ"][:, :, z:z + kz].astype(np.float32)
                            V = scipy.signal.fftconvolve(slab, K[::-1, ::-1, ::-1].astype(np.float32), mode="valid")[:, :, 0] < 0.5
                            M = np.zeros((N0, N1), bool)
                            M[:V.shape[0], :V.shape[1]] = V
                            M &= host
                        tight_[("m", i, z)] = M
                    return tight_[("m", i, z)]

                def place_at(z, fm=fmap, rad=lambda p: p.r):
                    """the copies of mov jointly on layer z, from each anchor: (J, states) of the best, or None"""
                    best = None
                    for anc in ((-1, -1), (1, -1), (-1, 1), (1, 1), None):
                        res["tried"] += 1
                        fixed, done = list(fixed0), []
                        for p in mov:
                            ok = False
                            for i in pk.family_set(t, p.orient_index):
                                M0 = fm(i, z)
                                if M0 is None:
                                    continue
                                M = M0.copy()
                                for j, ab0 in done:          # the room the copies already put take (gap included)
                                    _apply_conflict(M, ab0, *pk._pair_mask(t, j, i, rad(p)))
                                cand = np.argwhere(M)
                                if not len(cand):
                                    continue
                                if anc is None:              # near the copy's own place
                                    key = np.hypot(*(cand - np.array(p.abc[:2])).T)
                                else:
                                    key = anc[0] * cand[:, 0] + anc[1] * cand[:, 1] + 1e-3 * (anc[1] * cand[:, 0])
                                for ab in cand[np.argsort(key, kind="stable")[:8]]:
                                    abc = (int(ab[0]), int(ab[1]), int(z))
                                    r_ = pk._try(t, i, abc, fixed, pk.lim_lo, pk.lim_hi, p.gap_req)
                                    if r_ is None:
                                        continue
                                    R, tr, d, obj, vlo, vhi, K = r_
                                    put(p, (R, tr, obj, vlo, vhi, i, abc, d))
                                    done.append((i, abc[:2]))
                                    ok = True
                                    break
                                if ok:
                                    break
                            if not ok:
                                break
                            fixed.append(p)
                        sig = tuple(done)
                        if len(done) == len(mov) and sig not in seen:      # (another anchor may give the same)
                            seen.add(sig)
                            J = objective(placed, unplaced, ctx)[0]
                            if best is None or J < best[0]:
                                best = (J, [st(p) for p in mov])
                        for p, s_ in zip(mov, saved):
                            put(p, s_)
                    return best

                def scan(zs, **kw):
                    """the lowest J over the layers zs: (J, states, z) or None"""
                    best = None
                    for z in zs:
                        if over():
                            break
                        b_ = place_at(z, **kw)
                        if b_ is not None and (best is None or b_[0] < best[0]):
                            best = (b_[0], b_[1], z)
                    return best

                def room(z):
                    """layer z holds two copies side by side (the first moving copy's orientation and its spins)"""
                    i0 = mov[0].orient_index
                    Mi = fmap(i0, z)
                    if Mi is None or not Mi.any():
                        return False
                    empty = np.zeros_like(Mi)
                    return any(pk._room_layer(t, i0, [j], mov[0].r, Mi,
                                              lambda j_: empty if fmap(j_, z) is None else fmap(j_, z)).any()
                               for j in pk.family_set(t, i0))

                best = scan(near)
                if (best is None or best[0] >= J0 - 1e-6) and MERGE_GLOBAL and not over():
                    # far layers only when no layer near the two levels helps: the nearest ones with room for two
                    kz = pk.kernel(t, mov[0].orient_index)[0].shape[2]
                    mid = 0.5 * (za + zb)
                    far = []
                    for z in sorted((z for z in range(int(pk.in_lo[2]), int(pk.in_hi[2]) - kz + 1)
                                     if z not in near and ok_z(z)), key=lambda z: abs(z - mid)):
                        if len(far) >= MERGE_GLOBAL or over():
                            break
                        if room(z):
                            far.append(z)
                    fb = scan(far)
                    if fb is not None and (best is None or fb[0] < best[0]):
                        best = fb
                if ((best is None or best[0] >= J0 - 1e-6) and NEST_TIGHT and getattr(pk.s, "nest_cavities", True)
                        and not over()):
                    # P-NEST precise cavities: the same layers again with the copies in the cavities of the placed
                    # parts at the tight spacing (a box that holds the family on one level only that tightly)
                    tb = scan(near, fm=fmap_tight, rad=lambda p: pk.tight_r(float(p.gap_req)))
                    if tb is not None and (best is None or tb[0] < best[0]):
                        best = tb
                if best is not None and best[0] < J0 - 1e-6:
                    for p, s_ in zip(mov, best[1]):
                        put(p, s_)
                    n_st = restagger(pk, placed, unplaced, ctx, mov, over,
                                     ok=lambda p, k: ok_z(int(p.abc[2]) + k) if p.abc else False)
                    for p in mov:
                        fc.stamp(p, +1)
                    res["moves"] += len(mov); res["merges"] += 1
                    log(f"    level merge: {t.name}: levels {lv[a]:.1f} + {lv[b]:.1f} mm ({cnt[a]} + {cnt[b]} copies) "
                        f"-> {len(mov)} copies at bottom {min(float(p.lo[2]) for p in mov):.1f} mm, "
                        f"J {J0:.2f} -> {objective(placed, unplaced, ctx)[0]:.2f}"
                        + (f" ({n_st} staggered in the band)" if n_st else ""))
                    merged = True
                    break
                for p in mov:
                    fc.stamp(p, +1)
            if not merged:
                break
        lab, lv = family_levels([float(p.lo[2]) for p in ps], family_band(ctx.settings, ps))
        need = need_of(ps)
        if len(lv) > need:
            log(f"    level merge: {t.name}: {len(lv)} levels {np.bincount(lab).tolist()}, {need} needed - no joint "
                f"layer found for two of them" + (" (budget)" if time.time() - t0 > budget else ""))
    res["runtime_s"] = round(time.time() - t0, 1)
    return res


def settle_pass(pk, placed, ctx, log=None, cancel=None, on_move=None):
    """P-FLOOR with floor mode 'always' (floor first, whatever the scarcity): every part that is not a copy of a
    grouped family (a family keeps its common levels, U-GROUP) is lowered straight down as far as the exact check
    allows, bottom parts first. The objective has no gravity term, so the optimizer may leave a small part floating
    where it smooths the fused-area profile; with 'always' the floor wins - but a move that makes the start or the
    finish of the build or a peak of the fused area worse than before (and above its limit) is undone (P-JUMPS, L4
    before L5): lowering a part the cross-section pass lifted to cover a large top cross-section must not leave that
    cross-section as the finish again."""
    log = log or (lambda *a: None)
    res = dict(moves=0, lowered_mm=0.0, refused=0, kept_up=[])
    floor = float(pk.lim_lo[2])
    PX = float(ctx.settings.peak_x)
    th = lambda: (lambda j: (j["peak_max"], j["onset_max"], j["finish_max"]))(
        jump_terms(build_profile(placed, ctx.nz), ctx.L1, **ctx.jt_kw))
    pk0, on0, fi0 = th()
    for p in sorted(placed, key=lambda q: float(q.lo[2])):
        if cancel and cancel():
            raise Cancelled()
        if ctx.part(p.template)["grouped"] or float(p.lo[2]) - floor < 0.5:
            continue
        others = [q for q in placed if q is not p]

        def at(dz):
            off = np.array([0.0, 0.0, dz])
            return pk.check(p.template, p.R, p.t + off, p.lo + off, p.hi + off, others, p.gap_req), off

        lo_d, hi_d, best = floor - float(p.lo[2]), 0.0, None
        chk, off = at(lo_d)
        if chk is not None:
            best = (lo_d, chk, off)
        else:                                  # bisection: hi_d is feasible (where it is), lo_d is not
            while hi_d - lo_d > 0.25:
                mid = 0.5 * (lo_d + hi_d)
                chk, off = at(mid)
                if chk is not None:
                    hi_d, best = mid, (mid, chk, off)
                else:
                    lo_d = mid
        if best is None or best[0] > -0.5:
            continue
        dz, chk, off = best
        saved = (p.t, p.lo, p.hi, p.gap, p.obj, p.abc)
        p.t, p.lo, p.hi, p.gap, p.obj = p.t + off, p.lo + off, p.hi + off, chk[0], chk[1]
        p.abc = (p.abc[0], p.abc[1], p.abc[2] + int(round(dz / pk.pitch))) if p.abc else p.abc
        pk1, on1, fi1 = th()
        if pk1 > max(pk0, PX) + 1e-6 or on1 > max(on0, ONSET_X) + 1e-6 or fi1 > max(fi0, ONSET_X) + 1e-6:
            p.t, p.lo, p.hi, p.gap, p.obj, p.abc = saved
            res["refused"] += 1
            # the audit's FLOOR check reads this: kept up on purpose (P-JUMPS before P-FLOOR), not free space missed
            res["kept_up"].append(dict(copy=p.name, drop_mm=round(-float(dz), 1),
                                       why="peak" if pk1 > max(pk0, PX) + 1e-6 else
                                       "start" if on1 > max(on0, ONSET_X) + 1e-6 else "finish"))
            continue
        pk0, on0, fi0 = max(pk0, pk1), max(on0, on1), max(fi0, fi1)
        res["moves"] += 1; res["lowered_mm"] = round(res["lowered_mm"] - dz, 1)
        log(f"    settle: {p.name:28s} {dz:+6.1f} mm -> bottom {p.lo[2]:6.1f} mm")
        if on_move is not None:
            on_move(placed)
    return res


SLIDE = True             # the slide pass in every floor mode (slide_pass; a switch for the tests)
SLIDE_TOL = 0.25         # mm: resolution of the slide pass (bisection between a free pose and a blocked one)
SLIDE_PASSES = 3         # most passes over the parts (a part that moved lets the ones above it follow)


def slide_pass(pk, placed, unplaced, ctx, log=None, cancel=None, deadline=None, on_move=None):
    """P-FLOOR, every floor mode, judged by J: a gravity settle and an XY slide of the free parts. Each part that is
    not a copy of a grouped family (a family keeps its common levels, U-GROUP) and not critical is moved straight down
    as far as the exact gaps and the box allow (bisection to SLIDE_TOL), then, if that does not lower it, slid towards
    the nearer side walls in x and y and lowered from there; a move is kept only when J does not rise and the part
    ends lower (or J falls) - the voxel grid's spacing and anchors leave a few mm to a voxel between parts and above
    the floor, and a part the optimizer left floating can follow the parts below it. Bottom parts first, up to
    SLIDE_PASSES passes. Parts only move down or sideways (plates and long thin parts never move up, P-LOW), keep their
    orientation (the small-parts cage moves as one), and the final pose of every move goes through Packer.check (gaps,
    way out) and the box limits (check() does not test them); abc is re-rounded to the mesh, so the voxel grids of the
    later stages stay within half a voxel of it (NEST_MARGIN). deadline: time mode only (an evaluation run stays
    reproducible). Returns {moves, slides, lowered_mm, tried, refused (refused_J of them because J would rise, the
    others by the exact check), passes, runtime_s}."""
    log = log or (lambda *a: None)
    t0 = time.time()
    res = dict(moves=0, slides=0, lowered_mm=0.0, tried=0, refused=0, refused_J=0, passes=0, runtime_s=0.0)
    lim_lo, lim_hi = np.asarray(pk.lim_lo, float), np.asarray(pk.lim_hi, float)
    J0 = objective(placed, unplaced, ctx)[0]

    def movable(p):
        return not ctx.part(p.template)["grouped"] and not (p.template.rules or {}).get("critical")

    def pose(p, off):
        return np.asarray(p.t, float) + off, np.asarray(p.lo, float) + off, np.asarray(p.hi, float) + off

    def gaps_ok(p, near, off):
        """the exact gaps (no way-out test) and the box limits of p moved by off"""
        tr, lo, hi = pose(p, off)
        if np.any(lo < lim_lo - 1e-9) or np.any(hi > lim_hi + 1e-9):
            return False
        obj = fcl.CollisionObject(p.template.bvh, fcl.Transform(np.asarray(p.R, float), tr))
        g = float(p.gap_req)
        for q in near:
            need = max(g, float(q.gap_req)) + 2 * TESS_TOL
            if max(np.max(q.lo - hi), np.max(lo - q.hi)) >= need:
                continue
            if dist(obj, Packer._obj(q)) < need:
                return False
        return True

    def furthest(p, others, u, D):
        """the longest move along the unit axis u, at most D mm, whose end pose keeps the gaps (bisection)"""
        if D < SLIDE_TOL:
            return 0.0
        reach = max(float(p.gap_req), max((float(q.gap_req) for q in others), default=0.0)) + 2 * TESS_TOL
        lo_s = np.minimum(p.lo, p.lo + u * D) - reach
        hi_s = np.maximum(p.hi, p.hi + u * D) + reach
        near = [q for q in others if _box_overlap(lo_s, hi_s, q.lo, q.hi)]
        res["tried"] += 1
        if gaps_ok(p, near, u * D):
            return D
        a, b = 0.0, D                        # a: free, b: blocked
        while b - a > SLIDE_TOL:
            m = 0.5 * (a + b)
            if gaps_ok(p, near, u * m):
                a = m
            else:
                b = m
        return a

    def anchor(p, tr):
        """the voxel anchor of a mesh pose, rounded (kernel origin o: t = abc pitch - o), and the offset left"""
        K, o = pk.kernel(p.template, p.orient_index)[:2]
        a = np.rint((np.asarray(tr, float) + o) / pk.pitch).astype(int)
        a = tuple(int(x) for x in np.clip(a, 0, np.maximum(np.array(pk.N) - np.array(K.shape), 0)))
        return a, float(np.abs(np.asarray(tr, float) - (np.array(a) * pk.pitch - o)).max())

    def exact(p, others, off):
        """the pose's exact check as Packer._try makes it: the voxel way-out test at the re-rounded anchor (a pair
        whose way out the voxels prove needs no sweep), then the gaps and the sweeps (check); None when refused"""
        tr, lo, hi = pose(p, off)
        nest = None
        if p.abc is not None:
            a, d_p = anchor(p, tr)
            nb = pk._neighbours(p.template, p.orient_index, a, others)
            if nb:
                nest, by = pk._extraction(p.template, p.orient_index, a, nb, float(p.gap_req), True, d_p)
                if by is not None:
                    return None
        return pk.check(p.template, np.asarray(p.R, float), tr, lo, hi, others, float(p.gap_req), nest=nest)

    def apply(p, off, chk):
        p.t, p.lo, p.hi = pose(p, off)
        p.gap, p.obj = chk
        if p.abc is not None:
            p.abc = anchor(p, p.t)[0]

    for ps in range(SLIDE_PASSES):
        moved = False
        res["passes"] = ps + 1
        for p in sorted([q for q in placed if movable(q)], key=lambda q: float(q.lo[2])):
            if cancel and cancel():
                raise Cancelled()
            if deadline is not None and time.time() > deadline:
                break
            if p.template.bvh is None:
                p.template.bvh = make_bvh(p.template.mesh)
            others = [q for q in placed if q is not p]
            saved = (p.t, p.lo, p.hi, p.gap, p.obj, p.abc)
            z0 = float(p.lo[2])
            off = np.zeros(3)
            dz = furthest(p, others, np.array([0.0, 0.0, -1.0]), z0 - float(lim_lo[2]))
            kind = "settle"
            if dz < SLIDE_TOL:                   # nothing below: towards the nearer side walls, then down from there
                kind = "slide"
                for a in (0, 1):
                    c = 0.5 * float(p.lo[a] + p.hi[a])
                    lower = c < 0.5 * float(lim_lo[a] + lim_hi[a])
                    u = np.zeros(3); u[a] = -1.0 if lower else 1.0
                    D = float(p.lo[a] - lim_lo[a]) if lower else float(lim_hi[a] - p.hi[a])
                    m = furthest(p, others, u, D)
                    if m >= SLIDE_TOL:
                        off = off + u * m
                        p.t, p.lo, p.hi = pose(p, u * m)
                if not off.any():
                    continue
                dz = furthest(p, others, np.array([0.0, 0.0, -1.0]), float(p.lo[2]) - float(lim_lo[2]))
                p.t, p.lo, p.hi = saved[:3]
                if dz < SLIDE_TOL:
                    continue
            off = off + np.array([0.0, 0.0, -dz])
            # J first (it reads only the poses: milliseconds), then the exact check (FCL sweeps of the ways out)
            p.t, p.lo, p.hi = pose(p, off)
            J1 = objective(placed, unplaced, ctx)[0]
            p.t, p.lo, p.hi = saved[:3]
            if J1 > J0 + 1e-9:
                res["refused"] += 1
                res["refused_J"] += 1
                continue
            chk = exact(p, others, off)
            if chk is None:                      # a gap the bisection missed, or no way out (P-NEST)
                res["refused"] += 1
                continue
            apply(p, off, chk)
            J0 = J1
            moved = True
            res["moves"] += 1
            res["slides"] += kind == "slide"
            res["lowered_mm"] = round(res["lowered_mm"] + z0 - float(p.lo[2]), 1)
            log(f"    {kind}: {p.name:28s} by ({off[0]:+.1f}, {off[1]:+.1f}, {off[2]:+.1f}) mm -> bottom {p.lo[2]:6.1f} mm")
            if on_move is not None:
                on_move(placed)
        if not moved or (deadline is not None and time.time() > deadline):
            break
    res["runtime_s"] = round(time.time() - t0, 2)
    return res


def spread_target(v):
    """SPREAD: the packing density band (lo, hi) as fractions, sorted and within 1-30 %; () when off (None, 0, 'off',
    a band whose upper end is 0). Percent values (5, 8) are read as such."""
    if v is None or (isinstance(v, str) and v.strip().lower() in ("", "off", "none", "0")) \
            or (isinstance(v, (list, tuple)) and len(v) == 0) or v is False:
        return ()
    try:
        lo, hi = (float(x) for x in (v if isinstance(v, (list, tuple)) else str(v).replace("-", " ").split()))
    except (TypeError, ValueError):
        return (0.05, 0.08)
    if max(lo, hi) <= 0:
        return ()
    if max(lo, hi) > 1.0:                        # percent: both ends (1 8 is 1-8 %, not 100 % and 8 %)
        lo, hi = lo / 100.0, hi / 100.0
    lo, hi = sorted((float(np.clip(lo, 0.01, 0.30)), float(np.clip(hi, 0.01, 0.30))))
    return (lo, hi)


def spread_ref(vol, H_min, sc, s):
    """SPREAD (USER 2026-12-03: "most parts are pressed to the floor while global optimisation should spread them out
    ... weighing the cross-section improvement against a density target of 5-8 %"): (reference area A_ref of the fused
    area per layer in mm2, height allowance in mm above the compact height). The compact reference vol / H_min while
    the volume is scarce; in a roomy one, blended by 1 - sc, the area per layer of the target density's middle
    (P-JUMPS then counts the layers more crowded than 1.5 x that as peaks, so the cross-section pass and J lift parts
    off the floor), and the build may grow (at the relaxed height cost) up to the height of the target's lower end.
    (None, 0) when spreading is off."""
    band = spread_target(getattr(s, "spread_density", ()))
    if not band or vol <= 0:
        return None, 0.0
    bx, by = float(s.box[0]), float(s.box[1])
    A_c = vol / max(H_min, 1.0)
    A_t = 0.5 * (band[0] + band[1]) * bx * by
    Hu = max(1.0, float(s.box[2]) - s.wall_z - s.wall_top)
    H_lo = min(Hu, vol / (band[0] * bx * by) - s.wall_z)             # height above the floor clearance at density lo
    return sc * A_c + (1.0 - sc) * min(A_c, A_t), max(0.0, H_lo - H_min) * (1.0 - sc)


HEIGHT_UNDER = 0.5        # height scarcity: 1 when the compact density is this share of the target's lower end below it


def height_scarcity(vol, H_min, sc, s):
    """(sc_h, compact density): the scarcity the build height counts with. With a density target (SPREAD) the
    compact density d_c = volume / (box floor x (floor clearance + H_min)) - the report's density of the compact
    build; below the target's lower end lo the height counts more: sc_h = max(sc, clip((lo - d_c) / (HEIGHT_UNDER lo),
    0, 1)) - at half the lower end or below as scarce. Without a target or volume: (sc, None)."""
    band = spread_target(getattr(s, "spread_density", ()))
    if not band or vol <= 0 or H_min <= 0:
        return float(sc), None
    d_c = float(vol) / (float(s.box[0]) * float(s.box[1]) * (float(H_min) + float(s.wall_z)))
    under = float(np.clip((band[0] - d_c) / (HEIGHT_UNDER * band[0]), 0.0, 1.0))
    return max(float(sc), under), d_c


def scarcity(work, settings, log=None, cancel=None):
    """P-FLOOR (USER 2026-10-17, DESIGN 3.3): how scarce the build volume is, from a quick compact pre-pack (pitch x2,
    one attempt, floor first always, the job's own orientations, voxel check only, no optimizers). Compact: the
    orientations pass the job's quality filter, but the placement has no quality terms (centre pull, border band, P-LOW,
    orientation penalty, ...) - a centred first part must not leave the others out of a box they fit in.
      s = H_min / H_usable (1 if a part did not fit), sc = clip((s - 0.4) / 0.4, 0, 1); a part too large for the
      empty usable box in every orientation its rule allows (oversize) fits no layout and says nothing about the
      volume: it is left out of that test (knapsack 6.1; summary scarcity 'oversize')
      floor weight: auto = floor_weight x max(sc, 0.05), always = floor_weight, off = 0
      height allowance = min(H_usable - H_min, max(10, 0.25 H_min)) x (1 - sc) (0 when scarce or floor mode always) + cs_extra_height
    Returns (JobContext, summary dict)."""
    t0 = time.time()
    s = settings
    pk0 = Packer(s, log=None)
    sub = Settings.from_dict(dict(asdict(s), pitch=2.0 * pk0.pitch, attempts=1, floor_mode="always", orient_level="fast",
                                  compact=False, cross_section=False, optimize=False))
    # the job's own orientation ratings (rated once, before this): a fresh rating of every part at the fast level took
    # most of this stage's time - 200 s of the owner's 47-part job of 2026-12-03 with fine meshes. Copies of the
    # lists, so nothing the pre-pack does reaches the job's templates.
    clones = []
    for t in work:
        c = clone_template(t, share=t.orients is not None)
        if t.orients is not None:
            c.orients, c.penalty, c.terms = list(t.orients), np.array(t.penalty, float), list(t.terms)
            c.spins, c.spin_base, c.reserve = dict(t.spins or {}), dict(t.spin_base or {}), list(t.reserve or [])
            c.profiles, c.ext = dict(t.profiles or {}), dict(t.ext or {})
        clones.append(c)
    pk = Packer(sub, log=None, cancel=cancel)
    pk.approx = pk0.pitch
    pk.q = 0.0                                               # full corner bias, no quality terms while placing
    for t in clones:
        pk.ctx.part(t)["q"] = 0.0
    placed, unplaced = pk.run(clones, make_orders(clones, sub, 1)[0], exact=False)
    Hu = max(1.0, float(s.box[2]) - s.wall_z - s.wall_top)
    H_min = max((float(p.hi[2]) for p in placed), default=s.wall_z) - s.wall_z
    inner = np.array([float(s.box[0]) - 2 * s.wall_xy, float(s.box[1]) - 2 * s.wall_xy, Hu]) + 1e-3

    def fits_empty(t):
        """in one of the orientations the pre-pack packs with (the job's) or the candidates of the job's level (the
        audit tests the same set)"""
        hv = np.asarray(t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices, float)
        Rs = list(t.orients or []) + list(allowed_candidates(t, s.orient_level))
        return any(np.all(np.ptp(hv @ np.asarray(R, float).T, axis=0) <= inner) for R in Rs)

    oversize = [t for t, _ in unplaced if not fits_empty(t)]
    short = [t for t, _ in unplaced if not any(t is o for o in oversize)]
    ratio = 1.0 if short else H_min / Hu
    sc = float(np.clip((ratio - 0.4) / 0.4, 0.0, 1.0))
    # the parts that can be placed (an oversize part fits no layout: it would inflate the reference area and the
    # spreading height); the cage as the engine packs it (bars and contents)
    vol = sum(t.qty * (1000.0 * float(t.info["volume_cm3"]) if (t.info or {}).get("volume_cm3")
                       else abs(float(t.mesh.volume)) if t.mesh.is_watertight else float(t.mesh.convex_hull.volume))
              for t in work if t.name not in {o.name for o in oversize})     # clones: by name
    # the height's scarcity (USER 2026-12-07: "the density is 1.3 % which is really bad. It used extra z axis space
    # for not much benefit but huge damage"): a build below the density target even at its compact height counts
    # its height as scarce - a taller build only makes it emptier (more layers, more powder, more time)
    sc_h, d_c = height_scarcity(vol, H_min, sc, s)
    fw = {"auto": float(s.floor_weight) * max(sc_h, 0.05), "always": float(s.floor_weight), "off": 0.0}[s.floor_mode]
    allow = 0.0 if (sc_h >= 1.0 or s.floor_mode == "always") else \
        max(0.0, min(Hu - H_min, max(10.0, 0.25 * H_min)) * (1.0 - sc_h))
    allow_room = allow                                       # the report says what the allowance is made of
    allow += float(s.cs_extra_height or 0)
    A_ref = vol / max(H_min, 1.0)                            # mean fused area per mm of the compact pack
    sp_ref, sp_allow = spread_ref(vol, H_min, sc, s) if (sc < 1.0 and s.floor_mode != "always") else (None, 0.0)
    if sp_ref is not None:                                   # SPREAD: a roomy build towards the target density
        A_ref = sp_ref
        allow = max(allow, sp_allow + float(s.cs_extra_height or 0))
    band = spread_target(getattr(s, "spread_density", ()))
    A_pk = 0.5 * (band[0] + band[1]) * float(s.box[0]) * float(s.box[1]) if band else 0.0
    ctx = JobContext(s, sc=sc, s=ratio, H_min=H_min, pre_unplaced=len(unplaced), floor_weight=fw, allowance=allow,
                     A_ref=A_ref, sc_h=sc_h, A_pk=A_pk)
    info = dict(s=round(ratio, 3), sc=round(sc, 3), mode=s.floor_mode, H_min_mm=round(H_min, 1), H_usable_mm=round(Hu, 1),
                floor_weight=round(fw, 3), allowance_mm=round(allow, 1), pre_unplaced=len(unplaced),
                sc_height=round(sc_h, 3), density_compact=round(d_c, 4) if d_c is not None else None,
                area_peak_cm2=round(max(A_ref, A_pk) / 100.0, 2),
                allowance_parts=dict(room=round(allow_room, 1), spread=round(sp_allow, 1),
                                     extra=round(float(s.cs_extra_height or 0), 1)),
                oversize=sorted({t.name for t in oversize}), area_ref_cm2=round(A_ref / 100.0, 2),
                spread=dict(density=list(s.spread_density), applied=sp_ref is not None) if s.spread_density else None,
                runtime_s=round(time.time() - t0, 1),
                # the job context unrounded: the layout editor (knapsack_edit) recomputes J of an edited layout with it
                exact=dict(s=float(ratio), sc=sc, H_min=float(H_min), floor_weight=float(fw), allowance=float(allow),
                           A_ref=float(A_ref), pre_unplaced=len(unplaced), vol=float(vol), sc_h=float(sc_h),
                           A_pk=float(A_pk)))
    if log:
        log(f"  scarcity: a compact pre-pack needs {H_min:.0f} of {Hu:.0f} mm{f', {len(unplaced)} parts left out' if unplaced else ''}"
            f"{f' ({len(oversize)} too large for the box: not counted)' if oversize else ''}"
            f" (s = {ratio:.2f}) -> sc = {sc:.2f} ({'scarce' if sc >= 0.999 else 'relaxed' if sc <= 0.001 else 'partly scarce'}), "
            f"floor weight {fw:.2f}, height allowance {allow:.0f} mm"
            + (f"; compact density {100 * d_c:.1f} % below your target: the height counts as "
               f"{'scarce' if sc_h >= 0.999 else f'{sc_h:.2f} scarce'}" if d_c is not None and sc_h > sc + 1e-9 else "")
            + f"  [{info['runtime_s']} s]")
    return ctx, info


def groups_summary(placed, ctx):
    """summary key 'groups': one row per part with placed copies (grouping, orientation, base levels, neighbours)"""
    fams = {}
    for p in placed:
        if p.template.source != CAGE_SRC and not p.template.info.get("in_cage"):
            fams.setdefault(p.template.name, []).append(p)
    gt = group_terms(placed, ctx)[2]
    rows = []
    for name, ps in fams.items():
        lo = np.array([p.lo for p in ps]); hi = np.array([p.hi for p in ps])
        gxy, dz, neigh = family_pairs(lo, hi)
        iu = np.triu_indices(len(ps), 1)
        md = dz[iu][neigh[iu]]
        ref = family_ref(ps)
        z0 = ref.R[2]
        spins = sorted({int(round(math.degrees(math.atan2(*(p.R @ np.linalg.inv(ref.R))[[1, 0], 0])))) % 360 for p in ps})
        row = dict(template=name, grouping="grouped" if ctx.part(ps[0].template)["grouped"] else "scattered", members=len(ps),
                   orientation_same=all(np.abs(p.R[2] - z0).max() <= 1e-3 for p in ps), base_mm=round(float(np.median(lo[:, 2])), 1),
                   levels_mm=family_levels(lo[:, 2], family_band(ctx.settings, ps))[1], min_neighbour_dz_mm=round(float(md.min()), 1) if len(md) else None,
                   neighbour_pairs=int(len(md)), z_spins_deg=spins)
        if name in gt:
            row.update(per_level=gt[name]["per_level"], aligned=gt[name]["aligned"], spread=gt[name]["spread"],
                       levels_needed=gt[name].get("levels_needed"), per_level_quota=gt[name].get("per_level_quota"))
        rows.append(row)
    return rows


def conflicts_applied(placed, settings, advice=()):
    """summary key 'conflicts_applied': the conflicts of the rule book (knapsack_rules.CONFLICTS) that affected this
    job, with knapsack's resolution and the parts concerned ([] = the whole job)"""
    mode = "hp"
    used = []
    for p in placed:
        if p.template.source != CAGE_SRC and p.template not in used:
            used.append(p.template)
    roles = lambda t: {r.get("role") for r in (t.rules or {}).get("faces") or []} | ({"cosmetic"} if (t.rules or {}).get("cosmetic") else set())
    names = lambda f: [t.name for t in used if f(t)]
    I = lambda t: t.info or {}

    def chosen_terms(t):
        out = []
        for p in placed:
            if p.template is t and t.terms and p.orient_index < len(t.terms) and t.terms[p.orient_index]:
                out.append(t.terms[p.orient_index])
        return out
    grouped = [t.name for t in used if part_grouping(t, settings) == "grouped" and sum(p.template is t for p in placed) > 1]
    stacked = set()
    for i, a in enumerate(placed):
        for b in placed[i + 1:]:
            if (min(a.hi[0], b.hi[0]) > max(a.lo[0], b.lo[0]) and min(a.hi[1], b.hi[1]) > max(a.lo[1], b.lo[1])
                    and (a.lo[2] >= b.hi[2] or b.lo[2] >= a.hi[2])):
                stacked |= {a.template.name, b.template.name}
    ctx = JobContext.default(settings)
    trig = dict(
        K1=names(lambda t: I(t).get("plate")),
        K2=names(lambda t: I(t).get("long_thin")),
        K3=names(lambda t: any(x.get("first", 0) > 0 and x.get("bleed", 0) > 0 for x in chosen_terms(t))),
        K4=names(lambda t: "text_embossed" in roles(t)),
        K5=[], K7=[], K15=[], K24=[], K25=[],
        K6=grouped,
        K8=names(lambda t: "cosmetic" in roles(t)),
        K10=names(lambda t: I(t).get("dense")),
        K11=names(lambda t: I(t).get("dense")),
        K13=names(lambda t: float((t.rules or {}).get("gap") or settings.gap) < 5.0),
        K14=sorted(stacked),
        K16=names(lambda t: ctx.part(t)["pull"] > 0) if len(names(lambda t: ctx.part(t)["pull"] > 0)) > 1 else None,
        K17=names(lambda t: I(t).get("plate") and not I(t).get("big")),
        K18=names(lambda t: bool(I(t).get("_cyl"))),
        K19=grouped,
        K20=names(lambda t: I(t).get("long_thin") and (I(t).get("_cyl") or (t.rules or {}).get("holes_critical")
                                                        or (t.rules or {}).get("load_axis"))),
        K23=names(lambda t: "cosmetic" in roles(t)) if settings.material == "PA12W" else None,
        K27=[] if any("CONFLICT" in a for a in advice) else None,
        K30=names(lambda t: I(t).get("dense")),
        K31=[] if settings.material == "TPU" else None,
        K35=[],                                   # the placement's fused-area term: every job (USER 2026-12-07)
        K36=grouped if stagger_band(settings) > LEVEL_TOL + 1e-9 else None,
    )
    out = []
    for c in CONFLICTS:
        parts = trig.get(c["id"])
        if parts is None or (parts == [] and c["id"] not in ("K5", "K7", "K15", "K24", "K25", "K27", "K31", "K35")):
            continue
        out.append(dict(id=c["id"], title=c["title"], mode=mode, resolution=c["resolution"].get(mode, ""), parts=parts))
    return out


class FrameEmitter:
    """Live part motion for the UI (DESIGN 3.8). Calls frames(dict) from the main process only:
    {seq, t, stage, kind, items, best}, items = [{name, key, m}] with m the 4x4 transform (row-major, 16 floats).
    'layout' frames are rate-limited to ~4 per second; the newest one that was held back is sent by flush()."""

    def __init__(self, fn, log=None, rate=4.0):
        self.fn, self.log = fn, log or (lambda *a: None)
        self.seq, self.t0, self.dt, self.last, self.pending = 0, time.time(), 1.0 / rate, -1e9, None
        self.cage = None                                   # (composite, cage template, sub-placements)

    def items(self, placed):
        out = []
        for p in placed:
            T = _T(p)
            if self.cage is not None and p.template is self.cage[0]:
                comp, cage_t, sub = self.cage
                out.append(dict(name=f"{cage_t.name}_1", key=cage_t.uid or cage_t.name, m=T.ravel().tolist()))
                out += [dict(name=q.name, key=q.template.uid or q.template.name, m=(T @ _T(q)).ravel().tolist()) for q in sub]
            else:
                out.append(dict(name=p.name, key=p.template.uid or p.template.name, m=T.ravel().tolist()))
        return out

    def _send(self, stage, kind, items, best):
        if self.fn is None:
            return
        self.seq += 1
        try:
            self.fn(dict(seq=self.seq, t=round(time.time() - self.t0, 3), stage=stage, kind=kind, items=items, best=best))
        except Exception as ex:                            # the UI must never break a job
            self.log(f"  (live frames off: {type(ex).__name__}: {ex})")
            self.fn = None

    def place(self, stage, placements, best=None):
        self._send(stage, "place", self.items(placements), best)

    def remove(self, stage, placements, best=None):
        self._send(stage, "remove", self.items(placements), best)

    def layout(self, stage, placed, best=None, force=False):
        now = time.time()
        if not force and now - self.last < self.dt:
            self.pending = (stage, self.items(placed), best)
            return
        self.pending, self.last = None, now
        self._send(stage, "layout", self.items(placed), best)

    def flush(self):
        if self.pending is not None:
            stage, items, best = self.pending
            self.pending, self.last = None, time.time()
            self._send(stage, "layout", items, best)


def best_info(placed, unplaced, ctx, J=None):
    """the 'best' entry of a frame: {J, height_mm, placed}"""
    if J is None:
        J = objective(placed, unplaced, ctx)[0]
    return dict(J=round(float(J), 3), height_mm=round(max((float(p.hi[2]) for p in placed), default=0.0), 1),
                placed=sum(ctx.part(p.template)["count"] for p in placed))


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
            t.pts = None; t.kernels = {}; t.profiles = {}; t.orients = None
        placed, unplaced = pk.run(small, make_orders(small, sub, 1)[0])
        if not unplaced:
            break
        L *= 1.2
    else:
        log("knapsack:   small parts cage: the small parts could not be packed")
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
    cage_t = Template(name="small_parts_cage", source=CAGE_SRC, mesh=cm, qty=1, rules=dict(orientation="fixed"),
                      uid="small_parts_cage")
    analyze(cage_t); cage_t.info["classes"] = ["cage"]
    comp = Template(name="small_parts_cage", source=CAGE_SRC, mesh=comp_mesh, qty=1, rules=dict(orientation="upright"),
                    uid="small_parts_cage_block")
    analyze(comp); comp.info.update(classes=["cage"], dense=False, plate=False, long_thin=False, _cyl=[], holes=0)
    comp.info["cage_contents"] = sum(t.qty for t in small)
    # the contents' orientations in the cage frame: Packer._cage_turns keeps the turns of the cage that keep them in
    # their locks
    comp.cage_members = [(p.template, int(p.orient_index), np.asarray(p.R, float)) for p in placed]
    log(f"knapsack:   small parts cage: {len(placed)} parts < {s.cage_volume:g} cm³ in a "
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
        cage_t.orients, cage_t.penalty, cage_t.terms, cage_t.n_free = [np.eye(3)], np.zeros(1), [None], 1
        cage_t.bvh = make_bvh(cage_t.mesh)
        # the block the stages packed (cage + contents, same pose as the cage): the layout editor (knapsack_edit) moves
        # the cage as one part and recomputes J with it, as the engine did
        cage_t.block, cage_t.block_index = comp, int(p.orient_index)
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
# part colours: the dataviz categorical palette (validated for colour-blind separation; mid lightness, so a part
# reads on the light and the dark viewer); names are always shown next to them
PALETTE = [(0.165, 0.471, 0.839), (0.922, 0.408, 0.204), (0.106, 0.686, 0.478), (0.929, 0.631, 0.000), (0.910, 0.482, 0.643), (0.000, 0.514, 0.000), (0.384, 0.314, 0.839), (0.890, 0.286, 0.282)]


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
    """colour per template: the app's part-card colour (t.info['color']) where set, so build views, exports and
    report match the part list; the others (e.g. the cage) take the palette colours no template of the job uses"""
    own = {id(t): tuple(t.info["color"]) for t in templates if (t.info or {}).get("color") is not None}
    used = set(own.values())
    free = [c for c in PALETTE if tuple(c) not in used] or list(PALETTE)
    out, k = {}, 0
    for t in templates:
        if id(t) in own:
            out[id(t)] = own[id(t)]
        else:
            out[id(t)] = free[k % len(free)]; k += 1
    return out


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
              '<metadata name="Application">knapsack</metadata>\n<resources>\n<basematerials id="1">')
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


def _top_terms(t, i, n=3, settings=None):
    """the n largest weighted penalty terms of orientation i: 'term (rule id) contribution; ...'"""
    tm = t.terms[i] if t.terms and i < len(t.terms) else None
    if not tm:
        return ""
    ex = [e for e in explain_terms(tm, part_weights(t, settings)) if e[4] > 0.005][:n]
    return "; ".join(f"{k} ({rid}) {c:.2f}" for k, rid, v, w, c in ex)


LAYER_MM = 0.08                     # MJF layer thickness (the report's layer numbers: layer 1 = z 0-0.08 mm)
LIST_KEYS = ("matrix", "lo_mm", "hi_mm", "centre_mm", "size_mm", "layers", "face_roles")   # JSON only, not in the CSV


def _rules_text(rules):
    """the part settings of a report row as JSON, without the face ids of the face roles (thousands of ints)"""
    r = {k: v for k, v in (rules or {}).items() if k not in ("orientation",) and v}
    if isinstance(r.get("faces"), list):
        r["faces"] = [{k: v for k, v in f.items() if k != "face_ids"} if isinstance(f, dict) else f for f in r["faces"]]
    return json.dumps(r) if r else ""


def copy_face_roles(t, R, settings=None):
    """compact U-FACE result of one copy, [dict(role, area_mm2, normal_build, tilt_deg, ok)] (knapsack_audit.face_checks;
    cached per template and R; [] without face roles or without the audit module)"""
    if not ((t.rules or {}).get("faces") or (t.rules or {}).get("cosmetic")):
        return []
    from knapsack_rules import stair_limits
    mat = str(getattr(settings, "material", "PA12") or "PA12")
    stair = stair_limits(mat, getattr(settings, "print_profile", "balanced") or "balanced")
    key = (np.round(np.asarray(R, float), 6).tobytes(), mat, stair, repr((t.rules.get("faces"), t.rules.get("cosmetic"))))
    cache = t.__dict__.setdefault("_face_rows", {})
    if key not in cache:
        try:
            from knapsack_audit import face_checks
            cache[key] = [dict(role=f["role"], area_mm2=f["area_mm2"], normal_build=f["normal_build"],
                               tilt_deg=f["tilt_deg"], ok=f["ok"]) for f in face_checks(t, R, mat, stair)]
        except Exception:
            cache[key] = []
    return [dict(f) for f in cache[key]]


def report_rows(placed, unplaced, settings=None):
    """one row per copy (the CSV / JSON report, the app's hover rows): the CAD-origin translation tx / ty / tz and the
    matrix of the STEP / 3MF export, the world bounds lo_mm / hi_mm / centre_mm / size_mm (box frame: the floor corner
    at the origin, X along the box width, Y depth, Z up), the layers (LAYER_MM, layer 1 at the floor), the gap margin
    (nearest part - requirement), in_lock / relaxed (the orientation lock) and the face-role result face_roles"""
    rows = []
    for p in placed:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            e = Rot.from_matrix(p.R).as_euler("xyz", degrees=True)
        t = p.template
        if p.lo is not None and p.hi is not None:
            lo, hi = np.asarray(p.lo, float), np.asarray(p.hi, float)
        else:
            V = np.asarray(t.mesh.vertices, float) @ np.asarray(p.R, float).T + np.asarray(p.t, float)
            lo, hi = V.min(0), V.max(0)
        lock = bool(in_lock(t, p.orient_index))
        rows.append(dict(part=p.name, source=Path(t.source).name, placed=True,
                         rx_deg=round(e[0], 3), ry_deg=round(e[1], 3), rz_deg=round(e[2], 3),
                         tx=round(p.t[0], 3), ty=round(p.t[1], 3), tz=round(p.t[2], 3),
                         gap_required_mm=p.gap_req, nearest_part_mm=round(min(p.gap, 1e6), 2),
                         hp_penalty=round(float(t.penalty[p.orient_index]), 3) if t.penalty is not None and len(t.penalty) > p.orient_index else 0.0,
                         hp_terms=_top_terms(t, p.orient_index, settings=settings),
                         classes=" ".join(t.info.get("classes", [])),
                         in_cage=t.info.get("in_cage", ""),
                         part_settings=_rules_text(t.rules),
                         matrix=[[round(float(x), 7) for x in row] for row in _T(p)[:3]],
                         lo_mm=[round(float(x), 3) for x in lo], hi_mm=[round(float(x), 3) for x in hi],
                         centre_mm=[round(float(x), 3) for x in (lo + hi) / 2], size_mm=[round(float(x), 3) for x in hi - lo],
                         layers=[int(math.floor(lo[2] / LAYER_MM + 1e-6)) + 1, max(int(math.ceil(hi[2] / LAYER_MM - 1e-6)), 1)],
                         gap_margin_mm=round(min(float(p.gap), 1e6) - float(p.gap_req or 0.0), 2),
                         in_lock=lock, relaxed=bool((p.turn is not None or not lock) and not is_loose(p)),
                         loosened=is_loose(p),
                         face_roles=copy_face_roles(t, p.R, settings)))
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
    rows = report_rows(placed, unplaced, settings)
    hosts = {r.get("copy"): r.get("host") for r in (summary.get("nesting") or []) if isinstance(r, dict)}
    for r in rows:                                        # P-NEST: the part a copy lies in (summary nesting)
        if r.get("placed"):
            r["nested_in"] = hosts.get(r["part"], "") or ""
    import csv
    csvp = out.parent / (out.stem + "_report.csv")
    keys = []
    for r in rows:
        for k in r:
            if k not in keys and k not in LIST_KEYS:     # list values (matrix, bounds, face roles) are in the JSON only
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
    fig.suptitle(f"knapsack: {summary['placed']}/{summary['requested']} parts in {X:g} × {Y:g} × {Z:g} mm, "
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
def _states(placed):
    return [(p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc, p.gap) for p in placed]


def _restore_states(placed, states):
    for p, st in zip(placed, states):
        p.R, p.t, p.obj, p.lo, p.hi, p.orient_index, p.abc, p.gap = st


# automatic time budgets (s) per run-time preset, from the greedy time t: (factor, min, max)
RUN_TARGET = dict(quick=150.0, normal=300.0)    # s: relaxed searches only while the job stays below this
ROOM_TIME = (30.0, 180.0)                       # s: make room's budget, 1.5x the greedy time within this, x sqrt(copies
                                                # left over) - past the run-time target: fitting comes first (L0)
ROOM_TRIES = 40                                 # evaluation mode: its tries per copy left over (reproducible)
RESHAPE_TIME = (15.0, 60.0)                     # s: reshape's budget, 0.5x the greedy time within this
CS_ORIENTS = 6                                  # cross-section pass: orientations (distinct kernels) a relocation
                                                # searches - its own, equally good ones, the lock's other up directions
RESHAPE_N = 40                                  # reshape: at most this many parts around and above the copy move
RESHAPE_XY = 20.0                               # mm: ... whose XY boxes come this close to its own
ROOM_CORNER_W = 0.5                             # make room: pull towards the try's corner (per the free span, x and y)
RUN_SLACK = 5.0                                 # s: ... less this for the later stages' overruns (their last move,
                                                # the final check and the summary)
AUTO_BUDGET = dict(quick=dict(optimizer=(1.0, 20, 180), compaction=(0.3, 10, 60)),
                   normal=dict(optimizer=(2.0, 60, 240), compaction=(0.5, 20, 90)))


# knapsack 6.2 (USER 2026-12-03: "the packing shouldn't take that long when space is not scarce; the algorithm should
# work harder when a lot of parts are there to pack"): the automatic budgets scale with the job's effort - its size (the
# copies to place, square root, against EFFORT_REF) times its need (EFFORT_FREE of the budgets in a volume that is not
# scarce, all of them when it is), at most 1: a few parts in a roomy box get a fraction of AUTO_BUDGET's bounds. Never
# more than them: a first version gave a full box of many parts up to 2.5x the budgets and the optimizer patience per
# copy - on 70 and 150 parts the layouts were no better (70: J 58.8 vs 57.8 in 121 s instead of 81; 150, over-full:
# 112 placed instead of 114 in 580 s instead of 243): the coarse search's further gains do not survive the
# full-resolution decode (NOTES, What 6.2 changed).
EFFORT_REF = 40.0                   # copies: a job of this size, scarce, gets AUTO_BUDGET's bounds as they were
EFFORT_SIZE = (0.3, 1.0)            # bounds of the size factor sqrt(copies / EFFORT_REF)
EFFORT_FREE = 0.25                  # the need factor of a volume that is not scarce (sc = 0); 1 when scarce


def job_effort(n, sc):
    """(size, need, effort) of a job of n copies at scarcity sc: size = sqrt(n / EFFORT_REF) within EFFORT_SIZE (at
    most 1), need = EFFORT_FREE + (1 - EFFORT_FREE) x sc, effort = size x need (1: AUTO_BUDGET's bounds)"""
    size = float(np.clip(math.sqrt(max(1.0, float(n)) / EFFORT_REF), *EFFORT_SIZE))
    need = EFFORT_FREE + (1.0 - EFFORT_FREE) * float(np.clip(sc, 0.0, 1.0))
    return size, need, size * need


def auto_budget(stage, t, settings, effort=1.0):
    """a stage's automatic budget: f x t (t: the greedy placement's time) within AUTO_BUDGET's bounds x effort"""
    f, lo, hi = AUTO_BUDGET[settings.run_time][stage]
    e = float(effort)
    return float(np.clip(f * t, lo * e, hi * e))


def cs_budget(t, size=1.0):
    """the cross-section pass's automatic budget: 0.5 t within 15-120 s x the job's size factor (the fused area per
    layer matters in a roomy box too: no need factor)"""
    return float(np.clip(0.5 * t, 15.0 * size, 120.0 * size))


def run_target(settings, effort=1.0):
    """s: the relaxed searches run only while the job stays below this (RUN_TARGET, whatever the effort)"""
    return RUN_TARGET[settings.run_time]


def pack(templates, settings: Settings, out, mesh_in_step="tessellated", preview=True, log=print, progress=None, cancel=None,
         formats=("step", "3mf", "png"), frames=None):
    """the packing job (_pack). The kernel spectra the job leaves in this process's cache (kspec_cache) are dropped
    when the last pack() running in the process ends: an idle app holds none"""
    with _KSPEC_LOCK:
        _KSPEC_USERS[0] += 1
    try:
        return _pack(templates, settings, out, mesh_in_step, preview, log, progress, cancel, formats, frames)
    finally:
        with _KSPEC_LOCK:
            _KSPEC_USERS[0] -= 1
            last = _KSPEC_USERS[0] == 0
        if last and _KSPEC:
            _KSPEC[0].clear()


def _pack(templates, settings: Settings, out, mesh_in_step="tessellated", preview=True, log=print, progress=None, cancel=None,
          formats=("step", "3mf", "png"), frames=None):
    # learned multipliers: knapsack_learn.learned_weights is the one source (use_learned off -> none, auto -> the
    # activated model, on -> the newest); a value carried in by the settings (a replayed job file) is never used
    lw = None
    if settings.use_learned != "off":
        try:
            import knapsack_learn
            lw = knapsack_learn.learned_weights(settings)
        except Exception as ex:
            log(f"knapsack: learned weights not loaded ({type(ex).__name__}: {ex}) - rule book weights")
    settings.learned_weights = lw or None
    if settings.learned_weights:
        log(f"knapsack: learned weight multipliers v{settings.learned_weights.get('version')} in use "
            f"(orientation {settings.learned_weights.get('orient') or {}}, build {settings.learned_weights.get('build') or {}})")
    relax_now = {}                                         # the relaxed search in progress (for the UI)
    if progress is not None:
        _progress = progress

        def progress(d):
            _progress(dict(d, relaxed=dict(relax_now)) if relax_now else d)
    pk = Packer(settings, log, progress, cancel)
    ks0 = (pk.kspec.hits, pk.kspec.misses)               # the process's kernel spectra: this job's hits / misses
    n_req = sum(t.qty for t in templates)
    log(f"knapsack: box {tuple(settings.box)} mm, gap {settings.gap} mm, walls {settings.wall_xy}/{settings.wall_z}/"
        f"{settings.wall_top} mm (side/floor/ceiling), {n_req} parts, quality {settings.quality:.2f} ({settings.priority_text()}), "
        f"{settings.material} {settings.print_profile}, run time {settings.run_time}, "
        f"floor {settings.floor_mode}, voxel {pk.pitch:.2f} mm, cross-section optimizer {'on' if settings.cross_section else 'off'}")
    seen = {}
    for t in templates:                                       # unique names (STEP assembly, reports)
        base = t.name
        if base in seen:
            seen[base] += 1
            t.name = f"{base}_{seen[base]}"
            while t.name in seen:
                seen[base] += 1; t.name = f"{base}_{seen[base]}"
        seen.setdefault(t.name, 1)
    for c in getattr(settings, "clamped", None) or []:
        log(f"knapsack: {c}: no gap below {GAP_MIN:g} mm (C-GAP, K13)")
    if float(settings.gap) < GAP_MIN:                       # Settings not made by from_dict
        log(f"knapsack: gap {settings.gap:g} mm -> {GAP_MIN:g} mm: no gap below {GAP_MIN:g} mm (C-GAP, K13)")
    for t in templates:
        t.pts = None; t.kernels = {}; t.profiles = {}; t.orients = None; t.ext = {}   # settings may have changed
        t.loose_idx, t.loose_mult, t.leftover_idx = None, {}, None
        reclassify(t, settings)
        g_req = (t.rules or {}).get("gap")
        if g_req and float(g_req) < GAP_MIN:
            log(f"knapsack: {t.name}: part gap {float(g_req):g} mm -> {GAP_MIN:g} mm: no gap below {GAP_MIN:g} mm (C-GAP, K13)")
        log(f"  {t.name:28s} x{t.qty:<3d} {t.info['dims']} mm  classes: {', '.join(t.info['classes']) or '-'}  "
            f"gap {pk.part_gap(t):g} mm  {part_grouping(t, settings)}")
    t0 = time.time()
    fr = FrameEmitter(frames, log) if frames else None
    timed = settings.optimizer_time <= 0 and not settings.optimizer_evals     # auto budgets, time mode

    def tail_s(t):
        """time mode: what the stages after the searches get (compaction, cross-section, level merge) + RUN_SLACK"""
        tl = auto_budget("compaction", t, settings, E) + cs_budget(t, E_size) + RUN_SLACK
        if any(ctx.part(u)["grouped"] for u in work):
            tl += float(np.clip(0.5 * t, 3.0, 15.0))
        return tl

    def fit_target(b, after):
        """time mode: a stage's automatic budget b within what the run-time target leaves it (after: the budgets of
        the stages that follow it), at least a quarter of b - a big job ends near RUN_TARGET instead of far past it"""
        if not timed:
            return b
        return float(min(b, max(0.25 * b, t0 + run_target(settings, E) - after - time.time())))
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
                if fr:
                    fr.cage = cage
    # ---- orientation candidates of every part (once; shared with every later stage and process)
    to = time.time()
    for k, t in enumerate(work):
        if cancel and cancel():
            raise Cancelled()
        if progress:
            progress(dict(stage="orienting", index=k, total=len(work), part=t.name))
        pk.prepare(t)
    pk.timing["orientations"] = time.time() - to
    # ---- scarcity (P-FLOOR): how much the build height matters for this job
    if progress:
        progress(dict(stage="scarcity", index=0, total=1, part="compact pre-pack"))
    ts = time.time()
    ctx, scar = scarcity(work, settings, log, cancel)
    n_copies = sum(int(t.qty) for t in work)
    ctx.effort = (1.0, 1.0, 1.0) if settings.optimizer_evals else \
        job_effort(n_copies, 1.0 if settings.floor_mode == "always" else ctx.sc)
    pk.ctx = ctx
    pk.timing["scarcity"] = time.time() - ts
    E_size, E_need, E = ctx.effort
    if settings.optimizer_time <= 0 and not settings.optimizer_evals:
        log(f"  effort {E:.2f} ({n_copies} copies: size {E_size:.2f}; scarcity: need {E_need:.2f}) - the automatic "
            f"budgets scale with it")
    stages = []

    def map_solution(bs):
        """the optimizer's best solution (its info best_solution: genes as rotation matrices) in the orientation lists
        as they are now - a relaxed step has re-oriented some parts: (order, forced genes, strategy, policy) per
        position and the solution (seq, genes, strategy, policy) for the optimizer's init; None if it does not belong
        to this job. A gene takes the index of its rotation (a Z spin: its candidate); one that is no longer a locked
        candidate takes the part's best locked one - a relaxed orientation stays the decoder's fallback (D5)."""
        import knapsack_optimizer as po
        tmpl = [ti for ti, t in enumerate(work) for _ in range(t.qty)]
        if list(bs.get("tmpl") or []) != tmpl or sorted(bs["seq"]) != list(range(len(tmpl))) or \
                len(bs["R"]) != len(tmpl) or not 0 <= int(bs["strat"]) < len(po.STRATEGIES):
            return None
        genes = []
        for c, R in enumerate(bs["R"]):
            t = work[tmpl[c]]
            n = t.n_free or len(t.orients)
            d = np.abs(np.asarray(t.orients) - np.asarray(R)).max(axis=(1, 2))
            g = int(np.argmin(d))
            if g >= n and t.spin_base:
                g = t.spin_base.get(g, g)
            if d.min() > 1e-6 or g >= n or not in_lock(t, g):
                g = min((i for i in range(n) if in_lock(t, i)), default=0,
                        key=lambda i: float(t.penalty[i]) if t.penalty is not None else 0.0)
            genes.append(g)
        seq, strat, pol = list(bs["seq"]), int(bs["strat"]), list(bs["pol"])
        return ([tmpl[c] for c in seq], [genes[c] for c in seq], strat, [pol[c] for c in seq],
                (seq, genes, strat, pol), bs.get("t_decode"))

    def search(scale=1.0, tag="", init=None, t_ref=None, seed=None, deadline=None, share=1):
        """greedy placement (one run, or the v2 restarts when the optimizer is off) and the global optimizer.
        A relaxed step continues the search before it: init (map_solution of its best solution) is decoded at full
        resolution instead of a new greedy run - a copy that fits in no locked orientation takes the decoder's
        relaxed fallback there - and starts chain 0 of the optimizer, which runs with its own seed. t_ref: the
        greedy time the budgets scale with (the first search's); deadline (time mode: the run-time target less the
        later stages): the optimizer ends by then, and it gets 1 / share of the time to it if that is more than its
        scaled budget (share: this step and the relaxed steps after it); the finish reserve is the measured decode
        time."""
        # ---- greedy placement (one run), or the v2 restarts when the optimizer is off; a relaxed step: the decode
        t_run = time.time()
        if init is not None:
            orders = [init[0]]
        else:
            orders = make_orders(work, settings, 1 if settings.optimize else settings.attempts)
        live = dict(placed=0, height_mm=0.0)

        def on_place(p):                                          # live frames; J is only known for whole layouts
            live.update(placed=live["placed"] + 1, height_mm=round(max(live["height_mm"], float(p.hi[2])), 1))
            fr.place("placing", [p], dict(J=None, **live))
        if settings.optimize or len(orders) == 1:
            pk.estimate_s = estimate_time(pk, work, settings, orders[:1], 1, optimizer_s=0.0)
            if settings.optimize:                                 # the optimizer's budget (auto: about the greedy run)
                pk.estimate_s = estimate_time(pk, work, settings, orders[:1], 1, optimizer_s=settings.optimizer_time
                                              if settings.optimizer_time > 0 else auto_budget("optimizer", pk.estimate_s, settings, E),
                                              effort=ctx.effort)
            if progress:
                progress(dict(stage="placing", index=0, total=len(orders[0]), done=0, total_all=len(orders[0]),
                              estimate_s=pk.estimate_s, part=""))
            pk.total_all = len(orders[0])
            # a relaxed step in time mode decodes by its deadline (OutOfTime: the step is given up, the layout kept)
            if init is not None:
                import knapsack_optimizer as po
                o0, forced0, st0, pol0 = init[:4]
                results = [pk.run(work, o0, forced=forced0, exact=True, strategy=po.STRATEGIES[st0], policy=pol0,
                                  on_place=on_place if fr else None, deadline=deadline)]
            else:
                results = [pk.run(work, orders[0], seed=0, on_place=on_place if fr else None,
                                  deadline=deadline if tag else None)]
        else:
            results = run_attempts(pk, work, settings, orders, log, progress, cancel)
        pk.timing["placement_wall"] = time.time() - t_run
        best = None
        for a, (placed, unplaced) in enumerate(results):
            J, _ = objective(placed, unplaced, ctx)
            top = max((float(p.hi[2]) for p in placed), default=0.0)
            pen = float(np.mean([p.template.penalty[p.orient_index] for p in placed])) if placed else 0.0
            log(f"  {'previous best' if init is not None else f'attempt {a+1}'}: {len(placed)}/{len(orders[a])} placed, "
                f"used height {top:.1f} mm, mean HP penalty {pen:.2f}, J {J:.2f}")
            nu = sum(ctx.part(t)["count"] for t, _ in unplaced)      # fitting first (L0), then J
            if best is None or (nu, J) < (best[4], best[0]):
                best = (J, placed, unplaced, a, nu)
        J_greedy, placed, unplaced, _, _ = best
        stages.append(dict(stage=("previous best" if init is not None else "greedy") + tag, J=round(J_greedy, 3)))
        t_pack = time.time() - t_run
        if fr:
            fr.layout("placing", placed, best_info(placed, unplaced, ctx, J_greedy), force=True)
        # ---- global optimizer (parallel tempering over order, orientations and strategy)
        opt_res = None
        seed = settings.seed if seed is None else seed
        if settings.optimize and sum(len(o) for o in orders[:1]) > 1:
            tg = time.time()
            budget = scale * (settings.optimizer_time if settings.optimizer_time > 0
                              else auto_budget("optimizer", t_pack if t_ref is None else t_ref, settings, E))
            if deadline is not None:                              # time mode: what the run-time target leaves
                left_s = deadline - time.time()
                budget = max(10.0, min(left_s, max(budget, left_s / share)))
            elif init is None and not tag:                        # the first search: the later stages keep theirs
                budget = fit_target(budget, tail_s(t_pack))
            # the finish: a full-resolution decode with forced orientations - about the greedy run without its
            # orientation ranking; a relaxed step measured one (its decode above, and the previous search's longest)
            t_full = max(t_pack, init[5] or 0.0) if init is not None else max(0.0, t_pack - pk.timing.get("coarse", 0.0))
            try:
                import knapsack_optimizer as po
                # evaluation mode: the budget scales the evaluations as well (a relaxed search: 0.4 x)
                evals = max(1, int(round(scale * settings.optimizer_evals))) if settings.optimizer_evals else 0
                placed, unplaced, opt_res = po.optimize(pk, work, ctx, orders[0], placed, unplaced, budget, log=log,
                                                        progress=progress, cancel=cancel, frames=fr, seed=seed,
                                                        evals=evals, t_full=t_full,
                                                        init=init[4] if init is not None else None)
                if isinstance(opt_res.get("provenance"), dict):  # PROVENANCE: the search it ran in
                    opt_res["provenance"]["search"] = tag.strip()[1:-1] if tag else "first"
            except Cancelled:
                raise
            except Exception as ex:                               # the greedy layout is complete and exact-checked: keep it
                import traceback
                err = f"{type(ex).__name__}: {ex}"
                log(f"  optimizer failed ({err}) - the greedy layout is kept")
                for line in traceback.format_exc(limit=-3).rstrip().splitlines():
                    log(f"    {line}")
                opt_res = dict(method="none", error=err, chains=0, processes=0, evaluations=0, rounds=0,
                               runtime_s=round(time.time() - tg, 1), J_greedy=round(J_greedy, 3), J_optimizer=round(J_greedy, 3),
                               J_final=round(J_greedy, 3), improved=False, moves_accepted={}, budget_s=round(budget, 1),
                               seed=seed, stopped_by="error", trace_coarse=[],
                               trace=[[0.0, round(J_greedy, 3), round(max((float(p.hi[2]) for p in placed), default=0.0), 1),
                                       sum(ctx.part(p.template)["count"] for p in placed)]])
            pk.timing["optimizer"] = time.time() - tg
            stages.append(dict(stage="optimizer" + tag, J=round(opt_res["J_optimizer"], 3)))
        return placed, unplaced, J_greedy, opt_res, t_pack, orders, results

    placed, unplaced, J_greedy, opt_res, t_pack, orders, results = search()
    t_full0 = max(0.0, t_pack - pk.timing.get("coarse", 0.0))   # the first search's estimate of a full decode
    # the locked search (every copy within its part's lock): the copies it left over per part (summary
    # relaxed_search). A relaxed search gives a relaxed orientation only to a copy that fits in no locked one at its
    # turn (Packer.run), so a part relaxed in the first step has no more copies above the lock than it left over
    # unless a relaxed copy took the room of a later one (ORI-lock compares them)
    locked_unplaced = {t.name: sum(1 for u, _ in unplaced if u is t) for t in work}
    relax_steps = []
    # ---- relaxed orientations (L0 before O-*): copies that fit in no orientation the quality filter allows. Step 1:
    # the parts with unplaced copies get the tolerance RELAX_STEPS[0]; step 2 (copies still left over): every part
    # gets RELAX_STEPS[1]. Each step continues the search before it: that search's best solution (the layout kept so
    # far), its genes re-indexed to the new orientation lists, is decoded at full resolution - only a copy that fits
    # in no locked orientation at its turn takes a relaxed one there (D5) - and starts the optimizer (chain 0) with
    # 0.4 x the optimizer budget and its own seed (seed + 1000 x step). Without such a solution (optimizer off) the
    # step runs the greedy again. A step runs only while the job stays within RUN_TARGET; in time mode the steps
    # share the time to the deadline that leaves the later stages their budgets (each at least its 0.4 x, the last
    # one the rest), since fitting a copy comes first (L0). Its layout is kept when it places more copies. The later
    # stages keep the budgets of the first search (t_pack).
    # With an evaluation budget (optimizer_evals) the wall clock decides nothing here: every step runs, with 0.4 x
    # the evaluations and no time-derived cap, so the same seed gives the same searches on any machine and load.
    # a part that fits the empty box in no candidate orientation is never placed by a relaxed search
    no_fit = {id(t) for t in work if t.orients and not any(pk._fits(t, R) for R in t.orients)}
    for step, delta in enumerate(RELAX_STEPS if settings.relax_orientation else ()):
        if not unplaced:
            break
        if all(id(t) in no_fit for t, _ in unplaced):
            log(f"  {len(unplaced)} copies did not fit: {', '.join(sorted({t.name for t, _ in unplaced}))} fit the empty box "
                f"in no candidate orientation - no relaxed search")
            break
        pool = [t for t, _ in unplaced if id(t) not in no_fit] if step == 0 else work
        tight = [t for t in {id(t): t for t in pool}.values() if t.reserve]
        if not tight:
            continue
        # run-time target: the later stages keep their budgets (compaction, cross-section, level merge: tail); the
        # step's start is one full-resolution decode (the previous search's longest), a relaxed greedy run instead
        # takes up to ~2.5x the first one
        tail = tail_s(t_pack)
        left = run_target(settings, E) - (time.time() - t0) - tail
        bs = (opt_res or {}).get("best_solution")
        if timed and left < ((bs.get("t_decode") or t_full0) if bs else 2.5 * t_pack) + 10:
            log(f"  {len(unplaced)} copies did not fit - no time left for a relaxed search (run time {settings.run_time})")
            break
        J_a = objective(placed, unplaced, ctx)[0]
        prev = {id(t): orient_state(t) for t in tight}
        for t in tight:
            pk.reorient(t, max(orient_delta(part_quality(t, settings)), delta))
        # a part whose reserve is beyond this tolerance gains no orientation: no search for it at this step
        same = [t for t in tight if all(in_lock(t, i) for i in range(t.n_free))]
        for t in same:
            orient_state(t, prev[id(t)])
        tight = [t for t in tight if t not in same]
        if not tight:
            continue
        log(f"  {len(unplaced)} copies did not fit - searching again with orientation tolerance {delta:g} for "
            f"{', '.join(t.name for t in tight)}")
        relax_now.update(step=step + 1, steps=len(RELAX_STEPS), delta=delta, copies=len(unplaced),
                         parts=[t.name for t in tight])
        init = map_solution(bs) if bs else None
        seed = settings.seed + 1000 * (step + 1)
        try:
            res_b = search(0.4, f" (relaxed {delta:g})", init=init, t_ref=t_pack if init is not None else None, seed=seed,
                           deadline=t0 + run_target(settings, E) - tail if timed else None,
                           share=len(RELAX_STEPS) - step)
        except OutOfTime:
            relax_now.clear()
            for t in tight:
                orient_state(t, prev[id(t)])
            relax_steps.append(dict(step=step + 1, delta=delta, parts=[t.name for t in tight], kept=False,
                                    start="previous best" if init is not None else "greedy", seed=None,
                                    unplaced_before=len(unplaced), unplaced_after=len(unplaced), relaxed_copies={},
                                    stopped_by="time"))
            log(f"  relaxed search {step + 1}: its decode did not end by the run-time target ({settings.run_time}) - "
                f"layout kept")
            break
        relax_now.clear()
        J_b = objective(res_b[0], res_b[1], ctx)[0]
        n_un = lambda un: sum(ctx.part(t)["count"] for t, _ in un)
        # the relaxed search exists to fit copies: its layout is kept if it places more of them (fitting every part
        # comes first, L0 - J1 charges each relaxed copy, so J may rise by its units)
        keep = n_un(res_b[1]) < n_un(unplaced)
        relax_steps.append(dict(step=step + 1, delta=delta, parts=[t.name for t in tight], kept=bool(keep),
                                start="previous best" if init is not None else "greedy",
                                seed=seed if res_b[3] is not None else None,      # the optimizer's (None: no optimizer)
                                unplaced_before=len(unplaced), unplaced_after=len(res_b[1]),
                                relaxed_copies={t.name: sum(1 for p in res_b[0] if p.template is t
                                                            and not in_lock(t, p.orient_index)) for t in tight}))
        if keep:
            placed, unplaced, J_greedy, opt_res, _, orders, results = res_b
            log(f"  relaxed orientations kept: J {J_a:.2f} -> {J_b:.2f}, {len(placed)} placed")
        else:
            for t in tight:
                orient_state(t, prev[id(t)])
            log(f"  relaxed orientations place no more copies ({len(res_b[1])} vs {len(unplaced)} left over, J {J_b:.2f} "
                f"vs {J_a:.2f}) - layout kept")
    if opt_res:
        opt_res.pop("best_solution", None)                  # engine-internal (rotation matrices), not for the summary
    # ---- large neighbourhood search: ruin & recreate compaction judged by J
    comp_res = None
    if settings.compact and placed and (len(placed) > 1 or unplaced):
        tcm = time.time()
        budget = settings.compact_time if settings.compact_time and settings.compact_time > 0 else \
            fit_target(auto_budget("compaction", t_pack, settings, E), tail_s(t_pack) - auto_budget("compaction", t_pack, settings, E))
        log(f"  compaction (large neighbourhood search, budget {budget:.0f} s) ...")
        on_move = (lambda pl: fr.layout("compaction", pl, best_info(pl, fc.unplaced, ctx))) if fr else None
        fc = FloorCompactor(pk, work, placed, unplaced, log, progress, cancel, seed=settings.seed, ctx=ctx, on_move=on_move)
        # the refill of left-over copies ends with the budget too, except with an evaluation budget (reproducible)
        comp_res = fc.run(budget, refill_budget=not settings.optimizer_evals)
        placed, unplaced = fc.placed, fc.unplaced
        log(f"  compaction: build height {comp_res['height_before_mm']:.1f} -> {comp_res['height_after_mm']:.1f} mm, "
            f"{comp_res['placed_before']} -> {comp_res['placed_after']} placed, J {comp_res['score_before']} -> {comp_res['score_after']}, "
            f"moves {comp_res['moves']} ({comp_res['tried']} tried) in {comp_res['runtime_s']} s")
        pk.timing["compaction"] = time.time() - tcm
        stages.append(dict(stage="compaction", J=round(objective(placed, unplaced, ctx)[0], 3)))
    # ---- grouped families: two under-filled levels re-placed jointly on one layer (one level fewer, U-GROUP)
    merge = None
    if placed and any(ctx.part(t)["grouped"] for t in work):
        tmg = time.time()
        # half the packing time, 3-15 s; at least MERGE_FLOOR for a family of 3+ copies (a merge re-places more than
        # two copies jointly: the testbench's 12 grouped pin blocks need 4.3 s on a loaded machine, more than 3 s)
        big = max((sum(1 for p in placed if p.template is t) for t in work if ctx.part(t)["grouped"]), default=0)
        budget = float(np.clip(0.5 * t_pack, MERGE_FLOOR if big >= 3 else 3.0, 15.0))
        merge = merge_levels(pk, placed, unplaced, ctx, log, cancel, budget=budget)
        pk.timing["merge"] = time.time() - tmg
        if merge["families"]:
            log(f"  level merge: {merge['merges']} merges, {merge['moves']} grouped copies re-placed "
                f"({merge['tried']} joint placements tried) in {merge['runtime_s']} s, budget {budget:.0f} s")
        if merge["merges"]:
            stages.append(dict(stage="level merge", J=round(objective(placed, unplaced, ctx)[0], 3)))
    # ---- grouped families: copies a few mm off a fuller level of their family onto it (one plane per level)
    if placed and any(ctx.part(t)["grouped"] for t in work):
        snap = snap_levels(pk, placed, unplaced, ctx, log, cancel)
        if snap["moves"]:
            log(f"  level snap: {snap['moves']} grouped copies moved onto their family's level")
            stages.append(dict(stage="level snap", J=round(objective(placed, unplaced, ctx)[0], 3)))
    # ---- every floor mode: the free parts settled down and slid towards the side walls, a move kept only when J does
    # not rise (slide_pass); before the leftover refill, which uses the room this leaves on top
    slide = None
    if SLIDE and placed:
        tsl = time.time()
        on_move = (lambda pl: fr.layout("settle", pl, best_info(pl, unplaced, ctx))) if fr else None
        slide = slide_pass(pk, placed, unplaced, ctx, log, cancel,
                           deadline=None if settings.optimizer_evals else tsl + float(np.clip(0.1 * t_pack, 2.0, 10.0)),
                           on_move=on_move)
        pk.timing["slide"] = time.time() - tsl
        if slide["moves"]:
            stages.append(dict(stage="slide", J=round(objective(placed, unplaced, ctx)[0], 3)))
            log(f"  slide: {slide['moves']} parts moved ({slide['slides']} sideways), lowered by {slide['lowered_mm']:.1f} "
                f"mm in total, {slide['refused']} refused, in {slide['runtime_s']} s")
    # ---- leftover copies: their rejected orientations (t.reserve) appended after the others (placed copies keep
    # their index), one refill on top of the finished layout; a copy placed this way counts as relaxed
    if unplaced and placed and settings.relax_orientation:
        extra = {}
        for t in {id(t): t for t, _ in unplaced}.values():
            if t.reserve:
                n0 = len(t.orients)
                for R, p_, tm in t.reserve:
                    t.orients.append(R); t.terms.append(tm); t.penalty = np.r_[t.penalty, p_]
                extra[id(t)] = (t, list(range(n0, len(t.orients))))
                # by index (the audit's leftover check): loosened orientations may be appended after them later
                t.leftover_idx = set(getattr(t, "leftover_idx", None) or ()) | set(range(n0, len(t.orients)))
        if extra:
            fc = FloorCompactor(pk, work, placed, unplaced, log, progress, cancel, seed=settings.seed, ctx=ctx)
            fc.extra = {k: v[1] for k, v in extra.items()}
            n0 = len(fc.placed)
            # one compaction budget at most (each copy that finds no place searches every orientation), except with an
            # evaluation budget (reproducible)
            b_l = settings.compact_time if settings.compact_time and settings.compact_time > 0 else \
                fit_target(auto_budget("compaction", t_pack, settings, E), cs_budget(t_pack, E_size) + RUN_SLACK)
            tl = time.time()
            fc.refill(None if settings.optimizer_evals else tl + b_l)
            pk.timing["leftover"] = time.time() - tl
            if len(fc.placed) > n0:
                placed, unplaced = fc.placed, fc.unplaced
                log(f"  leftover copies: {len(placed) - n0} more placed in a rejected orientation")
                stages.append(dict(stage="leftover", J=round(objective(placed, unplaced, ctx)[0], 3)))
    # ---- make room (L0, USER 2026-12-03: not placing all parts is the absolute last resort): copies still left over
    # take the place of a few placed parts, which are put back around them; its own budget, past the run-time target
    room = None
    fc = FloorCompactor(pk, work, placed, unplaced, log, progress, cancel, seed=settings.seed + 77, ctx=ctx) \
        if unplaced and placed else None
    if fc is not None and fc.room_left():
        # every orientation it has beyond the lock: the relaxed and rejected ones only with relax_orientation on
        # (_reinsert's tiers), its loosened ones with loosening on
        fc.extra = {id(t): [i for i in range(t.n_free or 0, len(t.orients)) if not in_lock(t, i)]
                    for t in {id(t): t for t, _ in unplaced}.values() if t.orients}
        tr = time.time()
        n_left = len(fc.room_left())
        b_r = None if settings.optimizer_evals else float(np.clip(1.5 * t_pack, ROOM_TIME[0], ROOM_TIME[1])) * n_left ** 0.5
        added, tries = fc.make_room(b_r, max_tries=ROOM_TRIES * n_left if settings.optimizer_evals else None)
        pk.timing["make_room"] = time.time() - tr
        room = dict(left_before=n_left, placed=added, tries=tries, runtime_s=round(time.time() - tr, 1),
                    budget_s=None if b_r is None else round(b_r, 1))
        log(f"  make room: {added} of {n_left} left-over copies placed by moving others ({tries} tries in "
            f"{room['runtime_s']} s)")
        if added:
            placed, unplaced = fc.placed, fc.unplaced
            stages.append(dict(stage="make room", J=round(objective(placed, unplaced, ctx)[0], 3)))
    # ---- reshape (LOOSEN, P-JUMPS): a copy that alone makes a layer above the peak limit - a big flat part on the
    # floor - stood up or tilted, the parts above it put back around it; judged by J. Before the cross-section pass,
    # which then smooths the layers around it
    reshape = None
    if placed:
        fc = FloorCompactor(pk, work, placed, unplaced, log, progress, cancel, seed=settings.seed + 91, ctx=ctx)
        if fc.reshape_candidates():
            trs = time.time()
            b_rs = None if settings.optimizer_evals else float(np.clip(0.5 * t_pack, RESHAPE_TIME[0], RESHAPE_TIME[1]))
            J_rs = objective(placed, unplaced, ctx)[0]
            kept, tries, names = fc.reshape(b_rs, max_tries=6 if settings.optimizer_evals else None)
            pk.timing["reshape"] = time.time() - trs
            reshape = dict(kept=kept, tries=tries, parts=names, runtime_s=round(time.time() - trs, 1),
                           budget_s=None if b_rs is None else round(b_rs, 1))
            log(f"  reshape: {kept} cop{'y' if kept == 1 else 'ies'} turned for the fused area ({tries} tries in "
                f"{reshape['runtime_s']} s)" + (f": {', '.join(names)}" if names else ""))
            if kept:
                placed, unplaced = fc.placed, fc.unplaced
                stages.append(dict(stage="reshape", J=round(objective(placed, unplaced, ctx)[0], 3)))
                reshape["J"] = [round(J_rs, 3), round(objective(placed, unplaced, ctx)[0], 3)]
    # ---- cross-section optimizer (P-JUMPS): jump cost only, height limit max(H0, the compact height + allowance)
    cs = None
    if placed:
        J_before = objective(placed, unplaced, ctx)[0]
        saved = _states(placed)
        opt = CrossSectionOptimizer(pk, work, placed, log, progress, cancel, ctx=ctx, unplaced=unplaced)
        A0, top0 = opt.A.copy(), float(opt.tops.max())
        cs = dict(enabled=bool(settings.cross_section), dz_mm=CS_DZ, before=None, metrics_before=None)
        t_cs = time.time()
        if settings.cross_section:
            budget = settings.cs_time if settings.cs_time and settings.cs_time > 0 else \
                fit_target(cs_budget(t_pack, E_size), RUN_SLACK)
            log(f"  cross-section optimizer (budget {budget:.0f} s, height limit {opt.Hlim:.1f} mm) ...")
            on_move = (lambda pl: fr.layout("cross-section", pl, best_info(pl, unplaced, ctx))) if fr else None
            n_lz0 = len(pk.loose_log)                    # LOOSEN ledger: the moves of a run not kept are dropped
            res = opt.run(budget, on_move=on_move)
            n_lz1 = len(pk.loose_log)
            J_after = objective(placed, unplaced, ctx)[0]
            # the same pass without J per move (v6's), from the same start, ending at the lowest J along its path: J
            # per move refuses a move that pays off only with the next ones; the lower J of the two is kept. With an
            # evaluation budget (reproducible) the second run has a budget of its own, otherwise what the first one
            # left; the summary's stopped_by is 'time' when either run was cut or the second could not start, so
            # 'converged' still means the pass gives the same layout on any machine
            left = budget if settings.optimizer_evals else budget - (time.time() - t_cs)
            stops = [res.get("stopped_by"), "time"]
            if left > 1.0:
                st_m = _states(placed)
                _restore_states(placed, saved)
                opt2 = CrossSectionOptimizer(pk, work, placed, log, progress, cancel, ctx=ctx, unplaced=unplaced,
                                             per_move=False)
                res2 = opt2.run(left, on_move=on_move)
                stops[1] = res2.get("stopped_by")
                J2 = objective(placed, unplaced, ctx)[0]
                log(f"  cross-section: J {J_before:.2f} -> {J_after:.2f} with J per move, {J2:.2f} along the pass's own path"
                    f" - {'the latter' if J2 < J_after - 1e-9 else 'the former'} kept")
                if J2 < J_after - 1e-9:
                    opt, res, J_after = opt2, res2, J2
                    del pk.loose_log[n_lz0:n_lz1]
                else:
                    _restore_states(placed, st_m)
                    del pk.loose_log[n_lz1:]
            res = dict(res, runs_stopped_by=stops, stopped_by="time" if "time" in stops else res.get("stopped_by"))
            cs.update(res, before=[round(float(x) / 100, 3) for x in A0[:opt.nz]], metrics_before=cs_metrics(A0, top0))
            if J_after > J_before + 1e-6:                     # jumps better but the whole layout worse: keep the old one
                _restore_states(placed, saved)
                del pk.loose_log[n_lz0:]
                opt.A, opt.tops = A0, np.array([float(p.hi[2]) for p in placed])
                cs.update(reverted=True, score_after=res["score_before"])
                log(f"  cross-section: J {J_before:.2f} -> {J_after:.2f} would rise - moves undone")
            stages.append(dict(stage="cross-section", J=round(min(J_before, J_after), 3)))
        pk.timing["cross_section"] = time.time() - t_cs
        top = float(opt.tops.max())
        cs.update(after=[round(float(x) / 100, 3) for x in opt.A[:opt.nz]], metrics_after=cs_metrics(opt.A, top),
                  height_limit_mm=round(opt.Hlim, 2))
        cs["after_pass"] = cs["after"]       # the pass's own result; 'after' follows the later settle moves
        mb, ma = cs["metrics_before"], cs["metrics_after"]
        if mb:
            log(f"  cross-section: largest jump {mb['max_jump_cm2']:.1f} -> {ma['max_jump_cm2']:.1f} cm², peak {mb['peak_cm2']:.1f} -> "
                f"{ma['peak_cm2']:.1f} cm², all jumps {mb['rss_jumps_cm2']:.0f} -> {ma['rss_jumps_cm2']:.0f} cm², "
                f"jump cost {cs['score_before']} -> {cs['score_after']}, {sum(cs['moves'].values())} moves in {cs['runtime_s']} s")
        else:
            log(f"  cross-section: largest jump {ma['max_jump_cm2']:.1f} cm² at {ma['critical_height_mm']:.0f} mm, "
                f"peak {ma['peak_cm2']:.1f} cm² (optimizer off)")
    stag = None                                   # v3's Z-stagger pass is gone in v4
    # ---- floor mode 'always': settle every free part onto what is below it
    settle = None
    if placed and settings.floor_mode == "always":
        tst = time.time()
        on_move = (lambda pl: fr.layout("settle", pl, best_info(pl, unplaced, ctx))) if fr else None
        settle = settle_pass(pk, placed, ctx, log, cancel, on_move)
        if settle["moves"]:
            stages.append(dict(stage="settle", J=round(objective(placed, unplaced, ctx)[0], 3)))
            log(f"  settle (floor mode always): {settle['moves']} parts lowered by {settle['lowered_mm']:.1f} mm in total")
            if cs is not None:                 # the final profile includes the settled parts
                A = build_profile(placed, ctx.nz)
                cs.update(after=[round(float(x) / 100, 3) for x in A[:ctx.nz]],
                          metrics_after=cs_metrics(A, max(float(p.hi[2]) for p in placed)), after_settle=True)
        pk.timing["settle"] = time.time() - tst
    # ---- P-NEST, the exact final check (L0): every pair of parts whose boxes overlap comes apart along a straight
    # path that keeps the pair's gap (FCL sweeps), and the layout comes apart part by part (no set locked together).
    # Every placement and move was checked pair by pair already, so nothing is expected to be trapped; if a pair is
    # (a last resort), its smaller part is left out, and of a set locked together its smallest part: a part that
    # cannot be taken out makes the layout invalid, whatever it gains
    nest = None
    if placed:
        tn = time.time()
        nest = nesting_check(placed, log)
        removed = []
        while nest["trapped"] or nest["stuck"]:
            if nest["trapped"]:
                name, why = nest["trapped"][0][0], f"cannot be taken out of {nest['trapped'][0][1]}"
            else:
                name = nest["stuck"][0]
                why = "is locked together with " + ", ".join(nest["stuck"][1:4])
            p = next(q for q in placed if q.name == name)
            placed.remove(p)
            unplaced.append((p.template, p.copy))
            removed.append(p.name)
            log(f"knapsack: {p.name} {why} - left out (P-NEST, L0)")
            nest = nesting_check(placed, log)
        nest["removed"] = removed
        pk.timing["detangle"] = time.time() - tn
        if removed:
            stages.append(dict(stage="detangle", J=round(objective(placed, unplaced, ctx)[0], 3)))
            if cs is not None:
                A = build_profile(placed, ctx.nz)
                cs.update(after=[round(float(x) / 100, 3) for x in A[:ctx.nz]],
                          metrics_after=cs_metrics(A, max((float(p.hi[2]) for p in placed), default=0.0)))
    # summary relaxed_orientation: the parts with copies in a relaxed orientation (not in_lock) in the final layout -
    # a relaxed search, a leftover refill; not every part a kept relaxed search looked at
    relaxed = {p.template.name for p in placed if p.template.source != CAGE_SRC and not in_lock(p.template, p.orient_index)
               and not is_loose(p)}
    for p in placed:            # the cage in a turn outside its lock (a fallback, Packer._cage_turns): the contents that
        if p.template.source == CAGE_SRC and not in_lock(p.template, p.orient_index):   # left their own locks
            relaxed.update(cage_turn_cost(p.template, p.R, settings)[1])
    relaxed = sorted(relaxed)
    # ... and per such copy its turn (strict D5, the audit's ORI-lock): where it took the relaxed orientation, how many
    # of the part's locked candidates its search tried, and whether it and every copy placed before it are still
    # where they were then (so the final layout shows the room it had); None: no record of a locked search
    lo_now = {p.name: np.asarray(p.lo, float) for p in placed}
    same_lo = lambda n, lo: n in lo_now and float(np.abs(lo_now[n] - lo).max()) < 1e-6
    turns = {p.name: None if p.turn is None else dict(
        stage=p.turn["stage"], locked_tried=p.turn["locked_tried"], locked_n=p.turn["locked_n"],
        unmoved=bool(same_lo(p.name, p.turn["lo"]) and all(same_lo(n, lo) for n, lo in p.turn["before"])))
        for p in placed if p.template.source != CAGE_SRC and not in_lock(p.template, p.orient_index) and not is_loose(p)}
    J_final, J_terms, J_det = objective(placed, unplaced, ctx, detail=True)
    J_tiers = dict(J0=round(J_det["U"], 3), J1=round(J_det["J1"], 3), Js=round(J_det["Js"], 3), r=round(J_det["r"], 3),
                   soft_cap=SOFT_CAP, slope=round(J_det["slope"], 6),
                   J1_terms={k: round(v, 3) for k, v in J_det["J1_terms"].items()})
    # the terms uncompressed and without learned multipliers: what a learning record stores (retraining never fits
    # its own output); terms (the contributions to J) are compressed by the soft cap. With a model, J1_raw is the J1
    # of those terms (the relaxed copies' units with rule-book penalties): sum(terms_raw) = J0 + J1_raw + r
    J_raw = dict(J_det["raw"])
    if settings.learned_weights:
        d_rb = objective(placed, unplaced, ctx, learned=False, detail=True)[2]
        J_raw, J_tiers["J1_raw"] = d_rb["raw"], round(d_rb["J1"], 3)
    groups = groups_summary(placed, ctx)
    jumps = jumps_summary(build_profile(placed, ctx.nz), ctx.L1, **ctx.jt_kw) if placed else None
    if opt_res is not None:
        opt_res["J_final"] = round(J_final, 3)
    optimizer = opt_res or dict(method="restarts" if not settings.optimize else "none", chains=len(orders),
                                evaluations=len(results), runtime_s=0.0, J_greedy=round(J_greedy, 3), J_final=round(J_final, 3),
                                trace=[[round(t_pack, 2), round(J_greedy, 3), round(max((float(p.hi[2]) for p in placed), default=0.0), 1),
                                        len(placed)]])
    out_templates = list(templates)
    if cage:
        comp, cage_t, sub = cage
        placed = expand_cage(placed, comp, cage_t, sub)
        if any(t is comp for t, c in unplaced):
            log("knapsack: the small-parts cage did not fit")
            unplaced = [(t, c) for t, c in unplaced if t is not comp] + [(q.template, q.copy) for q in sub]
        out_templates.append(cage_t)
    if progress:
        progress(dict(stage="writing", index=len(placed), total=n_req))
    t_fc = time.time()
    dmin, pair, lo, hi = final_check(placed)
    pk.timing["final_check"] = time.time() - t_fc
    vol = sum(abs(p.template.mesh.volume) for p in placed)
    is_cage = lambda p: p.template.source == CAGE_SRC
    used_h = float(hi[2]) if placed else 0.0
    bx, by, bz = settings.box
    density = dict(used=vol / (bx * by * used_h) if used_h > 0 else 0.0, box=vol / (bx * by * bz))
    if cs and cs.get("after"):                                # volume per third of the box height (fused-area profile)
        A = np.array(cs["after"], float) * 100 * CS_DZ          # mm³ per slab
        zz = (np.arange(len(A)) + 0.5) * CS_DZ
        tot = A.sum() + 1e-9
        thirds = [float(A[(zz >= k * bz / 3) & (zz < (k + 1) * bz / 3)].sum()) for k in range(3)]
        density.update(thirds_share=[x / tot for x in thirds], thirds_density=[x / (bx * by * bz / 3) for x in thirds])
    colors = template_colors(out_templates)
    advice = process_advice(templates, placed, settings, density.get("used"))
    if placed and ctx.sc_h is not None and ctx.sch > ctx.sc + 1e-6 and settings.floor_mode == "auto":
        d_c = (scar or {}).get("density_compact")
        band = spread_target(settings.spread_density)
        advice.append(f"The parts fill the box sparsely: even packed as low as they go the build would hold "
                      f"{100 * float(d_c or 0):.1f} % (your target {100 * band[0]:.0f}-{100 * band[1]:.0f} %), so its height "
                      f"counted as scarce - a taller build only gets emptier (more layers, powder and time). To reach "
                      f"the target, add parts or use a lower box. [USER 2026-12-07, P-FLOOR, K34]")
    if settings.floor_mode == "always" and ctx.sc < 1.0 and placed:
        # USER 2026-12-03: "the parts were all pushed to the floor" - in a build with room, that was the setting
        advice.append(f"Floor mode 'always' kept every part as low as it goes although the build had room (scarcity "
                      f"{ctx.sc:.2f}; 1 = full): no spreading over the height, the parts settled onto what is below "
                      f"them. Floor mode 'auto' spreads a roomy build towards your density target and keeps the floor "
                      f"first for a full one. [P-FLOOR, K34]")
    summary = dict(engine=dict(version=__version__, date=__date__),          # which release packed it
                   settings=asdict(settings), requested=n_req, placed=sum(1 for p in placed if not is_cage(p)),
                   cage=(dict(parts=sum(1 for p in placed if p.template.info.get("in_cage")),
                              size_mm=[round(float(x), 1) for x in cage[1].mesh.extents])
                         if cage and any(is_cage(p) for p in placed) else None),
                   unplaced=[f"{t.name}_{c}" for t, c in unplaced],
                   min_gap_mm=float(dmin) if np.isfinite(dmin) else None, closest_pair=pair,
                   envelope_mm=[lo.tolist(), hi.tolist()] if placed else None,
                   used_height_mm=float(hi[2]) if placed else 0.0,
                   part_volume_cm3=vol / 1000, fill_ratio=vol / float(np.prod(settings.box)), density=density,
                   compaction=comp_res, merge=merge, make_room=room, reshape=reshape, relaxed_orientation=relaxed,
                   effort=dict(size=round(float(E_size), 4), need=round(float(E_need), 4), total=round(float(E), 4)),
                   loosened=loosened_summary(placed, ctx, pk, density.get("used"), templates),
                   relaxed_search=dict(locked_unplaced=locked_unplaced, steps=relax_steps, turns=turns)
                   if relax_steps or relaxed else None,
                   learned=dict(version=settings.learned_weights.get("version"), orient=settings.learned_weights.get("orient"),
                                build=settings.learned_weights.get("build")) if settings.learned_weights else None,
                   mean_hp_penalty=float(np.mean([p.template.penalty[p.orient_index] for p in placed])) if placed else None,
                   advice=advice, runtime_s=round(time.time() - t0, 1),
                   priority_text=settings.priority_text(), goal_shares=settings.shares(), cross_section=cs,
                   per_part=[dict(name=t.name, requested=t.qty, placed=sum(1 for p in placed if p.template is t))
                             for t in templates if t.qty > 0],
                   groups=groups, scarcity=scar,
                   objective=dict(J=round(J_final, 3), terms=J_terms, terms_raw=J_raw, tiers=J_tiers, stages=stages),
                   optimizer=optimizer, jumps=jumps, stagger=stag, settle=settle, slide=slide,
                   nesting=list(nest["nested"]) if nest else [],
                   nest_check=dict(enabled=bool(settings.nest_cavities), min_cavity_mm=float(settings.nest_min_cavity_mm),
                                   pairs=nest["pairs"] if nest else 0, nested=len(nest["nested"]) if nest else 0,
                                   trapped=[list(x) for x in nest["trapped"]] if nest else [],
                                   order_ok=bool(nest["order_ok"]) if nest else True,
                                   stuck=list(nest["stuck"]) if nest else [],
                                   order=list(nest["order"]) if nest else [],
                                   removed=list(nest["removed"]) if nest else [],
                                   sweeps=nest["sweeps"] if nest else 0, runtime_s=nest["runtime_s"] if nest else 0.0,
                                   placement=dict(voxel_tests=int(pk.timing.get("nest_voxel_n", 0)),
                                                  sweeps=int(pk.timing.get("nest_sweep_n", 0)),
                                                  trapped_positions=int(pk.timing.get("nest_trapped_n", 0)),
                                                  tight_searches=int(pk.timing.get("nest_tight_n", 0)),
                                                  tight_placements=int(pk.timing.get("nest_tight_placed_n", 0))),
                                   method="every pair with overlapping boxes: FCL sampled sweep along the 26 lattice "
                                          "directions and the parts' own axes, clearance = the pair's gap; then the "
                                          "layout taken apart part by part, one straight move each"),
                   conflicts_applied=conflicts_applied(placed, settings, advice),
                   templates=[dict(key=t.uid or t.name, name=t.name,
                                   color="#%02x%02x%02x" % tuple(int(round(255 * c)) for c in colors[id(t)]))
                              for t in out_templates])
    if summary["min_gap_mm"] is None:
        summary["min_gap_mm"] = float("inf")
    log(f"knapsack: {summary['placed']}/{n_req} placed | min gap {summary['min_gap_mm']:.2f} mm | used height "
        f"{summary['used_height_mm']:.0f} mm | packing density {100*density['used']:.1f} % of the used height "
        f"({100*summary['fill_ratio']:.1f} % of the box)"
        + (f" | lower third holds {100*density['thirds_share'][0]:.0f} % of the part volume" if density.get("thirds_share") else "")
        + f" | J {J_greedy:.1f} (greedy) -> {J_final:.1f}")
    if unplaced:
        log("knapsack: NOT placed: " + ", ".join(summary["unplaced"]))
        log("knapsack: fitted per part: " + ", ".join(f"{d['name']} {d['placed']}/{d['requested']}" for d in summary["per_part"]))
    if fr:
        fr.flush()
        fr.layout("final", placed, dict(J=round(J_final, 3), height_mm=round(used_h, 1), placed=summary["placed"]), force=True)
    t_out = time.time()
    files = write_outputs(placed, unplaced, out_templates, settings, out, summary, mesh_in_step, preview, log, formats)
    summary["files"] = files
    pk.timing["outputs"] = time.time() - t_out
    pk.timing.update(kspec_hit_n=pk.kspec.hits - ks0[0], kspec_miss_n=pk.kspec.misses - ks0[1])  # main process
    tm = {k: (round(v, 1) if isinstance(v, float) else v) for k, v in pk.timing.items()}
    summary["timing"] = tm
    if files.get("json"):                                 # add the timing to the written report
        try:
            jd = json.loads(Path(files["json"]).read_text()); jd["timing"] = tm
            Path(files["json"]).write_text(json.dumps(jd, indent=1, default=float))
        except Exception:
            pass
    log("knapsack: time " + ", ".join(f"{k} {v}{'' if k.endswith('_n') else ' s'}" for k, v in tm.items()))
    if settings.learn_log:                                 # learning data (separate from packing; never raises)
        try:
            import knapsack_learn
        except ImportError:                                # v7: the learning modules are not part of knapsack 7 (E4)
            log("knapsack: learning data not written (not part of knapsack 7)")
        else:
            jid = knapsack_learn.log_job(summary, placed, templates, settings, name=Path(str(out)).name, log=log)
            summary["learning_job"] = jid
    return summary, placed, unplaced
