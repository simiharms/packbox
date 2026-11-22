"""unit tests of the packing engine's exact speed-ups (knapsack 6): the FFT correlation of FreeSpace without the x / y
padding, with the kernel and grid spectrum caches and the bucketed z length must give exactly the anchors of the
padded correlation (knapsack 5) on random grids; scoring only the lowest free anchors of each column must give the
same best anchors as scoring every one; the tracked build top of the counted grids (CountGrids) must equal the scan;
and an evaluation budget must give the same layout for one and two worker processes.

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



if __name__ == "__main__":
    unittest.main()
