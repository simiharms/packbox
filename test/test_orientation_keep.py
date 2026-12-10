"""unit tests of an orientation the operator turned in the part dialog: rules 'R' with the orientation rule 'upright'
(the packer turns the part about Z from there, knapsack 7) or 'fixed' (the engine keeps exactly that orientation);
'auto' and 'free' ignore it. In knapsack 7 every part reaches the engine as 'upright' plus its R: 'fixed', 'auto' and
'free' are coerced by knapsack_v7.coerce_rules. The rule book's allowed candidates, the coercion, a packed job and the
audit. (The app's check of the rotation it receives is tested in test_app_v7.)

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
import knapsack_v7 as v7  # noqa: E402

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
        """knapsack 7: a part set 'fixed' is packed as 'upright' in its R (coerce_rules): every copy keeps the tilt"""
        kept = block("kept", **v7.coerce_rules(dict(orientation="fixed", R=TURN.tolist())))
        up = block("up", **v7.coerce_rules(dict(orientation="upright", R=TURN.tolist())))
        self.assertEqual(kept.rules["orientation"], "upright")
        s, summ, placed, unplaced = self.pack(kept, up)
        self.assertEqual(unplaced, [])
        for p in placed:
            R = np.asarray(p.R, float)
            self.assertAlmostEqual(float((R @ TURN.T)[2, 2]), 1.0, places=6)
            self.assertTrue(np.allclose(R[2], TURN[2], atol=1e-6), R)
        import knapsack_audit as ka
        rows = ka.audit(summ, placed, unplaced, [kept, up], s)
        self.assertEqual([(r["rule"], r["part"], r["value"]) for r in rows if r["status"] in ("FAIL", "ERROR")], [])


class CoerceTest(unittest.TestCase):
    def test_rotation_checked_and_kept(self):
        """knapsack_v7.coerce_rules (the app's part_rules and the command line): every orientation rule becomes
        'upright'; R is kept when it is a rotation other than the identity"""
        for mode in ("fixed", "upright", "auto", "free"):
            r = v7.coerce_rules(dict(orientation=mode, R=TURN.tolist()))
            self.assertEqual(r["orientation"], "upright", mode)
            self.assertTrue(np.allclose(r["R"], TURN, atol=1e-8), mode)
        for bad in (dict(orientation="fixed", R=(-np.eye(3)).tolist()), dict(orientation="fixed", R=[[1, 2, 3]] * 3),
                    dict(orientation="fixed", R="x"), dict(orientation="fixed", R=np.eye(3).tolist())):
            self.assertNotIn("R", v7.coerce_rules(bad), bad)
        # the coerced part turns about Z from the turn only, the way the operator tilted it
        t = block(**v7.coerce_rules(dict(orientation="fixed", R=TURN.tolist())))
        for R in pr.allowed_candidates(t, "normal"):
            self.assertTrue(np.allclose(R[2], TURN[2], atol=1e-9))


if __name__ == "__main__":
    unittest.main()
