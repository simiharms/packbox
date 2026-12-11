"""the HP build-layout rules as the RapidMade MJF guide (ch. 5) restates them, measured on a packed job - not through
knapsack's own audit (knapsack 6.1). One job with the part types the guide names: a solid 60 mm block (dense), flat
plates, long thin rods (260 and 150 mm), brackets with critical holes, tubes, critical clamp rings and tiny cubes:
  >= 5 mm between parts, dense parts >= dense_gap (15 mm) from every neighbour, >= 10 mm from the side walls and the
  floor, every part placed and inside; rods lying along Y, low (within LONG_BAND of the floor clearance) and on a
  staircase (USER 2026-12-02: not all starting on one layer); plates flat or (under 200 mm) on edge along Y, in the
  lowest quarter; critical parts centred and low; tiny parts in the cage; dense blocks at an angle with a small start
  and end (O-DENSE, O-RAMP) and never lined up in rows in one pose (P-NOARRAY); the density reported against HP's target.

    python -m unittest discover -s test -p "test_guide.py"        (about a minute)
"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import trimesh

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_rules as pr  # noqa: E402

R_ = REPO / "test" / "rules"


class GuideLayoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import fcl
        # evaluation mode (optimizer_evals) and room for compaction and the cross-section pass (they stop when they
        # converge): the layout then does not depend on how busy the machine is - under the automatic budgets of
        # 'quick' a pass cut by the clock at another move left a plate at 43 mm against a limit of 38 mm
        s = cls.s = pc.Settings.from_dict(dict(learn_log=False, use_learned="off", seed=0, workers=1, optimizer_evals=60,
                                               run_time="quick", compact_time=600.0, cs_time=600.0))
        tpl = []
        tpl += pc.load_file(R_ / "block_60.step", 3)
        tpl += pc.load_file(R_ / "plate_150x100x3.step", 3)
        tpl += pc.load_file(R_ / "rod_260.step", 2)
        tpl += pc.load_file(R_ / "rod_150.step", 3)
        tpl += pc.load_file(R_ / "bracket_holes.step", 4, rules=dict(holes_critical=True))
        tpl += pc.load_file(R_ / "tube_60x40.step", 2)
        tpl += pc.load_file(REPO / "test" / "F_clamp_ring.step", 2, rules=dict(critical=True))
        cube = pc.Template(name="tiny", source="tiny.stl", mesh=trimesh.creation.box((6.0, 6.0, 6.0)), qty=6, uid="tiny")
        pc.analyze(cube)
        tpl.append(cube)
        cls.tpl = tpl
        with tempfile.TemporaryDirectory() as d:
            cls.summ, cls.placed, cls.unplaced = pc.pack(tpl, s, str(Path(d) / "k"), "tessellated", False,
                                                         log=lambda m: None, formats=())
        cls.W = {}
        for p in cls.placed:
            V = np.asarray(p.template.mesh.vertices, float) @ np.asarray(p.R, float).T + np.asarray(p.t, float)
            cls.W[p.name] = (p, V.min(0), V.max(0))
        cls.objs = {}
        for n, (p, _, _) in cls.W.items():
            m = p.template.mesh
            b = fcl.BVHModel()
            b.beginModel(len(m.vertices), len(m.faces))
            b.addSubModel(np.asarray(m.vertices, float), np.asarray(m.faces, np.int32))
            b.endModel()
            cls.objs[n] = fcl.CollisionObject(b, fcl.Transform(np.asarray(p.R, float), np.asarray(p.t, float)))

    def base(self, n):
        return n.rsplit("_", 1)[0]

    def copies(self, name):
        return [p for p in self.placed if self.base(p.name) == name]

    def test_placed_and_inside(self):
        self.assertEqual(self.unplaced, [])
        box = np.asarray(self.s.box, float)
        for n, (_, lo, hi) in self.W.items():
            self.assertTrue(np.all(lo >= self.s.wall_xy * np.array([1, 1, 0]) - 1e-6) and lo[2] >= self.s.wall_z - 1e-6, n)
            self.assertTrue(np.all(hi[:2] <= box[:2] - self.s.wall_xy + 1e-6) and hi[2] <= box[2] - self.s.wall_top + 1e-6, n)
        self.assertGreaterEqual(self.s.wall_z, 10.0)                  # 10-20 mm from the walls of the build volume

    def test_gaps(self):
        import fcl
        dense = {t.name for t in self.tpl if (t.info or {}).get("dense")}
        self.assertIn("block_60", dense)
        in_cage = {n for n, (p, _, _) in self.W.items() if (p.template.info or {}).get("in_cage") or p.template.source == pc.CAGE_SRC}
        names = sorted(self.objs)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                if a in in_cage and b in in_cage:
                    continue                                          # the cage holds its contents at the cage gap
                la, ha, lb, hb = self.W[a][1], self.W[a][2], self.W[b][1], self.W[b][2]
                if np.any(la - hb > 20) or np.any(lb - ha > 20):
                    continue
                r = fcl.DistanceResult()
                fcl.distance(self.objs[a], self.objs[b], fcl.DistanceRequest(), r)
                need = self.s.dense_gap if (self.base(a) in dense or self.base(b) in dense) else self.s.gap
                self.assertGreaterEqual(r.min_distance, need - 1e-3, (a, b))
        self.assertGreaterEqual(self.s.dense_gap, 15.0)

    def test_long_parts_low_and_staggered(self):
        rods = self.copies("rod_260") + self.copies("rod_150")
        for p in rods:
            e = self.W[p.name][2] - self.W[p.name][1]
            self.assertEqual(int(np.argmax(e)), 1, p.name)                # lying, long axis along Y
            self.assertLessEqual(self.W[p.name][1][2], self.s.wall_z + pc.LONG_BAND + 1.0, p.name)
        zb = sorted(float(self.W[p.name][1][2]) for p in rods)
        levels = 1 + sum(1 for a, b in zip(zb, zb[1:]) if b - a >= 2.0)
        self.assertGreaterEqual(levels, 3, zb)                            # a staircase, not one layer

    def test_plates_and_critical_parts(self):
        H = max(float(v[2][2]) for v in self.W.values())
        for p in self.copies("plate_150x100x3"):
            e = self.W[p.name][2] - self.W[p.name][1]
            self.assertTrue(int(np.argmin(e)) == 2 or int(np.argmax(e)) == 1, p.name)   # flat, or on edge along Y
            self.assertLessEqual(self.W[p.name][1][2], 0.25 * H + 1e-6, p.name)
        cen = np.asarray(self.s.box[:2], float) / 2
        others = [float(np.linalg.norm((v[1][:2] + v[2][:2]) / 2 - cen)) for n, v in self.W.items()
                  if self.base(n) != "F_clamp_ring" and not (v[0].template.info or {}).get("in_cage")]
        for p in self.copies("F_clamp_ring"):
            d = float(np.linalg.norm((self.W[p.name][1][:2] + self.W[p.name][2][:2]) / 2 - cen))
            self.assertLessEqual(d, float(np.median(others)), p.name)
            self.assertLessEqual(self.W[p.name][1][2], 0.5 * H, p.name)

    def test_cage(self):
        cage = [p for p in self.placed if p.template.source == pc.CAGE_SRC]
        inside = {self.base(p.name) for p in self.placed if (p.template.info or {}).get("in_cage")}
        self.assertEqual((len(cage), inside), (1, {"tiny"}))

    def test_dense_parts_at_an_angle_not_in_rows(self):
        blocks = self.copies("block_60")
        for p in blocks:
            R = np.asarray(p.R, float)
            cz = float(np.max(np.abs(np.asarray(p.template.info["_obb_axes"]) @ R[2])))
            self.assertLess(cz, np.cos(np.radians(20)), p.name)        # no box axis near vertical
            self.assertLess(pr.ramp_term(p.template, R), 0.2, p.name)  # an edge or a corner first and last
        for i, a in enumerate(blocks):
            for b in blocks[i + 1:]:
                ma = (self.W[a.name][1] + self.W[a.name][2]) / 2
                mb = (self.W[b.name][1] + self.W[b.name][2]) / 2
                same = np.allclose(np.asarray(a.R, float), np.asarray(b.R, float), atol=1e-6)
                al = min(abs(ma[0] - mb[0]), abs(ma[1] - mb[1])) < pc.ALIGN_MM
                zo = self.W[a.name][1][2] < self.W[b.name][2][2] and self.W[b.name][1][2] < self.W[a.name][2][2]
                size = min(np.min(self.W[a.name][2][:2] - self.W[a.name][1][:2]), np.min(self.W[b.name][2][:2] - self.W[b.name][1][:2]))
                gap = max(abs(ma[0] - mb[0]) - size, abs(ma[1] - mb[1]) - size)
                self.assertFalse(same and al and zo and gap < size, (a.name, b.name))

    def test_density_reported(self):
        adv = [str(a) for a in (self.summ.get("advice") or []) if "density" in str(a).lower()]
        self.assertTrue(any("target" in a for a in adv), adv)


if __name__ == "__main__":
    unittest.main()
