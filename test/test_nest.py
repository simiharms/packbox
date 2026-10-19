"""unit tests of cavity nesting (P-NEST, knapsack 5) beyond the testbench's traps: three frames linked as a set like
Borromean rings - every pair comes apart, the three never do - fail the engine's final check (nesting_check), the
audit and the layout editor's validation (the draft's nest_check too); moving one frame away makes the layout valid.

    python -m unittest discover -s test -p "test_nest.py"        (a few seconds)
"""
import sys
import unittest
from pathlib import Path

import fcl
import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_audit as pa  # noqa: E402
import knapsack_edit as ke  # noqa: E402
import knapsack_testparts as tp  # noqa: E402

FAST = dict(run_time="quick", optimize=False, compact=False, cross_section=False, attempts=1, workers=1,
            orient_level="fast", use_learned="off", learn_log=False, seed=0)


def borromean(centre=(150.0, 150.0, 100.0)):
    """(placements, templates) of the three frames at one centre: no two linked, the three linked"""
    c = np.asarray(centre, float)
    P, T = [], []
    for k, R in tp.BORROMEAN_R.items():
        t = pc.Template(name=k, source=k + ".stl", mesh=tp.frame_ring(), qty=1, uid=k)
        pc.analyze(t)
        t.orients, t.penalty, t.terms, t.n_free, t.pen_lock = [R], np.zeros(1), [None], 1, float("inf")
        V = np.asarray(t.mesh.vertices, float) @ R.T + c
        t.bvh = pc.make_bvh(t.mesh)
        obj = fcl.CollisionObject(t.bvh, fcl.Transform(R, c))
        P.append(pc.Placement(t, 1, R, c.copy(), float("inf"), obj, 0, V.min(0), V.max(0), 5.0))
        T.append(t)
    return P, T


class LinkedSetTest(unittest.TestCase):
    def setUp(self):
        self.P, self.T = borromean()
        self.s = pc.Settings.from_dict(dict(FAST, box=(300.0, 300.0, 200.0), gap=5.0))

    def test_every_pair_comes_apart(self):
        for a in range(3):
            for b in range(a + 1, 3):
                self.assertGreater(pc.dist(self.P[a].obj, self.P[b].obj), 5.0 + 2 * pc.TESS_TOL)
        res = pc.nesting_check(self.P, order=False)
        self.assertEqual((res["pairs"], res["trapped"]), (3, []))

    def test_final_check_rejects_the_set(self):
        res = pc.nesting_check(self.P)
        self.assertFalse(res["ok"])
        self.assertFalse(res["order_ok"])
        self.assertEqual(sorted(res["stuck"]), ["fA_1", "fB_1", "fC_1"])
        self.assertEqual(res["trapped"], [])

    def test_audit_fails_the_set(self):
        res = pc.nesting_check(self.P)
        au = pa._Audit(dict(nesting=res["nested"]), self.P, [], self.T, self.s)
        au.c_nest()
        rows = [r for r in au.rows if r["rule"] == "P-NEST"]
        self.assertTrue(any(r["status"] == "FAIL" and "fA_1" in r["part"] for r in rows), rows)
        self.assertFalse(any(r["status"] == "PASS" and r["part"] == "-" for r in rows), rows)

    def test_editor_marks_the_set_invalid(self):
        # an app job as knapsack 5.0's engine reported it (the set was a diagnostic then): its packed pairs are trusted,
        # its stuck parts are not
        lay = ke.EditLayout(self.P, [], self.T, self.s, ctx=pc.JobContext.default(self.s), summary=dict(
            nesting=[], nest_check=dict(enabled=True, pairs=3, trapped=[], order_ok=False, stuck=["fA_1", "fB_1", "fC_1"])))
        self.assertTrue(lay.trust_base)
        res = lay.validate([])
        self.assertEqual(sorted(res["invalid"]), ["fA_1", "fB_1", "fC_1"])
        for p in res["parts"]:
            self.assertTrue(any("locked together" in r and "P-NEST" in r for r in p["reasons"]), p["reasons"])
        nc = res["summary"]["nest_check"]               # the draft: the edited layout's own set test
        self.assertFalse(nc["order_ok"])
        self.assertEqual(sorted(nc["stuck"]), ["fA_1", "fB_1", "fC_1"])
        # a save's final check says the same (the app answers 409 on '_trapped')
        S = lay.build([], final=True)[0]
        self.assertEqual(sorted(a for a, _ in S["_trapped"]), ["fA_1", "fB_1", "fC_1"])
        # one frame lifted out of the others: the rest comes apart, every part valid
        res = lay.validate([dict(op="move", part="fA_1", d=[0.0, 0.0, 60.0])])
        self.assertTrue(res["ok"], [p["reasons"] for p in res["parts"]])
        self.assertTrue(res["summary"]["nest_check"]["order_ok"])
        # moved by hand into the set (no packed pose to trust): the same verdict
        lay = ke.EditLayout(self.P, [], self.T, self.s, ctx=pc.JobContext.default(self.s), summary={})
        far = [dict(op="move", part="fA_1", d=[0.0, 0.0, 60.0])]
        self.assertTrue(lay.validate(far, summary=False)["ok"])
        res = lay.validate(far + [dict(op="move", part="fA_1", d=[0.0, 0.0, -60.0])], summary=False)
        self.assertEqual(sorted(res["invalid"]), ["fA_1", "fB_1", "fC_1"])
        self.assertEqual(sorted(res["stuck"]), ["fA_1", "fB_1", "fC_1"])

    def test_editor_with_the_engines_plan(self):
        """a packed layout that comes apart (fA lifted above the others): the engine's order is
        the editor's plan; moving fA down into the others locks the three, moving it along its long axis does not"""
        P, T = borromean()
        up = np.array([0.0, 0.0, 60.0])
        P[0].t = P[0].t + up
        P[0].lo, P[0].hi = P[0].lo + up, P[0].hi + up
        P[0].obj = fcl.CollisionObject(P[0].template.bvh, fcl.Transform(P[0].R, P[0].t))
        nest = pc.nesting_check(P)
        self.assertTrue(nest["ok"], nest)
        self.assertEqual(len(nest["order"]), 3)
        summ = dict(nesting=nest["nested"], nest_check=dict(enabled=True, pairs=nest["pairs"], trapped=[], order_ok=True,
                                                            stuck=[], order=nest["order"]))
        lay = ke.EditLayout(P, [], T, self.s, ctx=pc.JobContext.default(self.s), summary=summ)
        self.assertTrue(lay.validate([], summary=False)["ok"])
        self.assertEqual(sorted(lay._plan()[0][k][0] for k in range(3)), [0, 1, 2])   # the engine's order, all three
        res = lay.validate([dict(op="move", part="fA_1", d=[0.0, 0.0, -60.0])], summary=False)
        self.assertEqual(sorted(res["invalid"]), ["fA_1", "fB_1", "fC_1"])
        res = lay.validate([dict(op="move", part="fA_1", d=[10.0, 0.0, 0.0])], summary=False)
        self.assertTrue(res["ok"], [p["reasons"] for p in res["parts"]])


if __name__ == "__main__":
    unittest.main()
