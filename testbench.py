#!/usr/bin/env python3
"""
packbox testbench - checks finished packing jobs against the HP MJF "tips & tricks" rules, 1:1 per rule.

    python testbench.py PARTS_DIR                    # standard profile, all STEP/STL/3MF in the folder
    python testbench.py PARTS_DIR --profile quick    # fast smoke test
    python testbench.py --synthetic                  # built-in rule parts (no files needed)
    python testbench.py PARTS_DIR --synthetic --profile full -o tb_out

Only finished jobs are analysed: "single" jobs contain one part, "holistic" jobs contain all parts.
Optional PARTS_DIR/parts.csv sets quantities and part settings:
    file,qty,goal,critical,holes_critical,quality,gap,cosmetic
    bracket.step,4,accuracy,1,1,,,
    cover.stl,2,look,,,,,0 0 1          (cosmetic = face normal in part coordinates, several separated by ;)

Output (folder -o): report.html (open in a browser), results.csv (one row per check), jobs.csv, results.json and
the packed files of every job. Statuses: PASS, WARN (rule not met but allowed by the settings), FAIL (bug or hard
rule violated), AMBIG (the guide does not decide clearly), INFO (measured value), ERROR (exception).
"""
from __future__ import annotations

import argparse, csv, html, json, math, os, sys, time, traceback
from pathlib import Path

import numpy as np
import trimesh

sys.path.insert(0, str(Path(__file__).parent))
import packbox_core as pc

RULES = {
    "INV-count":    ("every requested part is placed or reported", "-"),
    "INV-box":      ("parts inside the box and the wall clearances", "-"),
    "INV-gap":      ("every pair at least max(gap_i, gap_j) apart (exact mesh distance)", "-"),
    "INV-files":    ("STEP / 3MF written; 3MF contains every placed part", "-"),
    "MESH-holes":   ("a part given as STEP and as mesh: same holes and classes from both", "5, 13"),
    "R01-borders":  ("avoid the borders; critical parts nearer the centre", "5, 10, 12, 20"),
    "R02-stair":    ("no surfaces 0-20 deg to horizontal (stair-stepping)", "6, 8, 15, 21"),
    "R03-cosmetic": ("cosmetic faces upside down", "6, 14"),
    "R04-last":     ("small last area to fuse, else rotate > 20 deg (flowchart)", "5, 6, 19"),
    "R05-capill":   ("small top surface area (capillarity)", "12, 15, 18"),
    "R06-dense":    ("dense parts >= dense gap apart, small first area", "5, 6, 7, 20"),
    "R07-long":     ("thin & long: <= 200 mm vertical, > 200 mm horizontal, low in the bucket", "5, 11"),
    "R08-warpage":  ("plates / honeycombs with minimum height (accuracy)", "12, 16"),
    "R09-holes":    ("holes / small features in the XY plane, cylinders vertical", "5, 13"),
    "R10-fused":    ("fused area: optimizer never worse, largest jump reported", "10"),
    "R11-mech":     ("mechanical: short build, low packing density", "9"),
    "R12-process":  ("one print mode / cooling per job: conflicts reported", "4, 9, 11"),
    "R13-diag":     ("diagonal finish: big planar faces 30-60 deg to the base plate (look & feel, shop rule)", "12"),
    "FLOOR":        ("floor first: no part could sit lower; lower-third share and packing density", "-"),
    "ORI-optimal":  ("orientation within the quality tolerance of the HP optimum", "-"),
    "INV-spin":     ("HP penalty does not change when the part spins about Z", "-"),
    "AMB":          ("ambiguity: different orientations with (nearly) equal HP cost", "-"),
}
PROFILES = {
    #           single-part jobs: goals x qualities          holistic jobs: list of setting overrides
    "quick":    (["balanced", "accuracy"], [1.0],
                 [dict(), dict(priority="accuracy", quality=1.0, grouping="grouped")]),
    "standard": (["balanced", "look", "accuracy", "mechanical"], [0.5, 1.0],
                 [dict(priority=p) for p in ("balanced", "look", "accuracy", "mechanical")]
                 + [dict(quality=0.0), dict(quality=1.0), dict(grouping="grouped"), dict(cross_section=False),
                    dict(search="exact")]),
    "full":     (["balanced", "look", "accuracy", "mechanical"], [0.0, 0.5, 1.0],
                 [dict(priority=p, quality=q, grouping=g, cross_section=c)
                  for p in ("balanced", "look", "accuracy", "mechanical") for q in (0.0, 0.5, 1.0)
                  for g in ("mixed", "grouped") for c in (True, False)]),
}
TOL = 1e-3


def axis_angle_to_z(R, v):
    v = np.asarray(v, float); v = v / np.linalg.norm(v)
    return float(np.degrees(np.arccos(min(1.0, abs((R @ v)[2])))))


# =========================================================================== synthetic rule parts
def synthetic_parts(folder: Path):
    """one or two parts per rule; written as STL (plus manifest rows)"""
    folder.mkdir(parents=True, exist_ok=True)
    T = trimesh.creation
    def rot(m, axis, deg):
        m = m.copy(); m.apply_transform(trimesh.transformations.rotation_matrix(math.radians(deg), axis)); return m
    parts = {
        "rod_150_d10.stl": rot(T.cylinder(5, 150, sections=48), [0, 1, 0], 90),            # R07 vertical
        "rod_260_d12.stl": rot(T.cylinder(6, 260, sections=48), [0, 1, 0], 90),            # R07 horizontal
        "plate_150x100x3.stl": T.box((150, 100, 3)),                                      # R08, R04, R05
        "strip_300x30x3.stl": T.box((300, 30, 3)),                                        # R07 + plate
        "tube_d60_h40.stl": T.annulus(20, 30, 40, sections=96),                           # R09 cylinder
        "dense_block_60.stl": T.box((60, 60, 60)),                                        # R06
        "dense_cyl_d70_h50.stl": T.cylinder(35, 50, sections=96),                         # R06 + R09
        "tetrahedron_80.stl": trimesh.Trimesh([[0, 0, 0], [80, 0, 0], [40, 69.3, 0], [40, 23.1, 65.3]],
                                              [[0, 2, 1], [0, 1, 3], [1, 2, 3], [0, 3, 2]]),   # R10 staircase
        "cone_d80_h60.stl": T.cone(40, 60, sections=96),                                  # R02 / R04
        "wedge_cosmetic.stl": trimesh.Trimesh([[0, 0, 0], [80, 0, 0], [80, 50, 0], [0, 50, 0], [0, 0, 25], [0, 50, 25]],
                                              [[0, 2, 1], [0, 3, 2], [0, 1, 4], [3, 5, 2], [1, 2, 5], [1, 5, 4], [0, 4, 5], [0, 5, 3]]),  # R03
        "thin_wall_120x2x60.stl": T.box((120, 2, 60)),                                    # plate standing?
        "sphere_d50.stl": T.icosphere(4, 25),                                             # no rule (control)
        "oversize_500.stl": T.box((500, 40, 40)),                                         # robustness: does not fit
        "tiny_2mm.stl": T.box((2, 2, 2)),                                                 # robustness: below voxel size
        "open_mesh_box.stl": None,                                                        # robustness: not watertight
    }
    ob = T.box((40, 30, 20)); ob = trimesh.Trimesh(ob.vertices, ob.faces[2:], process=False)
    parts["open_mesh_box.stl"] = ob
    wedge = parts["wedge_cosmetic.stl"]; wedge.fix_normals()
    for name, m in parts.items():
        if name != "open_mesh_box.stl":
            m.fix_normals()
        m.export(folder / name)
    # the slanted face of the wedge is the cosmetic surface
    wn = wedge.face_normals[np.argmax(wedge.face_normals[:, 0] + wedge.face_normals[:, 2])]
    manifest = [dict(file="tetrahedron_80.stl", qty=4), dict(file="rod_150_d10.stl", qty=2),
                dict(file="tube_d60_h40.stl", qty=2), dict(file="dense_block_60.stl", qty=2),
                dict(file="wedge_cosmetic.stl", qty=1, goal="look", cosmetic=" ".join(f"{x:.5f}" for x in wn)),
                dict(file="plate_150x100x3.stl", qty=1, goal="accuracy", critical=1)]
    return manifest


# =========================================================================== loading
def read_manifest(folder: Path):
    f = folder / "parts.csv"
    if not f.exists():
        return {}
    rows = {}
    with open(f, newline="") as fh:
        for r in csv.DictReader(fh):
            if r.get("file"):
                rows[r["file"].strip()] = r
    return rows


def rules_from_row(r):
    rules = {}
    if not r:
        return rules
    if (r.get("goal") or "").strip() in list(pc.EMPHASIS_PRESETS):
        rules["priority"] = r["goal"].strip()
    if str(r.get("critical", "")).strip() in ("1", "true", "yes", "x"):
        rules["critical"] = True
    if str(r.get("holes_critical", "")).strip() in ("1", "true", "yes", "x"):
        rules["holes_critical"] = True
    if str(r.get("quality", "")).strip():
        rules["quality"] = float(r["quality"])
    if str(r.get("gap", "")).strip():
        rules["gap"] = float(r["gap"])
    if str(r.get("cosmetic", "")).strip():
        rules["cosmetic"] = [[float(x) for x in n.split()] for n in str(r["cosmetic"]).split(";") if n.strip()]
    return rules


def load_parts(folders, manifest_extra, log):
    items, results, by_stem = [], [], {}
    for folder in folders:
        man = read_manifest(folder)
        man.update({m["file"]: {k: str(v) for k, v in m.items()} for m in manifest_extra.get(str(folder), [])})
        for f in sorted(folder.iterdir()):
            if f.suffix.lower() not in pc.SUPPORTED:
                continue
            row = man.get(f.name, {})
            t0 = time.time()
            try:
                ts = pc.load_file(f, int(row.get("qty") or 1), "solid", rules_from_row(row))
                for t in ts:
                    t.qty = int(row.get("qty") or 1)
                    items.append(t)
                    by_stem.setdefault((str(folder), t.name), {})["brep" if t.info.get("brep") else "mesh"] = t
                    w = []
                    if not t.mesh.is_watertight:
                        w.append("mesh not watertight: volume / density / cross-section unreliable")
                    if t.info.get("volume_cm3") is None:
                        w.append("no volume -> 'dense' cannot be detected")
                    results.append(dict(job="load", part=t.name, rule="LOAD", status="WARN" if w else "PASS",
                                        value=f"{t.info['triangles']} tri, {t.info['dims']} mm, classes {t.info['classes'] or '-'}"
                                              f", holes {t.info['holes']}", expected="loads, analysed",
                                        note="; ".join(w) + f" ({time.time() - t0:.1f} s)"))
                log(f"  loaded {f.name}: {len(ts)} part(s) {time.time() - t0:.1f} s")
            except Exception as ex:
                results.append(dict(job="load", part=f.name, rule="LOAD", status="ERROR", value="", expected="loads",
                                    note=f"{type(ex).__name__}: {ex}"))
                log(f"  LOAD ERROR {f.name}: {ex}")
    for (_, name), d in sorted(by_stem.items()):     # STEP is exact: the mesh analysis must find the same features
        if len(d) < 2:
            continue
        b, m = d["brep"].info, d["mesh"].info
        hb, hm = b["holes"], m["holes"]
        ok = abs(hb - hm) <= max(1, round(0.1 * hb)) and set(b["classes"]) == set(m["classes"])
        results.append(dict(job="load", part=name, rule="MESH-holes", status="PASS" if ok else "WARN",
                            value=f"holes STEP {hb} / mesh {hm}; classes {b['classes'] or '-'} / {m['classes'] or '-'}",
                            expected="same holes (±10 %) and classes", note=""))
    return items, results


# =========================================================================== checks
class Checker:
    def __init__(self, job, settings, summary, placed, unplaced, templates, requested):
        self.job, self.s, self.summ, self.placed, self.unplaced = job, settings, summary, placed, unplaced
        self.templates, self.requested = templates, requested
        self.out = []

    def add(self, part, rule, status, value="", expected="", note=""):
        self.out.append(dict(job=self.job, part=part, rule=rule, status=status, value=str(value), expected=str(expected), note=note))

    # ---------------- invariants
    def invariants(self):
        s, P = self.s, self.placed
        n = sum(1 for p in P if p.template.source != "(generated cage)") + len(self.unplaced)
        self.add("-", "INV-count", "PASS" if n == self.requested else "FAIL", f"{len(P)} placed + {len(self.unplaced)} unplaced",
                 self.requested, ", ".join(self.summ.get("unplaced", [])[:6]))
        lo_lim = np.array([s.wall_xy, s.wall_xy, s.wall_z]) - TOL
        hi_lim = np.array(s.box) - np.array([s.wall_xy, s.wall_xy, s.wall_z]) + TOL
        bad = [p.name for p in P if np.any(p.lo < lo_lim) or np.any(p.hi > hi_lim)]
        self.add("-", "INV-box", "FAIL" if bad else "PASS", f"{len(bad)} outside", "0", ", ".join(bad[:6]))
        worst, viol = float("inf"), []
        for i in range(len(P)):
            for j in range(i + 1, len(P)):
                a, b = P[i], P[j]
                need = max(a.gap_req, b.gap_req)
                box_d = float(np.linalg.norm(np.maximum(np.maximum(a.lo - b.hi, b.lo - a.hi), 0)))
                d = box_d if box_d >= need + 1.0 else pc.dist(a.obj, b.obj)
                worst = min(worst, d - need)
                if d < need - TOL:
                    viol.append(f"{a.name}/{b.name} {d:.2f}<{need:g}")
        self.add("-", "INV-gap", "FAIL" if viol else "PASS",
                 f"min margin {worst:.2f} mm" if np.isfinite(worst) else "single part", ">= 0", "; ".join(viol[:5]))
        files = self.summ.get("files", {})
        need = ("3mf", "json", "csv") if P else ("json", "csv")           # nothing placed -> report only
        miss = [k for k in need if not files.get(k) or not Path(files[k]).exists() or Path(files[k]).stat().st_size == 0]
        note = ""
        if files.get("3mf") and Path(files["3mf"]).exists() and P:
            try:
                sc = trimesh.load(files["3mf"])
                ng = len(sc.graph.nodes_geometry) if hasattr(sc, "graph") else 1     # instanced: one node per copy
                if ng != len(P):
                    miss.append(f"3mf has {ng} parts")
                note = f"3mf parts {ng}"
            except Exception as ex:
                miss.append(f"3mf unreadable: {ex}")
        if P and any(p.template.shape is not None for p in P) and not files.get("step"):
            miss.append("step")
        self.add("-", "INV-files", "FAIL" if miss else "PASS", ", ".join(miss) or "ok", "all written", note)

    # ---------------- per part
    def part_rules(self):
        s, P = self.s, self.placed
        if not P:
            return
        cen = np.array(s.box[:2]) / 2
        half = np.linalg.norm(np.array(s.box[:2]) / 2)
        dxy = {p.name: float(np.linalg.norm((p.lo[:2] + p.hi[:2]) / 2 - cen) / half) for p in P}
        zlo = sorted(float(p.lo[2]) for p in P)
        crit = [p for p in P if p.template.rules.get("critical")]
        other = [p for p in P if not p.template.rules.get("critical")]
        if crit and other:
            mc, mo = np.mean([dxy[p.name] for p in crit]), np.mean([dxy[p.name] for p in other])
            self.add("critical parts", "R01-borders", "PASS" if mc <= mo + 0.05 else ("WARN" if s.quality > 0 else "INFO"),
                     f"centre distance {mc:.2f} (others {mo:.2f})", "critical nearer the centre")
        wall = min(min(float(p.lo[0]), float(p.lo[1]), s.box[0] - float(p.hi[0]), s.box[1] - float(p.hi[1])) for p in P)
        self.add("-", "R01-borders", "INFO", f"closest side-wall distance {wall:.1f} mm", f">= {s.wall_xy:g}")
        for p in P:
            if p.template.source != "(generated cage)":
                self.part(p, dxy, zlo)
        # dense pairs
        if s.dense_gap:
            dense = [p for p in P if p.template.info.get("dense")]
            for p in dense:
                d = min([pc.dist(p.obj, q.obj) for q in P if q is not p] or [float("inf")])
                self.add(p.name, "R06-dense", "PASS" if d >= s.dense_gap - TOL else "FAIL",
                         f"nearest part {d:.1f} mm" if np.isfinite(d) else "alone", f">= {s.dense_gap:g} mm")

    def part(self, p, dxy, zlo):
        t, R, s = p.template, p.R, self.s
        info = t.info
        sh = pc.part_shares(t, s)
        w = pc.part_weights(t, s)
        q = pc.part_quality(t, s)
        pen, terms = pc.hp_penalty(t, R, w)
        mode = t.rules.get("orientation", "auto")
        Rz = np.array([[math.cos(0.65), -math.sin(0.65), 0], [math.sin(0.65), math.cos(0.65), 0], [0, 0, 1]])
        pz = pc.hp_penalty(t, Rz @ R, w)[0]
        self.add(p.name, "INV-spin", "PASS" if abs(pz - pen) < 1e-6 else "FAIL", f"{pen:.4f} vs {pz:.4f} after 37° about Z", "equal")
        # orientation optimality / ambiguity against all candidates that fit the box
        Rs = [X for X in pc.candidate_orientations(t, s.orient_level) if pc.allowed_orientation(X, t.rules)] or [np.eye(3)]
        inner = np.array([s.box[0] - 2 * s.wall_xy, s.box[1] - 2 * s.wall_xy, s.box[2] - 2 * s.wall_z]) + 1e-3
        hv = t.mesh.convex_hull.vertices if len(t.mesh.vertices) > 64 else t.mesh.vertices
        cand = [(pc.hp_penalty(t, X, w), X) for X in Rs if np.all(np.ptp(hv @ X.T, axis=0) <= inner)]
        if cand and mode == "auto":
            best = min(c[0][0] for c in cand)
            tol = 3.0 * (1 - q) ** 2 + 0.08 + 0.03
            regret = pen - best
            self.add(p.name, "ORI-optimal", "PASS" if regret <= tol + 1e-9 else "FAIL", f"penalty {pen:.3f} (best {best:.3f})",
                     f"<= best + {tol:.2f} (quality {q:.2f})", "" if regret <= tol else "outside the quality filter - bug")
            # ambiguity: equal-cost orientations whose "up" direction differs
            cand.sort(key=lambda c: c[0][0])
            Rb, tb = cand[0][1], cand[0][0][1]
            up_b = Rb.T @ np.array([0, 0, 1.0])
            for (pv, tv), X in cand[1:]:
                if pv - best > 0.03:
                    break
                up = X.T @ np.array([0, 0, 1.0])
                ang = math.degrees(math.acos(min(1.0, abs(float(up @ up_b)))))
                # same term values = the same physical situation (symmetric part), not an ambiguity
                dterm = sum(abs(tv[k] - tb.get(k, 0)) * w.get(k, 1) for k in tv if k in w)
                if ang > 25 and dterm > 0.05:
                    diff = sorted(((abs(tv[k] - tb.get(k, 0)) * w.get(k, 0), k) for k in tv if k in w), reverse=True)[:3]
                    self.add(p.name, "AMB", "AMBIG", f"cost {best:.3f} vs {pv:.3f}, up-axis {ang:.0f}° apart",
                             "one clear optimum", "terms pulling apart: " + ", ".join(k for _, k in diff))
                    break
        # R13 diagonal finish (shop rule): share of the big planar faces inside the band
        if terms.get("diag") is not None and info.get("_planes") and s.diag_finish:
            st = "WARN" if terms["diag"] > 0.3 and sh["look"] >= 0.5 and mode == "auto" and q >= 0.5 else "INFO"
            self.add(p.name, "R13-diag", st, f"deviation {terms['diag']:.2f} (0 = all big faces {s.diag_min:g}-{s.diag_max:g}°)",
                     "≈ 0 for look & feel")
        # R02 stair
        self.add(p.name, "R02-stair", "WARN" if terms["stair"] > 0.05 and sh["look"] >= 0.5 else "INFO",
                 f"{100 * terms['stair']:.1f} % of the surface 2-20°", "≈ 0 for look & feel")
        # R03 cosmetic
        for n in t.rules.get("cosmetic") or []:
            nz = float((R @ (np.array(n) / np.linalg.norm(n)))[2])
            self.add(p.name, "R03-cosmetic", "PASS" if nz <= -0.7 else ("WARN" if nz < 0.2 else "FAIL"),
                     f"face normal z = {nz:.2f}", "≤ -0.7 (facing down)")
        # R04 last area / R05 capillarity
        big = terms["last"] > 0.08
        holes = info.get("holes", 0) > 0 or bool(info.get("cylindrical"))     # XY features or a cylindrical body (R09)
        if big:
            acc = sh["accuracy"] >= 0.5
            st = "WARN" if q >= 0.5 and not acc and (sh["look"] >= 0.5 or not holes) else "INFO"
            note = ("kept flat: accuracy goal, horizontal against warpage (R08, p12)" if acc else
                    "kept: XY features / cylinder vertical (flowchart NO branch, R09)" if holes and sh["look"] < 0.5 else "flowchart: rotate > 20°")
            self.add(p.name, "R04-last", st, f"last area {100 * terms['last']:.1f} %", "small", note)
        else:
            self.add(p.name, "R04-last", "PASS", f"last area {100 * terms['last']:.1f} %", "small")
        self.add(p.name, "R05-capill", "WARN" if terms["top"] > 0.15 and sh["look"] >= 0.5 else "INFO",
                 f"top area {100 * terms['top']:.1f} %", "small (look & feel)")
        if info.get("dense"):
            self.add(p.name, "R06-dense", "INFO", f"first area {100 * terms['first']:.1f} %, wall {info.get('wall_mm')} mm",
                     "small first area")
        # R07 thin & long
        if info.get("long_thin"):
            a = axis_angle_to_z(R, info["_long_axis"])
            if info["length"] <= 200:
                st = "PASS" if a <= 10 else ("FAIL" if q >= 0.99 and mode == "auto" else "WARN")
                exp = "vertical (≤ 10°)"
            else:
                st = "PASS" if a >= 80 else ("FAIL" if q >= 0.99 and mode == "auto" else "WARN")
                exp = "horizontal (≥ 80°)"
            self.add(p.name, "R07-long", st, f"long axis {a:.0f}° from vertical, length {info['length']:.0f} mm", exp)
            rank = sum(1 for z in zlo if z < float(p.lo[2]) - 1e-6) / max(1, len(zlo))
            self.add(p.name, "R07-long", "PASS" if rank <= 0.5 or float(p.lo[2]) <= s.wall_z + 5 else "WARN",
                     f"bottom at {p.lo[2]:.1f} mm (lower than {100 * (1 - rank):.0f} % of parts)", "bottom of the bucket")
        # R08 warpage (plates)
        if info.get("plate"):
            h = float(p.hi[2] - p.lo[2]); c = min(info["dims"])
            st = "PASS" if h <= 1.5 * c + 1 else ("WARN" if sh["accuracy"] >= 0.5 else "INFO")
            self.add(p.name, "R08-warpage", st, f"height {h:.1f} mm (thickness {c:.1f})",
                     "minimum height for accuracy" + ("" if sh["accuracy"] >= 0.5 else "; tilted is allowed (flowchart / capillarity)"))
        # R09 holes / cylinders
        for c in info.get("_cyl", [])[:4]:
            a = axis_angle_to_z(R, c["ax"])
            need = sh["accuracy"] >= 0.5 or t.rules.get("holes_critical")
            if info.get("long_thin") and info["length"] > 200 and not c["holes"]:
                self.add(p.name, "R09-holes", "INFO", f"cylinder axis {a:.0f}° from vertical",
                         "horizontal: R07 (> 200 mm) takes precedence"); continue
            st = "PASS" if a <= 10 else ("WARN" if need else "INFO")
            self.add(p.name, "R09-holes", st, f"{'hole' if c['holes'] else 'cylinder'} axis {a:.0f}° from vertical ({c['holes']} holes)",
                     "≤ 10° (round in XY)" if need else "vertical preferred")

    # ---------------- job level
    def job_rules(self):
        cs = self.summ.get("cross_section")
        if cs and cs.get("metrics_before"):
            mb, ma = cs["metrics_before"], cs["metrics_after"]
            worse = ma["max_jump_cm2"] > mb["max_jump_cm2"] + 1e-6 or ma["peak_cm2"] > mb["peak_cm2"] + 1e-6
            self.add("-", "R10-fused", "FAIL" if worse else "PASS",
                     f"jump {mb['max_jump_cm2']} → {ma['max_jump_cm2']} cm², peak {mb['peak_cm2']} → {ma['peak_cm2']} cm²",
                     "never worse", f"{sum(cs['moves'].values())} moves")
        elif cs:
            self.add("-", "R10-fused", "INFO", f"jump {cs['metrics_after']['max_jump_cm2']} cm² (optimizer off)", "")
        sh = self.s.shares()
        if sh["mechanical"] >= 0.5:
            self.add("-", "R11-mech", "INFO", f"height {self.summ['used_height_mm']:.0f} mm, density {100 * self.summ['fill_ratio']:.1f} %",
                     "short, low density")
        P = self.placed
        used = list({id(p.template): p.template for p in P}.values())
        shs = [pc.part_shares(t, self.s) for t in used]
        mech = any(x["mechanical"] >= 0.5 for x in shs)
        acc = any(x["accuracy"] >= 0.5 for x in shs) or any(t.rules.get("critical") or t.rules.get("holes_critical") for t in used)
        warp = any(t.info.get("long_thin") or t.info.get("plate") for t in used)
        adv = " ".join(self.summ.get("advice", []))
        if mech and acc:
            self.add("-", "R12-process", "PASS" if "CONFLICT print mode" in adv else "FAIL", "mechanical + accurate parts",
                     "print-mode conflict reported")
        if mech and warp:
            self.add("-", "R12-process", "PASS" if "CONFLICT cooling" in adv else "FAIL", "mechanical + warpage-prone parts",
                     "cooling conflict reported")
        if warp and not mech:
            self.add("-", "R12-process", "PASS" if "slow cooling" in adv else "FAIL", "warpage-prone parts", "slow-cooling advice")
        # floor first: density, lower third, and whether a part could drop lower (a gap the packer missed)
        dn = self.summ.get("density") or {}
        if dn:
            self.add("-", "FLOOR", "INFO", f"density {100 * dn['used']:.1f} % of the used height ({100 * dn['box']:.1f} % of the box)"
                     + (f", lower third {100 * dn['thirds_share'][0]:.0f} % of the part volume" if dn.get("thirds_share") else ""), "")
        if self.s.floor_first and len(P) > 1:
            top = max(P, key=lambda p: p.hi[2])
            if not (top.template.source == "(generated cage)" or top.template.rules.get("critical")):
                try:
                    pk = pc.Packer(self.s, log=None)
                    # grid from the parts packed in the main box (cage contents use the cage's own voxel grid);
                    # the exact check below still sees every part
                    grid = [q for q in P if not q.template.info.get("in_cage") and q.template.source != "(generated cage)"]
                    fc = pc.FloorCompactor(pk, [], grid, [], None)
                    k = grid.index(top)
                    fc.stamp(top, -1)
                    others = [q for q in P if q is not top]
                    res = fc._place(top.template, fc._orients(top.template, top.orient_index), top.r, top.gap_req, others,
                                    fc._score_drop(k))
                    fc.stamp(top, +1)
                    lower = res is not None and res[0][5][2] < top.hi[2] - max(2.0, 2 * pk.pitch)
                    self.add(top.name, "FLOOR", ("INFO" if self.s.cs_extra_height > 0 else "WARN") if lower else "PASS",
                             f"top part could drop to {res[0][5][2]:.1f} mm" if lower else f"top part at {top.hi[2]:.1f} mm cannot drop",
                             "no part can drop lower (2 voxels)")
                except Exception as ex:
                    self.add("-", "FLOOR", "ERROR", f"{type(ex).__name__}: {ex}", "")
        tm = self.summ.get("timing", {})
        self.add("-", "TIME", "INFO", f"{self.summ.get('runtime_s')} s", "", ", ".join(f"{k} {v}" for k, v in tm.items()))


# =========================================================================== jobs
def run_job(name, templates, settings, outdir, log, write_files=True):
    t0 = time.time()
    for t in templates:
        t.pts = None; t.kernels = {}; t.profiles = {}
    requested = sum(t.qty for t in templates)
    try:
        summ, placed, unplaced = pc.pack(templates, settings, outdir / name / name, "tessellated", preview=write_files,
                                         log=lambda m: None)
    except Exception as ex:
        return [dict(job=name, part="-", rule="CRASH", status="ERROR", value=f"{type(ex).__name__}: {ex}",
                     expected="no exception", note=traceback.format_exc()[-1500:])], None
    ck = Checker(name, settings, summ, placed, unplaced, templates, requested)
    for fn in (ck.invariants, ck.part_rules, ck.job_rules):
        try:
            fn()
        except Exception as ex:
            ck.add("-", "CHECK", "ERROR", f"{fn.__name__}: {type(ex).__name__}: {ex}", "", traceback.format_exc()[-1200:])
    nplaced = sum(1 for p in placed if p.template.source != "(generated cage)")
    row = dict(job=name, parts=requested, placed=nplaced, height_mm=round(summ["used_height_mm"], 1),
               min_gap_mm=round(summ["min_gap_mm"], 2) if np.isfinite(summ["min_gap_mm"]) else "",
               density_pct=round(100 * summ["fill_ratio"], 2), mean_penalty=summ.get("mean_hp_penalty"),
               seconds=round(time.time() - t0, 1), settings=settings_text(settings),
               preview=summ.get("files", {}).get("png", ""))
    cage = " + cage" if nplaced < len(placed) else ""
    log(f"  {name}: {nplaced}/{requested} placed{cage}, {row['seconds']} s")
    return ck.out, row


def settings_text(s):
    return (f"{s.priority_text()} q={s.quality:g} {s.grouping} cs={'on' if s.cross_section else 'off'} "
            f"{s.search} {s.orient_level} gap={s.gap:g} walls={s.wall_xy:g}/{s.wall_z:g}")


# =========================================================================== report
def write_report(outdir, results, jobs, meta):
    outdir.mkdir(parents=True, exist_ok=True)
    keys = ["job", "part", "rule", "status", "value", "expected", "note"]
    with open(outdir / "results.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys); w.writeheader(); [w.writerow({k: r.get(k, "") for k in keys}) for r in results]
    if jobs:
        with open(outdir / "jobs.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(jobs[0].keys())); w.writeheader(); [w.writerow(j) for j in jobs]
    (outdir / "results.json").write_text(json.dumps(dict(meta=meta, jobs=jobs, results=results), indent=1, default=str))
    stat = ["FAIL", "ERROR", "WARN", "AMBIG", "PASS", "INFO"]
    rules = list(RULES) + ["LOAD", "CRASH", "CHECK", "TIME"]
    cnt = {r: {s: 0 for s in stat} for r in rules}
    for r in results:
        cnt.setdefault(r["rule"], {s: 0 for s in stat})[r["status"]] = cnt.get(r["rule"], {}).get(r["status"], 0) + 1
    e = html.escape
    rows = "".join(
        f"<tr><td><b>{e(r)}</b></td><td>{e(RULES.get(r, ('', ''))[0])}</td><td>{e(RULES.get(r, ('', ''))[1])}</td>"
        + "".join(f"<td class='n {s.lower()}'>{cnt[r][s] or ''}</td>" for s in stat) + "</tr>"
        for r in rules if r in cnt and sum(cnt[r].values()))
    issues = [r for r in results if r["status"] in ("FAIL", "ERROR", "WARN", "AMBIG")]
    order = {s: i for i, s in enumerate(stat)}
    issues.sort(key=lambda r: (order[r["status"]], r["rule"], r["job"]))
    irows = "".join(f"<tr class='{r['status'].lower()}'><td>{e(r['status'])}</td><td>{e(r['rule'])}</td><td>{e(r['job'])}</td>"
                    f"<td>{e(r['part'])}</td><td>{e(r['value'])}</td><td>{e(r['expected'])}</td><td>{e(r['note'][:400])}</td></tr>"
                    for r in issues)
    jrows = "".join("<tr>" + "".join(f"<td>{e(str(j[k]))}</td>" for k in j if k != "preview")
                    + (f"<td><a href='{e(os.path.relpath(j['preview'], outdir))}'>preview</a></td>" if j.get("preview") else "<td></td>")
                    + "</tr>" for j in jobs)
    jhead = "".join(f"<th>{e(k)}</th>" for k in (jobs[0] if jobs else {}) if k != "preview") + "<th></th>"
    tot = {s: sum(1 for r in results if r["status"] == s) for s in stat}
    doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>packbox testbench</title><style>
:root{{--bg:#f6f7f9;--panel:#fff;--ink:#1d2330;--muted:#6b7280;--line:#e3e5ea}}
@media (prefers-color-scheme:dark){{:root{{--bg:#12151b;--panel:#1a1e26;--ink:#e6e8ec;--muted:#9aa3b2;--line:#2a303b}}}}
body{{font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:var(--bg);color:var(--ink)}}
main{{max-width:1400px;margin:0 auto;padding:20px 16px}} h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:15px;margin:26px 0 8px}}
.muted{{color:var(--muted)}} table{{border-collapse:collapse;width:100%;background:var(--panel);font-size:12.5px}}
th,td{{text-align:left;padding:5px 8px;border-bottom:1px solid var(--line);vertical-align:top}} th{{color:var(--muted);font-weight:600}}
td.n{{text-align:right;font-variant-numeric:tabular-nums}} .wrap{{overflow-x:auto}}
.tiles{{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}} .tile{{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:8px 14px}}
.tile b{{display:block;font-size:20px}} td.fail,tr.fail td:first-child,td.error,tr.error td:first-child{{color:#c2410c;font-weight:700}}
td.warn,tr.warn td:first-child{{color:#a16207;font-weight:600}} td.ambig,tr.ambig td:first-child{{color:#7c3aed;font-weight:600}}
td.pass{{color:#15803d}}</style></head><body><main>
<h1>packbox testbench</h1><div class="muted">{e(meta['when'])} · profile {e(meta['profile'])} · {meta['n_parts']} parts · {len(jobs)} jobs · {meta['seconds']:.0f} s</div>
<div class="tiles">{''.join(f"<div class='tile'><b>{tot[s]}</b><span class='muted'>{s}</span></div>" for s in stat)}</div>
<h2>Rules (HP MJF tips &amp; tricks)</h2><div class="wrap"><table><tr><th>id</th><th>rule</th><th>guide p.</th>{''.join(f'<th>{s}</th>' for s in stat)}</tr>{rows}</table></div>
<h2>Issues ({len(issues)})</h2><div class="wrap"><table><tr><th>status</th><th>rule</th><th>job</th><th>part</th><th>value</th><th>expected</th><th>note</th></tr>{irows}</table></div>
<h2>Jobs</h2><div class="wrap"><table><tr>{jhead}</tr>{jrows}</table></div>
<p class="muted">FAIL = bug or hard rule violated · WARN = rule not met, allowed by the settings (quality / goal) · AMBIG = the guide does not decide clearly ·
INFO = measured value. All checks in results.csv.</p></main></body></html>"""
    (outdir / "report.html").write_text(doc)


# =========================================================================== main
def main(argv=None):
    ap = argparse.ArgumentParser(description="packbox testbench (HP MJF rules)")
    ap.add_argument("folders", nargs="*", help="folders with STEP / STL / 3MF parts (optional parts.csv)")
    ap.add_argument("--synthetic", action="store_true", help="add the built-in rule parts")
    ap.add_argument("--profile", choices=list(PROFILES), default="standard")
    ap.add_argument("--jobs", default="single,holistic", help="single, holistic or both")
    ap.add_argument("--box", nargs=3, type=float, default=(380, 284, 380))
    ap.add_argument("--attempts", type=int, default=1, help="attempts per job (default 1: deterministic, fast)")
    ap.add_argument("--orient", choices=("fast", "normal", "thorough"), default="normal")
    ap.add_argument("--no-files", action="store_true", help="single-part jobs without preview images")
    ap.add_argument("-o", "--out", default="testbench_out")
    a = ap.parse_args(argv)
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    log = print
    folders, extra = [Path(f) for f in a.folders], {}
    if a.synthetic:
        sf = out / "synthetic_parts"
        extra[str(sf)] = synthetic_parts(sf)
        folders.append(sf)
    if not folders:
        sys.exit("give a parts folder and/or --synthetic")
    log("testbench: loading parts")
    parts, results = load_parts(folders, extra, log)
    goals, quals, holistic = PROFILES[a.profile]
    jobs = []
    base = dict(box=tuple(a.box), orient_level=a.orient, attempts=a.attempts)
    kinds = a.jobs.split(",")
    if "single" in kinds:
        n = len(parts) * len(goals) * len(quals)
        log(f"testbench: {n} single-part jobs")
        for t in parts:
            for g in goals:
                for q in quals:
                    s = pc.Settings.from_dict(dict(base, priority=g, quality=q))
                    qty, t.qty = t.qty, 1
                    res, row = run_job(f"single_{t.name}_{g}_q{int(100 * q)}", [t], s, out / "jobs", log, not a.no_files)
                    t.qty = qty
                    results += res
                    if row:
                        jobs.append(row)
    if "holistic" in kinds and parts:
        fits = [t for t in parts if not t.name.startswith("oversize")] if a.synthetic else parts
        log(f"testbench: {len(holistic)} holistic jobs with {sum(t.qty for t in fits)} parts")
        for k, ov in enumerate(holistic):
            s = pc.Settings.from_dict(dict(base, **ov))
            res, row = run_job(f"holistic_{k + 1:02d}", fits, s, out / "jobs", log)
            results += res
            if row:
                jobs.append(row)
        if a.synthetic:                                   # robustness: a part that cannot fit + duplicates of everything
            res, row = run_job("robust_oversize", parts, pc.Settings.from_dict(dict(base)), out / "jobs", log, False)
            results += res
            if row:
                jobs.append(row)
    meta = dict(when=time.strftime("%Y-%m-%d %H:%M"), profile=a.profile, n_parts=len(parts), seconds=time.time() - t0,
                box=a.box, version=pc.__version__)
    write_report(out, results, jobs, meta)
    bad = sum(1 for r in results if r["status"] in ("FAIL", "ERROR"))
    log(f"testbench: {len(results)} checks, {bad} FAIL/ERROR -> {out / 'report.html'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
