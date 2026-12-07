"""unit tests of the packing engine's layout changes (knapsack 6): one voxel spacing (packer_spacing) for the packer,
the tight cavity search, the NEST_MARGIN shortcut, the level quota and the audit's level count; the safe-spacing
fallback after positions fail the exact gap check; the slide pass (gravity settle and XY slide, judged by J, the gaps,
the box limits and the voxel anchor kept); the optimizer's move at the build top, its stagnation stop (time mode
only) and its finish decoded on the worker processes.

    python -m unittest discover -s test -p "test_layout.py"        (about two minutes)
"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_optimizer as po  # noqa: E402
import knapsack_audit as pa  # noqa: E402

R = REPO / "test" / "rules"
BOX = (200.0, 160.0, 150.0)


def settings(**kw):
    return pc.Settings.from_dict(dict(dict(box=BOX, learn_log=False, use_learned="off", seed=0, workers=1, attempts=2,
                                           orient_level="fast"), **kw))


class SpacingTest(unittest.TestCase):
    def test_one_definition(self):
        """tight < pack < safe for every gap >= GAP_MIN at every pitch the engine uses; the packer's spacing is about
        the gap ((r + 1) x pitch between gap + 0.5 and gap + 1.5 pitches); dil_of, tight_r and the decoder's
        approximation all come from packer_spacing"""
        for p in (0.5, 1.0, 1.5, 2.5333, 3.8, 5.0):
            for g in (3.0, 4.0, 5.0, 6.5, 10.0, 15.0):
                r, rt, rs = (pc.packer_spacing(g, p, k) for k in ("pack", "tight", "safe"))
                self.assertLess(rt, r, (g, p))
                self.assertLess(r, rs, (g, p))
                self.assertGreaterEqual((r + 1) * p, g + 0.5 * p - 1e-9)
                self.assertLessEqual((r + 1) * p, g + 1.5 * p + 1e-9)
                self.assertGreaterEqual(rs * p, g + 0.75 * p - 1e-9)          # the voxels alone keep the gap
        s = settings()
        pk = pc.Packer(s, log=None)
        for g in (3.0, 5.0, 10.0):
            self.assertEqual(pk.dil_of(g), pc.packer_spacing(g, pk.pitch))
            self.assertEqual(pk.tight_r(g), pc.packer_spacing(g, pk.pitch, "tight"))
        cp = pc.Packer(pc.Settings.from_dict(dict(pc.asdict(s), pitch=2 * pk.pitch)), log=None)
        cp.approx = pk.pitch                       # the coarse decoder: the exact packer's expected distance
        for g in (3.0, 5.0, 10.0):
            rf = pc.packer_spacing(g, pk.pitch)
            x = (pc.packer_spacing(g, pk.pitch, "safe") + 1) * pk.pitch / cp.pitch - 1.0
            self.assertEqual(cp.dil_of(g), max(0, int(np.ceil(x - 1e-9))))
            # never closer than the exact packer's spacing (the decoder must not promise copies it cannot keep)
            self.assertGreaterEqual((cp.dil_of(g) + 1) * cp.pitch, (rf + 1) * pk.pitch - 1e-9)
        big = pc.Packer(settings(box=(380.0, 284.0, 380.0)), log=None)        # 2.53 mm voxels
        cb = pc.Packer(pc.Settings.from_dict(dict(pc.asdict(big.s), pitch=2 * big.pitch)), log=None)
        cb.approx = big.pitch
        self.assertEqual(big.dil_of(5.0), 2)                # 7.6 mm expected between the voxel sets
        self.assertEqual(cb.dil_of(5.0), 1)                 # the decoder: 10.1 mm, not 5.1 (r = 0)
        self.assertEqual(cb.dil_of(10.0), 2)
        small = pc.Packer(settings(box=(90.0, 110.0, 87.0)), log=None)       # 0.73 mm voxels
        cs = pc.Packer(pc.Settings.from_dict(dict(pc.asdict(small.s), pitch=2 * small.pitch)), log=None)
        cs.approx = small.pitch
        self.assertEqual((small.dil_of(5.0), cs.dil_of(5.0)), (7, 4))       # the safe spacing's 8 voxels: 4 coarse

    def test_quota_engine_and_audit(self):
        """the engine's level quota and the audit's level count use the same spacing: equal for a flat plate family"""
        s = pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0), orient_level="fast", learn_log=False, use_learned="off"))
        from knapsack_rules import reclassify
        for n in (8, 12, 20):
            t = pc.load_file(REPO / "test" / "traps" / "plate_100x80x3.stl", n, "solid",
                             dict(grouping="grouped", orientation="upright"), "qplate")[0]
            t.qty = n
            pk = pc.Packer(s, log=None)
            reclassify(t, s)
            pk.prepare(t)
            ctx = pc.JobContext.default(s)
            i = int(np.argmin(t.penalty))
            q_e = pc.level_quota(t, i, ctx, n)
            Rs = [np.asarray(t.orients[j], float) for j in range(t.n_free) if pc.in_lock(t, j)
                  and np.abs(np.asarray(t.orients[j][2]) - np.asarray(t.orients[i][2])).max() < 1e-3]
            q_a = pa.level_need(np.asarray(t.mesh.vertices, float), Rs, n, pc.part_gap(t, s), s.box, s.wall_xy,
                                pc.grid_pitch(s))
            self.assertEqual(q_e, q_a, n)


def _greedy(templates, s, order=None):
    ctx = pc.JobContext.default(s)
    pk = pc.Packer(s, log=None, ctx=ctx)
    for t in templates:
        pk.prepare(t)
    order = order or [k for k, t in enumerate(templates) for _ in range(t.qty)]
    placed, unplaced = pk.run(templates, order)
    return pk, ctx, placed, unplaced


class SafeFallbackTest(unittest.TestCase):
    def test_gap_failures_fall_back_to_the_safe_spacing(self):
        """rods (dense: 10 mm gap) and tubes: the packer's spacing puts the best positions closer than the exact gap
        check allows; the copies then take positions at the safe spacing - every copy placed, every gap kept (without
        the fallback 13 of the 22 copies are placed: a copy whose best positions all fail is left out, and so is every
        later copy of its part)"""
        s = settings(box=(380.0, 284.0, 160.0))
        tpl = pc.load_file(R / "rod_150.stl", 12, "solid", {}, None) + pc.load_file(R / "tube_60x40.stl", 10, "solid", {}, None)
        pk, ctx, placed, unplaced = _greedy(tpl, s)
        self.assertEqual(unplaced, [])
        self.assertGreater(pk.timing.get("safe_n", 0), 0)
        for a in range(len(placed)):
            for b in range(a + 1, len(placed)):
                need = max(placed[a].gap_req, placed[b].gap_req)
                self.assertGreaterEqual(pc.dist(pk._obj(placed[a]), pk._obj(placed[b])), need)


class SlideTest(unittest.TestCase):
    def layout(self, **rules):
        s = settings(box=(250.0, 200.0, 150.0))
        tpl = pc.load_file(R / "block_60.stl", 2, "solid", dict(rules), None) + \
            pc.load_file(R / "bracket_holes.stl", 2, "solid", {}, None)
        return (s,) + _greedy(tpl, s)

    def lift(self, pk, p, dz):
        off = np.array([0.0, 0.0, dz])
        p.t, p.lo, p.hi = p.t + off, p.lo + off, p.hi + off
        p.obj = None
        pk._obj(p)
        p.abc = (p.abc[0], p.abc[1], p.abc[2] + int(round(dz / pk.pitch)))

    def test_a_floating_part_comes_down(self):
        s, pk, ctx, placed, unplaced = self.layout()
        self.assertEqual(unplaced, [])
        p = max(placed, key=lambda q: float(q.hi[2]))
        z0 = float(p.lo[2])
        self.lift(pk, p, 40.0)
        J0 = pc.objective(placed, unplaced, ctx)[0]
        res = pc.slide_pass(pk, placed, unplaced, ctx)
        self.assertGreaterEqual(res["moves"], 1)
        self.assertLess(float(p.lo[2]), z0 + 40.0 - 30.0)
        self.assertLessEqual(pc.objective(placed, unplaced, ctx)[0], J0 + 1e-9)
        for q in placed:
            self.assertTrue(np.all(q.lo >= pk.lim_lo - 1e-9) and np.all(q.hi <= pk.lim_hi + 1e-9))
            K, o = pk.kernel(q.template, q.orient_index)[:2]
            self.assertLessEqual(float(np.abs(q.t - (np.asarray(q.abc) * pk.pitch - o)).max()), 0.5 * pk.pitch + 1e-6)
        for a in range(len(placed)):
            for b in range(a + 1, len(placed)):
                need = max(placed[a].gap_req, placed[b].gap_req) + 2 * pc.TESS_TOL
                self.assertGreaterEqual(pc.dist(placed[a].obj, placed[b].obj), need - 1e-6)
        self.assertEqual(pc.nesting_check(placed)["trapped"], [])

    def test_critical_parts_stay(self):
        s, pk, ctx, placed, unplaced = self.layout(critical=True)
        crit = [p for p in placed if p.template.rules.get("critical")]
        self.assertTrue(crit)
        p = crit[0]
        self.lift(pk, p, 30.0)
        before = np.array(p.t, float)
        pc.slide_pass(pk, placed, unplaced, ctx)
        np.testing.assert_array_equal(np.asarray(p.t, float), before)


class OptimizerTest(unittest.TestCase):
    def host(self):
        s = settings()
        tpl = pc.load_file(R / "bracket_holes.stl", 3, "solid", {}, None) + pc.load_file(R / "tube_60x40.stl", 3, "solid", {}, None)
        pk, ctx, placed, unplaced = _greedy(tpl, s)
        prob = po.Problem(tpl, ctx, pk=pk)
        order0 = [k for k, t in enumerate(tpl) for _ in range(t.qty)]
        inits = po._initial(prob, tpl, s, order0, placed, 0, 2)
        payload = po._coarse_payload(pk, tpl, ctx, inits, 0, 1)
        payload["choices"] = prob.choices
        return po.Host(payload, [0]).chains[0]

    def test_top_move(self):
        """the 'top' move changes a copy among the current layout's highest (or unplaced) ones: earlier in the order
        or another orientation gene"""
        ch = self.host()
        moves, top = po.MOVES, po.TOP_MOVE
        try:
            po.MOVES, po.TOP_MOVE = (("top", 0.0),), 1.0
            for _ in range(20):
                tops = set(ch._top_copies())
                kind, sol, k = ch._neighbour()
                if sol is None:
                    continue
                self.assertEqual(kind, "top")
                changed = {c for c in range(len(sol.genes)) if sol.genes[c] != ch.sol.genes[c]}
                moved = {c for c in tops if sol.seq.index(c) < ch.sol.seq.index(c)}
                self.assertTrue((changed | moved) & tops)
                self.assertTrue(sol.key(ch.prob) != ch.sol.key(ch.prob))
        finally:
            po.MOVES, po.TOP_MOVE = moves, top

    def test_stagnation_stops_time_mode_only(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tpl = lambda: pc.load_file(R / "bracket_holes.stl", 3, "solid", {}, None) + pc.load_file(R / "block_60.stl", 2, "solid", {}, None)
        old = po.STALL_ROUNDS
        try:
            po.STALL_ROUNDS = 1
            summ = pc.pack(tpl(), settings(optimizer_time=8.0, compact=False, cross_section=False),
                           str(Path(tmp.name) / "t"), "tessellated", False, log=lambda m: None, formats=())[0]
            self.assertEqual(summ["optimizer"]["stopped_by"], "stagnation")
            summ = pc.pack(tpl(), settings(optimizer_evals=30, compact=False, cross_section=False),
                           str(Path(tmp.name) / "e"), "tessellated", False, log=lambda m: None, formats=())[0]
            self.assertEqual(summ["optimizer"]["stopped_by"], "evaluations")
            rows = summ["optimizer"]["finish"]["rows"]                    # every candidate recorded (the report)
            self.assertEqual(len(rows), summ["optimizer"]["finish"]["candidates"])
            self.assertTrue(all(r[4] == "decoded" and r[2] is not None for r in rows), rows)   # evaluations: all
        finally:
            po.STALL_ROUNDS = old

    def test_worker_finish_deadlines(self):
        """time mode: a worker's first finish candidate runs to its own deadline (the budget + the reserve, as the main
        process's first one), a later one stops at the budget - here already past: (k, None, None, s), share ended"""
        import time
        s = settings()
        tpl = pc.load_file(R / "bracket_holes.stl", 2, "solid", {}, None) + pc.load_file(R / "tube_60x40.stl", 2, "solid", {}, None)
        pk, ctx, placed, unplaced = _greedy(tpl, s)
        prob = po.Problem(tpl, ctx, pk=pk)
        order0 = [k for k, t in enumerate(tpl) for _ in range(t.qty)]
        payload = po._coarse_payload(pk, tpl, ctx, po._initial(prob, tpl, s, order0, placed, 0, 2), 0, 1)
        payload["choices"] = prob.choices
        payload["full"] = po._full_payload(pk, tpl)
        host = po.Host(payload, [0])
        sol = host.chains[0].sol
        task = (sol.seq, sol.genes, sol.strat, sol.pol)
        out = host.full([(0,) + task, (1,) + task, (2,) + task], (time.time() + 120.0, time.time() - 1.0),
                        po._kernels(tpl))
        self.assertEqual([o[0] for o in out], [0, 1])
        self.assertIsNotNone(out[0][1])
        self.assertEqual(len(out[0][1]), len(placed))
        self.assertIsNone(out[1][1])

    def test_kernels_reach_the_workers_unchanged(self):
        """the main process's voxel kernels go to a finish worker as packed bits and come back identical (the same
        kernel, cavity model, origin, hash and layer counts: the worker's decode is the main process's)"""
        t = pc.load_file(R / "tube_60x40.stl", 1, "solid", {}, None)[0]
        pk = pc.Packer(settings(), log=None)
        pk.prepare(t)
        for i in range(min(3, len(t.orients))):
            pk.kernel(t, i)
        kd = po._kernels([t])[0]
        n = 0
        for key, v in t.kernels.items():
            if isinstance(key, int):
                u = po._unpack_kernel(key, kd[key])
                np.testing.assert_array_equal(u[0], v[0])
                self.assertEqual(u[0].dtype, v[0].dtype)
                np.testing.assert_array_equal(u[1], v[1])
                self.assertEqual(u[3], v[3])
                np.testing.assert_array_equal(u[4], v[4])
                self.assertIn(("col", key), kd)
                n += 1
        self.assertGreaterEqual(n, 1)

    def test_finish_on_the_workers(self):
        """an evaluation budget with two worker processes decodes the finish's candidates in three processes, every
        one of them (DeterminismTest: the same layout as in one process)"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tpl = pc.load_file(R / "bracket_holes.stl", 4, "solid", {}, None) + pc.load_file(R / "tube_60x40.stl", 3, "solid", {}, None)
        summ = pc.pack(tpl, settings(workers=2, optimizer_evals=24, compact=False, cross_section=False),
                       str(Path(tmp.name) / "w"), "tessellated", False, log=lambda m: None, formats=())[0]
        fin = summ["optimizer"]["finish"]
        self.assertEqual(fin["decoded"], fin["candidates"])
        if fin["candidates"] > 1:
            self.assertGreater(fin["processes"], 1)


if __name__ == "__main__":
    unittest.main()
