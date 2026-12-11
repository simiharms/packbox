"""knapsack 7, the research of 2026-12-10 (USER 2026-12-10: "go with the research. Implement the research. I want it to be
especially more aware of part placement in large cavities"): the placement decoder (Packer.run, FreeSpace).
  * ProfileCost: the profile cost pulled out of Packer.run (6.3's thermal() closure) - J's weights (DEC_J_WEIGHTS), J's
    exact cost on the 1 mm profile (jump_cost_rows, DEC_EXACT_RERANK), a change for adding or removing a copy
  * free anchors above the top while the score is not monotone in z (DEC_ABOVE_TOP)
  * large cavities (CAVITY_PREFER): candidates in the open cavities of placed hosts, a bonus there; a nest is kept by
    the passes after the decoder (CAVITY_KEEP); the contact term of scarce builds (DEC_CONTACT)
  * with every new switch off, Packer.run gives the layout of 6.3 (commit 03bb25e)

    python -m unittest discover -s test -p "test_research_place.py"        (about a minute)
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

TRAPS = REPO / "test" / "traps"
SWITCHES = ("DEC_J_WEIGHTS", "DEC_EXACT_RERANK", "DEC_ABOVE_TOP", "CAVITY_PREFER", "DEC_CONTACT")


class Switches:
    """with Switches(DEC_CONTACT=True, ...): the module switches set for the block, restored after it"""

    def __init__(self, **kw):
        self.kw, self.old = kw, {}

    def __enter__(self):
        for k, v in self.kw.items():
            self.old[k] = getattr(pc, k)
            setattr(pc, k, v)

    def __exit__(self, *a):
        for k, v in self.old.items():
            setattr(pc, k, v)


def all_off():
    return Switches(**{k: False for k in SWITCHES})


def T(name, mesh, qty, rules=None):
    t = pc.Template(name=name, source=name + ".stl", mesh=mesh, qty=qty, uid=name, rules=dict(rules or {}))
    pc.analyze(t)
    return t


def stl(name, qty, rules=None, label=None):
    return T(label or name, trimesh.load(str(TRAPS / name), force="mesh"), qty, rules)


def settings(**kw):
    d = dict(learn_log=False, use_learned="off", seed=0, workers=1, attempts=1, orient_level="fast", cage_small=False,
             optimize=False, compact=False, cross_section=False)
    d.update(kw)
    return pc.Settings.from_dict(d)


def pack(ts, s):
    with tempfile.TemporaryDirectory() as d:
        return pc.pack(ts, s, str(Path(d) / "k"), "tessellated", False, log=lambda m: None, formats=())


def thermal_63(layer, prof, ctx, s, pitch, wz, H_ref):
    """6.3's thermal() closure of Packer.run, verbatim (weights 1): the reference of ProfileCost.layers"""
    N2 = len(layer)
    T_vox = float(ctx.A_ref) / pitch ** 2
    T_pk = max(T_vox, float(ctx.A_pk or 0.0) / pitch ** 2)
    k_on = max(1, int(round(pc.ONSET_MM / pitch)))
    k5 = max(2, int(round(5.0 / pitch)))
    L, Z = len(prof), N2
    idx = np.arange(Z)[:, None] + np.arange(-k5, L + k5)[None, :]
    base = np.where(idx >= 0, np.r_[layer, np.zeros(L + k5)][np.maximum(idx, 0)], 0.0)
    new = base + np.r_[np.zeros(k5), prof, np.zeros(k5)][None, :]
    ends = ((idx >= wz) & (idx < wz + k_on)) | (idx >= H_ref - k_on)
    f = lambda x: (np.maximum(x / T_pk - float(s.peak_x), 0.0) ** 2 + ends * np.maximum(x / T_pk - pc.ONSET_X, 0.0) ** 2)

    def jc(x, k, lim):
        x0, x1, e = x[:, :-k], x[:, k:], idx[:, k:]
        r = np.abs(x1 - x0) / np.maximum(np.maximum(x0, x1), pc.REL_FLOOR * T_vox)
        return (np.maximum(r - lim, 0.0) ** 2 * (((x0 > 1e-6) & (x1 > 1e-6)) | (e < H_ref)) * (e > wz)).sum(1)
    L5 = float(s.jump_5mm)
    return ((f(new) - f(base)).sum(1) * pitch + jc(new, 1, ctx.L1) - jc(base, 1, ctx.L1) + jc(new, k5, L5) - jc(base, k5, L5))


class ProfileCostTest(unittest.TestCase):
    """ProfileCost: one profile model for the decoder and the compaction (research items 2 and 4)"""

    def setUp(self):
        self.s = settings(box=(200.0, 200.0, 200.0))
        self.ctx = pc.JobContext(self.s, sc=0.3, H_min=60.0, A_ref=900.0, A_pk=1400.0)
        self.rng = np.random.default_rng(3)

    def test_rows_are_jump_terms(self):
        """jump_cost_rows is jump_terms' cost, row by row (windows, peaks, start / finish, gaps)"""
        nz = 120
        rows = []
        for k in range(40):
            a = np.zeros(nz)
            z0, z1 = sorted(self.rng.integers(0, nz, 2))
            a[z0:z1 + 1] = self.rng.uniform(0, 3000, z1 - z0 + 1) * (self.rng.random(z1 - z0 + 1) > 0.15 * (k % 3))
            if k % 5 == 0 and z1 - z0 > 20:
                a[z0 + 5:z0 + 14] = 0.0                                    # a gap of 9 mm
            rows.append(a)
        rows.append(np.zeros(nz))
        X = np.array(rows)
        for kw in (dict(A_ref=900.0, A_pk=1400.0), dict(A_ref=900.0), dict()):
            got = pc.jump_cost_rows(X, 0.4, **kw)
            want = [pc.jump_terms(a, 0.4, **kw)["cost"] for a in X]
            np.testing.assert_allclose(got, want, rtol=1e-9, atol=1e-9)

    def test_layer_model_is_63s_thermal(self):
        """the layer model with weights 1 is 6.3's thermal() closure; DEC_J_WEIGHTS weighs peaks and start / end 0.25"""
        pitch, wz, H_ref, Z = 2.0, 3, 3 + 60.0 / 2.0, 100
        layer = np.zeros(Z)
        layer[3:20] = self.rng.uniform(50, 400, 17)
        prof = self.rng.uniform(20, 300, 9).astype(np.float32)
        old = pc.ProfileCost.layers(self.ctx, pitch, wz, H_ref, Z, j_weights=False)
        np.testing.assert_array_equal(old.sweep(layer, prof), thermal_63(layer, prof, self.ctx, self.s, pitch, wz, H_ref))
        new = pc.ProfileCost.layers(self.ctx, pitch, wz, H_ref, Z, j_weights=True)
        self.assertEqual((new.peak_w, new.onset_w), (pc.PEAK_W, pc.ONSET_W))
        big = 40.0 * prof                                                     # a peak: J's weight is a quarter
        self.assertLess(new.sweep(layer, big)[5], old.sweep(layer, big)[5])

    def test_add_and_remove(self):
        """change(): adding a copy at z and taking it out again are opposite (layer model and J model)"""
        pitch, Z = 2.0, 100
        pl = pc.ProfileCost.layers(self.ctx, pitch, 3, 33.0, Z)
        layer = np.zeros(Z)
        layer[3:30] = self.rng.uniform(50, 400, 27)
        prof = self.rng.uniform(20, 300, 7)
        for z in (3, 12, 40):
            up = pl.change(layer, prof, z)
            self.assertAlmostEqual(up, float(pl.sweep(layer, prof)[z]), places=9)
            after = layer.copy()
            after[z:z + len(prof)] += prof
            self.assertAlmostEqual(pl.change(after, prof, z, sign=-1.0), -up, places=9)
        pj = pc.ProfileCost.j(self.ctx)
        A = np.zeros(self.ctx.nz)
        A[10:70] = self.rng.uniform(200, 1500, 60)
        part = self.rng.uniform(100, 800, 80)                                 # 20 mm at CS_FINE
        for zb in (10.0, 33.3, 66.0):
            d = pj.change(A, part, zb)
            row = pc.profile_at(part, zb, self.ctx.nz)
            want = pc.jump_terms(A + row, self.ctx.L1, **self.ctx.jt_kw)["cost"] - \
                pc.jump_terms(A, self.ctx.L1, **self.ctx.jt_kw)["cost"]
            self.assertAlmostEqual(d, want, places=6)
            self.assertAlmostEqual(pj.change(A + row, part, zb, sign=-1.0), -want, places=6)
        np.testing.assert_allclose(pj.change(A, part, np.array([10.0, 33.3])),
                                   [pj.change(A, part, 10.0), pj.change(A, part, 33.3)])


class DecoderEquivalenceTest(unittest.TestCase):
    def test_switches_off_is_63(self):
        """every new switch off: the scarcity pre-pack (coarse decoder) and the greedy run (Packer.run) give 6.3's
        layout of a small job with grouped families, the thermal term, blocks and rods"""
        with all_off():
            ctx, fp, nu = decode_job()
        self.assertEqual(nu, 0)
        self.assertEqual(len(fp), len(GOLDEN_63))
        for got, want in zip(fp, GOLDEN_63):
            self.assertEqual(tuple(got[:2]), tuple(want[:2]))
            np.testing.assert_allclose(got[2], want[2], atol=0.011)


def decode_job():
    """the equivalence job; GOLDEN_63 below is its layout decoded by knapsack 6.3 (commit 03bb25e, the same code):
    (copy, orientation, translation in mm)"""
    s = settings(quality=0.5, box=(200.0, 200.0, 160.0), wall_z=5.0, gap=5.0, group_stagger=5.0)
    ts = [T("disc", trimesh.creation.cylinder(radius=18.0, height=4.0, sections=48), 6, dict(grouping="grouped")),
          T("plate", trimesh.creation.box((90.0, 60.0, 4.0)), 2, dict(grouping="grouped")),
          T("blk", trimesh.creation.box((30.0, 20.0, 15.0)), 5),
          T("rod", trimesh.creation.cylinder(radius=6.0, height=70.0, sections=24), 2)]
    pk = pc.Packer(s, log=None)
    for t in ts:
        t.pts = None; t.kernels = {}; t.profiles = {}; t.orients = None; t.ext = {}
        pc.reclassify(t, s)
        pk.prepare(t)
    ctx, _ = pc.scarcity(ts, s)
    pk.ctx = ctx
    placed, unplaced = pk.run(ts, pc.make_orders(ts, s, 1)[0], seed=0)
    return ctx, sorted((p.name, int(p.orient_index), [round(float(x), 2) for x in p.t]) for p in placed), len(unplaced)


GOLDEN_63 = [
    ('blk_1', 1, [69.71, 69.67, 23.04]),
    ('blk_2', 1, [69.71, 131.0, 29.71]),
    ('blk_3', 0, [145.71, 99.0, 36.37]),
    ('blk_4', 1, [52.37, 89.67, 48.37]),
    ('blk_5', 0, [140.37, 144.33, 36.37]),
    ('disc_1', 66, [32.56, 33.96, 41.38]),
    ('disc_2', 66, [47.22, 29.96, 45.38]),
    ('disc_3', 88, [85.96, 33.89, 45.38]),
    ('disc_4', 66, [168.56, 55.29, 44.05]),
    ('disc_5', 86, [95.29, 167.22, 45.38]),
    ('disc_6', 66, [172.56, 171.29, 45.38]),
    ('plate_1', 0, [99.33, 99.67, 35.33]),
    ('plate_2', 0, [110.0, 103.67, 35.33]),
    ('rod_1', 0, [133.95, 48.96, 34.29]),
    ('rod_2', 19, [36.6, 131.67, 34.4]),
]                                             # (decode_job() run on a checkout of knapsack 6.3, commit 03bb25e)


class AboveTopTest(unittest.TestCase):
    """DEC_ABOVE_TOP: free anchors above the dilated top (FreeSpace n_above, top_max)"""

    def test_layers_above_the_top(self):
        occ = np.zeros((30, 30, 40), bool)
        occ[:, :, :2] = True
        occ[5:10, 5:10, 2:8] = True                                         # top of the occupancy: layer 8
        K = np.ones((3, 3, 4), bool)
        fs2 = pc.FreeSpace(occ, np.zeros(3, int), np.array(occ.shape), K.shape).free(K)
        self.assertEqual((fs2.c0, fs2.c1), (8, 10))                          # 6.3: two layers
        fs5 = pc.FreeSpace(occ, np.zeros(3, int), np.array(occ.shape), K.shape, n_above=5).free(K)
        self.assertEqual((fs5.c0, fs5.c1), (8, 13))
        fsc = pc.FreeSpace(occ, np.zeros(3, int), np.array(occ.shape), K.shape, n_above=5, top_max=14.5).free(K)
        self.assertEqual(fsc.c1, 11)                                         # tops at most layer 14
        fsl = pc.FreeSpace(occ, np.zeros(3, int), np.array(occ.shape), K.shape, n_above=5, top_max=9.0).free(K)
        self.assertEqual(fsl.c1, 10)                                         # never fewer than the two layers
        allp = fs5.all()
        self.assertTrue(fs5.contains(allp).all())
        self.assertFalse(fs5.contains(np.array([[6, 6, 3], [0, 0, 13]])).any())

    def test_same_height_in_mm(self):
        """the coarse decoder (2x pitch) looks as far above the top in mm as the full-resolution one (within a layer)"""
        s = settings(box=(380.0, 284.0, 380.0))
        fine = pc.Packer(s, log=None)
        coarse = pc.Packer(pc.Settings.from_dict(dict(pc.asdict(s), pitch=2.0 * fine.pitch)), log=None)
        coarse.approx = fine.pitch
        hf, hc = fine.above_layers() * fine.pitch, coarse.above_layers() * coarse.pitch
        self.assertGreaterEqual(hf, pc.TH_GROW_MM + fine.pitch - 1e-9)
        self.assertGreaterEqual(hc, pc.TH_GROW_MM + fine.pitch - 1e-9)
        self.assertLess(abs(hf - hc), coarse.pitch)


class CavityTest(unittest.TestCase):
    """CAVITY_PREFER (USER 2026-12-10): small parts in the large open cavities of placed parts"""

    def test_large_cavity_model(self):
        s = settings(box=(200.0, 200.0, 120.0), gap=5.0)
        pk = pc.Packer(s, log=None)
        box, closed, lip = stl("open_box_120x120x70.stl", 1), stl("closed_box_120x120x70.stl", 1), \
            stl("lip_box_120x120x70_o40.stl", 1)
        cup = stl("cup_46x46x30.stl", 1)
        for t in (box, closed, lip, cup):
            pk.prepare(t)
        i0 = lambda t: int(np.argmin(t.penalty[:t.n_free]))
        self.assertGreater(int(pk.cavity_large(box, i0(box)).sum()), 1000)      # the open box: its inside
        self.assertEqual(int(pk.cavity_large(closed, i0(closed)).sum()), 0)     # a closed void is solid
        r = pk.tight_r(5.0)
        self.assertGreater(len(pk.cavity_room(cup, i0(cup), box, i0(box), r)), 0)
        self.assertEqual(len(pk.cavity_room(cup, i0(cup), closed, i0(closed), r)), 0)
        # an opening of 40 mm is a large cavity (>= 30 mm); at a 50 mm minimum it is not
        self.assertGreater(int(pk.cavity_large(lip, i0(lip)).sum()), 0)
        old = pc.CAVITY_MIN_OPENING_MM
        try:
            pc.CAVITY_MIN_OPENING_MM = 50.0
            self.assertLess(int(pk.cavity_large(lip, i0(lip)).sum()), 0.2 * int(pk.cavity_large(box, i0(box)).sum()))
        finally:
            pc.CAVITY_MIN_OPENING_MM = old

    def test_cavity_grid(self):
        """cavity_grid: cavity_room as a grid over the anchors relative to the host's, its value the snug factor (1 in
        a corner on the cavity's floor, 1 - CAVITY_SNUG in its middle), 0 elsewhere - the lookup Packer.run uses"""
        s = settings(box=(200.0, 200.0, 120.0), gap=5.0)
        pk = pc.Packer(s, log=None)
        box, cup = stl("open_box_120x120x70.stl", 1), stl("cup_46x46x30.stl", 1)
        for t in (box, cup):
            pk.prepare(t)
        ib, ic = int(np.argmin(box.penalty[:box.n_free])), int(np.argmin(cup.penalty[:cup.n_free]))
        r = pk.tight_r(5.0)
        rel = pk.cavity_room(cup, ic, box, ib, r)
        S = pk.cavity_grid(cup, ic, box, ib, r)
        self.assertGreater(len(rel), 0)
        self.assertEqual(int(np.count_nonzero(S)), len(rel))
        np.testing.assert_allclose(S[rel[:, 0], rel[:, 1], rel[:, 2]], pk.cavity_snug(cup, ic, box, ib, r), rtol=1e-6)
        self.assertAlmostEqual(float(S.max()), 1.0, places=6)
        self.assertGreaterEqual(float(S[S > 0].min()), 1.0 - pc.CAVITY_SNUG - 1e-6)
        self.assertEqual(S.shape, tuple(np.array(pk.kernel(box, ib)[0].shape) - pk.kernel(cup, ic)[0].shape + 1))
        # snug at the safe spacing (the voxels alone keep the gap): the same anchors, the factor 1 at the safe room's
        # walls and 1 - CAVITY_SNUG where only the tighter spacing has room
        rs = pc.packer_spacing(5.0, pk.pitch, "safe")
        Ss = pk.cavity_grid(cup, ic, box, ib, r, rs)
        self.assertEqual(int(np.count_nonzero(Ss)), len(rel))
        rr = pk.cavity_room(cup, ic, box, ib, rs)
        self.assertTrue(0 < len(rr) < len(rel))
        np.testing.assert_allclose(Ss[rr[:, 0], rr[:, 1], rr[:, 2]], pk.cavity_snug(cup, ic, box, ib, rs), rtol=1e-6)
        out = np.ones(S.shape, bool)
        out[rr[:, 0], rr[:, 1], rr[:, 2]] = False
        np.testing.assert_allclose(Ss[out & (Ss > 0)], 1.0 - pc.CAVITY_SNUG, rtol=1e-6)

    def test_roomy_build_nests(self):
        """a roomy build: the cups go into the open box beside them instead of onto the floor (6.3: the floor, lowest
        first); every nested cup comes out (nesting_check) and keeps its gap"""
        def job():
            return [stl("open_box_120x120x70.stl", 1, dict(orientation="upright"), "obox"),
                    stl("cup_46x46x30.stl", 4, dict(orientation="upright"), "cup")]
        s = settings(box=(320.0, 260.0, 160.0), gap=5.0, quality=0.5)
        with Switches(CAVITY_PREFER=False):
            off = pack(job(), s)
        on = pack(job(), s)
        n = lambda res: sum(1 for r in res[0].get("nesting") or [] if str(r.get("host", "")).startswith("obox"))
        self.assertEqual(len(on[2]), 0)
        self.assertGreaterEqual(n(on), 3, on[0].get("nesting"))
        self.assertGreater(n(on), n(off))
        self.assertTrue(on[0]["nest_check"]["order_ok"])
        self.assertTrue(pc.nesting_check(on[1])["ok"])
        for a in range(len(on[1])):
            for b in range(a + 1, len(on[1])):
                self.assertGreaterEqual(pc.dist(pc.Packer._obj(on[1][a]), pc.Packer._obj(on[1][b])), 5.0)

    def test_in_a_cavity_by_share(self):
        """cavity_share / in_cavity_of / cavity_guests: a placed copy lies in a large cavity by the share of its voxels
        alone - in the open box, not beside it, not in the closed one, and not with nest_cavities off"""
        from types import SimpleNamespace as NS
        s = settings(box=(200.0, 200.0, 120.0), gap=5.0)
        pk = pc.Packer(s, log=None)
        box, closed, cup = stl("open_box_120x120x70.stl", 1), stl("closed_box_120x120x70.stl", 1), stl("cup_46x46x30.stl", 1)
        for t in (box, closed, cup):
            pk.prepare(t)
        i0 = lambda t: int(np.argmin(t.penalty[:t.n_free]))
        S = pk.cavity_share(cup, i0(cup), box, i0(box))
        self.assertIsNotNone(S)
        self.assertEqual(S.shape, tuple(np.array(pk.kernel(box, i0(box))[0].shape) - pk.kernel(cup, i0(cup))[0].shape + 1))
        self.assertIsNone(pk.cavity_share(cup, i0(cup), closed, i0(closed)))
        self.assertIsNone(pk.cavity_share(box, i0(box), cup, i0(cup)))                 # a host smaller than the copy
        room = pk.cavity_room(cup, i0(cup), box, i0(box), pk.tight_r(5.0))
        self.assertTrue(np.all(S[room[:, 0], room[:, 1], room[:, 2]]))               # every anchor with room has the share
        at = np.array([20, 20, 10])
        host = NS(template=box, orient_index=i0(box), abc=tuple(int(x) for x in at))
        inside = NS(template=cup, orient_index=i0(cup), abc=tuple(int(x) for x in at + room[len(room) // 2]))
        beside = NS(template=cup, orient_index=i0(cup), abc=(2, 2, 10))
        self.assertEqual(pk.in_cavity_of(cup, i0(cup), [inside.abc, beside.abc], [host]).tolist(), [True, False])
        self.assertTrue(pk.cavity_guest(inside, [host, inside, beside]))
        self.assertFalse(pk.cavity_guest(beside, [host, inside, beside]))
        self.assertFalse(pk.cavity_guest(host, [host, inside, beside]))
        self.assertEqual(pk.cavity_guests([host, inside, beside]), [inside])
        with Switches(CAVITY_PREFER=False):
            self.assertEqual(pk.cavity_guests([host, inside, beside]), [])
        off = pc.Packer(settings(box=(200.0, 200.0, 120.0), gap=5.0, nest_cavities=False), log=None)
        self.assertEqual(off.cavity_guests([host, inside, beside]), [])

    def test_keep_filter(self):
        """CountGrids.cavity_keep (CAVITY_KEEP): a guest may only move to an anchor in a large cavity, its host only
        where the guest stays in it; a copy that is neither moves freely"""
        s = settings(box=(320.0, 260.0, 160.0), gap=5.0, quality=0.5)
        ts = [stl("open_box_120x120x70.stl", 1, dict(orientation="upright"), "obox"),
              stl("cup_46x46x30.stl", 1, dict(orientation="upright"), "cup"),
              T("far", trimesh.creation.box((20.0, 20.0, 20.0)), 1, dict(orientation="upright"))]
        pk = pc.Packer(s, log=None, ctx=pc.JobContext(s, sc=0.3, H_min=80.0, A_ref=600.0))
        for t in ts:
            pk.prepare(t)
        placed, unplaced = pk.run(ts, [0, 1])
        self.assertEqual(len(unplaced), 0)
        box, cup = placed
        self.assertTrue(pk.cavity_guest(cup, placed))
        # a third copy in the far corner of the build box, in no cavity
        K = pk.kernel(ts[2], 0)[0]
        far = pc.Placement(ts[2], 1, ts[2].orients[0], np.zeros(3), 99.0, None, 0, np.zeros(3), np.ones(3), 5.0,
                           tuple(int(x) for x in pk.in_hi - np.array(K.shape)), pk.dil_of(5.0))
        placed = [box, cup, far]
        g = pc.CountGrids()
        g.pk, g.placed = pk, placed
        self.assertIsNone(g.cavity_keep(2))
        keep = g.cavity_keep(1)                                                   # the guest
        out = tuple(int(x) for x in pk.in_lo)
        self.assertEqual(keep(cup.orient_index, [cup.abc, out], [box, far]).tolist(), [True, False])
        self.assertEqual(keep(cup.orient_index, [cup.abc], [far]).tolist(), [False])     # no host placed: nowhere
        keep = g.cavity_keep(0)                                                   # the host
        up = (box.abc[0], box.abc[1], box.abc[2] + 2)
        away = (box.abc[0] + 70, box.abc[1], box.abc[2])
        self.assertEqual(keep(box.orient_index, [box.abc, away], [cup, far]).tolist(), [True, False])
        self.assertEqual(keep(box.orient_index, [up], [cup, far]).tolist(),
                         [bool(pk.in_cavity_of(ts[1], cup.orient_index, [cup.abc],
                                               [pc.Placement(ts[0], 1, box.R, box.t, 0.0, None, box.orient_index, box.lo,
                                                             box.hi, 5.0, up, box.r)])[0])])
        self.assertIsNone(g.cavity_keep(0, out=(1,)))                             # the guest taken out with its host
        self.assertEqual(g.cavity_guests_of(0), [1])
        self.assertEqual(g.nest_group(0), [0, 1])                                 # the host with its guest
        self.assertIsNone(g.nest_group(1))
        self.assertIsNone(g.nest_group(2))
        with Switches(CAVITY_KEEP=False):
            self.assertIsNone(g.cavity_keep(1))
            self.assertIsNone(g.nest_group(0))

    def test_host_moves_with_its_guest(self):
        """the cross-section pass moves a host and its guest by one translation (family_vertical on nest_group, rigid).
        The slide pass before it leaves each of them off its voxel anchor by its own amount; the guest stays where it
        was in its host and keeps its exact gap to it. Posed again at their anchors - a family level's way - the two
        would end closer than the gap (4.5 mm at 5 mm): that shift is refused by the check inside the group"""
        need = 5.0 + 2 * pc.TESS_TOL

        def start():
            s = settings(box=(320.0, 260.0, 160.0), gap=5.0, quality=0.5)
            ts = [stl("open_box_120x120x70.stl", 1, dict(orientation="upright"), "obox"),
                  stl("cup_46x46x30.stl", 1, dict(orientation="upright"), "cup")]
            pk = pc.Packer(s, log=None, ctx=pc.JobContext(s, sc=0.3, H_min=80.0, A_ref=600.0, allowance=40.0))
            for t in ts:
                pk.prepare(t)
            placed, unplaced = pk.run(ts, [0, 1])
            self.assertTrue(pk.cavity_guest(placed[1], placed))
            pc.slide_pass(pk, placed, unplaced, pk.ctx)                           # as the run orders the passes
            cs = pc.CrossSectionOptimizer(pk, ts, placed, ctx=pk.ctx)             # (no J per move: any shift counts)
            self.assertEqual(cs.nest_group(0), [0, 1])
            return pk, placed, cs

        def off_anchor(pk, p):
            """how far the copy's mesh lies above its voxel anchor, mm"""
            return float(p.t[2] - (p.abc[2] * pk.pitch - pk.kernel(p.template, p.orient_index)[1][2]))

        def gap(placed):
            """the exact distance of host and guest, from objects made of their poses"""
            a, b = (pc.fcl.CollisionObject(pc.make_bvh(q.template.mesh),
                                           pc.fcl.Transform(np.asarray(q.R, float), np.asarray(q.t, float))) for q in placed)
            return pc.dist(a, b)

        def move(cs, placed, **kw):
            for j in (0, 1):
                cs.stamp(placed[j], -1)
            ok = cs.family_vertical([0, 1], float("inf"), **kw)                   # any shift that lowers the cost
            for j in (0, 1):
                cs.stamp(placed[j], +1)
            return ok

        pk, placed, cs = start()
        box, cup = placed
        self.assertGreater(abs(off_anchor(pk, box) - off_anchor(pk, cup)), 0.2)   # the case: each off by its own amount
        g0 = gap(placed)
        self.assertGreaterEqual(g0, need)
        z0 = (int(box.abc[2]), int(cup.abc[2]))
        rel, tb = np.array(cup.t) - np.array(box.t), np.array(box.t)
        self.assertTrue(move(cs, placed, rigid=True))
        dz = int(box.abc[2]) - z0[0]
        self.assertNotEqual(dz, 0)
        self.assertEqual(int(cup.abc[2]) - z0[1], dz)
        np.testing.assert_allclose(np.array(box.t) - tb, [0.0, 0.0, dz * pk.pitch], atol=1e-9)   # by whole layers
        np.testing.assert_allclose(np.array(cup.t) - np.array(box.t), rel, atol=1e-9)
        self.assertAlmostEqual(gap(placed), g0, places=6)
        self.assertLessEqual(cup.gap, g0 + 1e-6)                                  # its nearest copy is its host
        self.assertTrue(pk.cavity_guest(cup, placed))
        self.assertTrue(pc.nesting_check(placed)["ok"])
        # posed again at the anchors: no shift that brings the two closer than the gap is taken
        pk, placed, cs = start()
        move(cs, placed)
        self.assertGreaterEqual(gap(placed), need)

    def test_cross_section_pass_keeps_a_nest(self):
        """the cross-section pass leaves a nested block in its host (CAVITY_KEEP); without the rule it takes it out for
        a slightly lower jump cost - J and the pass's cost have no term for a nest"""
        def run():
            ts = [stl("open_box_120x120x70.stl", 1, dict(orientation="upright"), "obox"),
                  T("block", trimesh.creation.box((15.0, 15.0, 10.0)), 1, dict(orientation="upright"))]
            res = pack(ts, settings(box=(300.0, 300.0, 300.0), quality=0.5, cross_section=True, run_time="quick"))
            self.assertEqual(len(res[2]), 0)
            return [r["copy"] for r in res[0].get("nesting") or [] if str(r.get("host", "")).startswith("obox")], res
        nested, res = run()
        self.assertEqual(nested, ["block_1"])
        row = res[0]["nesting"][0]
        self.assertIsNotNone(row["direction"])
        self.assertGreater(row["path_mm"], 0.0)
        self.assertTrue(res[0]["nest_check"]["order_ok"])
        with Switches(CAVITY_KEEP=False):
            self.assertEqual(run()[0], [])

    def test_tilted_guest_keeps_its_tilt(self):
        """knapsack 7 parts (upright in the operator's rotation, turned about Z only, no relaxed orientations): a
        tilted block nests in the open box in one of its Z turns and keeps its tilt"""
        from scipy.spatial.transform import Rotation
        B = Rotation.from_euler("x", 30.0, degrees=True).as_matrix()
        ts = [stl("open_box_120x120x70.stl", 1, dict(orientation="upright"), "obox"),
              T("block", trimesh.creation.box((24.0, 14.0, 10.0)), 2, dict(orientation="upright", R=B.tolist()))]
        res = pack(ts, settings(box=(300.0, 300.0, 200.0), gap=5.0, quality=0.5))
        self.assertEqual(len(res[2]), 0)
        self.assertFalse(res[0]["relaxed_orientation"])
        rows = [r for r in res[0].get("nesting") or [] if str(r.get("host", "")).startswith("obox")]
        self.assertGreaterEqual(len(rows), 1, res[0].get("nesting"))
        for r in rows:
            self.assertIsNotNone(r["direction"])
            self.assertGreater(r["path_mm"], 0.0)
        self.assertTrue(res[0]["nest_check"]["order_ok"])
        for p in res[1]:
            if p.template.name == "block":
                self.assertTrue(np.allclose(np.asarray(p.R)[2], B[2], atol=1e-6))
                self.assertTrue(np.isinf(p.template.pen_lock))

    def test_every_nest_is_listed_with_its_way_out(self):
        """a knapsack 7 build through every pass (pinned settings, a short search): each copy the engine counts as lying
        in a large cavity has its row in summary 'nesting' with a direction and a path, the take-apart order holds,
        the audit finds no overlap, no gap below the spacing and no trapped copy, and enrich_summary's unpacking list
        has every row"""
        import knapsack_audit as pa
        import knapsack_v7 as v7
        from scipy.spatial.transform import Rotation
        B = Rotation.from_euler("x", 30.0, degrees=True).as_matrix()
        up = lambda **kw: v7.coerce_rules(dict(kw))
        ts = [stl("open_box_120x120x70.stl", 1, up(), "obox"), stl("cup_46x46x30.stl", 2, up(), "cup"),
              T("block", trimesh.creation.box((24.0, 14.0, 10.0)), 3, up(R=B.tolist()))]
        s = v7.pin_settings(pc.Settings.from_dict(dict(run_time="quick", optimizer_evals=8, workers=1, seed=0,
                                                        box=(300.0, 300.0, 300.0))))
        summ, placed, unplaced = pack(ts, s)
        self.assertEqual(len(unplaced), 0)
        rows = summ["nesting"]
        self.assertGreaterEqual(len(rows), 3, rows)
        for r in rows:
            self.assertTrue(str(r["host"]).startswith("obox"))
            self.assertIsNotNone(r["direction"])
            self.assertGreater(r["path_mm"], 0.0)
        self.assertTrue(summ["nest_check"]["order_ok"])
        self.assertEqual(summ["nest_check"].get("trapped") or [], [])
        self.assertTrue(pc.nesting_check(placed)["ok"])
        pk = pc.Packer(s, log=None)
        for t in ts:
            pk.prepare(t)
        guests = {p.name for p in pk.cavity_guests(placed)}
        self.assertGreaterEqual(len(guests), 3)
        self.assertLessEqual(guests, {r["copy"] for r in rows})                    # every guest has its row
        bad = [(r["rule"], r["part"], r["value"]) for r in pa.audit(summ, placed, unplaced, ts, s)
               if r["status"] in ("FAIL", "ERROR")]
        self.assertEqual(bad, [])
        S = v7.enrich_summary(dict(summ), placed, unplaced, ts, s, dict(build_id="build_20261210_1432"))
        self.assertEqual(sorted(r["copy"] for r in S["unpacking"]["nested"]), sorted(r["copy"] for r in rows))
        self.assertTrue(S["unpacking"]["order_ok"])
        for r in S["unpacking"]["nested"]:
            self.assertIsNotNone(r["dir_text"])
            self.assertGreater(r["path_mm"], 0.0)
        for p in placed:                                                           # the operator's tilt stays
            want = B[2] if p.template.name == "block" else np.array([0.0, 0.0, 1.0])
            self.assertTrue(np.allclose(np.asarray(p.R)[2], want, atol=1e-6))

    def test_cup_sized_guest_through_the_whole_run(self):
        """a whole knapsack 7 run (pinned settings, a short search) of the open box and one 46 mm cup in a 300 mm
        box. J alone puts the cup beside the box: the nest costs more than CAVITY_J_TOL there. The bound of a layout
        that is not higher (CAVITY_J_TOL_H) takes the layout with the cup in the box: the build no higher than without
        nests, the cup with its row, its way out and its place in the unpacking list, the choice named in the
        optimizer's provenance. With that bound off the cup stays beside the box"""
        import knapsack_v7 as v7

        def run(**kw):
            ts = [stl("open_box_120x120x70.stl", 1, v7.coerce_rules({}), "obox"),
                  stl("cup_46x46x30.stl", 1, v7.coerce_rules({}), "cup")]
            s = v7.pin_settings(pc.Settings.from_dict(dict(run_time="quick", optimizer_evals=8, workers=1, seed=0,
                                                            box=(300.0, 300.0, 300.0), **kw)))
            summ, placed, unplaced = pack(ts, s)
            self.assertEqual(len(unplaced), 0)
            return summ, placed, ts, s
        rows = lambda summ: [r for r in summ.get("nesting") or [] if str(r.get("host", "")).startswith("obox")]
        summ, placed, ts, s = run()
        self.assertEqual([r["copy"] for r in rows(summ)], ["cup_1"], summ.get("nesting"))
        self.assertIsNotNone(rows(summ)[0]["direction"])
        self.assertGreater(rows(summ)[0]["path_mm"], 0.0)
        self.assertTrue(summ["nest_check"]["order_ok"])
        nc = summ["optimizer"]["provenance"]["nest_choice"]                       # the choice is on record
        self.assertEqual((nc["nested"], nc["nested_lowest_J"]), (1, 0))
        self.assertGreater(nc["J"], nc["lowest_J"] * (1.0 + pc.CAVITY_J_TOL))     # beyond the first bound ...
        self.assertLessEqual(nc["J"], nc["lowest_J"] * (1.0 + pc.CAVITY_J_TOL_H) + 1e-6)
        self.assertLessEqual(nc["height"], nc["height_lowest_J"] + 1e-6)          # ... and not higher
        self.assertEqual(nc["tolerance"], pc.CAVITY_J_TOL_H)
        S = v7.enrich_summary(dict(summ), placed, [], ts, s, dict(build_id="build_20261211_0900"))
        self.assertEqual([r["copy"] for r in S["unpacking"]["nested"]], ["cup_1"])
        for p in placed:
            self.assertTrue(np.allclose(np.asarray(p.R)[2], [0.0, 0.0, 1.0], atol=1e-6))
        without = run(nest_cavities=False)[0]
        self.assertLessEqual(summ["used_height_mm"], without["used_height_mm"] + 1e-6)
        with Switches(CAVITY_J_TOL_H=0.0):
            low = run()[0]
        self.assertEqual(rows(low), [])
        self.assertNotIn("nest_choice", low["optimizer"]["provenance"])
        self.assertLess(low["optimizer"]["J_optimizer"], summ["optimizer"]["J_optimizer"])   # the price, in J

    def test_no_copy_lost_to_refused_nests(self):
        """a copy whose positions in the cavities are all refused still takes its best position outside (the open
        candidates beside the cavity ones): with CAVITY_TRIES 0 no position in a cavity is checked at all, and every
        cup is placed, on the floor"""
        def job():
            return [stl("open_box_120x120x70.stl", 1, dict(orientation="upright"), "obox"),
                    stl("cup_46x46x30.stl", 4, dict(orientation="upright"), "cup")]
        s = settings(box=(320.0, 260.0, 160.0), gap=5.0, quality=0.5)
        with Switches(CAVITY_TRIES=0):
            res = pack(job(), s)
        self.assertEqual(len(res[2]), 0)
        self.assertEqual([r for r in res[0].get("nesting") or [] if str(r.get("host", "")).startswith("obox")], [])
        self.assertEqual(res[0]["timing"].get("cavity_placed_n", 0), 0)

    def test_tight_spacing_in_a_tube(self):
        """dense pins (10 mm gap) fit an open tube D50 / 42 only at the tight spacing. With CAVITY_PREFER those
        positions are candidates beside every other one and a pin goes into the tube: a nesting row with the tube as
        host and a way out along its axis, the 10 mm gap to the tube kept. Without the switch both pins stand beside
        the tube (6.3 looks into it only after every orientation failed)"""
        def job():
            return [stl("tube_D50_H200.stl", 1, dict(orientation="upright"), "tube"),
                    stl("pin_D16_L80.stl", 2, dict(orientation="upright"), "pin")]
        s = settings(box=(160.0, 120.0, 225.0), gap=5.0, dense_gap=10.0, wall_z=5.0, quality=0.5)
        in_tube = lambda res: [r for r in res[0].get("nesting") or [] if str(r.get("host", "")).startswith("tube")]
        on = pack(job(), s)
        self.assertEqual(len(on[2]), 0)
        rows = in_tube(on)
        self.assertGreaterEqual(len(rows), 1, on[0].get("nesting"))
        for r in rows:
            self.assertTrue(str(r["copy"]).startswith("pin"))
            self.assertAlmostEqual(abs(float(r["direction"][2])), 1.0, places=6)      # out at an end of the tube
            self.assertGreater(r["path_mm"], 0.0)
        self.assertGreater(on[0]["timing"].get("cavity_placed_n", 0), 0)
        tube = next(p for p in on[1] if p.template.name == "tube")
        for p in on[1]:
            if p.template.name == "pin":
                self.assertGreaterEqual(pc.dist(pc.Packer._obj(p), pc.Packer._obj(tube)), 10.0)
        self.assertTrue(pc.nesting_check(on[1])["ok"])
        self.assertTrue(on[0]["nest_check"]["order_ok"])
        with Switches(CAVITY_PREFER=False):
            off = pack(job(), s)
        self.assertEqual(len(off[2]), 0)
        self.assertEqual(in_tube(off), [])

    def test_coarse_decoder_nests(self):
        """the optimizer's coarse decoder (2x pitch, voxel check only, exact=False) sees the nests its grid keeps open:
        with CAVITY_PREFER the cubes go into the box there too (6.3: one), each with a way out of it on that grid. Its
        spacing is the exact packer's safe one (dil_of): a cavity that holds copies only at the exact gap (four cups
        46 mm in the 112 mm box) holds fewer there - the finish decodes them exactly"""
        s = settings(box=(320.0, 260.0, 160.0), gap=5.0, quality=0.5)
        fine = pc.Packer(s, log=None)
        sub = pc.Settings.from_dict(dict(pc.asdict(s), pitch=2.0 * fine.pitch))

        def decode():
            ts = [stl("open_box_120x120x70.stl", 1, dict(orientation="upright"), "obox"),
                  T("cube", trimesh.creation.box((25.0, 25.0, 20.0)), 4)]
            pk = pc.Packer(sub, log=None, ctx=pc.JobContext(s, sc=0.3, H_min=80.0, A_ref=600.0))
            pk.approx = fine.pitch
            for t in ts:
                pk.prepare(t)
            placed, unplaced = pk.run(ts, [0, 1, 1, 1, 1], exact=False)
            box = next(p for p in placed if p.template.name == "obox")
            inside = [p for p in placed if p.template.name == "cube" and np.all(p.lo[:2] >= box.lo[:2])
                      and np.all(p.hi[:2] <= box.hi[:2]) and p.lo[2] < box.hi[2]]
            return pk, placed, unplaced, box, inside
        with Switches(CAVITY_PREFER=False):
            off = decode()
        pk, placed, unplaced, box, inside = decode()
        self.assertEqual(len(unplaced), 0)
        self.assertGreaterEqual(len(inside), 2)
        self.assertGreater(len(inside), len(off[4]))
        self.assertGreater(pk.timing.get("cavity_placed_n", 0), 0)
        for p in inside:                                                    # a way out of the box on the coarse grid
            nest, by = pk._extraction(p.template, p.orient_index, p.abc, [box], p.gap_req, exact=False)
            self.assertIsNone(by)

    def test_floor_parts_get_no_bonus(self):
        """a critical part (U-CRIT: as low as possible) is not pulled into a host's cavity by the bonus"""
        s = settings(box=(320.0, 260.0, 160.0), gap=5.0, quality=0.5)
        ts = [stl("open_box_120x120x70.stl", 1, dict(orientation="upright"), "obox"),
              stl("cup_46x46x30.stl", 2, dict(orientation="upright", critical=True), "cup")]
        res = pack(ts, s)
        self.assertEqual(len(res[2]), 0)
        for p in res[1]:
            if p.template.name == "cup":
                self.assertLess(float(p.lo[2]), s.wall_z + 2.0)


class ContactTest(unittest.TestCase):
    """DEC_CONTACT (Cui 2023's proximity): only in scarce builds"""

    def test_contact_only_when_scarce(self):
        """on in a scarce build (floor mode 'always'): one more correlation per orientation, every copy placed with its
        gap; off in a roomy build (HP's spacing advice)"""
        ts = lambda: [T("blk", trimesh.creation.box((40.0, 30.0, 20.0)), 6), T("cyl", trimesh.creation.cylinder(
            radius=12.0, height=30.0, sections=24), 4)]
        s = settings(box=(150.0, 120.0, 100.0), gap=4.0, quality=0.0, floor_mode="always", pitch=2.0)
        with Switches(DEC_CONTACT=True):
            res = pack(ts(), s)
        self.assertGreater(res[0]["timing"].get("contact", 0.0), 0.0)
        P = res[1]
        for a in range(len(P)):
            for b in range(a + 1, len(P)):
                self.assertGreaterEqual(pc.dist(pc.Packer._obj(P[a]), pc.Packer._obj(P[b])), 4.0)
        s2 = settings(box=(380.0, 284.0, 380.0), gap=4.0, quality=0.5, pitch=4.0)
        with Switches(DEC_CONTACT=True):
            res2 = pack(ts(), s2)
        self.assertEqual(len(res2[2]), 0)
        self.assertEqual(res2[0]["timing"].get("contact", 0.0), 0.0)        # roomy: off


if __name__ == "__main__":
    unittest.main()
