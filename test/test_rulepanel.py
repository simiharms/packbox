"""unit tests of the rule-book side panel of knapsack 7 (knapsack_rulepanel, spec 3.4) and the expected surface quality
per side (spec 6.5): the panel's tilt block against test/data/tilt_cases.json, which rules apply to which part, the
statuses at known rotations, parity with the audit (green <=> PASS), the highlights and their face bits, the fit test,
what full=0 leaves out, the speed while dragging, and the surface grades. No packing: the parts are parametric test
parts (knapsack_testparts) or meshes made here.

    python -m unittest discover -s test -p "test_rulepanel.py"        (about a minute)
"""
import base64
import importlib.util
import json
import math
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import trimesh
from scipy.spatial.transform import Rotation

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_audit as ka  # noqa: E402
import knapsack_core as pc  # noqa: E402
import knapsack_rulepanel as rp  # noqa: E402
import knapsack_rules as rb  # noqa: E402
import knapsack_testparts as tp  # noqa: E402
import knapsack_v7 as v7  # noqa: E402

TILT_CASES = REPO / "test" / "data" / "tilt_cases.json"


def rot(seq, *deg):
    return Rotation.from_euler(seq, deg, degrees=True).as_matrix()


def template(name, mesh, B=None):
    rules = {"orientation": "upright"}
    if B is not None:
        rules["R"] = np.asarray(B, float).tolist()
    t = pc.Template(name=name, source=f"{name}.stl", mesh=mesh, qty=1, uid=name, rules=rules)
    pc.analyze(t)
    return t


_PARTS = {}


def kind_part(kind, **params):
    """a parametric test part of knapsack_testparts (one mesh per kind and parameters, analysed once)"""
    key = (kind, tuple(sorted(params.items())))
    if key not in _PARTS:
        _PARTS[key] = template(kind, tp.mesh_of(tp.shape_of(kind, dict(tp.KINDS[kind], **params))))
    return _PARTS[key]


def settings(material="PA12", **kw):
    return rp.settings_of(dict(kw, material=material))


def rows_by_id(out):
    return {r["id"]: r for r in out["rules"]}


RS = {"I": np.eye(3), "Rx27": rot("x", 27.0), "Ry90": rot("y", 90.0), "Rxz45_20": rot("xz", 45.0, 20.0),
      "Rx180": rot("x", 180.0), "Ryx60_33": rot("yx", 60.0, 33.0)}


# ============================================================================ the tilt block
class TiltBlockTest(unittest.TestCase):
    def test_tilt_block_against_the_fixture(self):
        """the panel's tilt block is knapsack_v7.tilt_of of the rotation the panel judges, for every case of the shared
        fixture (the same vectors the dialog's tiltOf and the reports use)"""
        t = template("block", trimesh.creation.box((40.0, 30.0, 12.0)))
        cases = json.loads(TILT_CASES.read_text())["cases"]
        self.assertGreaterEqual(len(cases), 10)
        for case in cases:
            out = rp.panel(t, case["R"], settings(), full=False)
            tl = out["tilt"]
            self.assertAlmostEqual(tl["tilt_deg"], case["tilt_deg"], delta=0.01, msg=case["name"])
            self.assertAlmostEqual(tl["lean_deg"], case["lean_deg"], delta=0.01, msg=case["name"])
            np.testing.assert_allclose(tl["up_part"], case["up_part"], atol=1e-4, err_msg=case["name"])
            self.assertEqual(tl["axis_up"], case["axis_up"], case["name"])
            self.assertEqual(tl["lean_to"], case["lean_to"], case["name"])
            self.assertEqual(tl["text"], case["text"], case["name"])


# ============================================================================ which rules apply
class ApplicabilityTest(unittest.TestCase):
    def ids(self, t, material="PA12", R=np.eye(3)):
        out = rp.panel(t, R, settings(material), full=False)
        return {r["id"] for r in out["rules"]}, {r["id"]: r["reason"] for r in out["na"]}

    def test_checks_cover_the_orientation_rules_without_the_user_rules(self):
        want = {r["id"] for r in rb.RULES if r["scope"] == "orientation" and not r["id"].startswith("U-")}
        self.assertEqual(len(rp.CHECKS), len(want))
        self.assertEqual({c.id for c in rp.CHECKS}, want)
        for c in rp.CHECKS:
            for field in ("applies", "measure", "green", "red", "highlight"):
                self.assertTrue(callable(getattr(c, field)), (c.id, field))
            self.assertIn(c.spin if isinstance(c.spin, str) else "invariant", ("invariant", "turn"))

    def test_per_class(self):
        """plate -> O-WARP; long bar -> O-LONG, O-LONGY; part with holes -> O-HOLES; PA12W -> O-TIGER; TPU ->
        O-MATSURF; hollow, ribbed, thin-walled and dense parts their rules; every part shows 8-14 rules"""
        cases = [("plate", "PA12", {"O-WARP"}, {"O-LONG", "O-LONGY", "O-HOLES", "O-TIGER", "O-MATSURF"}),
                 ("rod_long", "PA12", {"O-LONG", "O-LONGY"}, {"O-WARP", "O-HOLES"}),
                 ("bracket", "PA12", {"O-HOLES"}, {"O-WARP", "O-LONG"}),
                 ("plate", "PA12W", {"O-WARP", "O-TIGER", "O-MATSURF"}, set()),
                 ("plate", "TPU", {"O-MATSURF"}, {"O-TIGER"}),
                 ("plate", "PA12S", {"O-TIGER"}, {"O-MATSURF"}),
                 ("hollow_box", "PA12FR", {"O-HOLLOW", "O-MATSURF"}, {"O-TIGER"}),
                 ("ribbed_panel", "PA12", {"O-RIBS"}, set()),
                 ("thinwall_box", "PA12", {"O-THINWALL", "O-SMALL"}, set()),
                 ("dense_block", "PA12", {"O-DENSE"}, {"O-THINWALL"})]
        for kind, material, present, absent in cases:
            ids, na = self.ids(kind_part(kind), material)
            self.assertTrue(present <= ids, (kind, material, present - ids))
            self.assertFalse(absent & ids, (kind, material, absent & ids))
            self.assertTrue(8 <= len(ids) <= 14, (kind, material, sorted(ids)))
            self.assertEqual(len(ids) + len(na), len(rp.CHECKS))
            self.assertTrue(all(na.values()), "every rule that does not apply says why")
        _, na = self.ids(kind_part("rod_long"))
        self.assertIn("O-LONG decides", na["O-HOLES"])
        self.assertIn("PA12S / PA12W", self.ids(kind_part("plate"), "PA12")[1]["O-TIGER"])

    def test_rows_carry_source_and_fix(self):
        out = rp.panel(kind_part("bracket"), rot("y", 20.0), settings(), full=True)
        for r in out["rules"]:
            self.assertTrue(r["sources"] and r["source"] and r["source_kind"], r["id"])
            self.assertIn(r["source_kind"], ("HP", "HP partner", "owner", "knapsack default"))
            self.assertTrue(r["what"] and r["fix"], r["id"])
            self.assertIn("PB", r["red_source"])
        stair = rows_by_id(out)["O-STAIR"]
        self.assertEqual((stair["source"], stair["source_kind"]), ("HP56 p7", "HP"))
        self.assertEqual(stair["fix"], rb.ISSUES[rb.ISSUE_BIT["stair"]]["fix"])
        tpu = rows_by_id(rp.panel(kind_part("plate"), np.eye(3), settings("TPU"), full=False))["O-MATSURF"]
        self.assertEqual((tpu["source"], tpu["source_kind"]), ("FAM-TPU", "HP partner"))
        self.assertEqual(rp.source_kind("USER 2026-12-02 (floor)"), "owner")
        self.assertEqual(rp.source_kind("PB (thresholds)"), "knapsack default")
        self.assertEqual(rp.source_short("HP56 p28-29 Fig 27 (start and finish)"), "HP56 p28-29")
        self.assertEqual(rp.source_short("RM ch. 5 (10-20 mm)"), "RM ch. 5")


# ============================================================================ statuses
class StatusTest(unittest.TestCase):
    def test_flat_plate_green_tilted_red(self):
        t = kind_part("plate")
        flat = rows_by_id(rp.panel(t, np.eye(3), settings(), full=False))["O-WARP"]
        self.assertEqual(flat["status"], "green")
        tilted = rows_by_id(rp.panel(t, rot("x", 45.0), settings(), full=False))["O-WARP"]
        self.assertEqual(tilted["status"], "red")
        self.assertAlmostEqual(tilted["value"], 45.0, places=3)
        self.assertGreaterEqual(tilted["weight"], rp.RED_WEIGHT)

    def test_red_needs_the_weight(self):
        """beyond the red limit but weighing less than 0.5 for the part: yellow (the audit's weight gate)"""
        t = kind_part("mushroom")
        out = rows_by_id(rp.panel(t, rot("x", 180.0), settings(), full=False))
        first = out["O-FIRST"]                           # balanced weight of 'first' is 0.43
        self.assertLess(first["weight"], rp.RED_WEIGHT)
        self.assertNotEqual(first["status"], "red")

    def test_rows_sorted_and_counted(self):
        out = rp.panel(kind_part("bracket"), rot("y", 20.0), settings(), full=True)
        rank = [rp.STATUS_RANK[r["status"]] for r in out["rules"]]
        self.assertEqual(rank, sorted(rank))
        for st in ("red", "yellow", "green"):
            self.assertEqual(out["counts"][st], sum(r["status"] == st for r in out["rules"]))
        self.assertEqual(out["counts"]["na"], len(out["na"]))
        json.dumps(out)                                  # plain JSON (no numpy types)

    def test_turn_rules_tagged_and_judged_at_the_first_turn(self):
        """O-LONGY is judged at the packer's first turn, which puts the long axis along Y when the footprint allows
        it: a long bar lying along X (operator's heading) is green, tagged 'turn'"""
        t = kind_part("rod_long")
        out = rows_by_id(rp.panel(t, rot("y", 90.0), settings(), full=True))
        ly = out["O-LONGY"]
        self.assertEqual(ly["spin"], "turn")
        self.assertIn("turn_note", ly)
        self.assertEqual(ly["status"], "green")
        self.assertEqual(out["O-LONG"]["spin"], "invariant")
        big = kind_part("flat_panel", L=240.0)           # longer than big_part_mm (200): only 'flat' counts
        self.assertEqual(rows_by_id(rp.panel(big, np.eye(3), settings(), full=False))["O-WARP"]["spin"], "invariant")
        self.assertEqual(rows_by_id(rp.panel(kind_part("plate"), np.eye(3), settings(), full=False))["O-WARP"]["spin"], "turn")


# the limits of spec 3.4, written out here a second time on purpose: rule -> (green limit, red limit, sense). 'max':
# green <= limit, red > limit; 'min': green >= limit, red < limit; red None: never red
SIN15, SIN45, COS30 = math.sin(math.radians(15.0)), math.sin(math.radians(45.0)), math.cos(math.radians(30.0))
LIMITS = {"O-STAIR": (0.05, 0.15, "max"), "O-CAPIL": (0.10, 0.25, "max"), "O-FIRST": (0.08, 0.20, "max"),
          "O-LAST": (0.08, 0.20, "max"), "O-BLEED": (0.05, 0.15, "max"), "O-XSEC": (0.05, 0.15, "max"),
          "O-RAMP": (0.50, None, "max"), "O-LONGY": (SIN15, SIN45, "max"), "O-HOLES": (10.0, 15.0, "max"),
          "O-SMALL": (0.0, 0.30, "max"), "O-THINWALL": (0.25, 0.50, "max"), "O-RIBS": (COS30, 0.50, "min"),
          "O-HOLLOW": (0.05, 0.15, "max"), "O-DENSE": (20.0, 10.0, "min"), "O-TIGER": (0.05, 0.15, "max")}
MATSURF_LIMITS = {"PA12W": (0.02, 0.06), "PA12FR": (0.10, 0.25), "TPU": (0.10, 0.25)}
EPS = 1e-6


class LimitsTest(unittest.TestCase):
    """every check turns green and red exactly at the limit of spec 3.4: its green and red functions are asked right
    at the limit and a hair beyond it, so a wrong number in CHECKS fails here whatever the test parts measure"""

    def edges(self, rid, green, red, sense, ctx=None):
        chk = rp.CHECK_BY_ID[rid]
        step = EPS if sense == "max" else -EPS
        self.assertTrue(chk.green(green, ctx), f"{rid}: green at {green}")
        self.assertFalse(chk.green(green + step, ctx), f"{rid}: not green beyond {green}")
        if red is None:
            for v in (-1e9, 0.0, 1.0, 1e9):
                self.assertFalse(chk.red(v, ctx), f"{rid}: never red")
        else:
            self.assertFalse(chk.red(red, ctx), f"{rid}: not red at {red}")
            self.assertTrue(chk.red(red + step, ctx), f"{rid}: red beyond {red}")

    def test_simple_limits(self):
        for rid, (green, red, sense) in LIMITS.items():
            self.edges(rid, green, red, sense)

    def test_material_limits(self):
        for material, (green, red) in MATSURF_LIMITS.items():
            self.edges("O-MATSURF", green, red, "max", SimpleNamespace(material=material))

    def test_every_check_has_its_limits_tested(self):
        self.assertEqual(set(LIMITS) | {"O-MATSURF", "O-HEIGHT", "O-WARP", "O-LONG"}, set(rp.CHECK_BY_ID))

    def test_height_against_the_lowest_candidate(self):
        """O-HEIGHT: green up to 0.05 of the length above the lowest height over the rule book's candidate
        orientations (computed here from candidate_orientations itself), never red"""
        for kind in ("plate", "rod_long", "bracket"):
            t = kind_part(kind)
            hull = t.mesh.convex_hull.vertices
            lowest = min(float(np.ptp(hull @ np.asarray(Rc)[2])) for Rc in rb.candidate_orientations(t, "fast"))
            lowest /= float(t.info["length"])
            self.assertAlmostEqual(rp.lowest_height(t), lowest, places=9, msg=kind)
            self.edges("O-HEIGHT", lowest + 0.05, None, "max", rp.context(t, np.eye(3), settings()))
        self.assertAlmostEqual(rp.lowest_height(kind_part("plate")), 4.0 / 80.0, places=6)   # 80 x 60 x 4, lying flat

    def test_warp_and_long(self):
        """O-WARP: flat up to 3 deg, red strictly between 10 and 80 deg; O-LONG: green from 80 deg from vertical, red
        below 60 deg"""
        warp = rp.CHECK_BY_ID["O-WARP"]
        flat = rp.context(kind_part("plate"), np.eye(3), settings())
        self.assertTrue(warp.green(3.0, flat))
        self.assertFalse(warp.green(3.0 + EPS, flat))
        self.assertFalse(warp.green(84.0, flat))
        for v, red in ((10.0, False), (10.0 + EPS, True), (45.0, True), (80.0 - EPS, True), (80.0, False), (90.0, False)):
            self.assertEqual(warp.red(v, flat), red, v)
        rod = kind_part("rod_long")
        self.edges("O-LONG", 80.0, 60.0, "min", rp.context(rod, rot("y", 90.0), settings()))


I3 = np.eye(3)
NARROW_X = dict(box=(80.0, 284.0, 380.0))                # 60 mm of room in X: an 80 mm plate on edge fits along Y only
NARROW_Y = dict(box=(380.0, 80.0, 380.0))                # ... along X only
SHORT_Y = dict(box=(380.0, 200.0, 380.0))                # 180 mm of room in Y: a 260 mm bar fits along X only
# rule, part, material, rotation, expected status, note. 'light': the value is beyond the red limit, and the row is
# yellow only because the rule weighs less than 0.5 for the part (the weight gate); a dict: other build settings
STATUS_CASES = [
    ("O-STAIR", "plate", "PA12", I3, "green", None),
    ("O-STAIR", "cone", "PA12", rot("x", 5.0), "yellow", None),
    ("O-STAIR", "plate", "PA12", rot("x", 5.0), "red", None),
    ("O-CAPIL", "plate", "PA12", rot("x", 30.0), "green", None),
    ("O-CAPIL", "dense_block", "PA12", rot("x", 5.0), "yellow", None),
    ("O-CAPIL", "plate", "PA12", I3, "red", None),
    ("O-FIRST", "plate", "PA12", rot("x", 30.0), "green", None),
    ("O-FIRST", "plate", "PA12", I3, "yellow", "light"),
    ("O-LAST", "plate", "PA12", rot("x", 30.0), "green", None),
    ("O-LAST", "dense_block", "PA12", rot("y", 90.0), "yellow", None),
    ("O-LAST", "plate", "PA12", I3, "red", None),
    ("O-BLEED", "plate", "PA12", I3, "green", None),
    ("O-BLEED", "ribbed_panel", "PA12", rot("x", 180.0), "yellow", "light"),
    ("O-XSEC", "plate", "PA12", I3, "green", None),
    ("O-XSEC", "rod_short", "PA12", rot("x", 45.0), "yellow", None),
    ("O-XSEC", "pins_block", "PA12", I3, "red", None),
    ("O-HEIGHT", "plate", "PA12", I3, "green", None),
    ("O-HEIGHT", "rod_long", "PA12", rot("x", 70.0), "yellow", None),
    ("O-RAMP", "dense_block", "PA12", rot("xy", 30.0, 20.0), "green", None),
    ("O-RAMP", "plate", "PA12", I3, "yellow", None),
    ("O-WARP", "plate", "PA12", I3, "green", None),
    ("O-WARP", "plate", "PA12", rot("x", 5.0), "yellow", None),
    ("O-WARP", "plate", "PA12", rot("x", 45.0), "red", None),
    ("O-WARP", "plate", "PA12", rot("x", 90.0), "green", NARROW_X),      # on its long edge, along Y
    ("O-WARP", "plate", "PA12", rot("x", 90.0), "yellow", NARROW_Y),     # on its long edge, along X
    ("O-LONG", "rod_long", "PA12", rot("x", 90.0), "green", None),
    ("O-LONG", "rod_long", "PA12", rot("x", 70.0), "yellow", None),
    ("O-LONG", "rod_long", "PA12", I3, "red", None),
    ("O-LONGY", "rod_long", "PA12", rot("y", 90.0), "green", None),
    ("O-LONGY", "rod_long", "PA12", rot("y", 90.0), "yellow", dict(SHORT_Y, light=True)),
    ("O-HOLES", "tube", "PA12", I3, "green", None),
    ("O-HOLES", "tube", "PA12", rot("x", 12.0), "yellow", None),
    ("O-HOLES", "tube", "PA12", rot("x", 30.0), "red", None),
    ("O-HOLES", "tube", "PA12", rot("x", 90.0), "red", None),
    ("O-SMALL", "pins_block", "PA12", rot("x", 180.0), "green", None),
    ("O-SMALL", "pins_block", "PA12", rot("x", 70.0), "yellow", None),
    ("O-SMALL", "pins_block", "PA12", I3, "red", None),
    ("O-THINWALL", "thinwall_box", "PA12", rot("xy", 30.0, 20.0), "green", None),
    ("O-THINWALL", "pins_block", "PA12", rot("x", 30.0), "yellow", None),
    ("O-THINWALL", "pins_block", "PA12", I3, "red", None),
    ("O-RIBS", "ribbed_panel", "PA12", rot("x", 180.0), "green", None),
    ("O-RIBS", "ribbed_panel", "PA12", rot("x", 135.0), "yellow", None),
    ("O-RIBS", "ribbed_panel", "PA12", I3, "red", None),
    ("O-HOLLOW", "hollow_box", "PA12", rot("x", 12.0), "green", None),
    ("O-HOLLOW", "hollow_box", "PA12", I3, "red", None),
    ("O-DENSE", "dense_block", "PA12", rot("x", 30.0), "green", None),
    ("O-DENSE", "dense_block", "PA12", rot("x", 12.0), "yellow", None),
    ("O-DENSE", "dense_block", "PA12", I3, "red", None),
    ("O-TIGER", "plate", "PA12W", rot("x", 30.0), "green", None),
    ("O-TIGER", "dense_block", "PA12W", rot("y", 90.0), "yellow", "light"),
    ("O-MATSURF", "plate", "PA12W", rot("x", 12.0), "green", None),
    ("O-MATSURF", "plate", "PA12W", I3, "yellow", "light"),
    ("O-MATSURF", "plate", "PA12FR", rot("x", 30.0), "green", None),
    ("O-MATSURF", "bracket", "PA12FR", rot("x", 12.0), "yellow", None),
    ("O-MATSURF", "plate", "PA12FR", I3, "red", None),
    ("O-MATSURF", "plate", "TPU", rot("y", 20.0), "green", None),
    ("O-MATSURF", "bracket", "TPU", rot("x", 90.0), "yellow", None),
    ("O-MATSURF", "plate", "TPU", I3, "red", None),
]
# no red case: never red (O-HEIGHT, O-RAMP), or the rule weighs less than 0.5 in knapsack 7's pinned Balanced goal mix
# (their 'light' cases above are beyond the red limit and stay yellow)
NO_RED_CASE = {"O-HEIGHT", "O-RAMP", "O-FIRST", "O-BLEED", "O-LONGY", "O-TIGER"}


class StatusTableTest(unittest.TestCase):
    def test_every_rule_on_either_side_of_its_limits(self):
        """each rule at a test part and rotations on either side of its green and red limits: the expected status,
        and the value on the expected side of the limits of spec 3.4"""
        panels = {}
        for rid, kind, material, R, want, note in STATUS_CASES:
            extra = dict(note) if isinstance(note, dict) else {}
            light = bool(extra.pop("light", False)) or note == "light"
            key = (kind, material, R.tobytes(), tuple(sorted(extra.items())))
            if key not in panels:
                panels[key] = rows_by_id(rp.panel(kind_part(kind), R, settings(material, **extra), full=True))
            self.assertIn(rid, panels[key], f"{rid} applies to {kind} ({material})")
            row = panels[key][rid]
            where = f"{rid} {kind} {material}: {row['value_text']}"
            self.assertEqual(row["status"], want, where)
            if rid in LIMITS or rid == "O-MATSURF":
                green, red, sense = LIMITS[rid] if rid in LIMITS else (*MATSURF_LIMITS[material], "max")
                sign = 1.0 if sense == "max" else -1.0
                is_green = sign * (row["value"] - green) <= 0
                beyond = red is not None and sign * (row["value"] - red) > 0
                self.assertEqual(is_green, want == "green", where)
                if want == "red" or light:
                    self.assertTrue(beyond, where)
                    self.assertEqual(row["weight"] >= rp.RED_WEIGHT, want == "red", where)
                elif want == "yellow":
                    self.assertFalse(beyond, where)

    def test_the_table_covers_every_rule(self):
        seen = {}
        for rid, _, _, _, want, _ in STATUS_CASES:
            seen.setdefault(rid, set()).add(want)
        for c in rp.CHECKS:
            self.assertIn("green", seen.get(c.id, ()), c.id)
            self.assertTrue(seen[c.id] & {"yellow", "red"}, c.id)
            if c.id not in NO_RED_CASE:
                self.assertIn("red", seen[c.id], c.id)
        for rid in NO_RED_CASE:
            self.assertNotIn("red", seen[rid], rid)


# ============================================================================ parity with the audit
class AuditParityTest(unittest.TestCase):
    """the panel's green <=> the audit's PASS for every rule both judge: 4 parts x 6 rotations in PA12W, and the
    ribbed, hollow, dense and pin parts x 3 rotations in TPU, PA12FR and PA12S. O-HEIGHT aside: the audit's reference
    is the part's own turns about Z, which share one height in knapsack 7 (LimitsTest checks the panel's reference).
    The audit judges a copy placed in the packer's first turn P0, where the panel judges the turn rules."""
    KINDS = ("plate", "rod_long", "bracket", "thinwall_box")
    MORE_KINDS = ("ribbed_panel", "hollow_box", "dense_block", "pins_block")
    BOX = dict(box=(1400.0, 1400.0, 700.0))              # room for every pose: P0 is the first pose of v7_order

    def audit_judged(self, parts, s):
        """{(template name, rule id): passed} from the audit's judge calls (O-RAMP from its rows)"""
        calls = []
        orig = ka._Audit.judge

        def spy(self_, rid, c, ok, *a, **k):
            calls.append((c.t.name, rid, bool(ok)))
            return orig(self_, rid, c, ok, *a, **k)

        placed = []
        for k, (t, P) in enumerate(parts):
            V = t.mesh.vertices @ np.asarray(P).T
            placed.append(pc.Placement(template=t, copy=1, R=np.asarray(P), t=np.array([20.0 + 330.0 * k, 20.0, 20.0])
                                       - V.min(0), gap=5.0))
        with mock.patch.object(ka._Audit, "judge", spy):
            rows = ka.audit({}, placed, [], [t for t, _ in parts], s)
        out = {}
        for name, rid, ok in calls:
            out[(name, rid)] = out.get((name, rid), True) and ok
        for r in rows:
            if r["rule"] == "O-RAMP" and r["value"] != "not applicable":
                out[(r["part"], "O-RAMP")] = r["status"] == "PASS"
        return out

    def parity(self, kinds, material, rotations):
        """{rule id: {True, False} seen} of the comparisons made, for one build per rotation"""
        s = settings(material, **self.BOX)
        seen = {}
        for name in rotations:
            B = RS[name]
            parts, panels = [], {}
            for kind in kinds:
                base = kind_part(kind)
                t = template(f"{kind}_{name}", base.mesh, B)
                t.info = base.info
                ctx = rp.context(t, B, s, full=True)
                parts.append((t, ctx.turns.P0))
                panels[t.name] = rows_by_id(rp.panel(t, B, s, full=True))
            audit = self.audit_judged(parts, s)
            for t, _ in parts:
                judged = {rid for (n, rid) in audit if n == t.name}
                self.assertEqual(set(panels[t.name]), judged, f"{t.name} {material}: the same rules apply")
                for rid in sorted(judged - {"O-HEIGHT"}):
                    green = panels[t.name][rid]["status"] == "green"
                    self.assertEqual(green, audit[(t.name, rid)],
                                     f"{t.name} {material} {rid}: panel {panels[t.name][rid]['status']} "
                                     f"({panels[t.name][rid]['value_text']}), audit PASS {audit[(t.name, rid)]}")
                    seen.setdefault(rid, []).append(green)
        return seen

    def test_green_iff_audit_pass(self):
        seen = self.parity(self.KINDS, "PA12W", list(RS))
        self.assertGreater(sum(len(v) for v in seen.values()), 150)

    def test_green_iff_audit_pass_other_parts_and_materials(self):
        """the rules the first four parts do not have (O-RIBS, O-HOLLOW, O-DENSE) and the material rule of TPU and
        PA12FR, each compared on its green and on its other side"""
        both = {}
        for material in ("TPU", "PA12FR", "PA12S"):
            seen = self.parity(self.MORE_KINDS, material, ("I", "Rx180", "Rxz45_20"))
            self.assertGreater(sum(len(v) for v in seen.values()), 100, material)
            if material == "PA12S":
                self.assertIn("O-TIGER", seen)
                self.assertNotIn("O-MATSURF", seen)
            else:
                self.assertEqual(set(seen["O-MATSURF"]), {True, False}, f"{material}: O-MATSURF green and not green")
            for rid, v in seen.items():
                both.setdefault(rid, set()).update(v)
        for rid in ("O-RIBS", "O-HOLLOW", "O-DENSE", "O-SMALL", "O-THINWALL", "O-HOLES"):
            self.assertEqual(both.get(rid), {True, False}, f"{rid}: compared green and not green")


# ============================================================================ highlights
FEATURE_RULES = ("O-XSEC", "O-HEIGHT", "O-RAMP", "O-WARP", "O-LONG", "O-LONGY", "O-HOLES", "O-SMALL", "O-RIBS",
                 "O-HOLLOW", "O-DENSE")
TERM_RULES = {"O-STAIR": "stair", "O-CAPIL": "top", "O-FIRST": "first", "O-LAST": "last", "O-BLEED": "bleed"}
KIND = {"O-STAIR": "mask", "O-XSEC": "part",
        "O-WARP": "axis", "O-LONG": "axis", "O-LONGY": "axis", "O-RIBS": "axis", "O-DENSE": "axis"}


class HighlightTest(unittest.TestCase):
    CASES = [("plate", "TPU", np.eye(3)), ("plate", "PA12W", rot("x", 30.0)), ("rod_long", "PA12W", rot("x", 30.0)),
             ("bracket", "PA12", rot("y", 20.0)), ("hollow_box", "PA12FR", np.eye(3)),
             ("ribbed_panel", "PA12", rot("x", 180.0)), ("thinwall_box", "PA12", rot("x", 10.0)),
             ("dense_block", "PA12", rot("xy", 30.0, 20.0)), ("pins_block", "PA12S", np.eye(3))]

    def test_kinds_bits_and_lengths(self):
        """every applicable rule's highlight carries bits (base64 packbits, little bit order) of the face count; the
        rules about a feature (plate faces, long sides, ...) always select faces, the rules about a condition select
        faces whenever their value is above 0 (O-STAIR ... O-BLEED: the faces their terms count; a term rounded to
        0.000 may still have a sliver) or exactly the issue mask's faces (mask kinds)"""
        for kind, material, R in self.CASES:
            t = kind_part(kind)
            out = rp.panel(t, R, settings(material), full=True)
            n = out["faces"]
            self.assertEqual(n, len(t.mesh.faces))
            mask = np.frombuffer(base64.b64decode(out["mask"]), "<u2")
            self.assertEqual(len(mask), n)
            for r in out["rules"]:
                hl = r["highlight"]
                self.assertEqual(hl["kind"], KIND.get(r["id"], "faces"), (kind, r["id"]))
                raw = base64.b64decode(hl["bits"])
                self.assertEqual(len(raw), (n + 7) // 8, (kind, r["id"]))
                sel = rp.bits_decode(hl["bits"], n)
                self.assertEqual(int(sel.sum()), hl["n"], (kind, r["id"]))
                if r["id"] in FEATURE_RULES:
                    self.assertGreater(hl["n"], 0, f"{kind} {r['id']}: a feature rule always shows faces")
                elif r["id"] in TERM_RULES:
                    if r["value"] > 0:
                        self.assertGreater(hl["n"], 0, f"{kind} {r['id']} {r['value']}")
                    if r["id"] != "O-STAIR":             # the share of the selected faces, weighted as the term
                        ctx = rp.context(t, R, settings(material))
                        w = np.clip((ctx.th_up - ctx.ang) / (ctx.th_up - 2.0), 0.0, 1.0)
                        self.assertAlmostEqual(float((t.mesh.area_faces * w)[sel].sum() / t.mesh.area), r["value"],
                                               delta=6e-4, msg=f"{kind} {r['id']}")
                elif r["id"] == "O-THINWALL":            # the thin regions the measure counts, of all thin regions
                    thin = np.asarray(t.info["_thin_faces"], int)
                    a = t.mesh.area_faces
                    self.assertAlmostEqual(float(a[sel].sum() / a[thin].sum()), r["value"], places=3, msg=kind)
                    self.assertTrue(np.all(np.isin(np.flatnonzero(sel), thin)), kind)
                if hl["kind"] == "mask":
                    bit = ((mask >> rb.ISSUE_BIT[hl["key"]]) & 1).astype(bool)
                    np.testing.assert_array_equal(sel, bit, err_msg=f"{kind} {r['id']}")
                elif r["id"] in ("O-TIGER", "O-MATSURF"):
                    if r["value"] > 0.0005:
                        self.assertGreater(hl["n"], 0, f"{kind} {r['id']}")
                    elif material != "PA12FR":           # PA12FR: a face near the stair limit counts next to nothing
                        self.assertEqual(hl["n"], 0, f"{kind} {r['id']}")
                if hl["kind"] == "axis":
                    self.assertAlmostEqual(float(np.linalg.norm(hl["axis"])), 1.0, places=5)
                    self.assertTrue(hl["label"])
                self.assertEqual(hl.get("xray"), True if r["id"] == "O-HOLLOW" else None, (kind, r["id"]))

    def test_a_rule_that_is_not_green_shows_faces(self):
        """no red or yellow row comes with an empty highlight: PA12FR's material rule on a flat top tilted 12 deg
        (its measure counts up to the stair limit), fine details standing high without facing up (O-SMALL), a hole
        12 deg off vertical (O-HOLES is yellow from 10 deg, the issue map flags holes from 15). A highlight without
        faces belongs to a green row and says so."""
        cases = self.CASES + [("plate", "PA12FR", rot("y", 12.0)), ("bracket", "PA12FR", rot("y", 12.0)),
                              ("pins_block", "PA12", np.eye(3)), ("relief_emboss", "PA12", np.eye(3)),
                              ("tube", "PA12", rot("y", 12.0)), ("thinwall_box", "PA12FR", rot("y", 5.0)),
                              ("plate", "PA12", rot("x", 90.0)), ("mushroom", "TPU", rot("x", 180.0))]
        shown = set()
        for kind, material, R in cases:
            out = rp.panel(kind_part(kind), R, settings(material), full=True)
            for r in out["rules"]:
                hl = r["highlight"]
                if r["status"] != "green":
                    self.assertGreater(hl["n"], 0, f"{kind} {material} {r['id']} is {r['status']}: {r['value_text']}")
                    shown.add(r["id"])
                if hl["n"]:
                    self.assertNotIn("note", hl, (kind, r["id"]))
                else:
                    self.assertEqual(hl["note"], rp.NO_FACES, (kind, r["id"]))
        self.assertTrue({"O-MATSURF", "O-SMALL", "O-HOLES"} <= shown)
        # a plate that counts as a thin wall (thin-wall limit above its thickness), standing on its edge: O-THINWALL
        # is red for its two big faces, which the issue map's thinwall bit leaves out
        s5 = settings(thin_wall_mm=5.0)
        thin_plate = pc.Template(name="thin_plate", source="thin_plate.stl", mesh=kind_part("plate").mesh, qty=1,
                                 uid="thin_plate", rules={"orientation": "upright"})
        pc.analyze(thin_plate, s5)
        row = rows_by_id(rp.panel(thin_plate, rot("x", 90.0), s5, full=True))["O-THINWALL"]
        self.assertEqual(row["status"], "red")
        sel = rp.bits_decode(row["highlight"]["bits"], len(thin_plate.mesh.faces))
        self.assertGreater(float(thin_plate.mesh.area_faces[sel].sum() / thin_plate.mesh.area), 0.8, "the big faces")
        tube = rows_by_id(rp.panel(kind_part("tube"), rot("y", 12.0), settings(), full=True))["O-HOLES"]
        self.assertEqual((tube["status"], tube["highlight"]["kind"]), ("yellow", "faces"))

    def test_holes_and_thin_regions_show_at_any_tilt(self):
        """O-HOLES paints the hole and cylinder faces and O-SMALL the thin regions, green or not"""
        t = kind_part("tube")
        patches = np.zeros(len(t.mesh.faces), bool)
        for _, f, _ in rb.cylinder_patches(t):
            patches[f] = True
        self.assertTrue(patches.any())
        for R in (np.eye(3), rot("x", 12.0), rot("x", 90.0)):
            np.testing.assert_array_equal(rp.rule_faces(t, R, "O-HOLES", settings=settings()), patches)
        pins = kind_part("pins_block")
        thin = np.zeros(len(pins.mesh.faces), bool)
        thin[np.asarray(pins.info["_thin_faces"], int)] = True
        for R in (np.eye(3), rot("x", 180.0)):
            np.testing.assert_array_equal(rp.rule_faces(pins, R, "O-SMALL", settings=settings()), thin)

    def test_ends_show_the_faces_inside_the_band(self):
        """O-RAMP and O-HEIGHT paint the faces lying in the first / last band (lowest / highest millimetre), not every
        face that reaches into it: a tube standing upright shows its two end rings, not its walls (their triangles
        span the whole height). An end on a corner has no face inside the band and shows the faces that reach it."""
        t = kind_part("tube")
        ctx = rp.context(t, np.eye(3), settings())
        lo, hi = ctx.zf
        a = t.mesh.area_faces
        for rid, band in (("O-RAMP", ctx.band), ("O-HEIGHT", 1.0)):
            sel = rp.rule_faces(t, np.eye(3), rid, ctx)
            self.assertTrue(sel.any(), rid)
            self.assertTrue(np.all((hi[sel] <= ctx.zmin + band) | (lo[sel] >= ctx.zmax - band)), rid)
            self.assertLess(float(a[sel].sum() / a.sum()), 0.25, f"{rid}: the end rings only")
            self.assertTrue(np.any(hi[sel] <= ctx.zmin + band) and np.any(lo[sel] >= ctx.zmax - band), "both ends")
        box = template("corner_box", trimesh.creation.box((60.0, 40.0, 50.0)))
        R = rot("xy", 30.0, 20.0)
        ctx = rp.context(box, R, settings())
        lo, hi = ctx.zf
        for rid, band in (("O-RAMP", ctx.band), ("O-HEIGHT", 1.0)):
            sel = rp.rule_faces(box, R, rid, ctx)
            self.assertTrue(np.any(sel & (lo <= ctx.zmin + band)) and np.any(sel & (hi >= ctx.zmax - band)), rid)
            self.assertTrue(np.all((lo[sel] <= ctx.zmin + band) | (hi[sel] >= ctx.zmax - band)), rid)
            self.assertLess(int(sel.sum()), len(sel), f"{rid}: the faces at the two corners, not the whole box")

    def test_axis_rules_paint_the_faces_of_their_axis(self):
        t = kind_part("rod_long")
        out = rows_by_id(rp.panel(t, rot("y", 90.0), settings(), full=True))
        sel = rp.bits_decode(out["O-LONG"]["highlight"]["bits"], len(t.mesh.faces))
        la = np.asarray(t.info["_long_axis"])
        self.assertTrue(np.all(np.abs(t.mesh.face_normals[sel] @ la) < math.sin(math.radians(10.0))))
        self.assertGreater(float(t.mesh.area_faces[sel].sum() / t.mesh.area), 0.8, "the lateral surface")
        np.testing.assert_allclose(np.abs(out["O-LONG"]["highlight"]["axis"]), np.abs(la), atol=1e-6)

    def test_part_frame_selections_do_not_depend_on_R(self):
        for kind in ("plate", "rod_long", "ribbed_panel", "hollow_box"):
            t = kind_part(kind)
            for rid in rp.PART_FRAME:
                ok, _ = rp.CHECK_BY_ID[rid].applies(t, settings())
                if not ok or rid == "O-DENSE":
                    continue
                a = rp.rule_faces(t, np.eye(3), rid, settings=settings())
                b = rp.rule_faces(t, rot("xz", 50.0, 10.0), rid, settings=settings())
                np.testing.assert_array_equal(a, b, err_msg=f"{kind} {rid}")
                self.assertTrue(a.any(), (kind, rid))

    def test_inner_shells(self):
        t = kind_part("hollow_box")
        sel = rp.rule_faces(t, np.eye(3), "O-HOLLOW", settings=settings())
        inner = t.mesh.split(only_watertight=False)
        n_inner = sum(len(b.faces) for b in inner if b.is_watertight and b.volume < 0)
        self.assertEqual(int(sel.sum()), n_inner)

    def test_matsurf_faces_per_material(self):
        t = kind_part("plate")
        nz = t.mesh.face_normals[:, 2]
        for material, want in (("TPU", np.abs(nz) > 0.99), ("PA12W", nz < -0.99), ("PA12FR", nz > 0.99),
                               ("PA12", np.zeros(len(nz), bool))):
            ctx = rp.context(t, np.eye(3), settings(material))
            np.testing.assert_array_equal(rp.matsurf_faces(ctx), want, err_msg=material)
            if material != "PA12":
                np.testing.assert_array_equal(rp.rule_faces(t, np.eye(3), "O-MATSURF", ctx), want, err_msg=material)

    def test_tiger_faces_at_R_and_at_the_first_turn(self):
        """rule_faces judges in R itself (a placed copy's pose, for the reports); the panel shows O-TIGER where it
        judges it, at the packer's first turn: a small PA12W plate standing with its big faces towards +-Y has tiger
        faces in R, and the packer's first turn (same footprint, less tiger) turns them towards X, so only its two
        small end faces (4.5 % of the surface) face +-Y there"""
        t = kind_part("plate")
        R = rot("x", 90.0)
        s = settings("PA12W")
        at_R = rp.rule_faces(t, R, "O-TIGER", settings=s)
        self.assertGreater(float(t.mesh.area_faces[at_R].sum() / t.mesh.area), 0.8)
        row = rows_by_id(rp.panel(t, R, s, full=True))["O-TIGER"]
        self.assertEqual(row["status"], "green")
        at_P0 = rp.bits_decode(row["highlight"]["bits"], len(t.mesh.faces))
        self.assertTrue(at_P0.any())
        self.assertFalse((at_P0 & at_R).any(), "the big faces no longer face +-Y")
        self.assertAlmostEqual(float(t.mesh.area_faces[at_P0].sum() / t.mesh.area), row["value"], places=3)
        self.assertLess(row["value"], 0.05)

    def test_no_negative_zero(self):
        out = rp.panel(kind_part("rod_long"), np.eye(3), settings(), full=True)
        self.assertNotIn("-0.0,", json.dumps(out["rules"]))

    def test_bits_round_trip(self):
        rng = np.random.default_rng(3)
        for n in (1, 7, 8, 9, 1000, 28813):
            sel = rng.random(n) < 0.3
            np.testing.assert_array_equal(rp.bits_decode(rp.bits_b64(sel), n), sel)


# ============================================================================ turns about Z and the box
class TurnsTest(unittest.TestCase):
    PARTS = ("plate", "rod_long", "bracket", "flat_panel", "strip_panel")
    # the last two: headings whose own turn angle comes out a hair below 0 in v7_order (it then sorts as 360)
    ROTS = (np.eye(3), rot("x", 27.0), rot("xz", 35.0, 17.0), rot("yx", 90.0, 33.0), rot("zyx", 12.0, 40.0, -20.0),
            rot("z", 30.0), rot("x", 90.0) @ rot("z", 30.0))

    def test_fits_any(self):
        """a 500 mm bar standing upright fits the default box in no turn about Z (and says by how much); a 250 mm
        bar does"""
        bar = template("bar500", trimesh.creation.box((20.0, 20.0, 500.0)))
        f = rp.fits_any(bar, np.eye(3), settings())
        self.assertFalse(f["any_turn"])
        self.assertEqual(f["room_mm"], [360.0, 264.0, 360.0])
        self.assertAlmostEqual(f["need_mm"][2], 500.0, places=1)
        self.assertIn("500 > 360 mm", f["text"])
        self.assertFalse(rp.panel(bar, np.eye(3), settings(), full=False)["fits"]["any_turn"])
        short = template("bar250", trimesh.creation.box((20.0, 20.0, 250.0)))
        g = rp.fits_any(short, np.eye(3), settings())
        self.assertTrue(g["any_turn"])
        self.assertEqual(g["text"], "")
        # lying, a 330 mm bar fits only turned off the box axes
        lying = template("bar330", trimesh.creation.box((330.0, 20.0, 20.0)))
        h = rp.fits_any(lying, np.eye(3), settings(box=(300.0, 300.0, 380.0)))
        self.assertTrue(h["any_turn"])
        self.assertNotIn(h["best_turn_deg"] % 90.0, (0.0,))

    def test_tight_fit(self):
        """the packer's voxel grid needs up to a few millimetres more than its own millimetre test (any_turn): a part
        that passes only that test is 'tight' and the text warns. The numbers are a 250 mm bar tilted 30 deg, 142.3 mm
        tall, which the packer left unplaced with 0.3, 1 and 2 mm of spare height and placed with 3 mm (packed in
        the review of this module, pitch 2.53 mm)"""
        bar = template("bar250_tilted", trimesh.creation.box((250.0, 20.0, 20.0)))
        B = rot("y", -30.0)
        need_z = rp.fits_any(bar, B, settings())["need_mm"][2]
        self.assertAlmostEqual(need_z, 142.3, places=1)
        for spare, tight in ((0.3, True), (1.0, True), (2.0, True), (3.0, False), (5.0, False)):
            f = rp.fits_any(bar, B, settings(box=(380.0, 284.0, need_z + 20.0 + spare)))
            self.assertTrue(f["any_turn"], spare)
            self.assertEqual(f["tight"], tight, spare)
            self.assertEqual("may leave it unplaced" in f["text"], tight, spare)
        block = template("block50", trimesh.creation.box((60.0, 40.0, 50.0)))
        self.assertTrue(rp.fits_any(block, np.eye(3), settings(box=(380.0, 284.0, 70.3)))["tight"])
        self.assertFalse(rp.fits_any(block, np.eye(3), settings(box=(380.0, 284.0, 71.0)))["tight"])
        roomy = rp.fits_any(block, np.eye(3), settings())
        self.assertEqual((roomy["any_turn"], roomy["tight"], roomy["text"]), (True, False, ""))
        unfit = rp.fits_any(template("bar500_up", trimesh.creation.box((20.0, 20.0, 500.0))), np.eye(3), settings())
        self.assertEqual((unfit["any_turn"], unfit["tight"]), (False, False))
        self.assertIn("tight", rp.panel(block, np.eye(3), settings(), full=False)["fits"])

    def test_best_turn_is_an_angle_below_360(self):
        """the operator's own heading is turn 0, never 360 (rounding noise can put its angle a hair below 0)"""
        for b in (0.0, 30.0, 70.0):
            R = rot("z", b)
            self.assertTrue(0.0 <= rp._turn_deg(R, R) < 1e-6, (b, rp._turn_deg(R, R), rp._turn_raw(R, R)))
        t = kind_part("plate")
        for b in np.arange(0.0, 90.0, 7.5):
            for R in (rot("z", b), rot("x", 90.0) @ rot("z", b)):
                turn = rp.fits_any(t, R, settings())["best_turn_deg"]
                self.assertTrue(0.0 <= turn < 360.0, (b, turn))

    def test_fast_turns_and_order_match_the_engine(self):
        """while dragging the panel builds the turn set from the outline points and orders it in closed form; the set
        is v7_turns' and the first pose is v7_order's, for every part, tilt and material"""
        for kind in self.PARTS:
            t = kind_part(kind)
            for R in self.ROTS:
                for material in ("PA12", "PA12W"):
                    s = settings(material)
                    fast, full = rp.context(t, R, s, full=False), rp.context(t, R, s, full=True)
                    a, b = fast.turns, full.turns
                    self.assertEqual(len(a.poses), len(b.poses), kind)
                    for P, X in zip(a.poses, b.poses):
                        np.testing.assert_allclose(P, X, atol=1e-9, err_msg=kind)
                    np.testing.assert_allclose(a.P0, b.P0, atol=1e-9, err_msg=f"{kind} {material}")
                    np.testing.assert_allclose(b.P0, rb.v7_order(t, rb.v7_turns(t, full.R, s.orient_level),
                                                                 full.prio, B=full.R)[0], atol=1e-12)
                    self.assertEqual(a.fit, b.fit)

    def test_spin_terms_equal_hp_penalty(self):
        for kind in self.PARTS:
            t = kind_part(kind)
            for material in ("PA12", "PA12S"):
                s = settings(material)
                ctx = rp.context(t, rot("xz", 35.0, 17.0), s)
                for P in ctx.turns.poses:
                    terms = rb.hp_penalty(t, P, dict(ctx.prio, ramp=0.0))[1]
                    got = rp.spin_terms(ctx, P)
                    for k in ("longy", "tiger", "warp"):
                        self.assertAlmostEqual(got[k], terms[k], places=9, msg=f"{kind} {material} {k}")


# ============================================================================ full=0 and speed
class FullTest(unittest.TestCase):
    def test_full0_leaves_out_the_slow_parts(self):
        t = kind_part("bracket")
        out0 = rp.panel(t, rot("y", 20.0), settings(), full=False)
        out1 = rp.panel(t, rot("y", 20.0), settings(), full=True)
        self.assertFalse(out0["full"])
        self.assertNotIn("mask", out0)
        self.assertNotIn("issues", out0)
        r0, r1 = rows_by_id(out0), rows_by_id(out1)
        self.assertTrue(r0["O-XSEC"]["pending"])
        self.assertIsNone(r0["O-XSEC"]["status"])
        self.assertIsNone(r0["O-XSEC"]["value"])
        self.assertEqual(r0["O-XSEC"]["value_text"], rp.PENDING_TEXT)
        self.assertEqual(out0["counts"]["pending"], 1)
        self.assertFalse(r1["O-XSEC"]["pending"])
        self.assertIsNotNone(r1["O-XSEC"]["value"])
        for r in out0["rules"]:
            self.assertNotIn("bits", r["highlight"], r["id"])
        for r in out1["rules"]:
            self.assertIn("bits", r["highlight"], r["id"])
        self.assertIn("mask", out1)
        self.assertTrue(out1["issues"])
        for rid in set(r0) - {"O-XSEC"}:                 # the rest is judged the same way
            self.assertEqual(r0[rid]["status"], r1[rid]["status"], rid)
            self.assertEqual(r0[rid]["value"], r1[rid]["value"], rid)

    def test_ramp_waits_above_the_face_limit(self):
        t = kind_part("bracket")
        with mock.patch.object(rp, "RAMP_FULL_FACES", 10):
            out0 = rows_by_id(rp.panel(t, np.eye(3), settings(), full=False))
            out1 = rows_by_id(rp.panel(t, np.eye(3), settings(), full=True))
        self.assertTrue(out0["O-RAMP"]["pending"])
        self.assertFalse(out1["O-RAMP"]["pending"])
        self.assertFalse(rows_by_id(rp.panel(t, np.eye(3), settings(), full=False))["O-RAMP"]["pending"])

    def test_speed_while_dragging(self):
        """median <= 30 ms for full=0 on a part of <= 30k faces (the spec's target is 10 ms; generous against load):
        a smooth bar whose every vertex lies on its hull, the worst case for the turns about Z, while it is turned"""
        t = template("capsule", trimesh.creation.capsule(height=180.0, radius=6.0, count=[120, 120]))
        self.assertLessEqual(len(t.mesh.faces), 30_000)
        rp.panel(t, np.eye(3), settings(), full=False)   # the per-template caches
        ts = []
        for k in range(15):
            R = rot("xyz", 27.0 + 2 * k, -15.0 + k, 3.0 * k)
            t0 = time.perf_counter()
            rp.panel(t, R, settings(), full=False)
            ts.append(1000.0 * (time.perf_counter() - t0))
        self.assertLessEqual(float(np.median(ts)), 30.0, f"median {np.median(ts):.1f} ms")


# ============================================================================ surface quality per side
class SurfaceSidesTest(unittest.TestCase):
    def sides(self, t, material, R=np.eye(3)):
        return {d["side"]: d for d in rp.surface_sides(t, R, settings(material))}

    def test_tpu_plate_has_a_material_headline_pa12_none(self):
        t = kind_part("plate")
        tpu = self.sides(t, "TPU")
        for side in ("+Z", "−Z"):
            self.assertEqual(tpu[side]["headline"], "material", side)
            self.assertIn("(TPU)", tpu[side]["text"])
            self.assertIn("FAM-TPU", tpu[side]["sources"][0])
        pa12 = self.sides(t, "PA12")
        for d in pa12.values():
            self.assertNotIn("material", d["grades"], d["side"])
        self.assertEqual(pa12["+Z"]["headline"], "flat_top")

    def test_pa12w_down_facing_flat_face_graded(self):
        t = kind_part("plate")
        w = self.sides(t, "PA12W")
        self.assertEqual(w["−Z"]["headline"], "material")
        self.assertEqual(w["−Z"]["facing"], "down")
        self.assertIn("PA12W", w["−Z"]["text"])
        self.assertNotEqual(w["+Z"]["headline"], "material")
        g = rp.face_grades(t, np.eye(3), settings("PA12W"))
        down_flat = t.mesh.face_normals[:, 2] < -0.99
        self.assertTrue(np.all(g[down_flat] == rp.GRADE_INDEX["material"]))

    def test_pa12fr_top_at_the_stair_limit_is_no_material_face(self):
        """PA12FR's material faces are the up-facing ones flatter than the stair limit. A flat top tilted exactly to
        the limit counts nothing in the measure: it is no material face and gets no material grade, whatever the
        rounding of R. A degree flatter it shows in the panel and is graded steps first; lying flat it is the side's
        material headline."""
        t = kind_part("plate")
        s = settings("PA12FR")
        th = rp.context(t, np.eye(3), s).th_up
        for R in (rot("x", th), rot("x", -th), rot("y", th), rot("zx", 30.0, th), np.round(rot("x", th), 6)):
            for d in rp.surface_sides(t, R, s):
                self.assertNotIn("material", d["grades"], d["side"])
            row = rows_by_id(rp.panel(t, R, s, full=True))["O-MATSURF"]
            self.assertEqual((row["status"], row["value"], row["highlight"]["n"], row["highlight"].get("note")),
                             ("green", 0.0, 0, rp.NO_FACES))
        near = rot("x", th - 1.0)
        top = self.sides(t, "PA12FR", near)["+Z"]
        self.assertEqual(top["headline"], "steps")
        self.assertNotIn("material", top["grades"])
        self.assertGreater(rows_by_id(rp.panel(t, near, s, full=True))["O-MATSURF"]["highlight"]["n"], 0)
        flat = self.sides(t, "PA12FR")
        self.assertEqual(flat["+Z"]["headline"], "material")
        self.assertNotIn("material", flat["−Z"]["grades"])

    def test_context_of_another_R_is_not_reused(self):
        t = kind_part("plate")
        ctx = rp.context(t, np.eye(3), settings("PA12W"))
        a = rp.face_grades(t, rot("x", 180.0), ctx=ctx)
        b = rp.face_grades(t, rot("x", 180.0), settings("PA12W"))
        np.testing.assert_array_equal(a, b)
        self.assertEqual({d["side"]: d["facing"] for d in rp.surface_sides(t, rot("x", 180.0), ctx=ctx)}["+Z"], "down")
        f = rp.fits_any(t, rot("x", 90.0), ctx=ctx)
        self.assertAlmostEqual(f["need_mm"][2], 60.0, places=1)

    def test_material_grade_uses_the_panel_highlight(self):
        t = kind_part("hollow_box")
        for material in ("TPU", "PA12W", "PA12FR"):
            ctx = rp.context(t, rot("x", 3.0), settings(material))
            g = rp.face_grades(t, ctx.R, ctx.s, ctx)
            sel = rp.rule_faces(t, ctx.R, "O-MATSURF", ctx)
            above = np.isin(g, [rp.GRADE_INDEX[k] for k in ("rough", "porosity", "steps")])
            np.testing.assert_array_equal(g == rp.GRADE_INDEX["material"], sel & ~above, err_msg=material)

    def test_sides_fields_and_tilt(self):
        """a plate tilted 27 deg: +Z up and -Z down, 27 deg from horizontal; shares add up; every side has a headline
        covering 10 % of it"""
        t = kind_part("plate")
        out = rp.surface_sides(t, rot("x", 27.0), settings())
        sides = {d["side"]: d for d in out}
        self.assertEqual(list(sides), [s for s in ("+Z", "−Z", "+X", "−X", "+Y", "−Y") if s in sides])
        self.assertEqual((sides["+Z"]["facing"], sides["−Z"]["facing"]), ("up", "down"))
        self.assertAlmostEqual(sides["+Z"]["angle_deg"], 27.0, places=1)
        self.assertAlmostEqual(sum(d["area_share"] for d in out), 1.0, places=3)
        self.assertEqual(sides["−Z"]["headline"], "smooth")
        self.assertEqual(sides["−Z"]["sources"], ["HP56 p24"])
        for d in out:
            self.assertAlmostEqual(sum(d["grades"].values()), 1.0, places=3)
            self.assertGreaterEqual(d["grades"][d["headline"]], rp.HEADLINE_SHARE)
            self.assertTrue(d["text"].startswith(d["icon"]))
        json.dumps(out)

    def test_bad_grades_take_precedence(self):
        """a ribbed panel upside down: its big flat face is a flat overhang above the ribs (rough), the ribs' ends a
        flat top"""
        t = kind_part("ribbed_panel")
        sides = self.sides(t, "PA12", rot("x", 180.0))
        self.assertEqual(sides["+Z"]["headline"], "rough")
        self.assertEqual(sides["+Z"]["severity"], "bad")
        self.assertIn("O-BLEED", sides["+Z"]["sources"][0])


# ============================================================================ RULES.md section
class RulesDocTest(unittest.TestCase):
    def test_rule_panel_limits_section(self):
        spec = importlib.util.spec_from_file_location("gen_rules_md", REPO / "docs" / "gen_rules_md.py")
        gen = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gen)
        before = (REPO / "RULES.md").stat().st_mtime_ns
        text = gen.build()
        self.assertEqual((REPO / "RULES.md").stat().st_mtime_ns, before, "build() writes nothing")
        sec = text[text.index("## Rule panel limits"):text.index("## Conflicts")]
        for c in rp.CHECKS:
            self.assertIn(f"| {c.id} |", sec)
        self.assertIn("knapsack defaults (PB)", sec)
        self.assertIn("### Expected surface quality per side", sec)
        for g in rp.GRADES:
            self.assertIn(g["key"], sec)
        self.assertNotIn("/nz/", sec, "a bar in a table cell is written as a slash: no |nz| in the texts")
        height = next(line for line in sec.splitlines() if line.startswith("| O-HEIGHT |"))
        self.assertIn("Not the audit's PASS", height)
        for line in sec.splitlines():                    # the tables keep their column counts
            if line.startswith("| O-"):
                self.assertEqual(line.count("|"), 9, line)


if __name__ == "__main__":
    unittest.main()
