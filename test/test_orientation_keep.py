"""unit tests of an orientation the user turned in the part popup (knapsack 6): rules 'R' with the orientation rule
'fixed' (the packer keeps exactly that orientation) or 'upright' (it turns the part about Z from there); 'auto' and
'free' ignore it. The rule book's allowed candidates, a packed job, the audit, the preview orientation and the app's
check of the rotation it receives.

    python -m unittest discover -s test -p "test_orientation_keep.py"        (about 20 s)
"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import trimesh
from scipy.spatial.transform import Rotation

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_rules as pr  # noqa: E402

TURN = Rotation.from_euler("xz", [30.0, 20.0], degrees=True).as_matrix()     # not a candidate of the rule book


def block(name="block", qty=2, **rules):
    t = pc.Template(name=name, source=f"{name}.stl", mesh=trimesh.creation.box((40.0, 30.0, 12.0)), qty=qty, uid=name,
                    rules=dict(rules))
    pc.analyze(t)
    return t


class AllowedCandidatesTest(unittest.TestCase):
    def test_fixed_keeps_the_turn(self):
        t = block(orientation="fixed", R=TURN.tolist())
        Rs = pr.allowed_candidates(t, "fast")
        self.assertEqual(len(Rs), 1)
        self.assertTrue(np.allclose(Rs[0], TURN))
        self.assertTrue(pr.allowed_orientation(TURN, t.rules))
        self.assertFalse(pr.allowed_orientation(np.eye(3), t.rules))

    def test_upright_turns_about_z_from_the_turn(self):
        t = block(orientation="upright", R=TURN.tolist())
        Rs = pr.allowed_candidates(t, "fast")
        self.assertGreaterEqual(len(Rs), 4)
        self.assertTrue(any(np.allclose(R, TURN) for R in Rs))
        for R in Rs:                                     # the turn's up axis stays up
            self.assertAlmostEqual(float((R @ TURN.T)[2, 2]), 1.0, places=6)
            self.assertTrue(pr.allowed_orientation(R, t.rules))
        self.assertFalse(pr.allowed_orientation(np.eye(3), t.rules))

    def test_auto_and_without_a_turn_as_before(self):
        t = block(orientation="auto", R=TURN.tolist())
        self.assertEqual(len(pr.allowed_candidates(t, "fast")), len(pr.candidate_orientations(t, "fast")))
        t = block(orientation="fixed")
        Rs = pr.allowed_candidates(t, "fast")
        self.assertTrue(len(Rs) == 1 and np.allclose(Rs[0], np.eye(3)))


class PackTest(unittest.TestCase):
    def pack(self, *templates):
        s = pc.Settings.from_dict(dict(box=(220.0, 180.0, 130.0), learn_log=False, use_learned="off", seed=0, workers=1,
                                       optimize=False, compact=False, run_time="quick"))
        with tempfile.TemporaryDirectory() as d:
            summ, placed, unplaced = pc.pack(list(templates), s, str(Path(d) / "k"), "tessellated", False,
                                             log=lambda m: None, formats=())
        return s, summ, placed, unplaced

    def test_packed_in_the_users_orientation(self):
        kept, up = block("kept", orientation="fixed", R=TURN.tolist()), block("up", orientation="upright", R=TURN.tolist())
        s, summ, placed, unplaced = self.pack(kept, up)
        self.assertEqual(unplaced, [])
        for p in placed:
            R = np.asarray(p.R, float)
            if p.template is kept:
                self.assertTrue(np.allclose(R, TURN, atol=1e-6), R)
            elif p.template is up:
                self.assertAlmostEqual(float((R @ TURN.T)[2, 2]), 1.0, places=6)
        import knapsack_audit as ka
        rows = ka.audit(summ, placed, unplaced, [kept, up], s)
        self.assertEqual([(r["rule"], r["part"], r["value"]) for r in rows if r["status"] in ("FAIL", "ERROR")], [])


class AppTest(unittest.TestCase):
    def test_rotation_checked_and_kept(self):
        import knapsack_app as ka
        r = ka.part_rules(dict(orientation="fixed", R=TURN.tolist()))
        self.assertTrue(np.allclose(r["R"], TURN, atol=1e-8))
        self.assertTrue(np.allclose(ka.part_rules(dict(orientation="upright", R=TURN.tolist()))["R"], TURN, atol=1e-8))
        for bad in (dict(orientation="auto", R=TURN.tolist()), dict(orientation="free", R=TURN.tolist()),
                    dict(orientation="fixed", R=(-np.eye(3)).tolist()), dict(orientation="fixed", R=[[1, 2, 3]] * 3),
                    dict(orientation="fixed", R="x"), dict(orientation="fixed", R=np.eye(3).tolist())):
            self.assertNotIn("R", ka.part_rules(bad), bad)
        # the preview shows the part in the user's orientation
        t = block(orientation="fixed", R=r["R"])
        s = pc.Settings.from_dict(dict(box=(220.0, 180.0, 130.0), learn_log=False, use_learned="off"))
        R, pen, terms, _ = ka.rule_book_orientation(t, s)
        self.assertTrue(np.allclose(R, TURN, atol=1e-8))
        self.assertAlmostEqual(pen, pr.hp_penalty(t, TURN, pc.part_weights(t, s), with_xsec=True)[0], places=6)


if __name__ == "__main__":
    unittest.main()
