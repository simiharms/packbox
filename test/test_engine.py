"""unit tests of the packing engine's exact speed-ups (knapsack 6): the FFT correlation of FreeSpace without the x / y
padding, with the kernel and grid spectrum caches and the bucketed z length must give exactly the anchors of the
padded correlation (knapsack 5) on random grids; scoring only the lowest free anchors of each column must give the
same best anchors as scoring every one; the tracked build top of the counted grids (CountGrids) must equal the scan;
the refill of left-over copies must give the same layout when it skips the repeated searches; an evaluation budget
must give the same layout for one and two worker processes; and in time mode a decode stops at its deadline, the
optimizer's workers cannot hold it past its start-up time, the stage budgets shrink to what the run-time target leaves
and cancel() still stops the job.

    python -m unittest discover -s test -p "test_engine.py"        (about a minute)
"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import scipy.fft

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
from knapsack_geom import dilate  # noqa: E402


def padded_positions(occ, lo, hi, kmax, K, raw=None, r=0, Kd=None, n_above=2, zcut=None):
    """the anchors of knapsack 5's FreeSpace: every axis padded to N + kmax - 1 (+ 2r with raw), no caches"""
    N = np.array(occ.shape)
    lo, hi = np.asarray(lo, int), np.asarray(hi, int)
    if zcut is None:
        zs = np.flatnonzero((occ[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]] > 0.5).any(axis=(0, 1)))
        zcut = int(lo[2] + zs[-1] + 1) if len(zs) else 0
        if raw is not None:
            zr = np.flatnonzero((raw > 0.5).any(axis=(0, 1)))
            zcut = max(zcut, int(zr[-1] + 1 + r) if len(zr) else 0)
    zcut = min(zcut, int(N[2]))
    ks = np.array(K.shape)
    pmax = hi - ks
    if np.any(pmax < lo):
        return np.zeros((0, 3), int)
    parts = []
    cl = min(zcut, int(pmax[2]) + 1)
    if zcut > 0 and cl > lo[2]:
        km = np.asarray(kmax, int) + (2 * r if raw is not None else 0)
        fs = [scipy.fft.next_fast_len(int(n + k - 1), real=True) for n, k in zip((N[0], N[1], zcut), km)]
        F = scipy.fft.rfftn((occ[:, :, :zcut] > 0.5).astype(np.float32), fs)
        C = scipy.fft.irfftn(F * scipy.fft.rfftn(K[::-1, ::-1, ::-1].astype(np.float32), fs), fs)
        o = ks - 1
        bad = C[o[0] + lo[0]:o[0] + pmax[0] + 1, o[1] + lo[1]:o[1] + pmax[1] + 1, o[2] + lo[2]:o[2] + cl] > 0.5
        if raw is not None and Kd is not None:
            F2 = scipy.fft.rfftn((raw[:, :, :zcut] > 0.5).astype(np.float32), fs)
            C2 = scipy.fft.irfftn(F2 * scipy.fft.rfftn(Kd[::-1, ::-1, ::-1].astype(np.float32), fs), fs)
            o = ks - 1 + r
            bad |= C2[o[0] + lo[0]:o[0] + pmax[0] + 1, o[1] + lo[1]:o[1] + pmax[1] + 1, o[2] + lo[2]:o[2] + cl] > 0.5
        parts.append(np.argwhere(~bad) + lo)
    c0 = max(zcut, int(lo[2]))
    c1 = int(pmax[2]) + 1 if n_above is None else min(int(pmax[2]) + 1, c0 + n_above)
    if c1 > c0:
        parts.append(np.mgrid[lo[0]:pmax[0] + 1, lo[1]:pmax[1] + 1, c0:c1].reshape(3, -1).T)
    return np.vstack(parts) if len(parts) > 1 else (parts[0] if parts else np.zeros((0, 3), int))


def blob(rng, shape, fill=0.5):
    """a random solid-ish voxel kernel (a box with random holes, its corners set so its bounding box is tight)"""
    K = rng.random(shape) < fill
    K[0, 0, 0] = K[-1, -1, -1] = True
    return K


def grid_with_parts(rng, N, w, n_parts, r):
    """(occ, raw): parts stamped at random interior anchors, occ dilated by r plus the walls w (lo) / w (hi)"""
    occ = np.zeros(N, bool)
    raw = np.zeros(N, bool)
    lo, hi = np.array(w[0]), np.array(N) - np.array(w[1])
    for _ in range(n_parts):
        ks = rng.integers(2, np.maximum(3, (hi - lo) // 3))
        K = blob(rng, ks, 0.6)
        a = lo + rng.integers(0, np.maximum(1, hi - lo - ks + 1))
        raw[a[0]:a[0] + ks[0], a[1]:a[1] + ks[1], a[2]:a[2] + ks[2]] |= K
        D = dilate(K, r)
        b = a - r
        s0, s1 = np.maximum(b, 0), np.minimum(b + D.shape, N)
        occ[s0[0]:s1[0], s0[1]:s1[1], s0[2]:s1[2]] |= D[s0[0] - b[0]:s1[0] - b[0], s0[1] - b[1]:s1[1] - b[1],
                                                         s0[2] - b[2]:s1[2] - b[2]]
    occ[:lo[0]] = occ[hi[0]:] = True
    occ[:, :lo[1]] = occ[:, hi[1]:] = True
    occ[:, :, :lo[2]] = occ[:, :, hi[2]:] = True
    return occ, raw, lo, hi


class FreeSpaceExactTest(unittest.TestCase):
    def same(self, a, b, msg):
        self.assertEqual(a.shape, b.shape, msg)
        self.assertTrue(np.array_equal(a, b), msg)          # same anchors in the same order

    def test_random_grids(self):
        rng = np.random.default_rng(6)
        kspec = pc.SpectrumCache(mb=64)
        n = 0
        for trial in range(40):
            N = tuple(int(x) for x in rng.integers(18, 48, 3))
            r = int(rng.integers(0, 4))
            wl = tuple(int(x) for x in rng.integers(0, 5, 3))      # walls thinner and thicker than r
            wh = tuple(int(x) for x in rng.integers(0, 5, 3))
            occ, raw, lo, hi = grid_with_parts(rng, N, (wl, wh), int(rng.integers(0, 6)), r)
            gspec = pc.SpectrumCache(n=3)
            kmax = np.minimum(rng.integers(2, 16, 3), hi - lo)
            Ks = [blob(rng, np.maximum(1, rng.integers(1, kmax + 1)), 0.7) for _ in range(3)]
            for zc in (None, int(rng.integers(0, N[2] + 3))):
                for use_raw in (False, True):
                    for n_above in (2, 0, None):
                        space = pc.FreeSpace(occ, lo, hi, kmax, raw if use_raw else None, r, n_above=n_above, zcut=zc,
                                             kspec=kspec, gspec=gspec, gver=(trial, "v"))
                        plain = pc.FreeSpace(occ, lo, hi, kmax, raw if use_raw else None, r, n_above=n_above, zcut=zc)
                        for rep in range(2):                 # the second time from the caches
                            for K in Ks:
                                Kd = dilate(K, r) if use_raw else None
                                ref = padded_positions(occ, lo, hi, kmax, K, raw if use_raw else None, r, Kd, n_above, zc)
                                msg = f"trial {trial} N {N} r {r} walls {wl}/{wh} K {K.shape} raw {use_raw} zcut {zc}"
                                self.same(space.positions(K, Kd), ref, msg)
                                self.same(plain.positions(K, Kd), ref, msg)
                                n += 1
        self.assertGreater(kspec.hits, 0)
        self.assertGreater(n, 1000)

    def test_cut_through_parts(self):
        """a zcut given below the build top (the caller's choice) is respected the same way"""
        rng = np.random.default_rng(1)
        occ, raw, lo, hi = grid_with_parts(rng, (30, 26, 34), ((2, 2, 1), (2, 2, 2)), 5, 2)
        K = blob(rng, (5, 4, 6))
        for zc in range(0, 36, 3):
            self.same(pc.FreeSpace(occ, lo, hi, K.shape, raw, 2, zcut=zc, kspec=pc.SpectrumCache()).positions(K, dilate(K, 2)),
                      padded_positions(occ, lo, hi, K.shape, K, raw, 2, dilate(K, 2), 2, zc), f"zcut {zc}")

    def test_margin_of_the_threshold(self):
        """the correlation counts are integers; the float32 FFT stays far from the 0.5 threshold on a box-sized grid"""
        rng = np.random.default_rng(3)
        occ, raw, lo, hi = grid_with_parts(rng, (150, 112, 120), ((4, 4, 2), (4, 4, 4)), 30, 3)
        K = blob(rng, (40, 30, 36), 0.8)
        sp = pc.FreeSpace(occ, lo, hi, K.shape)
        C = pc._irfftn(sp.Focc * pc._rfftn(K[::-1, ::-1, ::-1].astype(np.float32), sp.fshape), sp.fshape)
        self.assertLess(float(np.abs(C - np.round(C)).max()), 0.05)

    def test_zfast_buckets(self):
        for n in (1, 7, 40, 151, 333, 5000, 20000):
            f = pc.zfast(n)
            self.assertGreaterEqual(f, n)
            self.assertEqual(scipy.fft.next_fast_len(f, real=True), f)
        self.assertLess(len({pc.zfast(n) for n in range(40, 200)}), 15)

    def test_spectrum_cache_bound(self):
        c = pc.SpectrumCache(mb=1)
        Ks = [np.ones((8, 8, 8), bool) for _ in range(20)]
        for K in Ks:
            c.kernel(K, (64, 64, 32))
        self.assertLessEqual(c.bytes, 2 ** 20 + 64 * 64 * 17 * 8)
        self.assertGreater(c.misses, 0)

    def test_one_kernel_cache_per_process(self):
        """every Packer of a process shares one bounded kernel spectrum cache (a cache per Packer multiplied the bound
        by the Packers of a job: the main search, the scarcity pre-pack, each worker's coarse and finish decoders),
        and the last pack() running in the process leaves it empty"""
        R = REPO / "test" / "rules"
        s = pc.Settings.from_dict(dict(box=(200.0, 160.0, 150.0), learn_log=False, use_learned="off", seed=0, workers=1,
                                       attempts=1, orient_level="fast", optimize=False, compact=False, cross_section=False))
        a, b = pc.Packer(s, log=None), pc.Packer(pc.Settings.from_dict(dict(box=(100.0, 100.0, 100.0))), log=None)
        self.assertIs(a.kspec, b.kspec)
        self.assertIs(a.kspec, pc.kspec_cache())
        self.assertEqual(a.kspec.max_bytes, pc.KSPEC_MB * 2 ** 20)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tpl = pc.load_file(R / "block_60.stl", 2, "solid", {}, None)
        summ, placed, unplaced = pc.pack(tpl, s, str(Path(tmp.name) / "k"), "tessellated", False, log=lambda m: None,
                                         formats=())
        self.assertTrue(placed)
        self.assertGreater(summ["timing"]["kspec_hit_n"] + summ["timing"]["kspec_miss_n"], 0)
        self.assertEqual((len(pc.kspec_cache().d), pc.kspec_cache().bytes), (0, 0))


class LowestAnchorsTest(unittest.TestCase):
    def test_same_top_as_scoring_every_anchor(self):
        """Packer._lowest_top (scores of the lowest anchors per column only) gives the top k of np.argpartition over
        every anchor whenever it answers, for scores monotone in c with many ties"""
        rng = np.random.default_rng(5)
        answered = 0
        for trial in range(300):
            shape = tuple(int(x) for x in rng.integers(1, 14, 3))
            mask = rng.random(shape) < rng.uniform(0.05, 0.95)
            lo = np.array([1, 2, 0])
            pmax = lo + np.array(shape) - 1
            c0 = int(lo[2] + shape[2])
            fs = pc.FreeSet(lo, pmax, mask, c0, c0 + int(rng.integers(0, 3)))
            q = float(rng.choice([1.0, 0.25, 0.01]))                  # coarse steps: ties
            wx, wy, wz = (float(x) for x in rng.choice([0.0, 0.5, 1.0, 2.0], 3))
            wz = max(wz, 0.25)
            score = lambda f: np.round((wx * f[:, 0] + wy * (f[:, 1] % 3)) / q) * q + wz * f[:, 2] + 0.1 * (f[:, 2] > 7)
            topk = int(rng.choice([1, 3, 12]))
            full = fs.all()
            sel = pc.Packer._lowest_top(fs, score, topk)
            if not len(full):
                self.assertEqual(sel[2], 0)
                continue
            sc = score(full)
            k = min(topk, len(full))
            if sel is None:
                continue
            answered += 1
            ref = {tuple(int(x) for x in full[b]) for b in np.argpartition(sc, k - 1)[:k]}
            self.assertEqual({tuple(int(x) for x in b) for b in sel[1]}, ref, f"trial {trial}")
            self.assertEqual(int((sc <= np.partition(sc, k - 1)[k - 1]).sum()), k)      # unique: no tie at the k-th
            self.assertEqual(sel[2], len(full))
            self.assertTrue(np.array_equal(np.sort(sel[0]), np.sort(sc[np.argpartition(sc, k - 1)[:k]])))
        self.assertGreater(answered, 60)

    def test_lowest_lists_each_columns_lowest(self):
        rng = np.random.default_rng(8)
        mask = rng.random((7, 5, 9)) < 0.5
        fs = pc.FreeSet(np.zeros(3, int), np.array([6, 4, 8]), mask, 9, 11)
        pos, tails = fs.lowest(2)
        full = fs.all()
        for a in range(7):
            for b in range(5):
                col = sorted(int(c) for c in full[(full[:, 0] == a) & (full[:, 1] == b), 2])
                got = sorted(int(c) for c in pos[(pos[:, 0] == a) & (pos[:, 1] == b), 2])
                self.assertEqual(got[:2], col[:2])
        self.assertTrue(all(int(mask[tuple(pos[j, :2])].sum()) > 2 for j in tails))


class TrackedTopTest(unittest.TestCase):
    def test_zcut_follows_stamps(self):
        """CountGrids.zcut equals FreeSpace's own scan of the counted grids after random stamps and removals"""
        s = pc.Settings.from_dict(dict(box=(120.0, 100.0, 110.0), gap=5.0, learn_log=False, use_learned="off"))
        pk = pc.Packer(s, log=None)
        rng = np.random.default_rng(2)

        class G(pc.CountGrids):
            pass
        g = G()
        g.pk, g.N = pk, pk.N
        g._grids(pk)
        t = pc.Template(name="b", source="b.stl", mesh=None, qty=1, uid="b")
        t.kernels = {}
        live = []
        for step in range(120):
            if live and rng.random() < 0.4:
                p = live.pop(int(rng.integers(len(live))))
                g.stamp(p, -1)
            else:
                i = int(rng.integers(3))
                if i not in t.kernels:
                    t.kernels[i] = (blob(rng, rng.integers(2, 12, 3), 0.6), None, None, None, None)
                K = t.kernels[i][0]
                r = int(rng.integers(0, 4))
                a = pk.in_lo + rng.integers(0, np.maximum(1, pk.in_hi - pk.in_lo - np.array(K.shape) + 1))
                p = pc.Placement(t, 1, np.eye(3), np.zeros(3), 9.0, None, i, np.zeros(3), np.ones(3), 5.0,
                                 tuple(int(x) for x in a), r)
                g.stamp(p, +1)
                live.append(p)
            for r in (0, 2, 5):
                for big in (False, True):
                    ref = pc.FreeSpace(g.occ, pk.in_lo, pk.in_hi, (4, 4, 4), g.raw if big else None, r).zcut
                    self.assertEqual(min(g.zcut(r, big), int(pk.N[2])), ref, f"step {step} r {r} raw {big}")
        for p in live:
            g.stamp(p, -1)
        self.assertEqual(g._stamps, {})
        self.assertEqual(int(np.abs(g.raw).sum()), 0)


class RefillTest(unittest.TestCase):
    def test_skip_gives_the_same_refill(self):
        """FloorCompactor.refill skips a copy whose part found no place while nothing was placed since: the same
        layout as searching every copy, with fewer searches"""
        R = REPO / "test" / "rules"
        s = pc.Settings.from_dict(dict(box=(160.0, 160.0, 80.0), learn_log=False, use_learned="off", seed=0, workers=1,
                                       orient_level="fast"))
        tpl = pc.load_file(R / "block_60.stl", 7, "solid", {}, None) + pc.load_file(R / "bracket_holes.stl", 3, "solid", {}, None)
        pk = pc.Packer(s, log=None)
        for t in tpl:
            pk.prepare(t)
        ctx, _ = pc.scarcity(tpl, s)
        pk.ctx = ctx
        placed, unplaced = pk.run(tpl, pc.make_orders(tpl, s, 1)[0], seed=0)
        self.assertGreaterEqual(sum(1 for t, _ in unplaced if t is tpl[0]), 2)
        out, calls = [], []
        place0 = pc.FloorCompactor._place
        try:
            def place(self_, *a, **k):
                calls[-1] += 1
                return place0(self_, *a, **k)
            pc.FloorCompactor._place = place
            for skip in (False, True):
                pc.REFILL_SKIP = skip
                calls.append(0)
                fc = pc.FloorCompactor(pk, tpl, list(placed), list(unplaced), lambda m: None, None, lambda: False,
                                       seed=0, ctx=ctx)
                fc.refill()
                out.append(([(p.name, np.asarray(p.R).tobytes(), np.asarray(p.t).tobytes()) for p in fc.placed],
                            sorted(f"{t.name}_{c}" for t, c in fc.unplaced)))
        finally:
            pc.FloorCompactor._place = place0
            pc.REFILL_SKIP = True
        self.assertEqual(out[0], out[1])
        self.assertLess(calls[1], calls[0])


class CrossSectionTest(unittest.TestCase):
    def test_moves_judged_by_J(self):
        """the cross-section pass with the layout's unplaced copies judges every move by J too: J never rises over
        the pass (pack() no longer has to undo the whole pass for a few moves that lift a part above the build), and
        every pose it leaves passes the exact gap and box check"""
        R = REPO / "test" / "rules"
        s = pc.Settings.from_dict(dict(box=(220.0, 180.0, 200.0), learn_log=False, use_learned="off", seed=0, workers=1,
                                       attempts=1, orient_level="fast", optimize=False, compact=False, cross_section=False))
        tpl = (pc.load_file(R / "rod_150.stl", 4, "solid", {}, None) + pc.load_file(R / "tube_60x40.stl", 3, "solid", {}, None)
               + pc.load_file(R / "block_60.stl", 2, "solid", {}, None))
        pk = pc.Packer(s, log=None)
        for t in tpl:
            pk.prepare(t)
        ctx, _ = pc.scarcity(tpl, s)
        pk.ctx = ctx
        placed, unplaced = pk.run(tpl, pc.make_orders(tpl, s, 1)[0], seed=0)
        J0 = pc.objective(placed, unplaced, ctx)[0]
        opt = pc.CrossSectionOptimizer(pk, tpl, placed, ctx=ctx, unplaced=unplaced)
        res = opt.run(60.0)
        J1 = pc.objective(placed, unplaced, ctx)[0]
        self.assertLessEqual(J1, J0 + 1e-9)
        self.assertAlmostEqual(opt.J, J1, places=6)
        self.assertIn("refused_J", res)
        # without J per move (v6's pass): it ends at the lowest J along its path, never above the start
        opt2 = pc.CrossSectionOptimizer(pk, tpl, placed, ctx=ctx, unplaced=unplaced, per_move=False)
        res2 = opt2.run(60.0)
        J2 = pc.objective(placed, unplaced, ctx)[0]
        self.assertLessEqual(J2, J1 + 1e-9)
        self.assertAlmostEqual(opt2.J, J2, places=6)
        self.assertFalse(res2["J_per_move"])
        for p in placed:
            others = [q for q in placed if q is not p]
            self.assertTrue(np.all(p.lo >= pk.lim_lo - 1e-6) and np.all(p.hi <= pk.lim_hi + 1e-6))
            self.assertIsNotNone(pk.check(p.template, np.asarray(p.R, float), np.asarray(p.t, float), p.lo, p.hi, others,
                                          float(p.gap_req)))


class CageTurnsTest(unittest.TestCase):
    def test_turns_keep_the_contents_in_their_locks(self):
        """the small-parts cage turns about Z, and its contents with it: the turns that keep every content within its
        lock are the cage's lock (the testbench's robust_tiny, a tilted 2 mm cube: 1.343 in the cage, 1.481 with the
        cage turned by 90 deg - ORI-optimal FAIL under load); the others stay candidates outside it (a fallback, charged
        like a relaxed orientation), or are dropped with relax_orientation off. Here a 40 mm bar (0.36 cm3, O-LONGY):
        half turns keep its penalty, the others raise it beyond the lock"""
        import trimesh
        from scipy.spatial.transform import Rotation
        for relax in (True, False):
            s = pc.Settings.from_dict(dict(box=(200.0, 160.0, 150.0), learn_log=False, use_learned="off",
                                           relax_orientation=relax))
            pk = pc.Packer(s, log=None)
            tm = pc.Template(name="bar", source="bar.stl", mesh=trimesh.creation.box((40.0, 3.0, 3.0)), qty=1, uid="bar")
            pc.analyze(tm)
            pk.prepare(tm)
            oi = int(np.argmin(tm.penalty))
            Rq = np.asarray(tm.orients[oi], float)
            tm.pen_lock = float(tm.penalty[oi]) + 0.05         # a tight lock (K32 may widen the real one to the best
            #                                                    orientation without O-RAMP): the premise of this test
            turns = [Rotation.from_euler("z", a, degrees=True).as_matrix() for a in range(0, 360, 15)]
            comp = pc.Template(name="cage", source=pc.CAGE_SRC, mesh=trimesh.creation.box((10.0, 10.0, 10.0)), qty=1,
                               uid="cage")
            comp.orients, comp.penalty, comp.terms, comp.n_free = list(turns), np.zeros(len(turns)), [None] * len(turns), len(turns)
            comp.cage_members = [(tm, oi, Rq)]
            prio = pc.part_weights(tm, s)
            rise = [pc.hp_penalty(tm, R @ Rq, prio)[0] - pc.hp_penalty(tm, Rq, prio)[0] for R in turns]
            lock = max(float(tm.penalty[oi]), tm.pen_lock) - float(tm.penalty[oi])
            locked = [i for i, d in enumerate(rise) if d <= lock + 1e-9]
            self.assertIn(0, locked)                             # no turn: the contents as the cage packing put them
            self.assertIn(12, locked)                            # a half turn
            self.assertLess(len(locked), len(turns))
            pk._cage_turns(comp)
            idx = [int(np.argmin([np.abs(R - T).max() for T in turns])) for R in comp.orients]
            self.assertEqual((len(comp.penalty), comp.n_free, len(comp.terms)), (len(idx),) * 3)
            if not relax:
                self.assertEqual(idx, locked)                    # relax_orientation off: only the locked turns
                continue
            self.assertEqual(idx, list(range(len(turns))))       # every turn stays a candidate ...
            self.assertEqual([i for i in range(len(turns)) if pc.in_lock(comp, i)], locked)   # ... the lock as above
            for i in range(len(turns)):
                if i not in locked:                              # charged by the content's excess over its lock
                    self.assertAlmostEqual(float(comp.penalty[i]) - comp.pen_lock, rise[i] - lock, places=6)
                    self.assertEqual(pc.cage_turn_cost(comp, turns[i], s)[1], ["bar"])

    def test_a_cage_that_fits_only_turned_costs_no_part(self):
        """fitting first (L0 before O-*): a tray nearly fills the box and the cage of four 40 mm bars fits only in its
        pocket, turned by 90 deg - a turn outside the cage's lock. Every part is placed, the cage in that turn, charged
        in J1 and its bars listed as relaxed (the audit's ORI-optimal: WARN, not FAIL)"""
        import tempfile
        from pathlib import Path
        import trimesh
        def tray(ox=72.0, oy=60.0, oz=20.0, w=4.0, fl=4.0):
            T = trimesh.transformations.translation_matrix
            parts = [trimesh.creation.box((ox, oy, fl), T((0, 0, fl / 2)))]
            h = oz - fl
            parts += [trimesh.creation.box((ox, w, h), T((0, sy * (oy - w) / 2, fl + h / 2))) for sy in (-1, 1)]
            parts += [trimesh.creation.box((w, oy - 2 * w, h), T((sx * (ox - w) / 2, 0, fl + h / 2))) for sx in (-1, 1)]
            m = trimesh.util.concatenate(parts)
            m.merge_vertices()
            return m
        s = pc.Settings.from_dict(dict(box=(96.0, 84.0, 50.0), learn_log=False, use_learned="off", seed=0, workers=1,
                                       optimizer_evals=24, run_time="quick"))
        tr = pc.Template(name="tray", source="tray.stl", mesh=tray(), qty=1, uid="tray", rules=dict(orientation="fixed"))
        bar = pc.Template(name="bar", source="bar.stl", mesh=trimesh.creation.box((40.0, 3.0, 3.0)), qty=4, uid="bar")
        for t in (tr, bar):
            pc.analyze(t)
        with tempfile.TemporaryDirectory() as d:
            summ, placed, unplaced = pc.pack([tr, bar], s, str(Path(d) / "k"), "tessellated", False, log=lambda m: None,
                                             formats=())
        self.assertEqual((summ["placed"], summ["requested"], unplaced), (5, 5, []))
        self.assertEqual(summ["relaxed_orientation"], ["bar"])
        self.assertGreaterEqual(summ["objective"]["tiers"]["J1"], 200.0)
        self.assertGreaterEqual(summ["min_gap_mm"], 3.0 - 1e-6)
        import knapsack_audit as ka
        rows = ka.audit(summ, placed, unplaced, [tr, bar], s)
        self.assertEqual([(r["rule"], r["part"]) for r in rows if r["status"] in ("FAIL", "ERROR")], [])
        self.assertTrue(any(r["rule"] == "ORI-optimal" and r["part"].startswith("bar") and r["status"] == "WARN"
                            for r in rows))

    def test_editor_marks_a_cage_turn_out_of_its_contents_locks(self):
        """the layout editor judges a cage turn as the engine does (cage_turn_cost): turned by 90 deg its 40 mm bars
        leave their locks - marked out of lock and charged in J like a relaxed copy; a half turn is neither"""
        import tempfile
        from pathlib import Path
        import trimesh
        import knapsack_edit as ke
        s = pc.Settings.from_dict(dict(box=(300.0, 260.0, 100.0), learn_log=False, use_learned="off", seed=0, workers=1,
                                       optimizer_evals=12, run_time="quick"))
        bar = pc.Template(name="bar", source="bar.stl", mesh=trimesh.creation.box((40.0, 3.0, 3.0)), qty=4, uid="bar")
        pc.analyze(bar)
        from unittest import mock
        orient0 = pc.Packer.orientations

        def tight(pk, t, delta=None):                            # the bars' lock tight from the start (K32 may widen
            orient0(pk, t, delta)                                # the real one to the best orientation without O-RAMP,
            if t.name == "bar" and t.penalty is not None and len(t.penalty):   # which holds every Z turn of them)
                t.pen_lock = float(np.min(t.penalty)) + 0.05
        with tempfile.TemporaryDirectory() as d, mock.patch.object(pc.Packer, "orientations", tight):
            summ, placed, unplaced = pc.pack([bar], s, str(Path(d) / "k"), "tessellated", False, log=lambda m: None,
                                             formats=())
        cage = next(p for p in placed if p.template.source == pc.CAGE_SRC)
        lay = ke.EditLayout(placed, unplaced, [bar], s, summary=summ)
        v0 = lay.validate([])
        J0 = v0["summary"]["objective"]["J"]
        out = {}
        for deg in (90, 180):
            v = lay.validate([dict(op="rotate", part=cage.name, deg=deg)])
            u = next(p for p in v["parts"] if p["cage"])
            out[deg] = (v["ok"], u["out_of_lock"], v["summary"]["objective"]["J"] - J0 if v.get("summary") else None,
                        " ".join(u["notes"]))
        if not out[90][0]:
            self.skipTest("no room to turn the cage by 90 deg in this layout")
        self.assertTrue(out[90][1], out[90])
        self.assertGreaterEqual(out[90][2], 200.0)
        self.assertIn("bar", out[90][3])
        if out[180][0]:
            self.assertFalse(out[180][1], out[180])
            self.assertLess(abs(out[180][2]), 1.0)


class ScarcityTest(unittest.TestCase):
    def test_oversize_part_not_scarce(self):
        """P-FLOOR (knapsack 6.1): a part too large for the empty box in every allowed orientation fits no layout and
        says nothing about the volume - a small job with one does not count as scarce (it did in 6.0: s = 1, floor
        first); a left-out part that does fit the empty box still makes the volume scarce"""
        import trimesh
        s = pc.Settings.from_dict(dict(box=(200.0, 160.0, 200.0), learn_log=False, use_learned="off", seed=0, workers=1,
                                       attempts=1, orient_level="fast"))

        def tpl(name, ext, qty=1):
            t = pc.Template(name=name, source=name + ".stl", mesh=trimesh.creation.box(ext), qty=qty, uid=name)
            pc.analyze(t)
            return t
        small = tpl("small", (30.0, 20.0, 10.0), 2)
        ctx, info = pc.scarcity([small, tpl("huge", (400.0, 400.0, 400.0))], s)
        self.assertEqual((info["pre_unplaced"], info["oversize"]), (1, ["huge"]))
        self.assertLess(ctx.s, 0.4)
        self.assertEqual(ctx.sc, 0.0)
        # a left-out part that fits the empty box (two of them do not fit together): scarce
        ctx2, info2 = pc.scarcity([tpl("big", (150.0, 120.0, 170.0), 2)], s)
        self.assertGreaterEqual(info2["pre_unplaced"], 1)
        self.assertEqual((info2["oversize"], ctx2.sc), ([], 1.0))


class DeterminismTest(unittest.TestCase):
    def test_workers_one_and_two(self):
        """an evaluation budget gives the same layout in one process and in two (ENGINE-6), with the spectrum caches"""
        R = REPO / "test" / "rules"
        res = []
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for w in (1, 2):
            s = pc.Settings.from_dict(dict(box=(200.0, 160.0, 150.0), learn_log=False, use_learned="off", seed=0, workers=w,
                                           attempts=2, optimizer_evals=24, orient_level="fast", compact_time=600.0,
                                           cs_time=600.0))
            tpl = pc.load_file(R / "bracket_holes.stl", 4, "solid", {}, None) + pc.load_file(R / "tube_60x40.stl", 3, "solid", {}, None)
            summ, placed, unplaced = pc.pack(tpl, s, str(Path(tmp.name) / f"w{w}"), "tessellated",
                                             False, log=lambda m: None, formats=())
            res.append(([(p.name, np.asarray(p.R).tobytes(), np.asarray(p.t).tobytes()) for p in placed],
                        sorted(f"{t.name}_{c}" for t, c in unplaced), summ["optimizer"]["evaluations"]))
        self.assertGreater(len(res[0][0]), 0)
        self.assertEqual(res[0], res[1])


class BudgetTest(unittest.TestCase):
    """time mode: a decode stops at its deadline (OutOfTime), the optimizer keeps the best layout it has when its
    finish runs out of time, the stage budgets shrink to what the run-time target leaves, and cancel() still stops
    everything"""

    def out(self, name):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return str(Path(tmp.name) / name)

    def job(self, **kw):
        R = REPO / "test" / "rules"
        tpl = pc.load_file(R / "bracket_holes.stl", 3, "solid", {}, None) + pc.load_file(R / "block_60.stl", 2, "solid", {}, None)
        s = pc.Settings.from_dict(dict(dict(box=(200.0, 160.0, 150.0), learn_log=False, use_learned="off", seed=0, workers=1,
                                            attempts=2, orient_level="fast", optimizer_time=3.0, compact=False,
                                            cross_section=False), **kw))
        return tpl, s

    def test_deadline_stops_a_decode(self):
        tpl, s = self.job()
        pk = pc.Packer(s, log=None)
        for t in tpl:
            pk.prepare(t)
        order = [0, 0, 0, 1, 1]
        with self.assertRaises(pc.OutOfTime):
            pk.run(tpl, order, deadline=pc.time.time() - 1.0)
        placed, unplaced = pk.run(tpl, order, deadline=pc.time.time() + 600.0)
        self.assertEqual(len(placed) + len(unplaced), 5)
        pk.cancel = lambda: True
        with self.assertRaises(pc.Cancelled):                    # cancel comes first, with or without a deadline
            pk.run(tpl, order, deadline=pc.time.time() - 1.0)

    def test_finish_out_of_time_keeps_the_best_layout(self):
        """every full-resolution decode of the finish runs past its deadline: optimize() keeps the layout it started
        from and names the candidate that stopped; the first candidate's deadline is the budget + the reserve"""
        import knapsack_optimizer as po
        tpl, s = self.job(attempts=4)
        pk = pc.Packer(s, log=None)
        for t in tpl:
            pk.prepare(t)
        ctx, _ = pc.scarcity(tpl, s)
        pk.ctx = ctx
        order = pc.make_orders(tpl, s, 1)[0]
        placed, unplaced = pk.run(tpl, order, seed=0)
        run0, seen = pk.run, []

        def slow(*a, **k):                                     # the finish's decodes (the chains decode in a Host)
            if k.get("deadline") is not None:
                seen.append(k["deadline"])
                raise pc.OutOfTime()
            return run0(*a, **k)
        pk.run = slow
        t_a = pc.time.time()
        pl, un, info = po.optimize(pk, tpl, ctx, order, placed, unplaced, 60.0, log=None, workers=1, max_rounds=2)
        t_b = pc.time.time()
        self.assertEqual(len(seen), 1)                          # candidate 1 stopped, the others skipped
        self.assertGreaterEqual(seen[0], t_a + 60.0 + 12.0)     # reserve 0.2 x budget without t_full
        self.assertLessEqual(seen[0], t_b + 60.0 + 12.0)
        self.assertIs(pl, placed)
        self.assertFalse(info["improved"])
        self.assertEqual(info["finish_stopped"], "candidate 1 (budget)")
        self.assertEqual(info["J_optimizer"], info["J_greedy"])
        # an evaluation budget never stops a decode (reproducible): no deadline at all
        seen.clear()
        po.optimize(pk, tpl, ctx, order, placed, unplaced, 60.0, log=None, workers=1, evals=8)
        self.assertEqual(seen, [])

    def test_workers_late_for_the_start_up(self):
        """worker processes that cannot be ready by the end of the search time (their payload goes through the pipe,
        start() does not wait for them): the optimizer ends at once with the layout it started from, no child left"""
        import multiprocessing as mp
        import knapsack_optimizer as po
        tpl, s = self.job(attempts=2, workers=2)
        pk = pc.Packer(s, log=None)
        for t in tpl:
            pk.prepare(t)
        ctx, _ = pc.scarcity(tpl, s)
        pk.ctx = ctx
        order = pc.make_orders(tpl, s, 1)[0]
        placed, unplaced = pk.run(tpl, order, seed=0)
        t_a = pc.time.time()
        pl, un, info = po.optimize(pk, tpl, ctx, order, placed, unplaced, 0.05, log=None, workers=2)
        self.assertLess(pc.time.time() - t_a, 8.0)
        self.assertEqual(info["processes"], 2)
        self.assertEqual(info["evaluations"], 0)
        self.assertIs(pl, placed)
        self.assertEqual(mp.active_children(), [])

    def test_stage_budgets_fit_the_run_time_target(self):
        """time mode: with the run-time target already used up every stage gets a quarter of its automatic budget
        (the first optimizer search, compaction, cross-section); an explicit time budget is not cut"""
        import re
        tpl, s = self.job(optimizer_time=0.0, compact=True, cross_section=True, run_time="quick")
        logs = []
        tgt = pc.RUN_TARGET
        pc.RUN_TARGET = dict(quick=1.0, normal=1.0)
        try:
            summ, placed, unplaced = pc.pack(tpl, s, self.out("t"), "tessellated", False, log=logs.append, formats=())
        finally:
            pc.RUN_TARGET = tgt
        self.assertEqual(summ["placed"], 5)
        opt = summ["optimizer"]
        ef = summ["effort"]                                           # 6.2: a few copies in a roomy box: a fraction
        self.assertAlmostEqual(opt["budget_s"], 0.25 * 20.0 * ef["total"], places=1)   # 0.25 x clip(t, 20 E, 180 E)
        comp = [float(m) for l in logs for m in re.findall(r"compaction \(large neighbourhood search, budget ([0-9.]+) s", l)]
        cs = [float(m) for l in logs for m in re.findall(r"cross-section optimizer \(budget ([0-9.]+) s", l)]
        self.assertEqual(comp, [float(f"{0.25 * 10.0 * ef['total']:.0f}")])   # 0.25 x clip(0.3 t, 10 E, 60 E), as %.0f
        self.assertEqual(cs, [float(f"{0.25 * 15.0 * ef['size']:.0f}")])      # 0.25 x clip(0.5 t, 15 S, 120 S)
        self.assertLessEqual(summ["compaction"]["runtime_s"], 2.5 + 5.0)
        # an explicit optimizer budget is the user's: not cut
        tpl, s = self.job(optimizer_time=6.0, run_time="quick")
        pc.RUN_TARGET = dict(quick=1.0, normal=1.0)
        try:
            summ, _, _ = pc.pack(tpl, s, self.out("u"), "tessellated", False, log=lambda m: None, formats=())
        finally:
            pc.RUN_TARGET = tgt
        self.assertAlmostEqual(summ["optimizer"]["budget_s"], 6.0, places=1)

    def test_relaxed_step_out_of_time_is_no_search(self):
        """a relaxed step whose own decode does not end by the run-time target is given up (OutOfTime): the layout is
        kept and the summary records the step with stopped_by 'time', but no consumer counts it as a relaxed search
        that ran - the audit judges the copies left over by the locked orientations (not 'relaxed searches
        included': a free region for a relaxed orientation the engine never searched would be a FAIL) and the report
        does not say 'searched'"""
        import trimesh
        import knapsack_audit as pa
        import knapsack_report as kr
        plate = pc.Template(name="plate", source="plate.stl", mesh=trimesh.creation.box((80.0, 60.0, 4.0)), qty=9, uid="plate")
        pc.analyze(plate)
        s = pc.Settings.from_dict(dict(box=(90.0, 110.0, 87.0), quality=0.8, learn_log=False, use_learned="off", seed=0,
                                       workers=1, attempts=1, orient_level="fast", run_time="quick", optimize=False,
                                       compact=False, cross_section=False))
        run0, hits = pc.Packer.run, []

        def run(pk, *a, **k):                                     # only the relaxed step decodes with a deadline here
            if k.get("deadline") is not None:
                hits.append(1)
                raise pc.OutOfTime()
            return run0(pk, *a, **k)
        pc.Packer.run = run
        try:
            summ, placed, unplaced = pc.pack([plate], s, self.out("r"), "tessellated", False, log=lambda m: None, formats=())
        finally:
            pc.Packer.run = run0
        self.assertEqual(len(hits), 1)
        self.assertTrue(unplaced)
        steps = summ["relaxed_search"]["steps"]
        self.assertEqual([(x["stopped_by"], x["kept"]) for x in steps], [("time", False)])
        self.assertFalse(any("relaxed" in x["stage"] for x in summ["objective"]["stages"]))
        rows = pa.audit(summ, placed, unplaced, [plate], s)
        self.assertEqual([r for r in rows if r["status"] in ("FAIL", "ERROR")], [])
        floor = [r for r in rows if r["rule"] == "FLOOR"]
        self.assertTrue(any(r["part"] == "relaxed searches" and "to its end" in r["value"] for r in floor))
        part_rows = [r for r in floor if r["part"].startswith("plate")]
        self.assertTrue(part_rows)
        self.assertFalse(any("relaxed searches included" in str(r.get("note", "")) + str(r.get("expected", ""))
                             for r in part_rows))
        self.assertFalse(kr._relax_searched(summ))
        self.assertTrue(kr._relax_searched(dict(relaxed_search=dict(steps=steps + [dict(delta=0.9, parts=["plate"])]))))

    def test_cancel_during_the_finish(self):
        """cancel() while the workers decode their share of the finish: optimize() raises Cancelled at once - the busy
        workers are terminated, not sent 'stop' and waited for - and leaves no child process"""
        import multiprocessing as mp
        import knapsack_optimizer as po
        tpl, s = self.job(attempts=4, workers=2)
        pk = pc.Packer(s, log=None)
        for t in tpl:
            pk.prepare(t)
        ctx, _ = pc.scarcity(tpl, s)
        pk.ctx = ctx
        order = pc.make_orders(tpl, s, 1)[0]
        placed, unplaced = pk.run(tpl, order, seed=0)
        flag = dict(t=None)

        def log(m):
            if flag["t"] is None and "decoding the best" in str(m):
                flag["t"] = pc.time.time()
        pk.cancel = lambda: flag["t"] is not None
        with self.assertRaises(pc.Cancelled):
            po.optimize(pk, tpl, ctx, order, placed, unplaced, 60.0, log=log, workers=2, evals=24, cancel=pk.cancel)
        self.assertIsNotNone(flag["t"])
        self.assertLess(pc.time.time() - flag["t"], 1.5)
        self.assertEqual(mp.active_children(), [])

    def test_cancel_stops_pack(self):
        tpl, s = self.job()
        n = dict(k=0)

        def cancel():
            n["k"] += 1
            return n["k"] > 40
        with self.assertRaises(pc.Cancelled):
            pc.pack(tpl, s, self.out("c"), "tessellated", False, log=lambda m: None, formats=(),
                    cancel=cancel)


if __name__ == "__main__":
    unittest.main()
