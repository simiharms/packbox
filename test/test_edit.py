"""unit tests of the layout editor (knapsack_edit, knapsack 5 feature 4): the unedited layout gives the engine's figures,
a valid move, a collision, a part out of the box, undo (a shorter move list) and redo, Z turns and the orientation lock,
the small-parts cage moving as one, a part inside another's solid, the nesting extraction test (stubbed and, when the
engine has it, real), bad move lists, the writers and the audit on an edited layout, and the training box from a
learning store.

    python -m unittest discover -s test -p "test_edit.py"        (about a minute: one small packing job, one logged)
"""
import csv
import json
import math
import shutil
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np
import trimesh

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_edit as ke  # noqa: E402

FAST = dict(run_time="quick", optimize=False, compact=False, cross_section=False, attempts=1, workers=1,
            orient_level="fast", use_learned="off", learn_log=False, seed=0)
BOX = (220.0, 180.0, 130.0)


def templates():
    """four blocks, a long bar (its Z turn by 90 deg leaves the Y axis: O-LONGY), a hollow box and two small cubes
    (the small-parts cage)"""
    out = []

    def add(name, mesh, qty):
        t = pc.Template(name=name, source=name + ".stl", mesh=mesh, qty=qty, uid=name)
        pc.analyze(t)
        out.append(t)
    add("block", trimesh.creation.box((40.0, 30.0, 20.0)), 4)
    add("bar", trimesh.creation.box((120.0, 12.0, 8.0)), 1)
    add("solid", trimesh.creation.box((60.0, 50.0, 40.0)), 1)
    add("cube", trimesh.creation.box((6.0, 6.0, 6.0)), 2)
    return out


def pack(tmp, **kw):
    s = pc.Settings.from_dict(dict(FAST, box=BOX, **kw))
    ts = templates()
    summ, placed, unplaced = pc.pack(ts, s, Path(tmp) / "job" / "build", preview=False, formats=(), log=lambda m: None)
    tl, ids = [], set()
    for t in list(ts) + [p.template for p in placed]:
        if id(t) not in ids:
            ids.add(id(t))
            tl.append(t)
    return summ, placed, unplaced, tl, s


class EditTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="knapsack_edit_")
        t0 = time.time()
        cls.summ, cls.placed, cls.unplaced, cls.tl, cls.s = pack(cls.tmp)
        cls.pack_s = time.time() - t0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def lay(self):
        return ke.EditLayout(self.placed, self.unplaced, self.tl, self.s, summary=self.summ)

    def part(self, res, name):
        return next(p for p in res["parts"] if p["name"] == name)

    def free_dir(self, lay, res, name):
        """an axis direction and distance (2 mm) that keeps the part valid: the side with the most room to a wall"""
        p = self.part(res, name)
        s = self.s
        room = [(p["lo"][a] - (s.wall_xy if a < 2 else s.wall_z), a, -1) for a in range(3)] + \
               [((s.box[a] - (s.wall_xy if a < 2 else s.wall_top)) - p["hi"][a], a, 1) for a in range(3)]
        for r, a, sg in sorted(room, reverse=True):
            d = [0.0, 0.0, 0.0]
            d[a] = 2.0 * sg
            res2 = lay.validate([dict(op="move", part=name, d=d)])
            if res2["ok"]:
                return d, res2
        self.skipTest("no free direction for " + name)

    # ------------------------------------------------------------------ the unedited layout
    def test_unedited_layout_gives_the_engine_figures(self):
        res = self.lay().validate([])
        self.assertTrue(res["ok"], res["invalid"])
        S, E = res["summary"], self.summ
        self.assertAlmostEqual(S["objective"]["J"], E["objective"]["J"], places=3)
        for k in ("J0", "J1", "Js", "r"):
            self.assertAlmostEqual(S["objective"]["tiers"][k], E["objective"]["tiers"][k], places=3)
        self.assertEqual(S["objective"]["terms"], E["objective"]["terms"])
        self.assertAlmostEqual(S["used_height_mm"], E["used_height_mm"], places=6)
        self.assertAlmostEqual(S["min_gap_mm"], E["min_gap_mm"], places=4)
        self.assertAlmostEqual(S["density"]["used"], E["density"]["used"], places=9)
        self.assertEqual(json.dumps(S["groups"], default=float), json.dumps(E["groups"], default=float))
        self.assertEqual(S["jumps"]["cost"], E["jumps"]["cost"])
        self.assertEqual(S["manual_edits"]["n_moves"], 0)
        self.assertEqual({p["name"] for p in res["parts"] if p["cage"]}, {"small_parts_cage_1"})

    # ------------------------------------------------------------------ moves
    def test_valid_move(self):
        lay = self.lay()
        d, res = self.free_dir(lay, lay.validate([]), "block_1")
        p0 = self.part(lay.validate([]), "block_1")
        p1 = self.part(res, "block_1")
        self.assertTrue(p1["ok"] and p1["moved"])
        self.assertEqual(p1["shift_mm"], d)
        np.testing.assert_allclose(np.array(p1["lo"]) - np.array(p0["lo"]), d, atol=1e-6)
        M = np.array(p1["poses"]["block_1"]).reshape(4, 4)
        e = lay.base[lay.index["block_1"]]
        np.testing.assert_allclose(M[:3, 3], e["tr"] + np.array(d), atol=1e-6)
        me = res["summary"]["manual_edits"]
        self.assertEqual(me["n_moves"], 1)
        self.assertEqual(me["parts"][0]["name"], "block_1")
        self.assertIn("edited by hand", [x["stage"] for x in res["summary"]["objective"]["stages"]])

    def test_collision_marks_both_parts(self):
        lay = self.lay()
        res0 = lay.validate([])
        a, b = self.part(res0, "block_1"), self.part(res0, "block_2")
        ca = (np.array(a["lo"]) + np.array(a["hi"])) / 2
        cb = (np.array(b["lo"]) + np.array(b["hi"])) / 2
        res = lay.validate([dict(op="move", part="block_1", d=list(cb - ca))])
        self.assertFalse(res["ok"])
        self.assertIn("block_1", res["invalid"])
        self.assertIn("block_2", res["invalid"])
        self.assertTrue(any("block_2" in r for r in self.part(res, "block_1")["reasons"]))
        self.assertTrue(any("block_1" in r for r in self.part(res, "block_2")["reasons"]))
        # just inside the gap: the reason names the distance and the requirement
        gap_dir = (cb - ca) / np.linalg.norm(cb - ca)
        for step in np.arange(0.5, 60.0, 0.5):
            r = lay.validate([dict(op="move", part="block_1", d=list(gap_dir * step))])
            why = [x for x in self.part(r, "block_1")["reasons"] if x.startswith("gap ")]
            if why:
                need = max(lay.units[lay.unit_of["block_1"]]["req"], lay.units[lay.unit_of["block_2"]]["req"])
                self.assertRegex(why[0], rf"gap \d+\.\d+ mm to block_2 \(needs {need:g} mm")   # dense blocks: 10 mm
                break
        else:
            self.fail("no move into the gap found")

    def test_out_of_box_reasons(self):
        lay = self.lay()
        for d, word in (([0, 0, -500], "floor clearance"), ([0, 0, 500], "ceiling clearance"),
                        ([-500, 0, 0], "side wall clearance"), ([0, 500, 0], "side wall clearance")):
            res = lay.validate([dict(op="move", part="solid_1", d=d)])
            p = self.part(res, "solid_1")
            self.assertFalse(p["ok"], d)
            self.assertTrue(any(r.startswith(word) for r in p["reasons"]), (d, p["reasons"]))
        # back in: valid again
        res = lay.validate([dict(op="move", part="solid_1", d=[0, 0, 500]), dict(op="move", part="solid_1", d=[0, 0, -500])])
        self.assertTrue(res["ok"])

    def test_undo_and_back_and_forth(self):
        lay = self.lay()
        base = lay.validate([])
        d, _ = self.free_dir(lay, base, "block_3")
        m1 = dict(op="move", part="block_3", d=d)
        m2 = dict(op="rotate", part="bar_1", deg=180)
        both = lay.validate([m1, m2])
        undone = lay.validate([m1])                       # undo = the shorter list
        fresh = self.lay().validate([m1])
        self.assertEqual(undone["summary"]["objective"]["J"], fresh["summary"]["objective"]["J"])
        self.assertEqual(self.part(undone, "bar_1")["poses"], self.part(base, "bar_1")["poses"])
        self.assertNotEqual(self.part(both, "bar_1")["poses"], self.part(base, "bar_1")["poses"])
        back = lay.validate([m1, dict(op="move", part="block_3", d=[-x for x in d])])
        np.testing.assert_allclose(self.part(back, "block_3")["poses"]["block_3"], self.part(base, "block_3")["poses"]["block_3"],
                                   atol=1e-6)
        self.assertAlmostEqual(back["summary"]["objective"]["J"], base["summary"]["objective"]["J"], places=6)

    def test_turns_about_z(self):
        lay = self.lay()
        base = lay.validate([])
        four = lay.validate([dict(op="rotate", part="block_4", deg=90)] * 4)
        np.testing.assert_allclose(self.part(four, "block_4")["poses"]["block_4"], self.part(base, "block_4")["poses"]["block_4"],
                                   atol=1e-6)
        one = lay.validate([dict(op="rotate", part="block_4", deg=90)])
        p0, p1 = self.part(base, "block_4"), self.part(one, "block_4")
        self.assertAlmostEqual(p1["lo"][2], p0["lo"][2], places=6)          # the bottom stays
        c0 = (np.array(p0["lo"][:2]) + p0["hi"][:2]) / 2
        c1 = (np.array(p1["lo"][:2]) + p1["hi"][:2]) / 2
        np.testing.assert_allclose(c0, c1, atol=1.5e-3)                     # about the box centre (lo / hi: 0.001 mm)
        self.assertEqual(p1["turn_deg"], 90)
        # the long bar along X: O-LONGY - a turn out of the lock is allowed but marked (and an L1 unit of J)
        bar = lay.base[lay.index["bar_1"]]
        res = lay.validate([dict(op="rotate", part="bar_1", deg=90)])
        pb = self.part(res, "bar_1")
        t = bar["t"]
        if pc.in_lock(t, bar["oi"]) and pb["out_of_lock"]:
            self.assertTrue(any("orientation lock" in n for n in pb["notes"]))
            self.assertIn("bar_1", res["summary"]["manual_edits"]["spun_out_of_lock"])
            self.assertIn("bar", res["summary"]["relaxed_orientation"])
            self.assertGreaterEqual(res["summary"]["objective"]["tiers"]["J1"], base["summary"]["objective"]["tiers"]["J1"] + 200)

    def test_cage_moves_as_one(self):
        lay = self.lay()
        base = lay.validate([])
        cage = self.part(base, "small_parts_cage_1")
        self.assertEqual(len(cage["members"]), 3)
        d, res = self.free_dir(lay, base, "small_parts_cage_1")
        res = lay.validate([dict(op="move", part="cube_1", d=d)])            # a member selects the cage
        c1 = self.part(res, "small_parts_cage_1")
        for m in cage["members"]:
            a = np.array(cage["poses"][m]).reshape(4, 4)
            b = np.array(c1["poses"][m]).reshape(4, 4)
            np.testing.assert_allclose(b[:3, 3] - a[:3, 3], d, atol=1e-6)
        self.assertEqual(res["summary"]["placed"], self.summ["placed"])

    def test_part_inside_another_solid(self):
        lay = self.lay()
        res0 = lay.validate([])
        a, b = self.part(res0, "small_parts_cage_1"), self.part(res0, "solid_1")
        ca = (np.array(a["lo"]) + np.array(a["hi"])) / 2
        cb = (np.array(b["lo"]) + np.array(b["hi"])) / 2
        res = lay.validate([dict(op="move", part="small_parts_cage_1", d=list(cb - ca))])
        self.assertIn("small_parts_cage_1", res["invalid"])
        p = self.part(res, "small_parts_cage_1")
        self.assertTrue(any("solid_1" in r for r in p["reasons"]), p["reasons"])

    # ------------------------------------------------------------------ nesting extraction (P-NEST)
    def test_nesting_guard(self):
        with mock.patch.object(pc, "detangle_ok", create=True, new=lambda i, h, c, frames=None: [0.0, 0.0, 1.0]):
            lay = self.lay()
            self.assertTrue(lay.nest_on)
            res = lay.validate([])
            self.assertTrue(res["ok"] and res["checks"]["nesting"])
        if not hasattr(pc, "detangle_ok"):              # knapsack 4's engine: not checked, never blocking
            res = self.lay().validate([])
            self.assertFalse(res["checks"]["nesting"])
            self.assertIn("detangle_ok", res["checks"]["nesting_note"])

    def test_nesting_trapped_pair_with_stub(self):
        """an L-shaped host: a small block in its corner region has an overlapping box but no contact; the stub says
        it cannot come out -> both are invalid with the P-NEST reason"""
        host = trimesh.util.concatenate([trimesh.creation.box((80, 10, 30)).apply_translation((40, 5, 15)),
                                         trimesh.creation.box((10, 80, 30)).apply_translation((5, 40, 15))])
        th = pc.Template(name="ell", source="ell.stl", mesh=host, qty=1, uid="ell")
        tb = pc.Template(name="nub", source="nub.stl", mesh=trimesh.creation.box((10, 10, 10)), qty=1, uid="nub")
        for t in (th, tb):
            pc.analyze(t)
            t.orients, t.penalty, t.terms, t.n_free, t.pen_lock = [np.eye(3)], np.zeros(1), [None], 1, float("inf")
        s = pc.Settings.from_dict(dict(FAST, box=(200, 200, 100)))
        ph = pc.Placement(th, 1, np.eye(3), np.array([20.0, 20.0, 10.0]), 0, None, 0, np.array([20, 20, 10.0]),
                          np.array([100, 100, 40.0]), 5.0)
        pb = pc.Placement(tb, 1, np.eye(3), np.array([60.0, 60.0, 15.0]), 0, None, 0, np.array([55, 55, 10.0]),
                          np.array([65, 65, 20.0]), 5.0)
        calls = []

        def stub(inner, hostm, c, frames=None):           # the contract's test on world meshes
            calls.append((tuple(np.round(inner.bounds[0], 3)), c))
            return None

        def stub_pair(bvh_a, R_a, t_a, lo_a, hi_a, obj_b, lo_b, hi_b, c, frames=(), cache=None, limit=None):
            calls.append((tuple(np.round(lo_a, 3)), c))    # the engine's per-pair sweep on the parts' own BVHs
            return None
        with mock.patch.object(pc, "detangle_ok", create=True, new=stub), \
                mock.patch.object(pc, "pair_way", create=True, new=stub_pair):
            lay = ke.EditLayout([ph, pb], [], [th, tb], s, ctx=pc.JobContext.default(s), summary={})
            res = lay.validate([], summary=False)
        self.assertEqual(set(res["invalid"]), {"ell_1", "nub_1"})
        self.assertTrue(any("cannot be taken out of ell_1" in r for r in self.part(res, "nub_1")["reasons"]))
        self.assertEqual(calls[0][0], (55.0, 55.0, 10.0))  # the smaller part moves (inner = the nub)
        self.assertAlmostEqual(calls[0][1], 5.0)

    def test_hull_shortcut_is_safe(self):
        """parts whose convex hulls are need + HULL_MARGIN apart are never swept; nested hulls always are"""
        lay = self.lay()
        res = lay.validate([])
        a = next(p for p in res["parts"] if p["name"] == "block_1")
        e = lay.base[lay.index["block_1"]]
        body = (e["t"], e["R"], e["tr"])
        self.assertLess(lay._hull_dist(body, body), 0)        # the same hull: overlapping (GJK -1)
        far = (e["t"], e["R"], e["tr"] + np.array([0.0, 0.0, 500.0]))
        self.assertGreater(lay._hull_dist(body, far), 400)

    def test_real_detangle_when_the_engine_has_it(self):
        """the engine's own test (knapsack_core.detangle_ok): a cube in an open box comes out upwards; the same cube in
        a closed box is trapped - the editor marks both parts"""
        if not hasattr(pc, "detangle_ok"):
            self.skipTest("knapsack_core has no detangle_ok (the engine package of knapsack 5 adds it)")

        def shell(closed):
            w, L, H = 4.0, 80.0, 50.0
            parts = [trimesh.creation.box((L, L, w)).apply_translation((L / 2, L / 2, w / 2))]
            for (sx, sy, cx, cy) in ((L, w, L / 2, w / 2), (L, w, L / 2, L - w / 2), (w, L, w / 2, L / 2), (w, L, L - w / 2, L / 2)):
                parts.append(trimesh.creation.box((sx, sy, H)).apply_translation((cx, cy, H / 2)))
            if closed:
                parts.append(trimesh.creation.box((L, L, w)).apply_translation((L / 2, L / 2, H + w / 2)))
            return trimesh.util.concatenate(parts)
        s = pc.Settings.from_dict(dict(FAST, box=(200, 200, 120)))
        for closed in (False, True):
            th = pc.Template(name="host", source="host.stl", mesh=shell(closed), qty=1, uid="host")
            tc = pc.Template(name="cube", source="cube.stl", mesh=trimesh.creation.box((20, 20, 20)), qty=1, uid="cube")
            for t in (th, tc):
                pc.analyze(t)
                t.orients, t.penalty, t.terms, t.n_free, t.pen_lock = [np.eye(3)], np.zeros(1), [None], 1, float("inf")
            ph = pc.Placement(th, 1, np.eye(3), np.array([30.0, 30.0, 10.0]), 0, None, 0, *(np.asarray(th.mesh.bounds) + [30, 30, 10]), 5.0)
            pcb = pc.Placement(tc, 1, np.eye(3), np.array([70.0, 70.0, 30.0]), 0, None, 0, *(np.asarray(tc.mesh.bounds) + [70, 70, 30]), 5.0)
            lay = ke.EditLayout([ph, pcb], [], [th, tc], s, ctx=pc.JobContext.default(s), summary={})
            res = lay.validate([], summary=False)
            if closed:
                self.assertEqual(set(res["invalid"]), {"host_1", "cube_1"}, res["parts"])
            else:
                self.assertTrue(res["ok"], [p["reasons"] for p in res["parts"]])
                self.assertEqual(res["nested"][0]["copy"], "cube_1")
                # the row as the engine's summary.nesting has it: host, way out, the distance kept on the way
                row = res["nested"][0]
                self.assertEqual(row["host"], "host_1")
                self.assertGreater(row["direction"][2], 0.5, row)
                self.assertEqual(row["required_mm"], 5.0)
                self.assertGreaterEqual(row["clearance_mm"], 5.0)
                self.assertEqual(self.part(res, "cube_1")["nested_in"]["host"], "host_1")
                self.assertEqual(self.part(res, "cube_1")["nested_in"]["way"], "+Z")
                self.assertEqual(self.part(res, "host_1")["holds"], ["cube_1"])
                # moved out of the box's hull: no longer nested (and still valid)
                res = lay.validate([dict(op="move", part="cube_1", d=[60.0, 0.0, 0.0])], summary=False)
                self.assertEqual(res["nested"], [], res["nested"])
                # the final check of a save lists the same nested copy
                S = lay.build([], final=True)[0]
                self.assertEqual([(r["copy"], r["host"]) for r in S["nesting"]], [("cube_1", "host_1")])
                # an app job (the engine reported summary.nesting): a third part pushed into the host's wall makes the
                # host invalid; the cube, unmoved against it, keeps the engine's row (no new sweep)
                tb = pc.Template(name="block", source="block.stl", mesh=trimesh.creation.box((20, 20, 20)), qty=1, uid="block")
                pc.analyze(tb)
                tb.orients, tb.penalty, tb.terms, tb.n_free, tb.pen_lock = [np.eye(3)], np.zeros(1), [None], 1, float("inf")
                pbk = pc.Placement(tb, 1, np.eye(3), np.array([160.0, 70.0, 30.0]), 0, None, 0, *(np.asarray(tb.mesh.bounds) + [160, 70, 30]), 5.0)
                row = dict(row, direction=[0.0, 0.0, 1.0], clearance_mm=7.5, path_mm=60.0)
                lay = ke.EditLayout([ph, pcb, pbk], [], [th, tc, tb], s, ctx=pc.JobContext.default(s), summary=dict(nesting=[row]))
                self.assertTrue(lay.trust_base)
                res = lay.validate([dict(op="move", part="block_1", d=[-45.0, 0.0, 0.0])], summary=False)
                self.assertIn("host_1", res["invalid"])
                self.assertEqual([(r["copy"], r["host"], r["clearance_mm"]) for r in res["nested"]], [("cube_1", "host_1", 7.5)])
                self.assertEqual(self.part(res, "cube_1")["nested_in"]["way"], "+Z")

    # ------------------------------------------------------------------ input
    def test_bad_moves(self):
        lay = self.lay()
        for bad in ("x", [1], [dict(part="block_1")], [dict(op="move", part="block_1", d=[1, 2])],
                    [dict(op="move", part="block_1", d=[float("nan"), 0, 0])], [dict(op="rotate", part="block_1", deg=45)],
                    [dict(op="jump", part="block_1")], [dict(op="move", part="block_1", d=[1e9, 0, 0])]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                lay.validate(bad)
        with self.assertRaises(ValueError):
            lay.validate([dict(op="move", part="nope_9", d=[1, 0, 0])])
        self.assertEqual(ke.clean_moves([dict(part="block_1", deg=-90)])[0], dict(op="rotate", part="block_1", deg=270))

    def test_speed(self):
        lay = self.lay()
        lay.validate([])
        t0 = time.time()
        for k in range(5):
            lay.validate([dict(op="move", part="block_1", d=[0.0, 0.0, 0.1 * (k + 1)])])
        dt = (time.time() - t0) / 5
        self.assertLess(dt, 1.0)

    # ------------------------------------------------------------------ outputs and audit
    def test_writers_and_audit_on_the_edited_layout(self):
        lay = self.lay()
        d, _ = self.free_dir(lay, lay.validate([]), "block_2")
        moves = [dict(op="move", part="block_2", d=d)]
        S, placed, view = lay.build(moves, final=True)
        S.pop("_trapped", None)
        out = Path(self.tmp) / "edited" / "build"
        files = pc.write_outputs(placed, lay.unplaced, self.tl, self.s, out, S, preview=False, formats=("3mf",), log=lambda m: None)
        js = json.loads(Path(files["json"]).read_text())
        self.assertEqual(js["manual_edits"]["n_moves"], 1)
        with open(files["csv"]) as fh:
            row = next(r for r in csv.DictReader(fh) if r["part"] == "block_2")
        e = lay.base[lay.index["block_2"]]
        self.assertAlmostEqual(float(row["tx"]), round(e["tr"][0] + d[0], 3), places=3)
        with zipfile.ZipFile(files["3mf"]) as z:
            model = z.read("3D/3dmodel.model").decode()
        item = next(l for l in model.splitlines() if 'partnumber="block_2"' in l)
        M = [float(x) for x in item.split('transform="')[1].split('"')[0].split()]
        np.testing.assert_allclose(M[9:12], e["tr"] + np.array(d), atol=1e-5)
        import knapsack_audit as ka
        rows = ka.audit(S, placed, lay.unplaced, self.tl, self.s)
        fails = [r for r in rows if r["status"] in ("FAIL", "ERROR")]
        self.assertEqual(fails, [], fails[:3])
        self.assertTrue(any(r["rule"] == "INV-summary" and r["part"] == "manual edits" for r in rows))

    def test_audit_softens_engine_checks_of_an_edit(self):
        import knapsack_audit as ka
        a = ka._Audit(dict(manual_edits=dict(n_moves=2)), [], [], [], self.s)
        a.add("FLOOR", "x", "FAIL", note="a part could drop")
        a.add("INV-gap", "x", "FAIL")
        self.assertEqual(a.rows[0]["status"], "WARN")
        self.assertIn("edited by hand", a.rows[0]["note"])
        self.assertEqual(a.rows[1]["status"], "FAIL")


class TrainingBoxTest(unittest.TestCase):
    def test_training_layout_from_the_store(self):
        try:
            import knapsack_learn as kl
        except Exception as ex:
            self.skipTest(f"knapsack_learn: {ex}")
        tmp = Path(tempfile.mkdtemp(prefix="knapsack_train_"))
        try:
            st = kl.Store(tmp / "learn")
            summ, placed, unplaced, tl, s = pack(tmp, learn_log=True, learn_dir=str(st.root))
            jid = summ.get("learning_job")
            self.assertTrue(jid)
            lay = ke.training_layout(st, jid)
            res = lay.validate([])
            self.assertTrue(res["ok"], [(p["name"], p["reasons"]) for p in res["parts"] if not p["ok"]])
            names = {p["name"] for p in res["parts"]}
            self.assertIn("block_1", names)
            self.assertNotIn("small_parts_cage_1", names)          # the cage is not logged
            # the logged positions are the packed ones
            P = {p.name: p for p in placed}
            for p in res["parts"]:
                M = np.array(p["poses"][p["name"]]).reshape(4, 4)
                np.testing.assert_allclose(M[:3, 3], P[p["name"]].t, atol=0.02)
            m = [dict(op="move", part="block_1", d=[0, 0, 0.5])]
            r2 = lay.validate(m)
            self.assertEqual(r2["summary"]["manual_edits"]["source"], "training")
            lab = lay.label_layout(m, r2["summary"])
            self.assertEqual(len(lab["parts"]), len(res["parts"]))
            self.assertEqual(set(lab["parts"][0]) >= {"name", "template", "rx_deg", "ry_deg", "rz_deg", "tx", "ty", "tz"}, True)
            glb = ke.layout_glb(lay)
            self.assertEqual(glb[:4], b"glTF")
            if hasattr(kl, "label_layout_edit"):
                lid = kl.label_layout_edit(st, jid, lay.label_layout([]), lab, m, "test", source="training")
                self.assertTrue(any(r.get("id") == lid for r in st.labels("layout_edit")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
