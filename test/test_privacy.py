"""privacy of the consumer reports (knapsack 7, knapsack_report_consumer): a layout built directly (no packing) from
invented file names - Anna's knob inside Ben's cup (a nesting pair across consumers), Chloé's clip 2.1 mm from Ben's
cup (a gap pair across consumers below the 3 mm floor), a spacer without a consumer and a near-miss file whose name
holds a person's name - exported as one PDF per consumer. Checked: the zip's entries; in every report, none of the
other consumers' names, raw names, name keys, order numbers, volume numbers, file names or part names, and no
near-miss hint, in the guard's collected text, in pdftotext's text and in the PDF metadata; no build-wide facts; the
views render the consumer's own copies only; and the guard catches a foreign name injected into an issue text, a
legend label or a tick label, a name the word wrap splits over two lines, and a section that raises with a foreign
name in its message. A second export adds files whose names hold a named consumer's name or order number where the
parser does not read it (a file without a consumer called 'Anna Muster - spare knob.stl', Ben's file with Anna's name
in its part name): no report may print them.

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
# files whose names hold a named consumer's name or number where the parser does not read it
PLAIN_NAMED = ["Anna Muster - spare knob.stl", "pa12_hp-spare-Ben_Beispiel.stl", "100003 hinge-clip spare.stl"]
BEN_NAMED = ["pa12_hp-Ben_Beispiel-100002_O1-for Anna Muster.stl", "pa12_hp-Ben_Beispiel-100002_O2-spare 100003_O2.stl"]
BEN_MUSTER = "pa12_hp-Ben_Beispiel-100002_O1-Muster.stl"       # a part called 'Muster' (German: sample)
BUILD_WIDE = ["Build height", "build height", "used height", "Used height", "Density", "density", "Consumers",
              "copies in the build", "Objective"]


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


def layout(unplaced_clip=True, named_files=False):
    """(summary, placed, unplaced, templates, settings, meta) of the invented build: Ben's cup (an open box) on its
    side with its opening towards -Y, Anna's knob (tilted 27 deg by the operator) inside it, Chloé's clips (one 2.1 mm
    from the cup's outer wall), two spacers without a consumer, the near-miss bracket; one clip copy not placed. The
    nesting rows come from the engine's final check, the summary keys from knapsack_v7.enrich_summary. named_files
    adds PLAIN_NAMED, BEN_NAMED and BEN_MUSTER as small blocks in a free corner."""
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
    templates = [cup, knob, clip, spacer, near]
    if named_files:
        for k, src in enumerate(PLAIN_NAMED + BEN_NAMED + [BEN_MUSTER]):
            t = template(src, trimesh.creation.box((14.0, 12.0, 8.0)))
            templates.append(t)
            placed.append(place(t, np.eye(3), (40.0 + 40.0 * (k % 3), 215.0 + 35.0 * (k // 3), 20.0)))
    nest = pc.nesting_check(placed)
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

    def test_name_split_by_the_word_wrap_is_caught(self):
        """the page's word wrap draws each line as its own text: a foreign name split over two lines is still found"""
        krc, kr = self.krc, self.kr
        text = ("copy 1.1 lies in a cavity of a part of the consumer Ben Beispiel; it comes out along +Z (up) after "
                "unpacking")
        ty = kr._Type()
        split = lambda w: any(a.endswith("Ben") and b.startswith("Beispiel")
                              for a, b in zip(ty.wrap(text, w, 7.2), ty.wrap(text, w, 7.2)[1:]))
        width = next((w for w in np.arange(40.0, 120.0, 0.5) if split(w)), None)
        self.assertIsNotNone(width, "no width splits the name")
        self.assertFalse(any("Ben Beispiel" in ln for ln in ty.wrap(text, width, 7.2)))
        real = krc.page_views

        def with_para(doc, cj):
            real(doc, cj)
            p = doc.cur
            p.y = p.para(kr.MX, p.y + 4.0, width, text, 7.2)
        with mock.patch.object(krc, "page_views", with_para):
            with self.assertRaises(krc.PrivacyError) as c:
                self._one(ANNA, "inject_wrap.pdf")
        self.assertEqual(c.exception.string, "ben beispiel")
        self.assertFalse((self.tmp / "inject_wrap.pdf").exists())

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


class NamesInFileNamesTest(unittest.TestCase):
    """file names that hold a named consumer's name or order number where the parser does not read it: the files
    without a consumer 'Anna Muster - spare knob.stl', 'pa12_hp-spare-Ben_Beispiel.stl' and '100003 hinge-clip
    spare.stl', and Ben's own files '...-for Anna Muster.stl' and '...-spare 100003_O2.stl'. No report prints the name
    or number of a consumer it is not for; the parts are shown as 'file 3'."""

    @classmethod
    def setUpClass(cls):
        import knapsack_audit as ka
        import knapsack_report_consumer as krc
        cls.krc = krc
        cls.tmp = Path(tempfile.mkdtemp(prefix="knapsack_privacy_names_"))
        cls.summary, cls.placed, cls.unplaced, cls.templates, cls.s, cls.meta = layout(named_files=True)
        cls.rows = ka.audit(cls.summary, cls.placed, cls.unplaced, cls.templates, cls.s)
        krc.TEST_TEXTS = {}
        cls.res = krc.write_consumer_reports(cls.summary, cls.placed, cls.unplaced, cls.templates, cls.s,
                                             cls.tmp / "consumers", BUILD, audit=cls.rows, meta=cls.meta,
                                             zip_path=cls.tmp / "consumers.zip")
        cls.texts = dict(krc.TEST_TEXTS)
        krc.TEST_TEXTS = None

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def text(self, key):
        """the guard's collected strings of a report, and pdftotext's text of the written PDF"""
        path = next(f["path"] for f in self.res["files"] if f["key"] == key)
        flat = "\n".join(x for pg in self.texts[key]["pages"] for x in pg)
        return flat + "\n" + (pdf_text(path) if PDFTOTEXT else "") + "\n" + pdf_meta(path)

    def test_every_report_is_written(self):
        self.assertEqual(self.res["skipped"], [])
        with zipfile.ZipFile(self.res["zip"]) as z:
            self.assertEqual(set(z.namelist()), {f"{BUILD}_Anna_Muster.pdf", f"{BUILD}_Ben_Beispiel.pdf",
                                                 f"{BUILD}_Chloe_Exemple.pdf", f"{BUILD}_unassigned.pdf"})

    def test_shared_report_names_no_consumer(self):
        txt = self.text(None)
        for key, strings in PERSONAL.items():
            for x in strings[:5]:                        # names and numbers (the part words are in the plain files)
                self.assertFalse(found(txt, x), (key, x))
        for x in ["spare knob", "hinge-clip spare"] + PLAIN_NAMED + NEAR_STRINGS:
            self.assertFalse(found(txt, x), x)
        self.assertTrue(found(txt, "spacer"))            # a harmless file name is still shown
        files = set(re.findall(r"\bfile \d+\b", txt))
        self.assertEqual(len(files), len(PLAIN_NAMED), files)

    def test_named_report_names_no_other_consumer(self):
        txt = self.text(BEN)
        for key in (ANNA, CHLOE):
            for x in PERSONAL[key][:5]:
                self.assertFalse(found(txt, x), (key, x))
        for x in BEN_NAMED + ["for Anna Muster", "spare 100003"]:
            self.assertFalse(found(txt, x), x)
        self.assertTrue(found(txt, "Ben Beispiel"))
        self.assertTrue(found(txt, BEN_MUSTER))          # his other files are shown as before
        self.assertTrue(found(txt, CUP))
        self.assertEqual(len(set(re.findall(r"\bfile \d+\b", txt))), len(BEN_NAMED))
        for key in (ANNA, CHLOE):
            for x in PERSONAL[BEN][:5] + BEN_NAMED + [BEN_MUSTER]:
                self.assertFalse(found(self.text(key), x), (key, x))

    def test_own_part_label_hides_no_foreign_name(self):
        """Ben has a part called 'Muster': a text naming Anna Muster in his report is still stopped"""
        krc = self.krc
        tpl = dict(krc.CONSUMER_TEXT)
        tpl["P-NEST:host"] = "copy {copy} holds a part of Anna Muster in its cavity"
        with mock.patch.dict(krc.CONSUMER_TEXT, tpl):
            with self.assertRaises(krc.PrivacyError) as c:
                krc.write_consumer_report_pdf(self.summary, self.placed, self.unplaced, self.templates, self.s,
                                              self.tmp / "muster.pdf", BEN, audit=self.rows, meta=self.meta)
        self.assertEqual(c.exception.string, "anna muster")
        self.assertFalse((self.tmp / "muster.pdf").exists())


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

    def test_file_names_and_labels_are_never_own(self):
        krc = self.krc
        own = ["Ben Beispiel", "Ben_Beispiel", "ben beispiel", "100002", "100002_O1"]
        g = krc.Guard(BEN, PERSONAL[ANNA][:5], own)
        self.assertEqual(g.hit("Anna_Muster"), "anna muster")
        self.assertEqual(g.hit("2  Muster copy 1.1 lies in a cavity of Anna Muster's part"), "anna muster")
        self.assertIsNone(g.hit("2  Muster"))
        self.assertIsNone(g.hit("pa12_hp-Ben_Beispiel-100002_O1-Muster.stl  ·  vol. 100002_O1"))
        self.assertEqual(g.hit("pa12_hp-Ben_Beispiel-100002_O1-for Anna Muster.stl", strict=True), "anna muster")
        shared = krc.Guard(None, PERSONAL[ANNA][:5] + PERSONAL[CHLOE][:6], [])
        self.assertEqual(shared.hit("Anna Muster - spare knob", strict=True), "anna muster")
        self.assertEqual(shared.hit("100003 hinge-clip spare", strict=True), "100003")
        self.assertIsNone(shared.hit("spacer", strict=True))
        # a foreign string that only overlaps an own one is a hit; one wholly inside it is not
        g2 = krc.Guard("k", ["Muster Peter", "Anna Muster"], ["Anna Muster-Keller"])
        self.assertIsNone(g2.hit("Anna Muster-Keller"))
        self.assertEqual(g2.hit("Anna Muster-Keller and Anna Muster"), "anna muster")
        g3 = krc.Guard("k", ["Muster Peter"], ["Anna Muster"])
        self.assertEqual(g3.hit("Anna Muster Peter"), "muster peter")

    def test_copies_with_the_same_issue_text_share_a_line(self):
        """a rule the audit judges copy by copy gives one line per part and text, with all its copies"""
        import knapsack_report as kr
        job = kr._Job(self.summary, self.placed, self.unplaced, self.templates, self.s, BUILD, "x.pdf", by="parts")
        rows = [dict(rule="P-CENTER", status="WARN", copies=[f"spacer_{c}"]) for c in (1, 2)]
        cj = self.krc.ConsumerJob(job, None, dict(audit=rows))
        got = [(i["rule"], i["copies"], i["text"]) for i in cj.issues if i["rule"] == "P-CENTER"]
        self.assertEqual(len(got), 1, got)
        self.assertEqual(len(got[0][1]), 2)
        self.assertTrue(got[0][2].startswith("Check: "))

    def test_guard_sets_of_the_named_files(self):
        """the own strings are the consumer's name and numbers only; the shared report has none"""
        import knapsack_report as kr
        summary, placed, unplaced, templates, s, meta = layout(named_files=True)
        job = self.krc.kr._Job(summary, placed, unplaced, templates, s, BUILD, "x.pdf", by="parts")
        self.assertIs(kr, self.krc.kr)
        foreign, own = self.krc.guard_sets(job, None)
        self.assertEqual(own, [])
        for x in ("Anna Muster", "100001", "Ben Beispiel", "100002_O1", "Chloé Exemple", "Dora Probe"):
            self.assertIn(x, foreign)
        foreign, own = self.krc.guard_sets(job, BEN)
        self.assertEqual({x.casefold().replace("_", " ") for x in own},
                         {"ben beispiel", "100002", "100002 o1", "100002 o2"})
        cj = self.krc.ConsumerJob(job, BEN, dict(audit=[]))
        labels = {Path(e["t"].source).name: (e["label"], e["file"]) for e in cj.parts}
        self.assertEqual(labels[BEN_MUSTER], ("Muster", BEN_MUSTER))
        self.assertEqual(labels[CUP], ("cover-plate", CUP))
        for src in BEN_NAMED:
            self.assertRegex(labels[src][0], r"^file \d+$")
            self.assertIsNone(labels[src][1])
        shared = self.krc.ConsumerJob(job, None, dict(audit=[]))
        got = {Path(e["t"].source).name: e["label"] for e in shared.parts}
        for src in PLAIN_NAMED:
            self.assertRegex(got[src], r"^file \d+$")
        self.assertEqual(got[SPACER], "spacer")
        self.assertEqual(got[NEAR], "bracket")

    def test_strings_read_on_as_one_text(self):
        """assert_private finds a name over two text objects: split at a space, and broken inside a word"""
        from matplotlib.figure import Figure
        krc = self.krc

        def page(*lines):
            fig = Figure()
            ax = fig.add_axes([0, 0, 1, 1])
            for k, ln in enumerate(lines):
                ax.text(0.1, 0.9 - 0.1 * k, ln)
            return fig
        foreign = PERSONAL[BEN][:5] + [CUP]
        for lines in (("a part of the consumer Ben", "Beispiel; it comes out along +Z"),
                      ("of the consumer Ben_", "Beispiel"), ("order 100002_", "O1 of another"),
                      ("pa12_hp-Ben_Beis", "piel-100002_O1-cover-plate.stl"), ("order 1000", "02")):
            with self.subTest(lines=lines):
                with self.assertRaises(krc.PrivacyError):
                    krc.assert_private(page(*lines), foreign, PERSONAL[ANNA][:5], ANNA)
        own = ("Anna Muster", "copy 1.1 is 2.1 mm from another part", "Page 1 of 3", "Anna", "Muster")
        got = krc.assert_private(page(*own), foreign + ["Muster Peter"], PERSONAL[ANNA][:5], ANNA)
        self.assertLessEqual(set(own), set(got))
        g = krc.Guard(ANNA, foreign, PERSONAL[ANNA][:5])
        with self.assertRaises(krc.PrivacyError) as c:
            g.check(["Jürgen", "Ben", "Beispiel"])
        self.assertEqual(c.exception.string, "ben beispiel")
        g.check(["Ben", "and", "Beispiel", "10000", "x", "2"])      # not next to each other: no hit

    def test_one_word_names_and_short_numbers(self):
        """a foreign order number of 3 or 4 digits is no hit on its own on a page (every measure would match), only
        in its volume number; a one-word name is still a hit and gets the reason that says so"""
        krc = self.krc
        g = krc.Guard(BEN, ["May", "may", "150", "150_O1", "100009"], ["Ben Beispiel"])
        self.assertIsNone(g.hit("150.0, 115.0"))
        self.assertIsNone(g.hit("Build build_20261210_0150"))
        self.assertEqual(g.hit("vol. 150_O1"), "150 o1")
        self.assertEqual(g.hit("bracket 150", strict=True), "150")
        self.assertEqual(g.hit("order 100009"), "100009")
        self.assertEqual(g.hit("packed 10 May 2026 14:32"), "may")
        self.assertEqual(krc.skip_reason(krc.PrivacyError(BEN, "may")), krc.SKIP_PRIVACY_WORD)
        self.assertEqual(krc.skip_reason(krc.PrivacyError(BEN, "anna muster")), krc.SKIP_PRIVACY)
        for r in (krc.SKIP_PRIVACY, krc.SKIP_PRIVACY_WORD):
            self.assertIsNone(g.hit(r))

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
        vals = dict(copy="1.2", d=2.1, need=3.0, dir="+Z (up)", z="112", n=1, req=3, title="Stair-stepping",
                    value="18.0 %", expected="≤ 5 %", fix="Tilt it.")
        for k, tpl in krc.CONSUMER_TEXT.items():
            self.assertIsNone(g.hit(tpl.format(**vals)), k)


if __name__ == "__main__":
    unittest.main()
