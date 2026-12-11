"""unit tests of the knapsack 7 engine mode: the operator sets each part's tilt (rules 'R'), the packer only turns parts
about Z. The Z-turn set (knapsack_rules.v7_turns / v7_order), the tilt readout (knapsack_v7.tilt_of, against
test/data/tilt_cases.json), the per-part rules (coerce_rules) and the pinned settings (pin_settings), then packed jobs:
every copy keeps its tilt (cage contents included), the consumer and the card colour survive a re-analysis, and the
orientation search, the relaxed steps, LOOSEN and learning stay off. The file names are invented examples.

    python -m unittest discover -s test -p "test_v7_engine.py"        (a few minutes: four packing jobs)
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import trimesh
from scipy.spatial.transform import Rotation

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_rules as pr  # noqa: E402
import knapsack_v7 as v7  # noqa: E402

TRAPS = REPO / "test" / "traps"
FAST = dict(run_time="quick", optimizer_evals=8, workers=1, seed=0)


def rot(seq, *deg):
    return Rotation.from_euler(seq, deg, degrees=True).as_matrix()


def part(name, mesh, B=None, **rules):
    t = pc.Template(name=name, source=f"{name}.stl", mesh=mesh, qty=1, uid=name,
                    rules=dict(rules, orientation="upright", **({} if B is None else dict(R=np.asarray(B).tolist()))))
    pc.analyze(t)
    return t


def angle_of(R, B):
    S = np.asarray(R) @ np.asarray(B).T
    return float(np.degrees(np.arctan2(S[1, 0], S[0, 0])) % 360.0)


def foot(t, R):
    return float(np.prod(np.ptp(pr._hull_points(t) @ np.asarray(R).T, axis=0)[:2]))


def same_set(A, B):
    return len(A) == len(B) and all(min(np.abs(np.asarray(a) - np.asarray(b)).max() for b in B) < 1e-9 for a in A)


def pack(templates, settings, out):
    return pc.pack(templates, settings, str(Path(out) / "k"), "tessellated", False, log=lambda m: None, formats=())


# ============================================================================ the Z-turn set
class V7TurnsTest(unittest.TestCase):
    def setUp(self):
        self.box = part("box", trimesh.creation.box((40.0, 30.0, 12.0)))

    def test_counts(self):
        """at most 8 / 12 / 28 poses (fast / normal / thorough); 4 / 8 / 24 when the best heading is the operator's"""
        for level, (aligned, free) in dict(fast=(4, 8), normal=(8, 12), thorough=(24, 28)).items():
            self.assertEqual(len(pr.v7_turns(self.box, np.eye(3), level)), aligned, level)
            self.assertEqual(len(pr.v7_turns(self.box, rot("z", 20.0), level)), free, level)
            self.assertEqual(len(pr.v7_turns(self.box, rot("xz", 27.0, 20.0), level)), free, level)

    def test_closed_under_quarter_turns_and_tilt_kept(self):
        for B in (np.eye(3), rot("x", 27.0), rot("xz", 27.0, 20.0), rot("yx", 90.0, 33.0)):
            for level in ("fast", "normal", "thorough"):
                Rs = pr.v7_turns(self.box, B, level)
                self.assertTrue(any(np.allclose(R, B, atol=1e-9) for R in Rs), "the operator's heading is a pose")
                for R in Rs:
                    self.assertTrue(np.allclose(R[2], B[2], atol=1e-9), "a turn about Z keeps the tilt")
                    for a in (90.0, 180.0, 270.0):
                        self.assertTrue(any(np.allclose(pr._rz(a) @ R, X, atol=1e-9) for X in Rs), (level, a))

    def test_smallest_footprint_first(self):
        B = rot("xz", 27.0, 20.0)
        Rs = pr.v7_turns(self.box, B, "thorough")
        f = [foot(self.box, R) for R in Rs]
        self.assertAlmostEqual(f[0], min(f), places=6)
        self.assertEqual([round(x / f[0], 2) for x in f], sorted(round(x / f[0], 2) for x in f))
        # the part turned by 20 deg about Z: its smallest box lies at -20 deg, a quarter-turn orbit of 4 poses first
        Rs = pr.v7_turns(self.box, rot("z", 20.0), "normal")
        self.assertEqual(sorted(round(angle_of(R, np.eye(3)), 6) % 90.0 for R in Rs[:4]), [0.0] * 4)

    def test_snap_keeps_the_tightest_heading(self):
        """a long bar tilted so that its best heading lies 0.45 deg off the operator's grid: snapping it onto the grid
        would cost about 15 % of footprint, so the best heading keeps its own orbit (within the same maxima)"""
        bar = part("bar300", trimesh.creation.box((300.0, 12.0, 10.0)))
        B = rot("x", 27.0) @ rot("y", 1.0)
        th0 = pr.min_area_rect_heading((pr._hull_points(bar) @ B.T)[:, :2])
        self.assertLess(min(th0 % 90.0, 90.0 - th0 % 90.0), pr.V7_SNAP_DEG)      # inside the snap window
        best = min(foot(bar, pr._rz(a) @ B) for a in np.arange(0.0, 90.0, 0.01))
        self.assertGreater(foot(bar, B), best * 1.1)                              # the grid's heading is much wider
        for level, most in dict(fast=8, normal=12, thorough=28).items():
            Rs = pr.v7_turns(bar, B, level)
            self.assertLessEqual(foot(bar, Rs[0]), best * (1.0 + pr.V7_SNAP_FOOT), level)
            self.assertLessEqual(len(Rs), most, level)
            self.assertTrue(any(np.allclose(R, B, atol=1e-9) for R in Rs), level)  # the operator's heading stays
            for R in Rs:
                for a in (90.0, 180.0, 270.0):
                    self.assertTrue(any(np.allclose(pr._rz(a) @ R, X, atol=1e-9) for X in Rs), (level, a))

    def test_longy_breaks_the_tie(self):
        """a long bar: its four quarter turns have one footprint; v7_order puts the long axis along Y (O-LONGY), the
        set's own order keeps the operator's heading first"""
        bar = part("bar", trimesh.creation.box((150.0, 10.0, 8.0)))
        self.assertTrue(bar.info["long_thin"])
        Rs = pr.v7_turns(bar, np.eye(3), "normal")
        self.assertTrue(np.allclose(Rs[0], np.eye(3)))
        prio = pc.part_weights(bar, pc.Settings.from_dict(dict(material="PA12")))
        Ro = pr.v7_order(bar, Rs, prio)
        self.assertTrue(same_set(Ro, Rs))
        self.assertGreater(abs((Ro[0] @ np.array(bar.info["_long_axis"]))[1]), 0.999)

    def test_tiger_only_with_pa12s_and_pa12w(self):
        """a plate standing on its long edge: its big faces turned towards Y cost O-TIGER with PA12S / PA12W only"""
        plate = part("plate", trimesh.creation.box((80.0, 60.0, 4.0)), B=rot("x", 90.0))
        B = rot("x", 90.0)
        Rs = pr.v7_turns(plate, B, "normal")
        big_y = lambda R: abs((R @ np.array([0.0, 0.0, 1.0]))[1]) > 0.999        # the plate's normal along build Y
        for mat in ("PA12", "PA12GB", "TPU"):
            Ro = pr.v7_order(plate, Rs, pc.part_weights(plate, pc.Settings.from_dict(dict(material=mat))))
            self.assertTrue(big_y(Ro[0]), mat)                                  # angle 0 first: no tie-break
        for mat in ("PA12S", "PA12W"):
            Ro = pr.v7_order(plate, Rs, pc.part_weights(plate, pc.Settings.from_dict(dict(material=mat))))
            self.assertFalse(big_y(Ro[0]), mat)

    def test_packer_orientations_add_no_spins(self):
        """after Packer.orientations t.orients is exactly the fitting v7 set in v7 order (_add_spins appended nothing),
        for a scattered and a grouped part"""
        s = v7.pin_settings(pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0))))
        bar = part("bar", trimesh.creation.box((300.0, 12.0, 10.0)), B=rot("x", 15.0), grouping="grouped")
        plate = part("plate", trimesh.creation.box((80.0, 60.0, 4.0)), B=rot("xz", 30.0, 10.0), grouping="scattered")
        for t in (bar, plate):
            pk = pc.Packer(s, log=None)
            B = pr.base_rotation(t.rules)
            want = pr.v7_order(t, pr.v7_turns(t, B, s.orient_level), pc.part_weights(t, s), B=B)
            fits = [R for R in want if pk._fits(t, R)]
            pk.orientations(t)
            self.assertEqual(len(t.orients), len(fits), t.name)
            for R, X in zip(t.orients, fits):
                self.assertTrue(np.allclose(R, X, atol=1e-9), t.name)
            self.assertEqual(t.n_free, len(fits))
            self.assertTrue(np.isinf(t.pen_lock))
        self.assertLess(len(bar.orients), 12)                    # the bar along Y does not fit: dropped, not appended
        self.assertEqual(len(plate.orients), 12)

    def test_packer_orders_with_v7_order(self):
        """E1b: Packer._rulebook_candidates re-sorts the set with v7_order. A long bar as imported: v7_turns puts the
        operator's heading (long axis along X) first, the packer's first candidate lies along build Y (O-LONGY). A
        plate standing on its edge on a PA12W build: v7_turns puts its big faces towards Y first, the packer turns them
        away (O-TIGER)"""
        s = v7.pin_settings(pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0))))
        bar = part("bar", trimesh.creation.box((150.0, 10.0, 8.0)))
        self.assertTrue(bar.info["long_thin"])
        first = pr.v7_turns(bar, np.eye(3), s.orient_level)[0]
        pc.Packer(s, log=None).orientations(bar)
        long_y = lambda R: abs((R @ np.array(bar.info["_long_axis"]))[1]) > 0.999
        self.assertFalse(long_y(first))
        self.assertTrue(long_y(bar.orients[0]))
        sw = v7.pin_settings(pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0), material="PA12W")))
        B = rot("x", 90.0)
        plate = part("plate", trimesh.creation.box((80.0, 60.0, 4.0)), B=B)
        big_y = lambda R: abs((R @ np.array([0.0, 0.0, 1.0]))[1]) > 0.999         # the plate's normal along build Y
        self.assertTrue(big_y(pr.v7_turns(plate, B, sw.orient_level)[0]))
        pc.Packer(sw, log=None).orientations(plate)
        self.assertFalse(big_y(plate.orients[0]))

    def test_cage_gets_no_v7_turns(self):
        cage = pc.Template(name="small_parts_cage", source=pc.CAGE_SRC, mesh=trimesh.creation.box((30.0, 30.0, 20.0)),
                           qty=1, rules=dict(orientation="upright"))
        pc.analyze(cage)
        with mock.patch.object(pr, "v7_turns", side_effect=AssertionError("v7_turns for the cage")):
            Rs = pr.allowed_candidates(cage, "normal")
        self.assertTrue(all(abs(R[2, 2] - 1.0) < 1e-6 for R in Rs))
        with mock.patch.object(pr, "v7_turns", side_effect=AssertionError("called")):
            self.assertRaises(AssertionError, pr.allowed_candidates, self.box, "normal")


# ============================================================================ tilt readout, rules, settings
class TiltTest(unittest.TestCase):
    def test_tilt_cases(self):
        cases = json.loads((REPO / "test" / "data" / "tilt_cases.json").read_text())["cases"]
        self.assertGreaterEqual(len(cases), 12)
        for c in cases:
            got = v7.tilt_of(c["R"])
            self.assertAlmostEqual(got["tilt_deg"], c["tilt_deg"], delta=0.01, msg=c["name"])
            self.assertAlmostEqual(got["lean_deg"], c["lean_deg"], delta=0.01, msg=c["name"])
            self.assertTrue(np.allclose(got["up_part"], c["up_part"], atol=1e-4), c["name"])
            self.assertEqual((got["axis_up"], got["lean_to"], got["text"]), (c["axis_up"], c["lean_to"], c["text"]), c["name"])

    def test_turns_about_z(self):
        B = rot("xz", 27.0, 70.0)
        for a in (0.0, 45.0, 135.0):
            self.assertEqual(v7.tilt_of(pr._rz(a) @ B), v7.tilt_of(B))
            self.assertAlmostEqual(v7.tilt_of(B @ pr._rz(a))["tilt_deg"], v7.tilt_of(B)["tilt_deg"], places=6)


class RulesTest(unittest.TestCase):
    def test_rules_coerced(self):
        T = rot("xz", 30.0, 20.0)
        full = dict(orientation="fixed", R=T.tolist(), critical=True, priority="look", quality=0.9, gap=8.0,
                    holes_critical=True, load_axis=[1, 0, 0], faces=[dict(role="cosmetic", face_ids=[1, 2])],
                    cosmetic=[3], grouping="grouped", emphasis=dict(look=1))
        r = v7.coerce_rules(full)
        self.assertEqual(set(r), {"orientation", "R", "grouping"})
        self.assertEqual((r["orientation"], r["grouping"]), ("upright", "grouped"))
        self.assertTrue(np.allclose(r["R"], T, atol=1e-8))
        self.assertEqual(v7.coerce_rules(dict(orientation="auto", critical=True)), dict(orientation="upright"))
        self.assertEqual(v7.coerce_rules(dict(orientations="free", grouping="mixed")), dict(orientation="upright"))
        self.assertEqual(v7.coerce_rules(None), dict(orientation="upright"))
        for bad in ((-np.eye(3)).tolist(), [[1, 2, 3]] * 3, "x", np.eye(3).tolist()):     # not a rotation / identity
            self.assertNotIn("R", v7.coerce_rules(dict(orientation="upright", R=bad)), bad)
        self.assertEqual(v7.coerce_rules(dict(orientation="upright", grouping="scattered", R=None)),
                         dict(orientation="upright", grouping="scattered"))

    def test_rotation_problem(self):
        """rotation_problem says why coerce_rules drops an R (the command line logs it), and nothing for an R it keeps
        or the identity"""
        for ok in (None, np.eye(3).tolist(), rot("xz", 27.0, 20.0).tolist(), np.round(rot("x", 27.0), 4).tolist()):
            self.assertIsNone(v7.rotation_problem(ok), ok)
        bad = {"scaled": (1.1 * rot("x", 27.0)).tolist(),
               "mirror": (rot("x", 27.0) @ np.diag([1.0, 1.0, -1.0])).tolist(),
               "point mirror": (-np.eye(3)).tolist(), "skewed": [[1, 2, 3]] * 3, "text": "x", "short": [1, 2],
               "nan": [[float("nan")] * 3] * 3}
        for what, R in bad.items():
            self.assertIsNotNone(v7.rotation_problem(R), what)
            self.assertNotIn("R", v7.coerce_rules(dict(R=R)), what)
        self.assertIn("mirror", v7.rotation_problem(bad["mirror"]))

    def test_pin_settings(self):
        lines = []
        s = pc.Settings.from_dict(dict(quality=0.9, priority="look", loosen="more", search="exact", learn_log=True,
                                       use_learned="on", relax_orientation=True, optimize=False, gap=6.0))
        out = v7.pin_settings(s, given={"quality", "loosen", "gap"}, log=lines.append)
        self.assertIs(out, s)
        for k, v in v7.V7_PINNED.items():
            self.assertEqual(getattr(s, k), v, k)
        self.assertEqual(s.gap, 6.0)
        self.assertEqual(lines, ["knapsack 7: loosen is fixed at off", "knapsack 7: quality is fixed at 0.5"])

    def test_build_id(self):
        self.assertRegex(v7.default_build_id(), r"^build_\d{8}_\d{4}$")
        self.assertIsNone(v7.build_id_error("build_20261210_1432", ["pa12_hp-Anna_Muster-100001_O1-bracket.stl"]))
        for bad in ("", ".hidden", "a" * 61, "build 1", "bäu_1"):
            self.assertIsNotNone(v7.build_id_error(bad, []), bad)
        self.assertIsNotNone(v7.build_id_error("muster_run", ["pa12_hp-Anna_Muster-100001_O1-bracket.stl"]))
        self.assertIsNotNone(v7.build_id_error("build_100001", ["pa12_hp-Anna_Muster-100001_O1-bracket.stl"]))
        self.assertEqual(v7.sanitize_build_id("bäu 1"), "baeu_1")

    def test_default_build_id_passes_the_privacy_check(self):
        """the default ID's date or time can equal an order number of the job (3-10 digits): the default then takes
        another form that passes; a format error's suggestion passes the privacy check too"""
        from datetime import datetime
        now = datetime(2026, 12, 10, 14, 32, 5)
        files = ["pa12_hp-Ben_Beispiel-20261210_O1-clip.stl", "pa12_hp-Anna_Muster-100001_O1-bracket.stl"]
        self.assertEqual(v7.default_build_id(now), "build_20261210_1432")
        self.assertEqual(v7.default_build_id(now, []), "build_20261210_1432")
        self.assertIsNotNone(v7.build_id_error("build_20261210_1432", files))
        self.assertIsNotNone(v7.build_id_error("build_20261210_143205", files))
        self.assertEqual(v7.default_build_id(now, files), "build_202612101432")
        self.assertIsNone(v7.build_id_error(v7.default_build_id(now, files), files))
        self.assertEqual(v7.default_build_id(now, files[1:]), "build_20261210_1432")
        msg = v7.build_id_error("Anna Muster run", files)
        self.assertIn("For example: ", msg)
        example = msg.split("For example: ")[1]
        self.assertNotIn("Muster", example)
        self.assertIsNone(v7.build_id_error(example, files))
        self.assertTrue(v7.build_id_error("Anna Muster run").endswith("For example: Anna_Muster_run"))


# ============================================================================ packed jobs
def write_mesh(mesh, folder, name):
    p = Path(folder) / name
    mesh.export(str(p))
    return p


class BenchGateTest(unittest.TestCase):
    """the decision rule of tools/bench_v7.py (spec 2.10) on made-up results: no packing"""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(REPO / "tools"))
        import bench_v7
        cls.b = bench_v7

    @staticmethod
    def res(side, seed, placed, variant="", h=100.0):
        return dict(side=side, build="B", seed=seed, variant=variant, placed=placed, requested=10, height_mm=h,
                    density=0.05, jumps_n=0, jumps_worst=0.0, xsec=0.0, runtime_s=10.0)

    def test_rule_1_per_build_and_seed(self):
        v = "fast-q0.5-normal"
        ref = [self.res("ref63", 0, 10), self.res("ref63", 1, 9), self.res("ref63", 2, 10)]
        # one copy fewer on seed 0, one more on seed 1: the sums are equal, the variant still fails rule 1
        rows, pick, lines = self.b.decide(ref + [self.res("v7", 0, 9, v), self.res("v7", 1, 10, v),
                                                 self.res("v7", 2, 10, v)], ["B"], [0, 1, 2], [v])
        self.assertIsNone(pick, lines)
        self.assertEqual(rows[1]["fewer"], ["B (seed 0)"])
        rows, pick, lines = self.b.decide(ref + [self.res("v7", sd, 10, v, h=99.0) for sd in (0, 1, 2)],
                                          ["B"], [0, 1, 2], [v])
        self.assertEqual(pick, v, lines)

    def test_no_decision_without_every_reference(self):
        v = "fast-q0.5-normal"
        failed = dict(side="ref63", build="B", seed=1, variant="", error="timeout after 3600 s")
        ref = [self.res("ref63", 0, 10), failed, self.res("ref63", 2, 10)]
        rows, pick, lines = self.b.decide(ref + [self.res("v7", 0, 9, v), self.res("v7", 1, 10, v),
                                                 self.res("v7", 2, 10, v)], ["B"], [0, 1, 2], [v])
        self.assertIsNone(pick)
        self.assertIn("no decision", lines[0])
        self.assertIn("B seed 1", lines[0])

    def test_builds_that_pack_the_same_job_count_once(self):
        # two testbench builds that differ only in a setting knapsack 7 pins are one job
        spec = [("block", 4, None), ("ring", 2, {"grouping": "plane"})]
        fake = {"relax_on": (spec, {"relax_orientation": True, "gap": 5.0}, ""),
                "relax_off": (spec, {"relax_orientation": False, "gap": 5.0}, ""),
                "other_gap": (spec, {"gap": 6.0}, "")}
        keep = self.b.holistic_builds
        self.b.holistic_builds = lambda: fake
        try:
            builds, same = self.b.distinct_builds(["relax_on", "relax_off", "other_gap", "v7_bars12"])
        finally:
            self.b.holistic_builds = keep
        self.assertEqual(builds, ["relax_on", "other_gap", "v7_bars12"])
        self.assertEqual(same, [("relax_off", "relax_on")])


class TiltPackTest(unittest.TestCase):
    """one pack with pinned v7 settings, compaction and the cross-section pass on: a part tilted 27 deg (F_upper), a
    grouped part tilted 90 deg about Y and small tilted parts that go into the small-parts cage; with dense_wall 12 and
    thin_wall_mm 1.5, so the pack re-analyses every part (reclassify)"""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        d = Path(cls.dir)
        upper = d / "pa12_hp-Anna_Muster-100001_O1-upper.step"
        shutil.copy(REPO / "test" / "F_upper.step", upper)
        items = [(upper, 1, rot("x", 27.0), {}),
                 (write_mesh(trimesh.creation.box((50.0, 30.0, 12.0)), d, "pa12_hp-Ben_Beispiel-100002_O1-bracket.stl"),
                  3, rot("y", 90.0), dict(grouping="grouped")),
                 (write_mesh(trimesh.creation.box((8.0, 5.0, 4.0)), d, "pa12_hp-Ben_Beispiel-100002_O2-pin.stl"),
                  6, rot("xz", 35.0, 10.0), {}),
                 (write_mesh(trimesh.creation.cylinder(radius=4.0, height=3.0, sections=24), d, "spacer.stl"),
                  4, rot("y", 45.0), {})]
        cls.templates, cls.colors = [], {}
        for k, (path, qty, B, extra) in enumerate(items):
            for t in pc.load_file(path, qty, "solid", v7.coerce_rules(dict(extra, R=B.tolist()))):
                pc.analyze(t)                                        # as on upload: the default thresholds
                t.info["color"] = cls.colors[t.name] = (0.1 * (k + 1), 0.2, 0.3)
                cls.templates.append(t)
        cls.s = v7.pin_settings(pc.Settings.from_dict(dict(FAST, box=(380.0, 284.0, 380.0), compact=True,
                                                           cross_section=True, dense_wall=12.0, thin_wall_mm=1.5)))
        cls.summary, cls.placed, cls.unplaced = pack(cls.templates, cls.s, d)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_every_copy_keeps_tilt(self):
        self.assertEqual(self.unplaced, [])
        caged = [p for p in self.placed if (p.template.info or {}).get("in_cage") and p.template.source != pc.CAGE_SRC]
        self.assertTrue(caged, "the small parts are in the cage")
        self.assertTrue(any(p.template.source == pc.CAGE_SRC for p in self.placed))
        for p in self.placed:
            B = pr.base_rotation(p.template.rules)
            B = np.eye(3) if B is None else B
            self.assertTrue(np.allclose(np.asarray(p.R)[2], B[2], atol=1e-6), (p.name, np.asarray(p.R)[2], B[2]))
        grouped = [p for p in self.placed if p.template.name.endswith("bracket")]
        self.assertEqual(len(grouped), 3)

    def test_consumer_survives_reclassify(self):
        import knapsack_names as kn
        for t in self.templates:
            self.assertEqual((t.info["_dense_wall"], t.info["_thin_mm"]), (12.0, 1.5), t.name)   # re-analysed
            self.assertEqual(t.info["color"], self.colors[t.name], t.name)                       # E7
        want = {"upper": "anna muster|100001", "bracket": "ben beispiel|100002", "pin": "ben beispiel|100002",
                "spacer": None}
        for p in self.placed:
            if p.template.source == pc.CAGE_SRC:
                continue
            f = kn.consumer_of(p.template)
            kind = p.template.name.rsplit("-", 1)[-1]
            self.assertEqual(f.consumer_key if f.recognised else None, want[kind], p.name)
        S = v7.enrich_summary(dict(self.summary), self.placed, self.unplaced, self.templates, self.s,
                              dict(build_id="build_20261210_1432"))
        rows = {r["key"]: r for r in S["consumers"]}
        self.assertEqual((rows["anna muster|100001"]["copies_placed"], rows["ben beispiel|100002"]["copies_placed"]),
                         (1, 9))
        parts = {r["part"]: r for r in S["parts"]}
        for p in self.placed:
            if p.template.source != pc.CAGE_SRC:
                self.assertEqual(parts[p.name]["consumer"], want[p.template.name.rsplit("-", 1)[-1]], p.name)
        tilt = {p.name: parts[p.name]["tilt_deg"] for p in self.placed}
        self.assertAlmostEqual(tilt[next(n for n in tilt if "upper" in n)], 27.0, places=3)
        self.assertTrue(all(abs(tilt[n] - 90.0) < 1e-3 for n in tilt if "bracket" in n))


class SwitchedOffTest(unittest.TestCase):
    """one pack of three upright parts with pinned settings (learning asked for in the settings, then pinned off) and
    a fresh HOME: no orientation search, no relaxed steps, no LOOSEN, no learning"""

    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.mkdtemp()
        cage_src = pc.CAGE_SRC
        real_cands = pr.candidate_orientations

        def no_search(*a, **k):
            raise AssertionError("orientation search in knapsack 7")

        def cands(t, level):                                     # only the small-parts cage may still use them
            if t.source != cage_src:
                raise AssertionError(f"candidate_orientations for {t.name}")
            return real_cands(t, level)
        saved = sys.modules.pop("knapsack_learn", None)
        env = {k: v for k, v in os.environ.items() if k != "KNAPSACK_LEARN_DIR"}
        env["HOME"] = cls.home
        pc.clear_rating_cache()
        try:
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(pc, "orientation_penalties", no_search), \
                    mock.patch.object(pr, "orientation_penalties", no_search), \
                    mock.patch.object(pc.Packer, "_refine_orientations", no_search), \
                    mock.patch.object(pc.Packer, "_real_xsec", no_search), \
                    mock.patch.object(pr, "candidate_orientations", cands), \
                    mock.patch.object(pc, "candidate_orientations", cands), tempfile.TemporaryDirectory() as d:
                cls.s = v7.pin_settings(pc.Settings.from_dict(dict(FAST, box=(220.0, 180.0, 130.0), learn_log=True,
                                                                   use_learned="on", loosen="more", quality=0.9)))
                ts = [part("block", trimesh.creation.box((40.0, 30.0, 12.0)), B=rot("x", 20.0)),
                      part("plate", trimesh.creation.box((80.0, 60.0, 4.0)), B=rot("y", 30.0)),
                      part("bar", trimesh.creation.box((120.0, 10.0, 8.0)))]
                for t in ts:
                    t.qty = 2
                cls.summary, cls.placed, cls.unplaced = pack(ts, cls.s, d)
            cls.learn_imported = "knapsack_learn" in sys.modules
        finally:
            sys.modules.pop("knapsack_learn", None)
            if saved is not None:
                sys.modules["knapsack_learn"] = saved

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)

    def test_no_orientation_search(self):
        self.assertEqual(self.unplaced, [])
        self.assertEqual(len(self.placed), 6)

    def test_no_relaxed_steps(self):
        self.assertFalse(self.summary["relaxed_orientation"])
        self.assertFalse((self.summary.get("relaxed_search") or {}).get("steps"))
        self.assertEqual(self.summary["loosened"]["copies"], [])
        self.assertEqual(self.summary["loosened"]["mode"], "off")

    def test_no_learning(self):
        self.assertFalse((Path(self.home) / ".knapsack" / "learning").exists())
        self.assertFalse(self.learn_imported)
        self.assertIsNone(self.summary.get("learning_job"))
        self.assertIsNone(self.s.learned_weights)
        self.assertFalse(self.s.learn_log)


class CavityTest(unittest.TestCase):
    @unittest.expectedFailure                       # knapsack 7.0 gate (spec 2.9): passes once lane L6 ports the
    def test_cavity_when_roomy(self):               # 6.4 cavity-aware placement; L6 removes this mark
        """a roomy box, an open box as the host and one small block, both upright, pinned v7 settings: the block lies
        in the host, the build is no higher than with nest_cavities off, the block has a way out, enrich_summary lists
        it, and every copy keeps its tilt"""
        res = {}
        with tempfile.TemporaryDirectory() as d:
            host = Path(d) / "pa12_hp-Anna_Muster-100001_O1-tray.stl"
            shutil.copy(TRAPS / "open_box_120x120x70.stl", host)
            block = write_mesh(trimesh.creation.box((15.0, 15.0, 10.0)), d, "pa12_hp-Ben_Beispiel-100002_O1-block.stl")
            for nest in (True, False):
                ts = pc.load_file(host, 1, "solid", v7.coerce_rules({})) + pc.load_file(block, 1, "solid", v7.coerce_rules({}))
                s = v7.pin_settings(pc.Settings.from_dict(dict(FAST, box=(300.0, 300.0, 300.0), nest_cavities=nest)))
                res[nest] = (ts, s) + pack(ts, s, Path(d) / str(nest))
        ts, s, summ, placed, unplaced = res[True]
        self.assertEqual(unplaced, [])
        tray, blk = ts[0].name, ts[1].name
        rows = [r for r in summ["nesting"] if r["copy"] == f"{blk}_1" and r["host"] == f"{tray}_1"]
        self.assertEqual(len(rows), 1, summ["nesting"])
        self.assertLessEqual(summ["used_height_mm"], res[False][2]["used_height_mm"] + 1e-6)
        self.assertIsNotNone(rows[0]["direction"])
        self.assertGreater(rows[0]["path_mm"], 0.0)
        self.assertTrue(summ["nest_check"]["order_ok"])
        S = v7.enrich_summary(dict(summ), placed, unplaced, ts, s, dict(build_id="build_20261210_1432"))
        self.assertEqual([r["copy"] for r in S["unpacking"]["nested"]], [f"{blk}_1"])
        for p in placed:
            self.assertTrue(np.allclose(np.asarray(p.R)[2], [0.0, 0.0, 1.0], atol=1e-6))


if __name__ == "__main__":
    unittest.main()
