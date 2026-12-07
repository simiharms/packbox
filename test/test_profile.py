"""knapsack 6.2, after the owner's build of 2026-12-07 16:46 (150 parts, quality 0.00: 30 clips on one level, three flat
frames on the floor, a 1 mm change of 73 %, a 5 mm change of 66 %, start and peak 1.96x; "a good cross section isnt
about lowest possible area fused but most continuous z-diagram without much jumps"; "if the largest change is 52 %
then the algorithm shall be smart enough to see that the respective [part] shall be tilted by 25-35 degree if
possible ... within the bounds of the penalty of the part"). What changed:
  * profile-aware placement: the placement's thermal term (P-JUMPS) for every copy, whatever its quality (it ran only
    for parts with a quality above 0); a grouped copy that opens a level judged with the copies that will join it;
    peaks and start against the density target's middle as J; never above the relaxed cap by more than TH_GROW_MM,
    never a P-LOW part out of its band
  * the cross-section pass: its height limit the compact height + the allowance (not the layout's own top + the
    allowance), and a move that raises the build top pays for it (CS_RAISE_GAIN)
  * compaction stops when it has gained nothing real for a quarter of its budget
  * the optimizer's finish: twice the reserve when the workers decode beside the main process, its FFTs a fair share of
    the CPUs, every candidate recorded (the report names the decoded, cut and skipped ones)
  * the report names stage budgets set by hand

    python -m unittest discover -s test -p "test_profile.py"        (about a minute)
"""
import copy
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_report as kr  # noqa: E402


def settings(**kw):
    d = dict(learn_log=False, use_learned="off", seed=0, workers=1, attempts=1, orient_level="fast", cage_small=False)
    d.update(kw)
    return pc.Settings.from_dict(d)


def templates():
    """16 thin discs and 3 thin plates (grouped families) and 8 blocks: at quality 0 without the thermal term every
    disc lies flat on one layer (one 4 mm layer of 16 x 10 cm2)"""
    import trimesh
    out = []
    for name, mesh, q, rules in (("disc", trimesh.creation.cylinder(radius=18.0, height=4.0, sections=48), 16, dict(grouping="grouped")),
                                 ("plate", trimesh.creation.box((90.0, 60.0, 4.0)), 3, dict(grouping="grouped")),
                                 ("blk", trimesh.creation.box((30.0, 20.0, 15.0)), 8, {})):
        t = pc.Template(name=name, source=name + ".stl", mesh=mesh, qty=q, uid=name, rules=dict(rules))
        pc.analyze(t)
        out.append(t)
    return out


def pack(**kw):
    s = settings(quality=0.0, optimize=False, compact=False, cross_section=False, box=(200.0, 200.0, 200.0), wall_z=5.0,
                 gap=5.0, **kw)
    with tempfile.TemporaryDirectory() as d:
        return pc.pack(templates(), s, str(Path(d) / "k"), "tessellated", False, log=lambda m: None, formats=())


class ProfilePlacementTest(unittest.TestCase):
    def test_quality_zero_steers_by_the_profile(self):
        """quality 0: the thermal term places every copy (before 6.2 it ran only for parts with a quality above 0) - the
        disc family stands up instead of one flat layer, the plates do not start flat on the floor together"""
        w = pc.TH_PLACE_W
        try:
            pc.TH_PLACE_W = 0.0
            off = pack()
        finally:
            pc.TH_PLACE_W = w
        on = pack()
        for summ, placed, unplaced in (off, on):
            self.assertEqual(len(unplaced), 0)
        jo, jn = off[0]["objective"]["terms"]["jumps"], on[0]["objective"]["terms"]["jumps"]
        self.assertLess(jn, 0.25 * jo, (jo, jn))
        self.assertLess(on[0]["jumps"]["peak_max"], 2.0)
        self.assertGreater(off[0]["jumps"]["peak_max"], 3.0)
        h = lambda res, n: {round(float(p.hi[2] - p.lo[2]), 1) for p in res[1] if p.template.name == n}
        self.assertEqual(h(off, "disc"), {4.0})                          # flat, all on one level
        self.assertGreater(min(h(on, "disc")), 10.0)                     # turned within the lock (quality 0: wide)
        lv = {round(float(p.lo[2]), 1) for p in on[1] if p.template.name == "disc"}
        self.assertEqual(len(lv), 1)                                     # U-GROUP (L1): still one level


class CrossSectionHeightTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import trimesh
        s = settings(box=(200.0, 200.0, 200.0), wall_xy=10.0, wall_z=5.0, wall_top=10.0, gap=5.0)
        pk = pc.Packer(s, log=None)
        blk = pc.Template(name="blk", source="blk.stl", mesh=trimesh.creation.box((40.0, 40.0, 40.0)), qty=2, uid="blk")
        pc.analyze(blk)
        pc.reclassify(blk, s)
        pk.prepare(blk)
        placed = []
        lo = np.asarray(pk.in_lo)
        bv = blk.mesh.vertices                                            # its locked orientation with the smallest box
        ib = min((i for i in range(blk.n_free) if pc.in_lock(blk, i)),
                 key=lambda i: float(np.prod(np.ptp(bv @ np.asarray(blk.orients[i], float).T, axis=0))))
        for c, dx in enumerate((0, int(round(90.0 / pk.pitch))), 1):        # 90 mm apart (tilted: 57 mm wide)
            abc = (int(lo[0]) + dx, int(lo[1]), int(lo[2]))
            res = pk._try(blk, ib, abc, placed, pk.lim_lo, pk.lim_hi, pk.part_gap(blk))
            R, tr, d, obj, vlo, vhi, _ = res
            g = pk.part_gap(blk)
            placed.append(pc.Placement(blk, c, R, tr, d, obj, ib, vlo, vhi, g, abc, pk.dil_of(g)))
        cls.pk, cls.s, cls.placed, cls.blk = pk, s, placed, blk

    def opt(self, H_min, allowance):
        ctx = pc.JobContext.default(self.s)
        ctx.H_min, ctx.allowance, ctx.A_ref = H_min, allowance, 1000.0
        self.pk.ctx = ctx
        return pc.CrossSectionOptimizer(self.pk, [self.blk], [copy.copy(p) for p in self.placed], ctx=ctx, unplaced=[])

    def test_limit_from_the_compact_height(self):
        """the allowance is over the compact height H_min (H_cap), never over the layout's own top: a layout raised by
        an earlier stage got a second allowance (a stand-in of the owner's build: 325 instead of 235 mm)"""
        H0 = max(float(p.hi[2]) for p in self.placed)
        o = self.opt(60.0, 20.0)                                         # cap above the top: up to it
        self.assertAlmostEqual(o.Hlim, self.s.wall_z + 80.0, places=6)
        o = self.opt(10.0, 20.0)                                         # cap below the top: no higher than the top
        self.assertAlmostEqual(o.Hlim, H0, places=6)
        o = self.opt(0.0, 20.0)                                          # no pre-pack (H_cap infinite): H0 + allowance
        self.assertAlmostEqual(o.Hlim, H0 + 20.0, places=6)

    def test_raise_price(self):
        """a move that raises the build top by a share x of its height pays CS_RAISE_GAIN x x the current cost"""
        o = self.opt(60.0, 20.0)
        H0 = float(o.tops.max())
        self.assertEqual(o.raise_price(1.0, H0, H0 - 5.0), 0.0)
        self.assertEqual(o.raise_price(1.0, H0 - 10.0, H0), 0.0)
        exp = pc.CS_RAISE_GAIN * 0.5 * 10.0 / (H0 - self.s.wall_z)
        self.assertAlmostEqual(o.raise_price(0.5, H0 - 10.0, H0 + 10.0), exp, places=9)


class CompactionStallTest(unittest.TestCase):
    def test_stops_without_real_gain(self):
        """nothing to gain: the search ends long before its budget (stagnation, or the failure limit first)"""
        summ, placed, unplaced = pack()
        old = (pc.COMPACT_STALL, pc.COMPACT_STALL_S, pc.COMPACT_STALL_N)
        try:
            pc.COMPACT_STALL, pc.COMPACT_STALL_S, pc.COMPACT_STALL_N = 0.0, 1.0, 2
            s = settings(quality=0.0, box=(200.0, 200.0, 200.0), wall_z=5.0, gap=5.0)
            pk = pc.Packer(s, log=None)
            ctx = pc.JobContext.default(s)
            pk.ctx = ctx
            fc = pc.FloorCompactor(pk, list({id(p.template): p.template for p in placed}.values()), placed, [], ctx=ctx)
            res = fc.run(120.0)
        finally:
            pc.COMPACT_STALL, pc.COMPACT_STALL_S, pc.COMPACT_STALL_N = old
        self.assertIn(res["stopped_by"], ("stagnation", "converged", "nothing to move"))
        self.assertLess(res["runtime_s"], 60.0)


class ReportTextTest(unittest.TestCase):
    def test_budgets_set_by_hand(self):
        self.assertEqual(kr._budgets_text(dict(run_time="normal")), "normal budgets")
        self.assertEqual(kr._budgets_text(dict(run_time="normal", optimizer_time=300, compact_time=300.0, cs_time=0)),
                         "normal budgets; set by hand: optimizer 300 s, compaction 300 s")

    def test_finish_line(self):
        opt = dict(finish=dict(rows=[[1, 1587.6, 2073.2, 31.7, "decoded"], [2, 1590.0, None, 80.0, "stopped"],
                                     [3, 1600.0, None, None, "skipped"]], reserve_s=160.0))
        txt = kr._finish_text(opt)
        self.assertIn("1 of 3", txt)
        self.assertIn("cut by the budget: #2", txt)
        self.assertIn("not started (budget): #3", txt)
        self.assertEqual(kr._finish_text(dict()), "")


if __name__ == "__main__":
    unittest.main()
