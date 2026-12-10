"""privacy of the consumer reports (knapsack 7, knapsack_report_consumer): a layout built directly (no packing) from
invented file names - Anna's knob inside Ben's cup (a nesting pair across consumers), Chloé's clip 2.1 mm from Ben's
cup (a gap pair across consumers below the 3 mm floor), a spacer without a consumer and a near-miss file whose name
holds a person's name - exported as one PDF per consumer. Checked: the zip's entries; in every report, none of the
other consumers' names, raw names, name keys, order numbers, volume numbers, file names or part names, and no
near-miss hint, in the guard's collected text, in pdftotext's text and in the PDF metadata; no build-wide facts; the
views render the consumer's own copies only; and the guard catches a foreign name injected into an issue text, a
legend label or a tick label, and a section that raises with a foreign name in its message.

    python -m unittest discover -s test -p "test_privacy.py"        (about a minute)
"""
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import fcl
import numpy as np
import trimesh
from scipy.spatial.transform import Rotation

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_v7 as v7  # noqa: E402

PDFTOTEXT, PDFINFO = shutil.which("pdftotext"), shutil.which("pdfinfo")
BUILD = "build_20261210_1432"
KNOB = "pa12_hp-Anna_Muster-100001_O1-knob.stl"
CUP = "pa12_hp-Ben_Beispiel-100002_O1-cover-plate.stl"
CLIP = "pa12_hp-Chloé_Exemple-100003_O2-hinge-clip.stl"
SPACER = "spacer.stl"
NEAR = "pa12_hp-Dora_Probe-bracket.stl"
ANNA, BEN, CHLOE = "anna muster|100001", "ben beispiel|100002", "chloé exemple|100003"
# per consumer: the strings no other consumer's report may show
PERSONAL = {
    ANNA: ["Anna Muster", "Anna_Muster", "anna muster", "100001", "100001_O1", KNOB, Path(KNOB).stem, "knob"],
    BEN: ["Ben Beispiel", "Ben_Beispiel", "ben beispiel", "100002", "100002_O1", CUP, Path(CUP).stem, "cover-plate"],
    CHLOE: ["Chloé Exemple", "Chloé_Exemple", "Chloe Exemple", "chloé exemple", "100003", "100003_O2",
            CLIP, Path(CLIP).stem, "hinge-clip"],
}
NEAR_STRINGS = ["Dora Probe", "Dora_Probe", NEAR, Path(NEAR).stem]
BUILD_WIDE = ["Build height", "build height", "used height", "Used height", "Density", "density", "Consumers",
              "copies in the build", "in this build:", "Objective"]


def rx(deg):
    return Rotation.from_euler("x", deg, degrees=True).as_matrix()


def template(source, mesh, B=None, qty=1):
    name = Path(source).stem
    t = pc.Template(name=name, source=source, mesh=mesh, qty=qty, uid=name,
                    rules=v7.coerce_rules(dict(orientation="auto", R=None if B is None else np.asarray(B).tolist())))
    pc.analyze(t)
    return t


def place(t, R, centre, copy=1):
    """a placement of t in pose R with its bounding-box centre at centre (as test_v7_summary builds them)"""
    R = np.asarray(R, float)
    V = np.asarray(t.mesh.vertices, float) @ R.T
    tr = np.asarray(centre, float) - (V.min(0) + V.max(0)) / 2.0
    if t.bvh is None:
        t.bvh = pc.make_bvh(t.mesh)
    obj = fcl.CollisionObject(t.bvh, fcl.Transform(R, tr))
    return pc.Placement(t, copy, R, tr, float("inf"), obj, 0, V.min(0) + tr, V.max(0) + tr, 5.0)


def layout(unplaced_clip=True):
    """(summary, placed, unplaced, templates, settings, meta) of the invented build: Ben's cup (an open box) on its
    side with its opening towards -Y, Anna's knob (tilted 27 deg by the operator) inside it, Chloé's clips (one 2.1 mm
    from the cup's outer wall), two spacers without a consumer, the near-miss bracket; one clip copy not placed. The
    nesting rows come from the engine's final check, the summary keys from knapsack_v7.enrich_summary."""
    traps = REPO / "test" / "traps"
    cup = template(CUP, trimesh.load(str(traps / "open_box_120x120x70.stl"), force="mesh"))
    knob = template(KNOB, trimesh.creation.box((15.0, 15.0, 10.0)), B=rx(27.0))
    clip = template(CLIP, trimesh.creation.box((40.0, 20.0, 4.0)), qty=3 if unplaced_clip else 2)
    spacer = template(SPACER, trimesh.creation.cylinder(radius=8.0, height=12.0), qty=2)
    near = template(NEAR, trimesh.creation.box((30.0, 18.0, 6.0)))
    placed = [place(cup, rx(90.0), (150.0, 115.0, 70.0)), place(knob, rx(27.0), (150.0, 100.0, 70.0)),
              place(clip, np.eye(3), (232.1, 115.0, 20.0), 1), place(clip, np.eye(3), (300.0, 60.0, 20.0), 2),
              place(spacer, np.eye(3), (300.0, 220.0, 25.0), 1), place(spacer, np.eye(3), (330.0, 220.0, 25.0), 2),
              place(near, np.eye(3), (300.0, 150.0, 40.0))]
    nest = pc.nesting_check(placed)
    templates = [cup, knob, clip, spacer, near]
    unplaced = [(clip, 3)] if unplaced_clip else []
    summary = dict(nesting=nest["nested"],
                   nest_check=dict(enabled=True, order=nest["order"], order_ok=nest["order_ok"], removed=[]),
                   templates=[dict(key=t.uid, name=t.name, color="#000000") for t in templates],
                   placed=len(placed), requested=sum(int(t.qty) for t in templates))
    s = v7.pin_settings(pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0))))
    meta = dict(build_id=BUILD, printer="HP Jet Fusion 5600", company="")
    v7.enrich_summary(summary, placed, unplaced, templates, s, meta)
    return summary, placed, unplaced, templates, s, meta


def pdf_text(path):
    return subprocess.run([PDFTOTEXT, str(path), "-"], capture_output=True, text=True).stdout


def pdf_meta(path):
    if PDFINFO:
        return subprocess.run([PDFINFO, str(path)], capture_output=True, text=True).stdout
    raw = Path(path).read_bytes().decode("latin-1")
    return " ".join(re.findall(r"/(?:Title|Author|Subject) \(([^)]*)\)", raw))


def found(text, s):
    """s in text as a whole token, case-insensitive, also with '_' / '-' read as spaces"""
    norm = lambda x: re.sub(r"[_\-\s]+", " ", x.casefold())
    return re.search(r"(?<![^\W_])" + re.escape(norm(s)) + r"(?![^\W_])", norm(text)) is not None


class PrivacyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import knapsack_audit as ka
        import knapsack_report as kr
        import knapsack_report_consumer as krc
        cls.kr, cls.krc = kr, krc
        cls.tmp = Path(tempfile.mkdtemp(prefix="knapsack_privacy_"))
        cls.summary, cls.placed, cls.unplaced, cls.templates, cls.s, cls.meta = layout()
        cls.rows = ka.audit(cls.summary, cls.placed, cls.unplaced, cls.templates, cls.s)
        cls.meshes = {}
        for t in cls.templates:
            cls.meshes[id(t.mesh)] = t.name
        cls.calls = []
        real = kr.render_view

        def spy(items, *a, **k):
            cls.calls.append([id(m) for m, *_ in items])
            return real(items, *a, **k)
        krc.TEST_TEXTS = {}
        kr._THUMBS.clear()                               # every picture rendered (and recorded) in this export
        with mock.patch.object(kr, "render_view", spy):
            cls.res = krc.write_consumer_reports(cls.summary, cls.placed, cls.unplaced, cls.templates, cls.s,
                                                 cls.tmp / "consumers", BUILD, audit=cls.rows, meta=cls.meta,
                                                 zip_path=cls.tmp / "consumers.zip")
        cls.texts = dict(krc.TEST_TEXTS)
        krc.TEST_TEXTS = None

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def export(self, name, **kw):
        return self.krc.write_consumer_reports(self.summary, self.placed, self.unplaced, self.templates, self.s,
                                               self.tmp / name, BUILD, audit=self.rows, meta=self.meta,
                                               zip_path=self.tmp / f"{name}.zip", **kw)

    # ------------------------------------------------------------------ 1. the fixture holds the cross-consumer pairs
    def test_fixture_preconditions(self):
        nest = [(r["copy"], r["host"]) for r in self.summary["nesting"]]
        self.assertIn((Path(KNOB).stem + "_1", Path(CUP).stem + "_1"), nest)
        gap = [r for r in self.rows if r["rule"] in ("C-GAP", "INV-gap") and r["status"] == "FAIL"]
        pairs = {frozenset(p[:2]) for r in gap for p in r.get("pairs") or []}
        self.assertIn(frozenset((Path(CUP).stem + "_1", Path(CLIP).stem + "_1")), pairs)
        d = next(p[2] for r in gap for p in r["pairs"] if set(p[:2]) == {Path(CUP).stem + "_1", Path(CLIP).stem + "_1"})
        self.assertAlmostEqual(d, 2.1, delta=0.05)

    # ------------------------------------------------------------------ 3. the zip
    def test_zip_entries(self):
        want = {f"{BUILD}_Anna_Muster.pdf", f"{BUILD}_Ben_Beispiel.pdf", f"{BUILD}_Chloe_Exemple.pdf",
                f"{BUILD}_unassigned.pdf"}
        with zipfile.ZipFile(self.res["zip"]) as z:
            self.assertEqual(set(z.namelist()), want)
        self.assertEqual(self.res["skipped"], [])
        self.assertEqual({Path(f["path"]).name for f in self.res["files"]}, want)

    # ------------------------------------------------------------------ 4. no other consumer's data, three ways
    def reports(self):
        return {f["key"]: Path(f["path"]) for f in self.res["files"]}

    def forbidden(self, key):
        out = [s for k, v in PERSONAL.items() if k != key for s in v]
        return out + ["Dora Probe"] + (NEAR_STRINGS if key is None else [])

    def test_guard_text_has_no_foreign_data(self):
        for key in self.reports():
            pages = self.texts[key]["pages"]
            flat = "\n".join(s for pg in pages for s in pg)
            for s in self.forbidden(key):
                self.assertFalse(found(flat, s), (key, s))
            for s in PERSONAL.get(key, [])[:1]:
                self.assertTrue(found(flat, s), (key, s))      # the consumer's own name is there

    @unittest.skipIf(PDFTOTEXT is None, "pdftotext is not installed")
    def test_pdftotext_has_no_foreign_data(self):
        for key, path in self.reports().items():
            txt = pdf_text(path)
            for s in self.forbidden(key):
                self.assertFalse(found(txt, s), (key, s))

    def test_metadata_has_no_foreign_data(self):
        for key, path in self.reports().items():
            md = pdf_meta(path)
            for s in self.forbidden(key):
                self.assertFalse(found(md, s), (key, s))
            self.assertIn(BUILD, md)
            m = self.texts[key]["metadata"]
            self.assertEqual(m["Subject"], "Consumer report")
            self.assertEqual(m["Keywords"], "")

    # ------------------------------------------------------------------ 5. no build-wide facts
    def test_no_build_wide_labels(self):
        for key in self.reports():
            flat = "\n".join(s for pg in self.texts[key]["pages"] for s in pg)
            for lab in BUILD_WIDE:
                self.assertNotIn(lab, flat, (key, lab))
            self.assertIsNone(re.search(r"(?<![\w.])[ABC]\d{1,3}(?![\w.])", flat), key)   # no 'A3'-style copy labels
            self.assertNotRegex(flat, r"of \d+ in this build")

    # ------------------------------------------------------------------ 6. the views render own copies only
    def test_render_items_are_own(self):
        own_meshes = {}
        for key in self.reports():
            own_meshes[key] = {id(t.mesh) for t in self.templates if self._key(t) == key}
        n_own = {key: sum(1 for p in self.placed if self._key(p.template) == key) for key in self.reports()}
        multi = [c for c in self.calls if len(c) > 1]
        self.assertTrue(multi)
        for c in self.calls:
            owners = {k for k, ms in own_meshes.items() if set(c) <= ms}
            self.assertTrue(owners, f"a render with the meshes of several consumers: {[self.meshes.get(i) for i in c]}")
            if len(c) > 1:
                self.assertTrue(any(len(c) == n_own[k] for k in owners), (len(c), n_own))

    def _key(self, t):
        import knapsack_names as kn
        f = kn.consumer_of(t)
        return f.consumer_key if f.recognised else None

    # ------------------------------------------------------------------ 7. the guard on every text path
    def test_injected_issue_text_is_caught(self):
        krc = self.krc
        tpl = dict(krc.CONSUMER_TEXT)
        tpl["P-NEST"] = "copy {copy} lies in a cavity of Ben Beispiel's part; it comes out along {dir}"
        with mock.patch.dict(krc.CONSUMER_TEXT, tpl):
            res = self.export("inject_issue")
        skipped = {s["key"]: s for s in res["skipped"]}
        self.assertIn(ANNA, skipped)                     # Anna's knob lies in Ben's cup: her report names him
        self.assertEqual(skipped[ANNA]["reason"], krc.SKIP_PRIVACY)
        self.assertFalse((self.tmp / "inject_issue" / f"{BUILD}_Anna_Muster.pdf").exists())
        with zipfile.ZipFile(res["zip"]) as z:
            names = set(z.namelist())
        self.assertNotIn(f"{BUILD}_Anna_Muster.pdf", names)
        self.assertIn(f"{BUILD}_Chloe_Exemple.pdf", names)
        self.assertIn(f"{BUILD}_unassigned.pdf", names)

    def _one(self, key, name):
        return self.krc.write_consumer_report_pdf(self.summary, self.placed, self.unplaced, self.templates, self.s,
                                                  self.tmp / name, key, audit=self.rows, meta=self.meta)

    def test_injected_legend_and_tick_labels_are_caught(self):
        krc = self.krc
        real = krc.page_views

        def with_legend(doc, cj):
            real(doc, cj)
            ax = doc.cur.axes(20, 200, 40, 20)
            ax.plot([0, 1], [0, 1], label="Ben Beispiel")
            ax.legend()

        def with_tick(doc, cj):
            real(doc, cj)
            ax = doc.cur.axes(20, 200, 40, 20)
            ax.set_xticks([0.5])
            ax.set_xticklabels(["100002_O1"])
        for fn, name in ((with_legend, "legend"), (with_tick, "tick")):
            with self.subTest(name), mock.patch.object(krc, "page_views", fn):
                with self.assertRaises(krc.PrivacyError):
                    self._one(CHLOE, f"inject_{name}.pdf")
                self.assertFalse((self.tmp / f"inject_{name}.pdf").exists())

    def test_failing_section_drops_the_consumer(self):
        krc = self.krc
        real = krc.page_issues

        def boom(doc, cj):
            if cj.key == CHLOE:
                raise ValueError(f"something about {Path(CUP).stem}_1 went wrong")
            return real(doc, cj)
        with mock.patch.object(krc, "page_issues", boom):
            res = self.export("boom")
        skipped = {s["key"]: s["reason"] for s in res["skipped"]}
        self.assertEqual(skipped, {CHLOE: krc.SKIP_ERROR})
        self.assertEqual(len(res["files"]), 3)
        self.assertFalse((self.tmp / "boom" / f"{BUILD}_Chloe_Exemple.pdf").exists())
        if PDFTOTEXT:
            for f in res["files"]:
                self.assertNotIn("went wrong", pdf_text(f["path"]))


class GuardTest(unittest.TestCase):
    """the guard and the issue texts without writing a report"""

    @classmethod
    def setUpClass(cls):
        import knapsack_report_consumer as krc
        cls.krc = krc
        cls.summary, cls.placed, cls.unplaced, cls.templates, cls.s, cls.meta = layout()

    def test_own_name_containing_a_foreign_one(self):
        g = self.krc.Guard("anna muster keller|100009", foreign=["Anna Muster", "Anna_Muster", "anna muster", "100777"],
                           own=["Anna Muster-Keller", "Anna_Muster-Keller", "anna muster keller", "100009"])
        self.assertIsNone(g.hit("Anna Muster-Keller · bracket"))
        self.assertIsNone(g.hit("Generated for Anna Muster-Keller only."))
        self.assertIsNotNone(g.hit("a part of Anna Muster"))
        self.assertIsNotNone(g.hit("order 100777"))
        self.assertIsNone(g.hit("Benchmark 1007770"))        # whole tokens only
        g2 = self.krc.Guard(None, foreign=["Jürgen Größe"], own=[])
        self.assertIsNotNone(g2.hit("Juergen_Groesse"))       # ASCII-folded too

    def test_issue_text_reads_structured_fields_only(self):
        krc = self.krc

        class Strict(dict):
            def __getitem__(self, k):
                if k in ("note", "part", "value"):
                    raise AssertionError(f"consumer_issue_text read {k}")
                return dict.__getitem__(self, k)

            def get(self, k, d=None):
                if k in ("note", "part", "value"):
                    raise AssertionError(f"consumer_issue_text read {k}")
                return dict.get(self, k, d)
        knob = Path(KNOB).stem + "_1"
        t = next(p.template for p in self.placed if p.name == knob)
        ctx = dict(label={knob: "1.1"}, part={knob: 1}, template={knob: t}, R={knob: next(p.R for p in self.placed
                                                                                          if p.name == knob)},
                   terms=lambda tt, R: (dict(stair=0.18), {}))
        rows = [Strict(rule="C-GAP", status="FAIL", copies=[knob], pairs=[[knob, "x_1", 2.1, 3.0]], note="Ben_Beispiel",
                       part="Ben_Beispiel", value="Ben_Beispiel"),
                Strict(rule="O-STAIR", status="WARN", copies=[knob], note="n", part="p", value="v"),
                Strict(rule="U-NEW", status="WARN", copies=[knob], note="n", part="p", value="v")]
        out = [i for r in rows for i in krc.consumer_issue_text(r, ctx)]
        self.assertEqual(out[0]["text"], "copy 1.1 is 2.1 mm from another part (minimum 3.0 mm)")
        self.assertEqual((out[0]["gap"], out[0]["need"]), ((knob, 2.1), 3.0))
        self.assertIn("18.0 %", out[1]["text"])
        self.assertTrue(out[2]["text"].startswith("Check: "))
        # every template, filled with the test's values, passes the guard of every consumer
        g = krc.Guard(ANNA, [s for k, v in PERSONAL.items() if k != ANNA for s in v] + ["Dora Probe"],
                      PERSONAL[ANNA])
        vals = dict(copy="1.2", d=2.1, need=3.0, dir="+Z (up)", z=112.0, n=1, req=3, title="Stair-stepping",
                    value="18.0 %", expected="≤ 5 %", fix="Tilt it.")
        for k, tpl in krc.CONSUMER_TEXT.items():
            self.assertIsNone(g.hit(tpl.format(**vals)), k)


if __name__ == "__main__":
    unittest.main()
