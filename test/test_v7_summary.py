"""unit tests of knapsack_v7.enrich_summary (knapsack 7): the engine data the rule panel and the reports read - build,
consumers from the file names, template and copy fields, the unpacking list and the material check - on a layout built
directly (no packing): two consumers, a block nested in an open box lying on its side, a file whose name looks like a
consumer's but cannot be read, and a small-parts cage with a content. The file names are invented examples.

    python -m unittest discover -s test -p "test_v7_summary.py"        (a few seconds)
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import fcl
import numpy as np
import trimesh
from scipy.spatial.transform import Rotation

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_v7 as v7  # noqa: E402

TRAPS = REPO / "test" / "traps"
ANNA, BEN = "anna muster|100001", "ben beispiel|100002"
HOUSING = "pa12_hp-Anna_Muster-100001_O1-housing.stl"
KNOB = "pa12_hp-Ben_Beispiel-100002_O1-knob.stl"
WASHER = "pa12_hp-Ben_Beispiel-100002_O2-washer.stl"
NEAR = "pa12_hp-Chlo\u00e9_Exemple-clip.stl"                      # no volume number: a near-miss, unassigned
TPU_NAME = "ultrasint_tpu01_basf-Anna_Muster-100001_O3-strap.stl"   # says another material than the build's PA12


def rx(deg):
    return Rotation.from_euler("x", deg, degrees=True).as_matrix()


def template(name, source, mesh, B=None, qty=1):
    t = pc.Template(name=name, source=source, mesh=mesh, qty=qty, uid=name,
                    rules=v7.coerce_rules(dict(orientation="auto", R=None if B is None else B.tolist())))
    pc.analyze(t)
    return t


def place(t, R, centre, copy=1):
    """a placement of t in pose R with its bounding-box centre at centre"""
    R = np.asarray(R, float)
    V = np.asarray(t.mesh.vertices, float) @ R.T
    tr = np.asarray(centre, float) - (V.min(0) + V.max(0)) / 2.0
    if t.bvh is None:
        t.bvh = pc.make_bvh(t.mesh)
    obj = fcl.CollisionObject(t.bvh, fcl.Transform(R, tr))
    return pc.Placement(t, copy, R, tr, float("inf"), obj, 0, V.min(0) + tr, V.max(0) + tr, 5.0)


def layout():
    """(placed, templates, summary): the housing (an open box) lies on its side, its opening towards -Y; the knob,
    tilted 27 deg about X by the operator, lies inside it near the opening; the clip and the strap stand apart; the
    small-parts cage holds a washer. The nesting rows come from the engine's final check (before the cage, as in
    pack())."""
    housing = template("housing", HOUSING, trimesh.load(str(TRAPS / "open_box_120x120x70.stl"), force="mesh"))
    knob = template("knob", KNOB, trimesh.creation.box((15.0, 15.0, 10.0)), B=rx(27.0))
    clip = template("clip", NEAR, trimesh.creation.box((40.0, 20.0, 4.0)))
    strap = template("strap", TPU_NAME, trimesh.creation.box((60.0, 12.0, 3.0)), qty=2)
    washer = template("washer", WASHER, trimesh.creation.cylinder(radius=5.0, height=2.0))
    placed = [place(housing, rx(90.0), (150.0, 115.0, 70.0)), place(knob, rx(27.0), (150.0, 100.0, 70.0)),
              place(clip, np.eye(3), (300.0, 60.0, 20.0)), place(strap, np.eye(3), (300.0, 120.0, 20.0))]
    nest = pc.nesting_check(placed)
    cage_t = pc.Template(name="small_parts_cage", source=pc.CAGE_SRC, mesh=trimesh.creation.box((30.0, 30.0, 20.0)),
                         qty=1, rules=dict(orientation="fixed"), uid="small_parts_cage")
    pc.analyze(cage_t)
    washer.info["in_cage"] = "small_parts_cage"
    placed += [place(cage_t, np.eye(3), (300.0, 220.0, 30.0)), place(washer, np.eye(3), (300.0, 220.0, 30.0))]
    templates = [housing, knob, clip, strap, washer]
    summary = dict(nesting=nest["nested"], cage=dict(parts=1, size_mm=[30.0, 30.0, 20.0]),
                   nest_check=dict(enabled=True, order=nest["order"], order_ok=nest["order_ok"], removed=[]),
                   templates=[dict(key=t.uid, name=t.name, color="#000000") for t in templates + [cage_t]])
    return placed, templates, summary, [(strap, 2)]


class EnrichTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.placed, cls.templates, summary, cls.unplaced = layout()
        cls.s = v7.pin_settings(pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0))))
        cls.S = v7.enrich_summary(summary, cls.placed, cls.unplaced, cls.templates, cls.s,
                                  dict(build_id="build_20261210_1432", printer="HP Jet Fusion 5600 / 5620"))

    def test_build(self):
        b = self.S["build"]
        self.assertEqual((b["id"], b["printer"], b["material"], b["version"]),
                         ("build_20261210_1432", "HP Jet Fusion 5600 / 5620", "PA12", pc.__version__))
        self.assertEqual(b["material_label"], pc.MATERIALS["PA12"])
        self.assertRegex(b["packed_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d$")

    def test_consumers(self):
        rows = {r["key"]: r for r in self.S["consumers"]}
        self.assertIn(ANNA, rows)
        self.assertIn(BEN, rows)
        self.assertEqual((rows[ANNA]["copies_requested"], rows[ANNA]["copies_placed"]), (3, 2))   # housing, strap x2
        self.assertEqual((rows[BEN]["copies_requested"], rows[BEN]["copies_placed"]), (2, 2))     # knob, washer
        self.assertEqual(sorted(rows[BEN]["templates"]), ["knob", "washer"])
        unassigned = [r for r in self.S["consumers"] if r["key"] not in (ANNA, BEN)]
        self.assertEqual(sum(r["copies_placed"] for r in unassigned), 1)                          # the clip
        self.assertFalse(any("small_parts_cage" in (r.get("templates") or []) for r in self.S["consumers"]))

    def test_templates(self):
        rows = {r["name"]: r for r in self.S["templates"]}
        self.assertEqual(rows["housing"]["consumer"], ANNA)
        self.assertEqual(rows["knob"]["consumer"], BEN)
        self.assertEqual((rows["knob"]["volume"], rows["knob"]["order"], rows["knob"]["part_label"]),
                         ("100002_O1", "100002", "knob"))
        self.assertEqual(rows["knob"]["source"], KNOB)
        self.assertEqual((rows["knob"]["material_token"], rows["knob"]["material_family"], rows["knob"]["material_check"]),
                         ("pa12_hp", "PA12", "ok"))
        self.assertIsNone(rows["knob"]["near_miss"])
        self.assertIsNone(rows["clip"]["consumer"])
        self.assertIn("volume number", rows["clip"]["near_miss"])
        self.assertNotIn("Exemple", rows["clip"]["part_label"])
        self.assertEqual(rows["strap"]["material_check"], "mismatch")
        self.assertTrue(rows["small_parts_cage"]["cage"])
        self.assertIsNone(rows["small_parts_cage"]["consumer"])

    def test_material_check(self):
        rows = {r["template"]: r for r in self.S["material_check"]}
        self.assertEqual(set(rows), {"housing", "knob", "clip", "strap", "washer"})
        self.assertEqual((rows["strap"]["status"], rows["strap"]["family"], rows["strap"]["build"]), ("mismatch", "TPU", "PA12"))
        self.assertIn("TPU", rows["strap"]["text"])
        self.assertEqual(rows["housing"]["status"], "ok")
        off = v7.enrich_summary(layout()[2], self.placed, self.unplaced, self.templates, self.s, dict(material_check="off"))
        self.assertEqual({r["status"] for r in off["material_check"]}, {"off"})

    def test_parts(self):
        rows = {r["part"]: r for r in self.S["parts"]}
        k = rows["knob_1"]
        self.assertEqual(k["consumer"], BEN)
        self.assertAlmostEqual(k["tilt_deg"], 27.0, places=3)
        self.assertTrue(np.allclose(k["up_part"], rx(27.0)[2], atol=1e-6))
        self.assertAlmostEqual(k["spin_deg"], 0.0, places=3)
        # recomputed from the copy's pose: the engine's own value is 0 for an upright part
        self.assertGreater(k["hp_penalty"], 0.0)
        self.assertEqual(k["nested_in"], "housing_1")
        self.assertAlmostEqual(rows["housing_1"]["tilt_deg"], 90.0, places=3)
        self.assertEqual(rows["washer_1"]["consumer"], BEN)                  # a cage content keeps its consumer
        self.assertIsNone(rows["small_parts_cage_1"]["consumer"])
        self.assertIsNone(rows["clip_1"]["consumer"])
        self.assertFalse(rows["strap_2"]["placed"])
        self.assertEqual(rows["strap_2"]["consumer"], ANNA)
        self.assertAlmostEqual(rows["strap_2"]["tilt_deg"], 0.0, places=6)

    def test_unpacking_nested(self):
        u = self.S["unpacking"]
        self.assertTrue(u["order_ok"])
        self.assertEqual(u["removed"], [])
        self.assertEqual(len(u["nested"]), 1)
        r = u["nested"][0]
        self.assertEqual((r["step"], r["copy"], r["template"], r["consumer"]), (1, "knob_1", "knob", BEN))
        self.assertEqual((r["host"], r["host_template"], r["host_consumer"]), ("housing_1", "housing", ANNA))
        self.assertEqual((r["chain"], r["depth"]), (["housing_1"], 1))
        host = next(p for p in self.placed if p.name == "housing_1")
        self.assertTrue(np.allclose(r["dir_host"], np.asarray(host.R).T @ np.asarray(r["dir_box"]), atol=1e-3))
        self.assertTrue(np.allclose(r["dir_box"], [0.0, -1.0, 0.0], atol=1e-3), r["dir_box"])     # out of the opening
        self.assertEqual(r["dir_text"], "\u2212Y")
        self.assertEqual(r["dir_host_text"], "along the host's CAD +Z")                          # the box's open side
        self.assertTrue(np.allclose(r["anchor_mm"], [150.0, 100.0, 70.0], atol=0.1))
        self.assertGreater(r["path_mm"], 0.0)
        self.assertTrue(np.allclose(r["exit_mm"], np.asarray(r["anchor_mm"]) + (r["path_mm"] + 10.0) * np.asarray(r["dir_box"]),
                                    atol=0.2))
        self.assertIsNotNone(r["clearance_mm"])
        self.assertEqual(r["required_mm"], 5.0)

    def test_unpacking_cage(self):
        c = self.S["unpacking"]["cage"]
        self.assertTrue(c["present"])
        self.assertEqual(c["size_mm"], [30.0, 30.0, 20.0])
        self.assertTrue(np.allclose(c["anchor_mm"], [300.0, 220.0, 30.0], atol=0.1))
        self.assertEqual(c["contents"], [dict(copy="washer_1", template="washer", consumer=BEN)])

    def test_unpacking_chain(self):
        """a copy in a copy in a copy: the chain follows the hosts, the steps follow the engine's take-apart order"""
        box = lambda n: pc.Template(name=n, source=f"{n}.stl", mesh=trimesh.creation.box((10.0, 10.0, 10.0)), uid=n)
        P = [place(box(n), np.eye(3), (0.0, 0.0, 0.0)) for n in ("a", "b", "c")]
        summ = dict(nesting=[dict(copy="a_1", host="b_1", direction=[0, 0, 1], clearance_mm=4.0, required_mm=3.0, path_mm=20.0),
                             dict(copy="b_1", host="c_1", direction=[1, 0, 1], clearance_mm=3.5, required_mm=3.0, path_mm=30.0)],
                    nest_check=dict(order=[["b_1", [1, 0, 0]], ["a_1", [0, 0, 1]], ["c_1", None]], order_ok=False,
                                    removed=["d_1"]))
        u = v7.unpacking(summ, P)
        self.assertEqual([(r["step"], r["copy"], r["chain"], r["depth"]) for r in u["nested"]],
                         [(1, "b_1", ["c_1"], 1), (2, "a_1", ["b_1", "c_1"], 2)])
        self.assertEqual(u["nested"][0]["dir_text"], "+X+Z")
        self.assertEqual(u["nested"][1]["dir_text"], "+Z (up)")
        self.assertEqual((u["order_ok"], u["removed"]), (False, ["d_1"]))
        self.assertFalse(u["cage"]["present"])

    def test_report_json_rewritten(self):
        with tempfile.TemporaryDirectory() as d:
            jp = Path(d) / "k_report.json"
            jp.write_text(json.dumps(dict(timing=dict(total=1.0), parts=[])))
            placed, templates, summ, unplaced = layout()
            summ["files"] = dict(json=str(jp))
            v7.enrich_summary(summ, placed, unplaced, templates, self.s, dict(build_id="build_20261210_1432"))
            jd = json.loads(jp.read_text())
        self.assertEqual(jd["timing"], dict(total=1.0))
        for k in ("build", "templates", "consumers", "parts", "unpacking", "material_check"):
            self.assertIn(k, jd)
        self.assertEqual(jd["unpacking"]["nested"][0]["copy"], "knob_1")
        self.assertEqual(jd["build"]["id"], "build_20261210_1432")


if __name__ == "__main__":
    unittest.main()
