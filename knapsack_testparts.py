"""
knapsack_testparts - parametric test parts for the testbench and the rule audit, one or more per rule class of the
rule book (knapsack_rules): exact STEP from cadquery, STL and 3MF from its tessellation (trimesh export).

    import knapsack_testparts as tp
    parts = tp.all_parts("out/parts")                 # every kind in STEP, STL and 3MF
    parts += tp.random_parts(8, seed=1, out_dir="out/parts")
    rows = tp.verify(parts)                           # expected analysis vs knapsack_rules.analyze

    python knapsack_testparts.py -o out/parts          # generate everything and print the verification

Every part carries the analysis it must get from the rule book (classes, holes, cavities, thin-wall share ...),
derived from its own dimensions and the definitions in knapsack_rules.UNDEFINED_TERMS - not from analyze() - so a
mismatch is a finding about the rule book (or about the generator). Robustness parts (open mesh, inverted normals,
multi-body, tiny, oversize, inch-scale) only have to load and pack; face-region parts carry a picked point and the
region segment_region must return.
"""
from __future__ import annotations

import argparse, json, math, random, sys, tempfile
from dataclasses import dataclass, field, asdict
from pathlib import Path

import numpy as np
import trimesh

FORMATS = ("step", "stl", "3mf")
TESS = (0.05, 0.2)                     # chordal / angular tolerance of the tessellation, as knapsack_core loads STEP
DENSE_WALL, THIN_MM = 10.0, 2.0        # rule-book defaults (Settings.dense_wall, thin_wall_mm)


@dataclass
class TestPart:
    kind: str
    name: str
    files: dict = field(default_factory=dict)      # format -> path
    expect: dict = field(default_factory=dict)     # analysis the rule book must find (see _expect)
    rules: dict = field(default_factory=dict)      # part settings the kind is meant to be packed with
    params: dict = field(default_factory=dict)
    group: str = "class"                           # class | robust | region
    note: str = ""

    def json(self):
        return asdict(self)


# =========================================================================== shapes (cadquery)
def _cq():
    import cadquery as cq
    return cq


def _box(a, b, c):
    return _cq().Workplane("XY").box(a, b, c, centered=(True, True, False))


def _cyl(d, h, at=(0, 0, 0), axis="z"):
    cq = _cq()
    w = cq.Workplane("XY").circle(d / 2).extrude(h)
    if axis == "x":
        w = w.rotate((0, 0, 0), (0, 1, 0), 90)
    elif axis == "y":
        w = w.rotate((0, 0, 0), (1, 0, 0), -90)
    return w.translate(at)


def _strokes(L, W, stroke, n=6):
    """letter-like bars on a plate (raised or recessed text stand-in): n bars of 30 % of the plate length, alternately
    along X and Y, well inside the plate edge"""
    out = []
    for k in range(n):
        x = -0.3 * L + 0.6 * L * (k % 3) / 2
        y = -0.2 * W + 0.4 * W * (k // 3)
        out.append((x, y, (0.3 * L, stroke) if k % 2 == 0 else (stroke, 0.3 * W)))
    return out


def shape_of(kind, p):
    """cadquery Workplane of a kind with parameters p"""
    cq = _cq()
    if kind in ("plate", "flat_panel", "strip_panel"):
        return _box(p["L"], p["W"], p["T"])
    if kind == "ribbed_panel":
        w = _box(p["L"], p["W"], p["T"])
        for k in range(p["ribs"]):
            y = -p["W"] / 2 + (k + 1) * p["W"] / (p["ribs"] + 1)
            w = w.union(_box(p["L"], p["rib_t"], p["rib_h"]).translate((0, y, p["T"])))
        return w
    if kind in ("rod_short", "rod_long"):
        return _cyl(p["D"], p["L"])
    if kind == "tube":
        return cq.Workplane("XY").circle(p["D"] / 2).circle(p["d"] / 2).extrude(p["H"])
    if kind == "bracket":
        L, W, T, H, d = p["L"], p["W"], p["T"], p["H"], p["hole"]
        w = _box(L, W, T).union(cq.Workplane("XY").box(T, W, H, centered=(False, True, False)).translate((L / 2 - T, 0, 0)))
        for x in (-0.3 * L, 0.0):
            w = w.cut(_cyl(d, T + 2, (x, 0, -1)))
        return w.cut(_cyl(d, T + 2, (L / 2 - T - 1, 0, 0.6 * H), axis="x"))
    if kind == "dense_block":
        return _box(p["A"], p["B"], p["C"])
    if kind == "hollow_box":
        w = p["wall"]
        return _box(p["A"], p["B"], p["C"]).cut(_box(p["A"] - 2 * w, p["B"] - 2 * w, p["C"] - 2 * w).translate((0, 0, w)))
    if kind == "thinwall_box":
        w = p["wall"]
        return _box(p["A"], p["B"], p["C"]).cut(_box(p["A"] - 2 * w, p["B"] - 2 * w, p["C"]).translate((0, 0, w)))
    if kind == "pins_block":
        w = _box(p["A"], p["B"], p["C"])
        n, s = p["n"], p["A"] / (p["n"] + 1)
        for i in range(n):
            for j in range(n):
                w = w.union(_cyl(p["pin_d"], p["pin_h"] + 0.5, (-p["A"] / 2 + (i + 1) * s, -p["B"] / 2 + (j + 1) * s, p["C"] - 0.5)))
        return w
    if kind == "cone":                       # on a short skirt and with a blunt tip: no acute rim (would count as thin)
        top = cq.Solid.makeCone(p["D"] / 2, p["tip_d"] / 2, p["H"] - p["skirt"], pnt=cq.Vector(0, 0, p["skirt"] - 0.01))
        return _cyl(p["D"], p["skirt"]).union(cq.Workplane(obj=top))
    if kind == "sphere":
        return cq.Workplane("XY").sphere(p["D"] / 2)
    if kind == "mushroom":                   # widening cap that ends in a cylindrical band (no acute rim)
        cone_h = p["cap_h"] - p["band"]
        cap = cq.Solid.makeCone(p["cap_d1"] / 2, p["cap_d2"] / 2, cone_h, pnt=cq.Vector(0, 0, p["stem_h"]))
        return (_cyl(p["stem_d"], p["stem_h"] + 0.5).union(cq.Workplane(obj=cap))
                .union(_cyl(p["cap_d2"], p["band"] + 0.01, (0, 0, p["stem_h"] + cone_h - 0.01))))
    if kind in ("relief_emboss", "relief_deboss"):
        L, W, T, dep = p["L"], p["W"], p["T"], p["depth"]
        w = _box(L, W, T)
        for x, y, (sx, sy) in _strokes(L, W, p["stroke"]):
            bar = _box(sx, sy, dep + 0.5)
            w = w.union(bar.translate((x, y, T - 0.5))) if kind == "relief_emboss" else w.cut(bar.translate((x, y, T - dep)))
        return w
    # face-region parts
    if kind == "fillet_box":
        return _box(p["A"], p["B"], p["C"]).edges().fillet(p["r"])
    if kind == "chamfer_box":
        return _box(p["A"], p["B"], p["C"]).edges().chamfer(p["c"])
    if kind == "cyl_fillet":
        return _cyl(p["D"], p["H"]).faces(">Z").edges().fillet(p["r"])
    if kind == "recess_plate":
        return _box(p["A"], p["B"], p["C"]).cut(_box(p["a"], p["b"], p["depth"] + 1).translate((0, 0, p["C"] - p["depth"])))
    if kind == "multi_body":
        return cq.Workplane(obj=cq.Compound.makeCompound([_box(30, 20, 10).val(), _box(25, 25, 15).translate((60, 0, 0)).val()]))
    raise ValueError(f"unknown kind {kind}")


# =========================================================================== kinds, default parameters, expectations
# One entry per rule class (DESIGN section 6). Default parameters sit well inside the class thresholds of the rule
# book, so the expectation does not depend on rounding; SAMPLERS draw random sizes inside the same safe ranges.
KINDS = {
    "plate":         dict(L=80.0, W=60.0, T=4.0),
    "flat_panel":    dict(L=200.0, W=150.0, T=3.0),
    "strip_panel":   dict(L=150.0, W=50.0, T=3.0),       # span 150 mm, face 75 cm2: a flat panel only by its span
    "ribbed_panel":  dict(L=160.0, W=120.0, T=3.0, ribs=4, rib_h=12.0, rib_t=3.0),
    "rod_short":     dict(D=8.0, L=150.0),      # clear of the dense limit (dense_wall 10 mm)
    "rod_long":      dict(D=12.0, L=260.0),
    "tube":          dict(D=60.0, d=48.0, H=40.0),
    "bracket":       dict(L=80.0, W=40.0, T=6.0, H=45.0, hole=8.0),
    "dense_block":   dict(A=60.0, B=50.0, C=40.0),
    "hollow_box":    dict(A=60.0, B=50.0, C=40.0, wall=4.0),
    "thinwall_box":  dict(A=60.0, B=40.0, C=30.0, wall=1.5),
    "pins_block":    dict(A=30.0, B=30.0, C=8.0, n=3, pin_d=1.5, pin_h=8.0),
    "cone":          dict(D=80.0, H=60.0, skirt=4.0, tip_d=8.0),
    "sphere":        dict(D=50.0),
    "mushroom":      dict(stem_d=12.0, stem_h=30.0, cap_d1=40.0, cap_d2=70.0, cap_h=24.0, band=8.0),
    "relief_emboss": dict(L=100.0, W=70.0, T=4.0, depth=1.0, stroke=1.5),
    "relief_deboss": dict(L=100.0, W=70.0, T=4.0, depth=1.0, stroke=1.5),
}
# the rule each kind exercises first (for the report)
KIND_RULES = {
    "plate": "O-WARP, P-LOW", "flat_panel": "O-WARP (K1), C-PARALLEL", "strip_panel": "flat panel by its span (K1)",
    "ribbed_panel": "O-RIBS",
    "rod_short": "O-LONG (K2: on its side, along Y)", "rod_long": "O-LONG, O-LONGY", "tube": "O-HOLES",
    "bracket": "O-HOLES, U-HOLES", "dense_block": "C-DENSEGAP, O-DENSE", "hollow_box": "O-HOLLOW",
    "thinwall_box": "O-THINWALL (K17)", "pins_block": "O-SMALL", "cone": "O-STAIR, O-LAST", "sphere": "control",
    "mushroom": "O-BLEED / O-FIRST (K3)", "relief_emboss": "U-FACE text_embossed (K4)",
    "relief_deboss": "U-FACE text_debossed",
}
SAMPLERS = {
    "plate":         lambda r: dict(L=r.uniform(60, 95), W=r.uniform(50, 58), T=r.uniform(3.0, 4.5)),
    "flat_panel":    lambda r: dict(L=r.uniform(160, 240), W=r.uniform(110, 150), T=r.uniform(2.5, 4.0)),
    "strip_panel":   lambda r: dict(L=r.uniform(120, 150), W=r.uniform(40, 52), T=r.uniform(2.5, 3.5)),
    "ribbed_panel":  lambda r: dict(L=r.uniform(120, 180), W=r.uniform(100, 130), T=3.0, ribs=r.choice([3, 4, 5]),
                                    rib_h=r.uniform(8, 14), rib_t=3.0),
    # rods: clear of the dense threshold (a solid rod is dense above dense_wall; its voxel core is unstable up to ~12 mm)
    "rod_short":     lambda r: dict(D=r.uniform(6, 9), L=r.uniform(120, 180)),
    "rod_long":      lambda r: dict(D=r.uniform(13, 15), L=r.uniform(220, 300)),
    "tube":          lambda r: (lambda D: dict(D=D, d=D - r.uniform(8, 14), H=r.uniform(25, 60)))(r.uniform(40, 80)),
    "bracket":       lambda r: dict(L=r.uniform(60, 100), W=r.uniform(30, 50), T=r.uniform(5, 8), H=r.uniform(35, 60),
                                    hole=r.uniform(6, 10)),
    "dense_block":   lambda r: dict(A=r.uniform(40, 80), B=r.uniform(40, 70), C=r.uniform(35, 60)),
    "hollow_box":    lambda r: dict(A=r.uniform(50, 80), B=r.uniform(40, 60), C=r.uniform(30, 50), wall=r.uniform(3, 5)),
    "thinwall_box":  lambda r: dict(A=r.uniform(40, 80), B=r.uniform(30, 50), C=r.uniform(20, 40), wall=r.uniform(1.2, 1.6)),
    # block below dense_wall by more than the voxel pitch (a 9.9 mm slab already measures dense)
    "pins_block":    lambda r: dict(A=30.0, B=30.0, C=r.uniform(6, 9), n=3, pin_d=r.uniform(1.2, 1.6), pin_h=8.0),
    "cone":          lambda r: dict(D=r.uniform(50, 90), H=r.uniform(40, 70), skirt=4.0, tip_d=8.0),
    "sphere":        lambda r: dict(D=r.uniform(35, 70)),
    "mushroom":      lambda r: dict(stem_d=12.0, stem_h=r.uniform(20, 40), cap_d1=40.0, cap_d2=r.uniform(60, 80), cap_h=24.0,
                                    band=8.0),
    "relief_emboss": lambda r: dict(L=r.uniform(80, 110), W=r.uniform(55, 75), T=4.0, depth=1.0, stroke=1.5),
    "relief_deboss": lambda r: dict(L=r.uniform(80, 110), W=r.uniform(55, 75), T=4.0, depth=1.0, stroke=1.5),
}


DENSE_WALL = 10.0                # mm, the rule book's default dense_wall (UNDEFINED_TERMS 'dense part')


def _expect(kind, p):
    """analysis the rule book must find, from the part's own dimensions and the definitions the rule book documents
    (UNDEFINED_TERMS) read against the guides, not from its code: flat & thin = middle / smallest >= 10, thin & long =
    longest / middle >= 10, flat panel = flat & thin with span >= 100 mm or a planar face >= 80 cm2 - the span is the
    longest in-plane dimension (knapsack class, no rule of its own), dense = >= half of the material inside walls thicker than
    dense_wall (10 mm; a solid rod's wall is its diameter), thin walls = >= 5 % of the surface on walls thinner than
    thin_wall_mm."""
    e = dict(classes=[], holes=(0, 0), cavities=0, watertight=True, thin_share=(0.0, 0.02))
    if kind in ("plate", "flat_panel", "strip_panel", "relief_emboss", "relief_deboss"):
        h = p["T"] + (p.get("depth", 0) if kind == "relief_emboss" else 0)
        a, b = sorted((p["L"], p["W"]), reverse=True)
        cls = []
        if a / b < 10 and b / h >= 10:
            cls.append("plate")
            if a >= 100 or a * b >= 8000:                    # span = the longest in-plane dimension
                cls.append("flat_panel")
        e.update(classes=cls, thin_share=(0.0, 0.045) if kind == "relief_emboss" else (0.0, 0.02))
    elif kind == "ribbed_panel":
        e.update(classes=["ribbed"])
    elif kind in ("rod_short", "rod_long"):
        e.update(classes=(["long_thin"] if p["L"] / p["D"] >= 10 else []) + ["cylindrical"]
                 + (["dense"] if p["D"] > DENSE_WALL else []))
    elif kind == "tube":
        e.update(classes=["cylindrical"], holes=(1, 2))
    elif kind == "bracket":
        e.update(holes=(3, 6))
    elif kind in ("dense_block", "cone", "sphere", "mushroom"):
        e.update(classes=["dense"])
    elif kind == "hollow_box":
        e.update(classes=["hollow"], cavities=1)
    elif kind == "thinwall_box":
        e.update(classes=["thin_walls"], thin_share=(0.6, 1.0))
    elif kind == "pins_block":
        A, C, n, d, h = p["A"], p["C"], p["n"], p["pin_d"], p["pin_h"]
        lat = n * n * math.pi * d * h
        tot = 2 * A * A + 4 * A * C + lat
        share = lat / tot
        e.update(classes=["thin_walls"] if share >= 0.06 else [], thin_share=(0.6 * share, min(1.0, 1.4 * share + 0.01)))
    order = ("long_thin", "plate", "flat_panel", "cylindrical", "dense", "hollow", "ribbed", "thin_walls")
    e["classes"] = [c for c in order if c in e["classes"]]
    e["holes"] = list(e["holes"]); e["thin_share"] = [round(x, 3) for x in e["thin_share"]]
    return e


def _rules_of(kind, p):
    """part settings that make the kind exercise its rule (face roles in part coordinates)"""
    if kind == "relief_emboss":
        return dict(faces=[dict(role="text_embossed", point=[0.45 * p["L"], 0.45 * p["W"], p["T"]], normal=[0, 0, 1])])
    if kind == "relief_deboss":
        return dict(faces=[dict(role="text_debossed", point=[0.45 * p["L"], 0.45 * p["W"], p["T"]], normal=[0, 0, 1])])
    if kind == "bracket":
        return dict(holes_critical=True)
    if kind == "flat_panel":
        return dict(faces=[dict(role="cosmetic", point=[0.0, 0.0, 0.0], normal=[0, 0, -1])])
    return {}


# =========================================================================== writing files
def mesh_of(shape):
    """trimesh of a cadquery Workplane / Shape, tessellated like knapsack_core loads STEP"""
    s = shape.val() if hasattr(shape, "val") else shape
    if hasattr(shape, "vals") and len(shape.vals()) > 1:
        s = _cq().Compound.makeCompound(shape.vals())
    v, t = s.tessellate(*TESS)
    # validate: OCC leaves degenerate triangles at cone tips and sphere poles (the mesh would not be watertight)
    return trimesh.Trimesh(np.array([q.toTuple() for q in v], float), np.array(t, int), process=True, validate=True)


def _rotated(shape, euler_deg):
    """the shape rotated by intrinsic x, y, z Euler angles about the origin (random parts are not axis aligned)"""
    for ax, a in zip(((1, 0, 0), (0, 1, 0), (0, 0, 1)), euler_deg):
        if abs(a) > 1e-9:
            shape = shape.rotate((0, 0, 0), ax, float(a))
    return shape


def write_shape(shape, folder, name, formats=FORMATS, mesh=None):
    """STEP from the exact shape, STL / 3MF from its tessellation (or from mesh, if given)"""
    folder = Path(folder); folder.mkdir(parents=True, exist_ok=True)
    files = {}
    if "step" in formats and shape is not None:
        p = folder / f"{name}.step"
        _cq().exporters.export(shape, str(p), exportType="STEP")
        files["step"] = str(p)
    m = mesh if mesh is not None else (mesh_of(shape) if ({"stl", "3mf"} & set(formats)) else None)
    if "stl" in formats:
        p = folder / f"{name}.stl"; m.export(str(p)); files["stl"] = str(p)
    if "3mf" in formats:
        p = folder / f"{name}.3mf"; m.export(str(p), file_type="3mf"); files["3mf"] = str(p)
    return files


def make(kind, out_dir, formats=FORMATS, name=None, euler=None, **params):
    """one class part: files in out_dir, expected analysis and suggested part rules"""
    p = dict(KINDS[kind], **params)
    sh = shape_of(kind, p)
    if euler is not None:
        sh = _rotated(sh, euler)
    name = name or kind
    tp = TestPart(kind, name, write_shape(sh, out_dir, name, formats), _expect(kind, p), _rules_of(kind, p),
                  dict(p, euler=list(euler) if euler is not None else None), "class", KIND_RULES.get(kind, ""))
    if euler is not None and tp.rules.get("faces"):          # face roles are given in the file's coordinates
        from scipy.spatial.transform import Rotation as Rot
        Rm = Rot.from_euler("xyz", euler, degrees=True).as_matrix()          # = successive rotations about X, Y, Z
        tp.rules = dict(tp.rules, faces=[dict(f, point=(Rm @ np.array(f["point"])).round(4).tolist(),
                                              normal=(Rm @ np.array(f["normal"], float)).round(6).tolist())
                                         for f in tp.rules["faces"]])
    return tp


def all_parts(out_dir, formats=FORMATS, kinds=None):
    """every class kind with its default parameters"""
    return [make(k, out_dir, formats) for k in (kinds or KINDS)]


def random_parts(n, seed, out_dir=None, formats=FORMATS):
    """n parts of random kinds, sizes, orientations in the file and formats (one format per part, drawn from
    formats). Sizes stay inside the ranges where the expected classes are stable (SAMPLERS)."""
    out_dir = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="knapsack_parts_"))
    r = random.Random(seed)
    out = []
    kinds = sorted(KINDS)
    for k in range(n):
        kind = r.choice(kinds)
        p = {key: (round(v, 2) if isinstance(v, float) else v) for key, v in SAMPLERS[kind](r).items()}
        euler = [round(r.uniform(-180, 180), 1) for _ in range(3)]
        fmt = r.choice(list(formats))
        out.append(make(kind, out_dir, (fmt,), name=f"rnd{seed}_{k:02d}_{kind}", euler=euler, **p))
    return out


# =========================================================================== robustness and face-region parts
def robust_parts(out_dir):
    """files that must load (or fail with a clear message) and pack without a crash"""
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    T = trimesh.creation
    out = []

    def add(name, mesh, note, expect=None, shape=None, formats=("stl",)):
        files = write_shape(shape, out_dir, name, formats, mesh)
        out.append(TestPart(name, name, files, expect or {}, {}, {}, "robust", note))
    b = T.box((40, 30, 20))
    add("robust_open_mesh", trimesh.Trimesh(b.vertices, b.faces[2:], process=False), "box with two triangles missing",
        dict(watertight=False))
    inv = T.box((40, 30, 20)); inv.invert()
    add("robust_inverted", inv, "closed box, every normal inverted (negative volume)", dict(watertight=True))
    two = trimesh.util.concatenate([T.box((30, 20, 10)), T.box((25, 25, 15)).apply_translation((60, 0, 0))])
    add("robust_multibody", two, "two separate closed bodies in one STL", dict(watertight=True))
    add("robust_multibody_step", None, "two solids in one STEP (split into two parts)", dict(templates=2),
        shape=shape_of("multi_body", {}), formats=("step",))
    add("robust_tiny", T.box((2, 2, 2)), "2 mm cube: below the voxel size, goes into the small-parts cage")
    # longer than the space diagonal of the 5600's usable volume (360 x 264 x 360 mm: 573 mm), so no orientation fits;
    # a 500 mm bar would fit diagonally
    add("robust_oversize", T.box((700, 40, 40)), "700 mm: longer than the usable space diagonal of the 380 x 284 x 380 mm "
        "box (573 mm), fits in no orientation")
    br = mesh_of(shape_of("bracket", KINDS["bracket"])); br.apply_scale(1 / 25.4)
    add("robust_inch_scale", br, "bracket exported in inches (25.4x too small when read as mm)")
    return out


# =========================================================================== P-NEST: three frames linked as a set
def frame_ring(L=120.0, S=50.0, T=6.0, w=6.0):
    """a closed (watertight) rectangular frame centred at the origin: L along X, S along Y, T thick along Z, bars w
    wide"""
    a, b = L / 2.0, S / 2.0
    ai, bi = a - w, b - w
    ring = [(-a, -b), (a, -b), (a, b), (-a, b)] + [(-ai, -bi), (ai, -bi), (ai, bi), (-ai, bi)]
    V = np.array([(x, y, z) for z in (-T / 2.0, T / 2.0) for (x, y) in ring], float)
    F = []
    for k in range(4):                     # 0-3 outer bottom, 4-7 inner bottom, 8-11 outer top, 12-15 inner top
        n = (k + 1) % 4
        o0, o1, i0, i1 = k, n, 4 + k, 4 + n
        F += [(o0, i1, o1), (o0, i0, i1), (8 + o0, 8 + o1, 8 + i1), (8 + o0, 8 + i1, 8 + i0),
              (o0, o1, 8 + o1), (o0, 8 + o1, 8 + o0), (i0, 8 + i1, i1), (i0, 8 + i0, 8 + i1)]
    m = trimesh.Trimesh(V, np.array(F), process=True)
    trimesh.repair.fix_normals(m)
    return m


# the rotations of the three frames (columns: where the frame's X, Y, Z go): A long X / thin Z, B long Y / thin X,
# C long Z / thin Y - at one centre they hang together like Borromean rings: no two linked, the three linked
BORROMEAN_R = dict(fA=np.eye(3),
                   fB=np.array([[0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]),
                   fC=np.array([[0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]]))


REGION_PARTS = {
    # kind: params, picked point / normal, expected region: area range (mm2) and the largest allowed normal spread
    "fillet_box":   (dict(A=60.0, B=40.0, C=30.0, r=6.0), [0, 0, 30], [0, 0, 1],
                     "smooth blend: top face plus the fillet bands within 70 deg; no side faces"),
    "chamfer_box":  (dict(A=60.0, B=40.0, C=30.0, c=3.0), [0, 0, 30], [0, 0, 1],
                     "45 deg chamfers are sharp edges: exactly the top face"),
    "sphere":       (dict(D=50.0), [0, 0, 25], [0, 0, 1],
                     "smooth everywhere: limited to the 70 deg cap, not the whole part"),
    "cyl_fillet":   (dict(D=40.0, H=30.0, r=5.0), [0, 0, 30], [0, 0, 1],
                     "cylinder with a filleted rim: top disc plus the fillet up to 70 deg"),
    "recess_plate": (dict(A=80.0, B=60.0, C=10.0, a=40.0, b=30.0, depth=4.0), [0, 0, 6], [0, 0, 1],
                     "pocket floor bounded by sharp walls: exactly the pocket floor"),
}


def region_expect(kind, p, crease=25.0, drift=70.0):
    """(area range mm2, max angle of any region face to the seed normal, deg)"""
    if kind == "fillet_box":
        A, B, r = p["A"], p["B"], p["r"]
        top = (A - 2 * r) * (B - 2 * r)
        band = 2 * ((A - 2 * r) + (B - 2 * r)) * r * math.radians(drift)       # cylindrical fillet strips to 70 deg
        corners = 4 * 0.25 * 2 * math.pi * r * r * (1 - math.cos(math.radians(drift)))
        return (top + 0.8 * band, top + 1.1 * band + 1.2 * corners), drift + 1
    if kind == "chamfer_box":
        A, B, c = p["A"], p["B"], p["c"]
        a = (A - 2 * c) * (B - 2 * c)
        return (0.99 * a, 1.01 * a), 1.0
    if kind == "sphere":
        R = p["D"] / 2
        a = 2 * math.pi * R * R * (1 - math.cos(math.radians(drift)))
        return (0.9 * a, 1.1 * a), drift + 1
    if kind == "cyl_fillet":
        R, r = p["D"] / 2, p["r"]
        top = math.pi * (R - r) ** 2
        phi = math.radians(drift)
        band = 2 * math.pi * r * ((R - r) * phi + r * (1 - math.cos(phi)))     # torus band of the fillet to 70 deg
        return (top + 0.8 * band, top + 1.15 * band), drift + 1
    if kind == "recess_plate":
        a = p["a"] * p["b"]
        return (0.99 * a, 1.01 * a), 1.0
    raise ValueError(kind)


def region_parts(out_dir):
    out = []
    for kind, (p, point, normal, note) in REGION_PARTS.items():
        sh = shape_of(kind, p)
        files = write_shape(sh, out_dir, f"region_{kind}", ("step", "stl"))
        (lo, hi), spread = region_expect(kind, p)
        out.append(TestPart(kind, f"region_{kind}", files, dict(area_mm2=[round(lo, 1), round(hi, 1)], max_angle_deg=spread,
                                                                point=point, normal=normal), {}, p, "region", note))
    return out


# =========================================================================== issue-map parts (knapsack_rules.issue_map)
# A class part in a known orientation (Euler xyz deg applied to the part as generated) and the face-level problems
# the issue map must colour (want) and must not colour (never). Settings select the material.
ISSUE_CASES = {
    "plate_flat":          ("plate", (0, 0, 0), {}, ("capil",), ("stair", "tiger"), "flat plate: horizontal top"),
    "plate_tilt10":        ("plate", (10, 0, 0), {}, ("stair",), ("capil",),
                            "10 deg tilt: inside the stair band (25 deg up / 15 deg down, PA12 Balanced)"),
    "plate_tilt30":        ("plate", (30, 0, 0), {}, (), ("stair", "capil"), "30 deg tilt: above both stair limits"),
    "bracket_xhole":       ("bracket", (0, 0, 0), {}, ("hole",), (), "the upright's hole axis lies along X"),
    "bracket_upright":     ("bracket", (0, 90, 0), {}, ("hole",), (), "base on its side: the two base holes horizontal"),
    "thinwall_vertical":   ("thinwall_box", (0, 0, 0), {}, ("thinwall",), (), "1.5 mm walls standing vertical"),
    "thinwall_tilt30":     ("thinwall_box", (30, 0, 0), {}, ("thinwall", "smallup"), (),
                            "tilted 30 deg about X: the long walls lean, thin faces point up"),
    "plate_y_pa12w":       ("plate", (90, 0, 0), dict(material="PA12W"), ("tiger",), (), "big faces facing +-Y in PA12W"),
    "plate_y_pa12":        ("plate", (90, 0, 0), dict(material="PA12"), (), ("tiger",), "tiger stripes only for PA12S / PA12W"),
    "panel_cosmetic_up":   ("flat_panel", (180, 0, 0), {}, ("face",), (), "picked cosmetic face turned up"),
    "panel_cosmetic_down": ("flat_panel", (0, 0, 0), {}, (), ("face",), "picked cosmetic face down, exactly flat"),
    "deboss_down":         ("relief_deboss", (180, 0, 0), {}, ("face",), (), "debossed text must face up: turned down"),
    "emboss_up":           ("relief_emboss", (0, 0, 0), {}, ("face",), (),
                            "embossed text up: wrong for HP56 p7-8 Fig 4 (K4 resolved: face down)"),
    "emboss_down":         ("relief_emboss", (180, 0, 0), {}, (), ("face",), "embossed text face down, exactly flat (K4)"),
    "plate_tpu":           ("plate", (0, 0, 0), dict(material="TPU"), ("capil",), ("tiger",),
                            "TPU: the flat top shows capillarity like PA12 (no TPU-specific face problem; K31)"),
    "mushroom":            ("mushroom", (0, 0, 0), {}, ("bleed",), (), "flat underside of the cap above the stem"),
    "mushroom_flipped":    ("mushroom", (180, 0, 0), {}, (), ("bleed",), "cap down: the bulk at the bottom"),
}


def issue_parts(out_dir, formats=("step", "stl")):
    """the issue-map cases as TestParts (group 'issue'); expect = euler, settings, want, never"""
    out = []
    made = {}
    for name, (kind, euler, st, want, never, note) in ISSUE_CASES.items():
        if kind not in made:
            made[kind] = make(kind, out_dir, formats, name=f"issue_{kind}")
        base = made[kind]
        out.append(TestPart(kind, f"issue_{name}", dict(base.files), dict(euler=list(euler), settings=dict(st), want=list(want),
                                                                           never=list(never)),
                            dict(base.rules), dict(base.params), "issue", note))
    return out


def check_issue_part(tp, fmt, template=None):
    """issue map of an issue-map part in its case orientation: rows dict(part, kind, format, check, status, value,
    expected, note) - wanted / unwanted problems and the consistency with hp_penalty (knapsack_audit)"""
    import knapsack_rules as pr
    import knapsack_audit as pa
    from scipy.spatial.transform import Rotation as Rot
    if template is None:
        import knapsack_core as pc
        template = pc.load_file(tp.files[fmt], 1, "solid", dict(tp.rules))[0]
    settings = pa._settings_ns(tp.expect["settings"])
    pr.reclassify(template, settings)
    R = Rot.from_euler("xyz", tp.expect["euler"], degrees=True).as_matrix()
    prio = pr.part_weights(template, settings)
    im = pr.issue_map(template, R, settings, prio)
    share = {d["key"]: d["share"] for d in im["issues"]}
    nf = {d["key"]: d["faces"] for d in im["issues"]}
    got = ", ".join(f"{k} {100 * v:.1f} %" for k, v in share.items() if nf[k]) or "none"
    miss = [k for k in tp.expect["want"] if not nf[k]]
    extra = [k for k in tp.expect["never"] if nf[k]]
    rows = [dict(part=tp.name, kind=tp.kind, format=fmt, check="issue_map", status="FAIL" if miss or extra else "PASS",
                 value=got, expected=f"{' + '.join(tp.expect['want']) or '-'}; never {' / '.join(tp.expect['never']) or '-'}",
                 note=tp.note + (f"; missing {', '.join(miss)}" if miss else "") + (f"; unexpected {', '.join(extra)}" if extra else ""))]
    terms = pr.hp_penalty(template, R, prio)[1]
    bad = pa.issue_consistency(template, R, prio, im, terms)
    rows.append(dict(part=tp.name, kind=tp.kind, format=fmt, check="issue_vs_penalty", status="FAIL" if bad else "PASS",
                     value="; ".join(f"{k}: {why}" for k, why in bad) or "consistent",
                     expected="coloured faces <=> penalty term > 0 (knapsack_audit.ISSUE_TERMS)",
                     note="rule book: issue_map and hp_penalty disagree" if bad else ""))
    return rows


# =========================================================================== verification against the rule book
# Mismatches found by this module (run 2026-10-17): the expectation stays (it follows the rule book's own
# definitions); the note names the cause, so the testbench report shows the diagnosis next to the FAIL.
# (kind, check): why the check fails until the owner of knapsack_rules decides (status stays FAIL)
KNOWN_FINDINGS = {
}


def verify(parts, settings=None, log=None):
    """load every file of the class parts with knapsack_core.load_file and compare knapsack_rules.analyze with the
    expectation. Returns rows dict(part, kind, format, check, status, value, expected, note)."""
    import knapsack_core as pc
    rows = []
    for tp in parts:
        if tp.group != "class":
            continue
        for fmt, path in tp.files.items():
            try:
                ts = pc.load_file(path, 1, "solid", dict(tp.rules))
            except Exception as ex:
                rows.append(dict(part=tp.name, kind=tp.kind, format=fmt, check="load", status="ERROR", value=f"{type(ex).__name__}: {ex}",
                                 expected="loads", note=""))
                continue
            if len(ts) != 1:
                rows.append(dict(part=tp.name, kind=tp.kind, format=fmt, check="bodies", status="FAIL", value=f"{len(ts)} templates",
                                 expected="1", note=""))
                continue
            t = ts[0]
            if settings is not None:
                from knapsack_rules import reclassify
                reclassify(t, settings)
            rows += compare(tp, fmt, t.info)
            if log:
                log(f"  {tp.name}.{fmt}: classes {t.info.get('classes')} holes {t.info.get('holes')}")
    return rows


def compare(tp, fmt, info):
    """rows comparing one analysis (t.info) with tp.expect"""
    e, out = tp.expect, []

    def row(check, ok, value, expected, note=""):
        if not ok and (tp.kind, check) in KNOWN_FINDINGS:
            note = KNOWN_FINDINGS[(tp.kind, check)]
        out.append(dict(part=tp.name, kind=tp.kind, format=fmt, check=check, status="PASS" if ok else "FAIL",
                        value=str(value), expected=str(expected), note=note))
    got = list(info.get("classes") or [])
    row("classes", set(got) == set(e["classes"]), got or "-", e["classes"] or "-")
    h = int(info.get("holes") or 0)
    row("holes", e["holes"][0] <= h <= e["holes"][1], h, f"{e['holes'][0]}..{e['holes'][1]}")
    row("cavities", int(info.get("cavities") or 0) == e["cavities"], info.get("cavities"), e["cavities"])
    row("watertight", bool(info.get("watertight")) == e["watertight"], info.get("watertight"), e["watertight"])
    ts = float(info.get("thin_share") or 0.0)
    row("thin_share", e["thin_share"][0] - 1e-9 <= ts <= e["thin_share"][1] + 1e-9, ts, f"{e['thin_share'][0]}..{e['thin_share'][1]}")
    return out


def check_region(tp, mesh=None):
    """segment_region on a face-region part from its picked point: (status, value, note)"""
    import knapsack_rules as pr
    m = mesh if mesh is not None else trimesh.load(tp.files.get("stl") or next(iter(tp.files.values())), force="mesh")
    sf = pr.seed_face(m, tp.expect["point"], tp.expect["normal"])
    f = pr.segment_region(m, sf)
    inf = pr.region_info(m, f)
    lo, hi = tp.expect["area_mm2"]
    nn = m.face_normals[sf]                              # segment_region limits the drift from the seed triangle
    spread = float(np.degrees(np.arccos(np.clip(m.face_normals[f] @ nn, -1, 1))).max()) if len(f) else 0.0
    share = inf["area_mm2"] / float(m.area)
    ok = lo <= inf["area_mm2"] <= hi and spread <= tp.expect["max_angle_deg"] and share < 0.6
    return ("PASS" if ok else "FAIL",
            f"{inf['faces']} faces, {inf['area_mm2']:.0f} mm2 ({100 * share:.0f} % of the part), max {spread:.0f} deg from the seed",
            f"{lo:.0f}..{hi:.0f} mm2, <= {tp.expect['max_angle_deg']:.0f} deg, < 60 % of the part")


# =========================================================================== command line
def main(argv=None):
    ap = argparse.ArgumentParser(description="generate the knapsack test parts and verify the rule-book analysis")
    ap.add_argument("-o", "--out", default="testparts_out")
    ap.add_argument("--random", type=int, default=0, help="also N random parts")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--formats", default=",".join(FORMATS))
    a = ap.parse_args(argv)
    out = Path(a.out)
    fm = tuple(f for f in a.formats.split(",") if f)
    parts = all_parts(out / "class", fm) + (random_parts(a.random, a.seed, out / "random", fm) if a.random else [])
    rows = verify(parts)
    regions = region_parts(out / "region")
    for tp in regions:
        st, val, exp = check_region(tp)
        rows.append(dict(part=tp.name, kind=tp.kind, format="stl", check="region", status=st, value=val, expected=exp, note=tp.note))
    issues = issue_parts(out / "issue")
    for tp in issues:
        for fmt in tp.files:
            try:
                rows += check_issue_part(tp, fmt)
            except Exception as ex:
                rows.append(dict(part=tp.name, kind=tp.kind, format=fmt, check="issue_map", status="ERROR",
                                 value=f"{type(ex).__name__}: {ex}", expected="runs", note=""))
    robust = robust_parts(out / "robust")
    (out / "parts.json").write_text(json.dumps([tp.json() for tp in parts + regions + issues + robust], indent=1))
    bad = [r for r in rows if r["status"] != "PASS"]
    for r in rows:
        if r["status"] != "PASS" or r["check"] in ("classes", "region", "issue_map"):
            print(f"{r['status']:5s} {r['part']:28s} {r['format']:4s} {r['check']:10s} got {r['value']}  expected {r['expected']}")
    print(f"{len(rows)} checks, {len(bad)} not PASS; files in {out}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
