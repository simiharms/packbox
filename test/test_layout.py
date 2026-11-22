"""unit tests of the packing engine's layout changes (knapsack 6): one voxel spacing (packer_spacing) for the packer,
the tight cavity search, the NEST_MARGIN shortcut, the level quota and the audit's level count; the safe-spacing
fallback after positions fail the exact gap check.

    python -m unittest discover -s test -p "test_layout.py"
"""
import sys
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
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
            self.assertEqual(cp.dil_of(g), max(0, int(round((rf + 1) * pk.pitch / cp.pitch - 1.0))))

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


if __name__ == "__main__":
    unittest.main()
