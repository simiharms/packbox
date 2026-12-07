"""knapsack 6.3, after the owner's build of 2026-12-07 16:46 (150 parts, quality 0.00: 30 clips on one level, three flat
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
  * USER 2026-12-07: grouped copies side by side in one orientation with their bottoms staggered within a band
    (group_stagger, default 10 mm; 0 = one plane) - a level is the band, the placement picks each copy's height in it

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
    kw.setdefault("group_stagger", 0.0)                                 # the families' own steps: one plane
    s = settings(quality=0.0, optimize=False, compact=False, cross_section=False, box=(200.0, 200.0, 200.0), wall_z=5.0,
                 gap=5.0, **kw)
    with tempfile.TemporaryDirectory() as d:
        return pc.pack(templates(), s, str(Path(d) / "k"), "tessellated", False, log=lambda m: None, formats=())


class ProfilePlacementTest(unittest.TestCase):
    def test_quality_zero_steers_by_the_profile(self):
        """quality 0: the thermal term places every copy (before 6.3 it ran only for parts with a quality above 0) - the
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

    def opt(self, H_min, allowance, extra=0.0):
        s = pc.Settings.from_dict(dict(self.s.__dict__, cs_extra_height=extra))
        ctx = pc.JobContext.default(s)
        ctx.H_min, ctx.allowance, ctx.A_ref = H_min, allowance, 1000.0
        self.pk.ctx, self.pk.s = ctx, s
        return pc.CrossSectionOptimizer(self.pk, [self.blk], [copy.copy(p) for p in self.placed], ctx=ctx, unplaced=[])

    def test_limit_from_the_compact_height(self):
        """the allowance is over the compact height H_min (H_cap), never over a layout an earlier stage raised (a
        stand-in of the owner's build: 325 instead of 235 mm), never more than the old H0 + allowance (a floor-first
        build keeps its top) and never below the top; the owner's own extra height for the pass over the top as
        before"""
        H0 = max(float(p.hi[2]) for p in self.placed)
        o = self.opt(60.0, 20.0)                                         # cap above the top: the allowance over it
        self.assertAlmostEqual(o.Hlim, H0 + 20.0, places=6)
        o = self.opt(H0 - self.s.wall_z + 5.0, 20.0)                     # cap 25 mm above the top: up to the cap
        self.assertAlmostEqual(o.Hlim, H0 + 20.0, places=6)
        o = self.opt(H0 - self.s.wall_z - 10.0, 20.0)                    # cap 10 mm above the top
        self.assertAlmostEqual(o.Hlim, H0 + 10.0, places=6)
        o = self.opt(10.0, 20.0)                                         # cap below the top: no higher than the top
        self.assertAlmostEqual(o.Hlim, H0, places=6)
        o = self.opt(0.0, 20.0)                                          # no pre-pack (H_cap infinite): H0 + allowance
        self.assertAlmostEqual(o.Hlim, H0 + 20.0, places=6)
        o = self.opt(10.0, 20.0, extra=30.0)                             # the owner's extra height: over the top
        self.assertAlmostEqual(o.Hlim, H0 + 30.0, places=6)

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
            pc.COMPACT_STALL, pc.COMPACT_STALL_S, pc.COMPACT_STALL_N = 0.0, 0.0, 2      # stall after 2 tries
            s = settings(quality=0.0, box=(200.0, 200.0, 200.0), wall_z=5.0, gap=5.0)
            pk = pc.Packer(s, log=None)
            ctx = pc.JobContext.default(s)
            pk.ctx = ctx
            fc = pc.FloorCompactor(pk, list({id(p.template): p.template for p in placed}.values()), placed, [], ctx=ctx)
            res = fc.run(120.0)
        finally:
            pc.COMPACT_STALL, pc.COMPACT_STALL_S, pc.COMPACT_STALL_N = old
        self.assertEqual(res["stopped_by"], "stagnation")               # not the failure limit (54 tries)
        self.assertLess(res["tried"], 20)


class StaggerTest(unittest.TestCase):
    """USER 2026-12-07: identical copies side by side in one orientation, their bottoms a few mm apart (group_stagger)
    - their start a ramp instead of one step of the fused area"""

    def test_levels_as_a_band(self):
        zb = [5.0, 5.5, 9.0, 14.0, 14.9, 16.0, 30.0]
        lab, lv = pc.family_levels(zb)                                  # one plane: split at every step over 1 mm
        self.assertEqual(len(lv), 5)
        lab, lv = pc.family_levels(zb, 10.0)                            # a 10 mm band from each level's lowest bottom
        self.assertEqual(lab.tolist(), [0, 0, 0, 0, 0, 1, 2])
        self.assertEqual(lv, [5.0, 16.0, 30.0])
        lab, lv = pc.family_levels([0.0, 6.0, 12.0, 18.0], 6.5)          # no chain: 0..6 and 12..18
        self.assertEqual(lab.tolist(), [0, 0, 1, 1])
        self.assertEqual(pc.stagger_band(settings(group_stagger=0)), pc.LEVEL_TOL)
        self.assertEqual(pc.stagger_band(settings()), 10.0)             # the default
        self.assertEqual(pc.stagger_band(settings(), 4.0), 4.0)         # at most the copy height: no stacking in a level
        self.assertEqual(pc.stagger_band(settings(), 0.5), pc.LEVEL_TOL)
        self.assertEqual(settings(group_stagger=float("inf")).group_stagger, 0.0)          # invalid: one plane
        self.assertEqual(settings(group_stagger=500).group_stagger, pc.STAGGER_MAX)

    def test_family_ramps_on_one_level(self):
        """24 clips in one fixed orientation: one level of staggered bottoms (within the band) instead of a split; the
        audit's U-GROUP level row passes against the band"""
        import trimesh
        import knapsack_audit as ka

        def tpl():
            t = pc.Template(name="clip", source="clip.stl", mesh=trimesh.creation.box((20.0, 14.0, 22.0)), qty=24, uid="clip",
                            rules=dict(grouping="grouped", orientation="fixed", R=np.eye(3).tolist()))
            b = pc.Template(name="blk", source="blk.stl", mesh=trimesh.creation.box((30.0, 20.0, 15.0)), qty=8, uid="blk")
            for x in (t, b):
                pc.analyze(x)
            return [t, b]
        res = {}
        for st in (0.0, 10.0):
            T = tpl()
            s = settings(quality=0.0, optimize=False, compact=False, cross_section=False, box=(200.0, 200.0, 200.0),
                         wall_z=5.0, gap=5.0, group_stagger=st)
            with tempfile.TemporaryDirectory() as d:
                res[st] = (T, s) + pc.pack(T, s, str(Path(d) / "k"), "tessellated", False, log=lambda m: None, formats=())
        T, s, summ, placed, unplaced = res[10.0]
        self.assertEqual(len(unplaced), 0)
        zb = np.array([float(p.lo[2]) for p in placed if p.template.name == "clip"])
        g = next(x for x in summ["groups"] if x["template"] == "clip")
        self.assertEqual(len(g["levels_mm"]), 1, g)
        self.assertGreater(float(np.ptp(zb)), pc.LEVEL_TOL)             # staggered: the band was used ...
        self.assertLessEqual(float(np.ptp(zb)), 10.0 + 1e-6)            # ... and kept
        j0, j10 = res[0.0][2]["jumps"], summ["jumps"]
        self.assertLess(j10["cost"], j0["cost"], (j0, j10))             # the jump cost J counts: lower staggered
        rows = [r for r in ka.audit(summ, placed, unplaced, T, s) if r["rule"] in ("U-GROUP", "GROUP") and r["part"].startswith("clip")]
        lvl = [r for r in rows if r["part"] == "clip: level"]
        self.assertTrue(lvl and lvl[0]["status"] == "PASS", lvl)
        self.assertFalse([r for r in rows if r["status"] == "FAIL"], rows)

    def test_level_room(self):
        """the room check of a level that a copy would open: a greedy fill of the layer's free anchors, each copy
        blocking what its pair mask covers - a free 180 mm square holds a grid of 20 x 14 mm boxes, a strip one row"""
        import trimesh
        s = settings(box=(200.0, 200.0, 200.0), wall_xy=10.0, wall_z=5.0, gap=5.0)
        pk = pc.Packer(s, log=None)
        t = pc.Template(name="b", source="b.stl", mesh=trimesh.creation.box((20.0, 14.0, 22.0)), qty=60, uid="b",
                        rules=dict(orientation="fixed", R=np.eye(3).tolist()))
        pc.analyze(t)
        pc.reclassify(t, s)
        pk.prepare(t)
        i, r = 0, pk.dil_of(pk.part_gap(t))
        K = pk.kernel(t, i)[0]
        M = np.zeros((int(pk.N[0]), int(pk.N[1])), bool)
        M[pk.in_lo[0]:pk.in_hi[0] - K.shape[0] + 1, pk.in_lo[1]:pk.in_hi[1] - K.shape[1] + 1] = True
        n = pk._level_room(t, i, r, M, 200)
        g = (pc.packer_spacing(pk.part_gap(t), pk.pitch) + 1) * pk.pitch            # the packer's spacing
        grid = int((180.0 + g) // (20.0 + g)) * int((180.0 + g) // (14.0 + g))
        self.assertGreaterEqual(n, int(0.8 * grid))
        self.assertLessEqual(n, grid + 2)
        self.assertEqual(pk._level_room(t, i, r, M, 5), 5)                          # up to need
        S = np.zeros_like(M)
        S[pk.in_lo[0]:pk.in_hi[0] - K.shape[0] + 1, pk.in_lo[1]] = True             # one row of anchors
        self.assertEqual(pk._level_room(t, i, r, S, 200), int((180.0 + g) // (20.0 + g)))
        self.assertEqual(pk._level_room(t, i, r, np.zeros_like(M), 5), 0)

    def test_old_job_is_one_plane(self):
        """a summary from before the stagger (no group_stagger) is judged as one plane"""
        import knapsack_audit as ka
        self.assertEqual(ka._settings_ns(dict(box=[200, 200, 200])).group_stagger, 0.0)
        self.assertEqual(ka._settings_ns(dict(box=[200, 200, 200], group_stagger=8.0)).group_stagger, 8.0)
        import knapsack_edit as ke
        self.assertEqual(ke.record_settings(dict(settings=dict(box=[200, 200, 200]))).group_stagger, 0.0)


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

    def test_release_named(self):
        """the report and the app name the release with its date (USER 2026-12-07: a report of the morning and one of
        the evening both said 6.2); the Setup page names the release that packed the build"""
        now = f"{pc.__version__} ({pc.__date__})"
        self.assertEqual(kr._release("6.3", "2026-12-07"), "6.3 (2026-12-07)")
        self.assertEqual(kr._release("6.2", None), "6.2")
        self.assertEqual(kr._engine_text(dict(engine=dict(version=pc.__version__, date=pc.__date__))), f"knapsack {now}")
        self.assertEqual(kr._engine_text(dict(engine=dict(version="9.9", date="2099-01-01"))),
                         f"knapsack 9.9 (2099-01-01) (this report: knapsack {now})")
        self.assertEqual(kr._engine_text(dict()), f"knapsack before 6.3 (this report: knapsack {now})")
        self.assertEqual(kr._engine_text(dict(engine="junk")), f"knapsack before 6.3 (this report: knapsack {now})")


if __name__ == "__main__":
    unittest.main()
