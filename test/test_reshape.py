"""knapsack 6.2, after the owner's run of 2026-12-03 (47 parts, floor mode 'always': "the parts were all pushed to the
floor and the global optimizer failed to make a smooth fade"): a 188 x 182 x 7 mm base plate lay flat on the floor and
made one 238 cm2 layer, 4.5 x the reference. What changed, and the review fixes of the same day:
  * reshape: a copy that alone makes a layer above the peak limit is stood up or tilted (its loosened orientations),
    the parts around and above it taken out and put back around it; judged by J
  * the cross-section pass's loosened second try and its safe-spacing retry run (a reassigned radius kept both out)
  * a flat part's loosened orientations: each tilt at the turn about Z with the smallest footprint, every kind (30,
    60 deg, upright) gets a place
  * the orientation rating once per shape (RATE_CACHE), the scarcity pre-pack with the job's own ratings
  * make room: turn records by the copy's new orientation, no relaxed tier with relax_orientation off, no tries for an
    oversize copy; the spread target's percent reading

    python -m unittest discover -s test -p "test_reshape.py"        (about a minute)
"""
import sys
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402

R_ = REPO / "test" / "rules"
PLATE = R_ / "base_plate_188x182.step"


def settings(**kw):
    d = dict(learn_log=False, use_learned="off", seed=0, workers=1, attempts=1, orient_level="fast")
    d.update(kw)
    return pc.Settings.from_dict(d)


def thin_tilt(t, R):
    """deg between the plate's thin axis and Z (0 = flat)"""
    c = abs(float(np.asarray(R, float)[2] @ np.asarray(t.info["_thin_axis"], float)))
    return float(np.degrees(np.arccos(min(1.0, c))))


class SpreadParseTest(unittest.TestCase):
    def test_percent_and_off(self):
        """percent when either end is above 1 (the CLI's '1 8' is 1-8 %, not 8-30 %); 'off' and 0 0 switch it off"""
        for v in ("1 8", [1, 8], (1.0, 8.0)):
            self.assertEqual(pc.spread_target(v), (0.01, 0.08))
        self.assertEqual(pc.spread_target([5, 8]), (0.05, 0.08))
        self.assertEqual(pc.spread_target([0.05, 0.08]), (0.05, 0.08))
        for v in ("off", [0, 0], [], None, False):
            self.assertEqual(pc.spread_target(v), ())


class RatingCacheTest(unittest.TestCase):
    def test_same_part_rated_once(self):
        """the same part rated again (a job run again, the Parts step and the packer) reads the stored rating; what a
        caller gets is a copy; a copy elsewhere in an assembly, other settings or rules are rated on their own (the
        rating and the analysis depend on the position: review of 2026-12-03)"""
        s = settings()
        a = pc.load_file(R_ / "bracket_holes.step", 1)[0]
        b = pc.load_file(R_ / "bracket_holes.step", 1)[0]
        for t in (a, b):
            pc.reclassify(t, s)
        pc.clear_rating_cache()
        pk = pc.Packer(s, log=None)
        pk.prepare(a)
        pk.prepare(b)
        self.assertEqual(pk.timing.get("rating_cache_hit_n"), 1)
        self.assertEqual(len(a.orients), len(b.orients))
        self.assertTrue(np.allclose(a.penalty, b.penalty))
        self.assertTrue(all(np.allclose(x, y) for x, y in zip(a.orients, b.orients)))
        a.penalty[0] += 5.0; a.orients[0][0, 0] += 1.0                       # the cache keeps its own copy
        c = pc.load_file(R_ / "bracket_holes.step", 1)[0]; pc.reclassify(c, s)
        pk.prepare(c)
        self.assertTrue(np.allclose(c.penalty, b.penalty))
        m = pc.load_file(R_ / "bracket_holes.step", 1)[0]
        m.mesh = m.mesh.copy(); m.mesh.apply_translation((123.4, -55.5, 7.25)); pc.reclassify(m, s)
        self.assertNotEqual(pc.rating_key(m, s), pc.rating_key(c, s))       # moved: rated on its own
        s2 = settings(quality=0.2)
        d = pc.load_file(R_ / "bracket_holes.step", 1)[0]; pc.reclassify(d, s2)
        self.assertNotEqual(pc.rating_key(d, s2), pc.rating_key(c, s))
        e = pc.load_file(R_ / "bracket_holes.step", 1)[0]; e.rules = dict(critical=True); pc.reclassify(e, s)
        self.assertNotEqual(pc.rating_key(e, s), pc.rating_key(c, s))


class FlatLooseTest(unittest.TestCase):
    def test_plate_tilts_small_footprint(self):
        """the ribbed base plate rates best lying flat; its loosened orientations are 30 deg tilts at the turn with the
        smallest footprint (not 259 x 227 mm from a lock turned 45 deg), each pose once"""
        s = settings(orient_level="normal")
        t = pc.load_file(PLATE, 1)[0]
        pc.reclassify(t, s)
        pk = pc.Packer(s, log=None)
        pk.prepare(t)
        self.assertTrue(t.info.get("plate"))
        best = int(np.argmin(t.penalty[:t.n_free]))
        self.assertLess(thin_tilt(t, t.orients[best]), 1.0)                  # flat is the rule book's best
        li = sorted(pk.add_loose(t))
        self.assertTrue(li)
        hv = t.mesh.convex_hull.vertices
        for i in li:
            e = np.ptp(hv @ np.asarray(t.orients[i], float).T, axis=0)
            self.assertLess(e[0] * e[1], 215.0 * 215.0)                     # not a 45 deg footprint (259 x 227)
            self.assertGreater(thin_tilt(t, t.orients[i]), 20.0)             # tilted, never a few degrees
            self.assertLessEqual(float(t.penalty[i]), t.pen_lock + pc.loose_band(t, s) + 1e-9)
        poses = [np.asarray(t.orients[i], float) for i in li]
        for x in range(len(poses)):
            for y in range(x + 1, len(poses)):
                self.assertGreaterEqual(float(np.abs(poses[x] - poses[y]).max()), 0.02)


class ReshapeTest(unittest.TestCase):
    """the owner's case in small: the plate flat on the floor, blocks standing on it, a full floor around - reshape
    takes them out, tilts the plate low and puts the blocks back; the cross-section pass's loosened second try runs"""

    @classmethod
    def setUpClass(cls):
        import trimesh
        s = settings(box=(240.0, 240.0, 200.0), wall_xy=10.0, wall_z=5.0, wall_top=10.0, gap=5.0, cage_small=False,
                     orient_level="normal")
        pk = pc.Packer(s, log=None)
        plate = pc.load_file(PLATE, 1)[0]
        blk = pc.Template(name="blk", source="blk.stl", mesh=trimesh.creation.box((40.0, 40.0, 40.0)), qty=4, uid="blk")
        pc.analyze(blk)
        for t in (plate, blk):
            pc.reclassify(t, s)
            pk.prepare(t)
        pk.ctx = ctx = pc.JobContext.default(s)
        ctx.A_ref = 4000.0                                                # 40 cm2: the plate alone is ~7x over the limit
        placed = []

        def put(t, c, i, abc):
            res = pk._try(t, i, abc, placed, pk.lim_lo, pk.lim_hi, pk.part_gap(t))
            assert res is not None, (t.name, abc)
            R, tr, d, obj, vlo, vhi, _ = res
            g = pk.part_gap(t)
            placed.append(pc.Placement(t, c, R, tr, d, obj, i, vlo, vhi, g, tuple(abc), pk.dil_of(g)))

        hv = plate.mesh.convex_hull.vertices
        area = lambda i: float(np.prod(np.ptp(hv @ np.asarray(plate.orients[i], float).T, axis=0)[:2]))
        flat = [i for i in range(plate.n_free) if pc.in_lock(plate, i) and thin_tilt(plate, plate.orients[i]) < 1.0]
        i0 = min(flat, key=area)                                          # flat, turned to its own axes
        lo = np.asarray(pk.in_lo)
        vox = lambda mm: int(round(mm / pk.pitch))
        put(plate, 1, i0, (int(lo[0]) + 2, int(lo[1]) + 2, int(lo[2])))
        top = int(np.ceil((float(placed[0].hi[2]) + pk.part_gap(blk) + 1.0) / pk.pitch))   # a solid block: dense gap
        bv = blk.mesh.vertices                                            # its locked orientation with the smallest box
        ib = min((i for i in range(blk.n_free) if pc.in_lock(blk, i)),
                 key=lambda i: float(np.prod(np.ptp(bv @ np.asarray(blk.orients[i], float).T, axis=0))))
        for c, (dx, dy) in enumerate(((15, 15), (110, 15), (15, 110), (110, 110)), 1):
            put(blk, c, ib, (int(lo[0]) + vox(dx), int(lo[1]) + vox(dy), top))
        cls.pk, cls.ctx, cls.s, cls.placed, cls.plate, cls.blk = pk, ctx, s, placed, plate, blk

    def test_1_cross_section_loose_try_runs(self):
        """with r reassigned, relocate's loosened second try and its safe retry never ran (6.0 - 6.2)"""
        import copy
        opt = pc.CrossSectionOptimizer(self.pk, [self.plate, self.blk], [copy.copy(p) for p in self.placed], ctx=self.ctx,
                                       unplaced=[])
        calls = []
        orig = opt.relocate

        def spy(k, cur, r=None, loose=False):
            calls.append(loose)
            return orig(k, cur, r, loose)
        opt.relocate = spy
        k = 0
        opt.stamp(opt.placed[k], -1)
        orig(k, opt.cost(opt.A)[0])
        self.assertIn(True, calls)

    def test_2_reshape_tilts_the_plate(self):
        import copy
        placed = [copy.copy(p) for p in self.placed]
        fc = pc.FloorCompactor(self.pk, [self.plate, self.blk], placed, [], ctx=self.ctx)
        cands = fc.reshape_candidates()
        self.assertTrue(cands and fc.placed[cands[0][1]].template is self.plate)
        J0 = fc.J()
        kept, tries, names = fc.reshape(max_tries=4)
        self.assertEqual(kept, 1, (kept, tries))
        p = next(q for q in fc.placed if q.template is self.plate)
        self.assertTrue(pc.is_loose(p))
        self.assertGreater(thin_tilt(self.plate, p.R), 20.0)
        self.assertLess(fc.J(), J0)
        self.assertEqual(len(fc.placed), 5)                               # every part back (each by the exact gap check)
        self.assertLess(float(p.lo[2]), fc.s.wall_z + 0.25 * (fc.height() - fc.s.wall_z) + 1e-6)   # P-LOW: low


class LockAlternativeTest(unittest.TestCase):
    def test_low_quality_turns_within_the_lock(self):
        """the owner's build of 2026-12-07 (quality 0.15, a flat frame on the floor, start 2.1x the reference): a wide
        lock holds tilted orientations - reshape and the cross-section pass use them, free but for J's quality term;
        with loosening off too"""
        s = settings(box=(240.0, 240.0, 200.0), wall_xy=10.0, wall_z=5.0, wall_top=10.0, gap=5.0, cage_small=False,
                     orient_level="normal", quality=0.15, loosen="off")
        pk = pc.Packer(s, log=None)
        plate = pc.load_file(PLATE, 1)[0]
        pc.reclassify(plate, s)
        pk.prepare(plate)
        pk.ctx = ctx = pc.JobContext.default(s)
        ctx.A_ref = 4000.0
        hv = plate.mesh.convex_hull.vertices
        area = lambda i: float(np.prod(np.ptp(hv @ np.asarray(plate.orients[i], float).T, axis=0)[:2]))
        flat = [i for i in range(plate.n_free) if pc.in_lock(plate, i) and thin_tilt(plate, plate.orients[i]) < 1.0]
        tilted = [i for i in range(plate.n_free) if pc.in_lock(plate, i) and thin_tilt(plate, plate.orients[i]) > 20.0]
        self.assertTrue(flat and tilted)                                  # the wide lock holds both
        i0 = min(flat, key=area)
        lo = np.asarray(pk.in_lo)
        res = pk._try(plate, i0, (int(lo[0]) + 2, int(lo[1]) + 2, int(lo[2])), [], pk.lim_lo, pk.lim_hi, pk.part_gap(plate))
        R, tr, d, obj, vlo, vhi, _ = res
        g = pk.part_gap(plate)
        p = pc.Placement(plate, 1, R, tr, d, obj, i0, vlo, vhi, g, (int(lo[0]) + 2, int(lo[1]) + 2, int(lo[2])), pk.dil_of(g))
        opt = pc.CrossSectionOptimizer(pk, [plate], [p], ctx=ctx, unplaced=[])
        alts = opt.pk_lock_alts(plate, i0)
        self.assertTrue(alts and all(pc.in_lock(plate, i) for i in alts))
        self.assertTrue(any(thin_tilt(plate, plate.orients[i]) > 10.0 for i in alts))
        fc = pc.FloorCompactor(pk, [plate], [p], [], ctx=ctx)
        cands = fc.reshape_candidates()
        self.assertTrue(cands)
        kept, tries, names = fc.reshape(max_tries=4)
        self.assertEqual(kept, 1, (kept, tries))
        self.assertTrue(pc.in_lock(plate, p.orient_index) and not pc.is_loose(p))      # turned within its lock
        self.assertGreater(thin_tilt(plate, p.R), 10.0)                                   # no longer flat


class SparseBuildTest(unittest.TestCase):
    """the owner's build of 2026-12-07: 1.3 % density, 47 mm above its compact height ('extra z axis space for not
    much benefit but huge damage'), and 'a good cross section isn't about lowest possible area fused but most
    continuous z-diagram without much jumps'"""

    def test_height_counts_as_scarce_below_the_target(self):
        import knapsack_audit as pa
        s = settings()                                                   # default box, target 5-8 %
        sc_h, d_c = pc.height_scarcity(214500.0, 96.2, 0.0, s)          # that build: 215 cm3, compact 96 mm
        self.assertAlmostEqual(d_c, 214500.0 / (380 * 284 * (96.2 + s.wall_z)), places=6)
        self.assertEqual(sc_h, 1.0)                                      # below half the target's lower end
        self.assertEqual(pc.height_scarcity(1.5e6, 150.0, 0.0, s)[0], 0.0)   # a well filled roomy build: as before
        mid = pc.height_scarcity(0.0375 * 380 * 284 * (100.0 + s.wall_z), 100.0, 0.0, s)[0]   # 3.75 %: half way
        self.assertAlmostEqual(mid, 0.5, places=6)
        self.assertEqual(pa.height_scarcity(214500.0, 96.2, 0.0, s)[0], sc_h)   # the audit's own reading
        off = settings(spread_density=[])
        self.assertEqual(pc.height_scarcity(214500.0, 96.2, 0.0, off), (0.0, None))

    def test_peaks_against_the_target_area(self):
        """a sparse build's start of 2x its own small mean is no peak against a normally filled layer; the jumps
        (continuity) are measured as before"""
        import knapsack_audit as pa
        A = np.r_[np.zeros(10), np.full(10, 4600.0), np.full(200, 2000.0)]
        a0 = pc.jump_terms(A, 0.4, A_ref=2230.0)
        a1 = pc.jump_terms(A, 0.4, A_ref=2230.0, A_pk=7000.0)
        self.assertGreater(a0["onset_max"], 2.0)
        self.assertLess(a1["onset_max"], 1.0)
        self.assertEqual(a0["jumps"], a1["jumps"])                       # continuity unchanged
        self.assertLess(a1["cost"], a0["cost"])
        m = pa.profile_jumps(A, 2230.0, 0.4, 0.25, 1.5, A_pk=7000.0)
        self.assertAlmostEqual(m["onset"], a1["onset_max"], places=6)
        self.assertAlmostEqual(pa.peak_area(settings()), 0.065 * 380 * 284, places=3)

    def test_scarcity_reports_it(self):
        import trimesh
        s = settings(box=(380.0, 284.0, 380.0), cage_small=False)
        blk = pc.Template(name="blk", source="blk.stl", mesh=trimesh.creation.box((20.0, 20.0, 20.0)), qty=1, uid="blk")
        pk = pc.Packer(s, log=None)
        pc.analyze(blk); pc.reclassify(blk, s); pk.prepare(blk)
        ctx, info = pc.scarcity([blk], s)
        self.assertEqual(info["sc"], 0.0)
        self.assertEqual(info["sc_height"], 1.0)
        self.assertAlmostEqual(ctx.sch, 1.0)
        self.assertAlmostEqual(info["floor_weight"], float(s.floor_weight))
        self.assertAlmostEqual(info["allowance_mm"], float(s.cs_extra_height or 0.0), places=1)
        self.assertAlmostEqual(info["area_peak_cm2"], 0.065 * 380 * 284 / 100.0, places=1)


class TwoPlatesTest(unittest.TestCase):
    def test_both_plates_tilt(self):
        """two of the base plates flat side by side: reshape tilts the first, and the second's move takes the first out
        and puts it back loosened (it used to go back flat: the second stayed flat)"""
        s = settings(box=(394.0, 240.0, 250.0), wall_xy=10.0, wall_z=5.0, wall_top=10.0, gap=5.0, cage_small=False,
                     orient_level="normal")
        pk = pc.Packer(s, log=None)
        plate = pc.load_file(PLATE, 2)[0]
        pc.reclassify(plate, s)
        pk.prepare(plate)
        pk.ctx = ctx = pc.JobContext.default(s)
        ctx.A_ref = 4000.0
        hv = plate.mesh.convex_hull.vertices
        ext = lambda i: np.ptp(hv @ np.asarray(plate.orients[i], float).T, axis=0)
        flat = [i for i in range(plate.n_free) if pc.in_lock(plate, i) and thin_tilt(plate, plate.orients[i]) < 1.0]
        i0 = min(flat, key=lambda i: (ext(i)[0], ext(i)[0] * ext(i)[1]))
        placed = []

        def put(c, abc):
            res = pk._try(plate, i0, abc, placed, pk.lim_lo, pk.lim_hi, pk.part_gap(plate))
            self.assertIsNotNone(res)
            R, tr, d, obj, vlo, vhi, _ = res
            g = pk.part_gap(plate)
            placed.append(pc.Placement(plate, c, R, tr, d, obj, i0, vlo, vhi, g, tuple(abc), pk.dil_of(g)))
        lo = np.asarray(pk.in_lo)
        put(1, (int(lo[0]), int(lo[1]), int(lo[2])))
        put(2, (int(np.ceil((float(placed[0].hi[0]) + pk.part_gap(plate) + 1.0) / pk.pitch)), int(lo[1]), int(lo[2])))
        fc = pc.FloorCompactor(pk, [plate], placed, [], ctx=ctx)
        J0 = fc.J()
        kept, tries, names = fc.reshape(max_tries=8)
        self.assertEqual(kept, 2, (kept, tries, names))
        self.assertTrue(all(pc.is_loose(q) and thin_tilt(plate, q.R) > 20.0 for q in fc.placed))
        self.assertLess(fc.J(), J0)


class ScarcityOversizeTest(unittest.TestCase):
    def test_oversize_out_of_the_volume(self):
        """an oversize part (it fits the empty box in no orientation) is out of the scarcity volume: the pre-pack's
        clones are compared by name (by identity it was never excluded)"""
        import trimesh
        s = settings(box=(200.0, 200.0, 200.0), cage_small=False)
        blk = pc.Template(name="blk", source="blk.stl", mesh=trimesh.creation.box((40.0, 40.0, 40.0)), qty=2, uid="blk")
        big = pc.Template(name="big", source="big.stl", mesh=trimesh.creation.box((700.0, 40.0, 40.0)), qty=1, uid="big")
        pk = pc.Packer(s, log=None)
        for t in (blk, big):
            pc.analyze(t); pc.reclassify(t, s); pk.prepare(t)
        ctx, info = pc.scarcity([blk, big], s)
        self.assertEqual(info["oversize"], ["big"])
        self.assertAlmostEqual(info["exact"]["vol"], 2 * 40.0 ** 3, delta=1.0)


class MakeRoomTurnTest(unittest.TestCase):
    def test_turn_rule_and_oversize(self):
        """a copy put into its lock or a loosened orientation has no turn record; a relaxed one gets one (kept when it
        has one); an oversize copy gets no tries"""
        import trimesh
        s = settings(box=(210.0, 100.0, 60.0), wall_xy=10.0, wall_z=10.0, wall_top=10.0, gap=5.0, cage_small=False)
        pk = pc.Packer(s, log=None)
        t = pc.Template(name="blk", source="blk.stl", mesh=trimesh.creation.box((85.0, 60.0, 30.0)), qty=1, uid="blk")
        big = pc.Template(name="big", source="big.stl", mesh=trimesh.creation.box((300.0, 250.0, 200.0)), qty=1, uid="big")
        for x in (t, big):
            pc.analyze(x); pk.prepare(x)
        pk.ctx = ctx = pc.JobContext.default(s)
        i = int(np.argmin(t.penalty[:t.n_free]))
        lo = np.asarray(pk.in_lo)
        res = pk._try(t, i, (int(lo[0]), int(lo[1]), int(lo[2])), [], pk.lim_lo, pk.lim_hi, pk.part_gap(t))
        R, tr, d, obj, vlo, vhi, _ = res
        g = pk.part_gap(t)
        p = pc.Placement(t, 1, R, tr, d, obj, i, vlo, vhi, g, (0, 0, 0), pk.dil_of(g))
        fc = pc.FloorCompactor(pk, [t, big], [p], [(big, 1)], ctx=ctx)
        self.assertEqual(fc.room_left(), [])
        self.assertEqual(fc.make_room(budget=5.0), (0, 0))
        out = [j for j in range(len(t.orients)) if not pc.in_lock(t, j)]
        p.turn = None
        fc._set_turn(p, i, set(), [], "make room", vlo)
        self.assertIsNone(p.turn)
        if out:
            fc._set_turn(p, out[0], set(), [], "make room", vlo)
            self.assertIsInstance(p.turn, dict)
            rec = p.turn
            fc._set_turn(p, out[0], set(), [], "make room", vlo)
            self.assertIs(p.turn, rec)
            t.loose_idx = {out[0]}
            fc._set_turn(p, out[0], set(), [], "make room", vlo)
            self.assertIsNone(p.turn if pc.loose_band(t, s) > 0 else None)


class HandTurnedTest(unittest.TestCase):
    def test_loosened_copy_is_no_hand_turn(self):
        import knapsack_audit as pa
        summ = dict(manual_edits=dict(n_moves=2, spun_out_of_lock=["a_1"]),
                    relaxed_search=dict(turns={"r_1": {}}), loosened=dict(copies=[dict(copy="l_1")]))
        f = pa.hand_turned(summ)
        self.assertTrue(f("a_1"))
        self.assertFalse(f("r_1"))
        self.assertFalse(f("l_1"))
        self.assertTrue(f("x_1"))


if __name__ == "__main__":
    unittest.main()
