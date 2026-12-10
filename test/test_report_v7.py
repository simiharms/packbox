"""the build report of knapsack 7 (knapsack_report.write_report_pdf, knapsack_report_marks): on the invented layout of
test_privacy (three consumers and unassigned files, a copy nested in another consumer's part, a gap pair across
consumers, a copy not placed) the report renders its pages in order (overview, issues, unpacking, fused area, one
sorting checklist per consumer, then the technical pages) with no failed section and the pages' facts in the PDF's
text, every issue with a position has exactly one numbered marker and the list's numbers are the drawn ones; the
marker layout keeps its rules on synthetic anchor clouds; the gap rows carry every violating pair and a gap warning
without a pair is listed; the issue texts name the copies as the report does; a checklist takes one page up to 24
part types; the logo slot works without a logo, with one and with the placeholder; the consumer textures stripe only
their own items; the time is logged.

    python -m unittest discover -s test -p "test_report_v7.py"        (about a minute)
"""
import math
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import trimesh

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import knapsack_core as pc  # noqa: E402
import knapsack_report as kr  # noqa: E402
import knapsack_report_marks as krm  # noqa: E402
import knapsack_v7 as v7  # noqa: E402
import test_privacy as fx  # noqa: E402


def cloud(rng, n, kind, rect):
    x0, y0, w, h = rect
    if kind == "spread":
        return np.c_[rng.uniform(x0, x0 + w, n), rng.uniform(y0, y0 + h, n)]
    if kind == "clustered":
        return np.c_[rng.normal(x0 + w / 2, 12.0, n).clip(x0, x0 + w), rng.normal(y0 + h / 2, 10.0, n).clip(y0, y0 + h)]
    return np.c_[rng.uniform(x0 + 1, x0 + 19, n), rng.uniform(y0 + 1, y0 + 19, n)]     # one corner


class MarkerLayoutTest(unittest.TestCase):
    def check(self, rect, pts):
        images = krm.place_view(rect, pts)
        seen = []
        for img in images:
            labs = [l for l in img["labels"] if l is not None]
            self.assertLessEqual(len(labs), krm.MAX_PER_IMAGE)
            self.assertEqual(len(labs), len(img["idx"]))
            b = krm.layout_bounds((0.0, 0.0) + tuple(img["size"]))
            cs = [(l["x"], l["y"]) for l in labs]
            for i, c in enumerate(cs):
                self.assertTrue(b[0] <= c[0] <= b[2] and b[1] <= c[1] <= b[3], (c, b))
                for d in cs[i + 1:]:
                    self.assertGreaterEqual(math.dist(c, d), krm.LABEL_SEP - 1e-6)
            leaders = [krm._leader((l["x"], l["y"]), (l["ax"], l["ay"])) for l in labs]
            for i in range(len(leaders)):
                for j in range(i + 1, len(leaders)):
                    self.assertFalse(krm._cross(*leaders[i], *leaders[j]), (img["kind"], i, j))
            seen += img["idx"]
        self.assertEqual(sorted(seen), list(range(len(pts))))     # every anchor exactly one marker
        return images

    def test_marker_layout(self):
        rng = np.random.default_rng(7)
        rect = (20.0, 40.0, 150.0, 110.0)
        for n in (5, 30, 60):
            for kind in ("spread", "clustered"):
                with self.subTest(n=n, kind=kind):
                    self.check(rect, cloud(rng, n, kind, rect))
        imgs = self.check(rect, cloud(rng, 120, "corner", rect))
        self.assertGreaterEqual(sum(1 for i in imgs if i["kind"] == "zoom"), 4)
        # more than 30 spread anchors: an overflow view of the same camera
        imgs = self.check(rect, cloud(rng, 45, "spread", rect))
        self.assertTrue(any(i["kind"] == "overflow" for i in imgs) or any(i["kind"] == "zoom" for i in imgs))

    def test_marker_rules(self):
        labs = krm.layout_markers((0.0, 0.0, 100.0, 80.0), [(50.0, 40.0), (52.0, 41.0)])
        self.assertFalse(labs[0]["rail"])
        a = (labs[0]["x"] - 50.0, labs[0]["y"] - 40.0)
        self.assertAlmostEqual(math.hypot(*a), 7.0, places=6)          # 7 mm, up-right first
        self.assertGreater(a[0], 0)
        self.assertLess(a[1], 0)
        self.assertEqual(krm.SEV_WORD["AMBIG"], "CHECK")


    def test_labels_keep_off_the_parts_where_they_can(self):
        """with a part up-right of the anchor the label takes the next place that meets the rules on free ground;
        with parts everywhere it takes the first place, as without the test"""
        rect, a = (0.0, 0.0, 100.0, 80.0), [(50.0, 40.0)]
        lab = krm.layout_markers(rect, a, on_part=lambda x, y: x > 50.0 and y < 40.0)[0]
        self.assertAlmostEqual(math.hypot(lab["x"] - 50.0, lab["y"] - 40.0), 7.0, places=6)
        self.assertLess(lab["x"], 50.0)                             # up-left, the second angle
        self.assertLess(lab["y"], 40.0)
        first = krm.layout_markers(rect, a)[0]
        full = krm.layout_markers(rect, a, on_part=lambda x, y: True)[0]
        self.assertEqual((full["x"], full["y"]), (first["x"], first["y"]))

    def test_tight_knot_gets_a_zoom(self):
        """more than 6 anchors within 15 x 15 mm are zoomed, 6 are not; every anchor keeps exactly one marker"""
        rect = (20.0, 40.0, 150.0, 110.0)
        knot = [(60.0 + 2.0 * k, 90.0 + 1.5 * (k % 3)) for k in range(7)]
        self.assertEqual([i["kind"] for i in self.check(rect, knot)], ["main", "zoom"])
        self.assertEqual([i["kind"] for i in self.check(rect, knot[:6])], ["main"])

    def test_further_issues_of_a_copy_point_elsewhere(self):
        cid = np.full((40, 40), -1)
        cid[10:30, 5:35] = 0                                        # one copy, 30 x 20 pixels
        view = dict(extent=(0.0, 40.0, 0.0, 40.0), ss=1, px=1.0, cid=cid, outline=np.zeros((40, 40), bool))
        centres, counts = kr.item_centres(view, 1)
        a = krm.visible_point(view, 0, centres, counts)
        b = krm.visible_point(view, 0, centres, counts, taken=[a])
        c = krm.visible_point(view, 0, centres, counts, taken=[a, b])
        self.assertEqual(a, (20.0, 20.0))                           # the middle of the copy
        for q in (b, c):
            self.assertEqual(cid[int(40 - q[1]), int(q[0])], 0)     # on the copy
        self.assertGreater(min(math.dist(a, b), math.dist(a, c), math.dist(b, c)), 10.0)


class GapPairsTest(unittest.TestCase):
    def test_every_violating_pair(self):
        """a crowded row of blocks 2 mm apart: more than 6 violating pairs, all of them in the rows' pairs, and one
        pair issue per pair"""
        import knapsack_audit as ka
        t = fx.template("pa12_hp-Anna_Muster-100001_O1-tile.stl", trimesh.creation.box((10.0, 10.0, 6.0)), qty=10)
        P = [fx.place(t, np.eye(3), (40.0 + 12.0 * k, 100.0, 20.0), k + 1) for k in range(10)]
        s = v7.pin_settings(pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0))))
        a = ka._Audit({}, P, [], [t], s)
        a.c_gap()
        rows = {r["rule"]: r for r in a.rows if r["rule"] in ("INV-gap", "C-GAP") and r["status"] == "FAIL"}
        self.assertEqual(set(rows), {"INV-gap", "C-GAP"})
        for r in rows.values():
            self.assertEqual(len(r["pairs"]), 9)                    # neighbours only: 2 mm; the next ones 14 mm
            self.assertTrue(all(abs(p[2] - 2.0) < 0.05 and p[3] >= 3.0 for p in r["pairs"]))
        self.assertGreater(len(rows["C-GAP"]["pairs"]), 6)          # more than the note's six
        job = kr._Job({}, P, [], [t], s, "x", "x", by="consumer")
        job.audit_rows = a.rows
        issues = krm.collect_issues(job, a.rows)
        pairs = [i for i in issues if i["kind"] == "pair"]
        self.assertEqual(len(pairs), 9)                             # one issue per pair (the two rules' rows merged)
        self.assertEqual({frozenset(i["pair"]) for i in pairs}, {frozenset(p[:2]) for p in rows["C-GAP"]["pairs"]})


    def test_gap_warning_without_a_pair_is_listed(self):
        """a build gap of 4 mm (allowed, below the guide's 5 mm) and no pair too close: C-GAP is WARN with no pair;
        the issue list carries it as an issue of the whole build"""
        import knapsack_audit as ka
        t = fx.template("pa12_hp-Anna_Muster-100001_O1-tile.stl", trimesh.creation.box((10.0, 10.0, 6.0)), qty=2)
        P = [fx.place(t, np.eye(3), (40.0 + 40.0 * k, 100.0, 20.0), k + 1) for k in range(2)]
        s = v7.pin_settings(pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0), gap=4.0)))
        a = ka._Audit({}, P, [], [t], s)
        a.c_gap()
        row = next(r for r in a.rows if r["rule"] == "C-GAP")
        self.assertEqual((row["status"], row["pairs"]), ("WARN", []))
        job = kr._Job({}, P, [], [t], s, "x", "x", by="consumer")
        issues = krm.collect_issues(job, a.rows)
        self.assertEqual([(i["rule"], i["severity"], i["kind"]) for i in issues], [("C-GAP", "WARN", "build")])
        self.assertIn("build gap 4 mm", issues[0]["what"])


class IssueTextTest(unittest.TestCase):
    """the list's texts (no rendering): rows as knapsack_audit writes them, on two part types of two consumers"""

    @classmethod
    def setUpClass(cls):
        cls.a = fx.template("pa12_hp-Anna_Muster-100001_O1-tile.stl", trimesh.creation.box((10.0, 10.0, 6.0)), qty=3)
        cls.b = fx.template("pa12_hp-Ben_Beispiel-100002_O1-cover-plate.stl", trimesh.creation.box((30.0, 20.0, 4.0)))
        cls.P = [fx.place(cls.a, np.eye(3), (17.0, 100.0, 20.0), 1), fx.place(cls.a, np.eye(3), (200.0, 100.0, 20.0), 2),
                 fx.place(cls.b, np.eye(3), (200.0, 23.0, 20.0), 1)]
        s = v7.pin_settings(pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0))))
        cls.job = kr._Job({}, cls.P, [(cls.a, 3)], [cls.a, cls.b], s, "x", "x", by="consumer")
        cls.A, cls.B = cls.a.name, cls.b.name

    def issues(self, rows):
        return krm.collect_issues(self.job, rows)

    def test_iso_view_is_framed_on_a_low_build(self):
        """a build of 23 mm in a 380 mm box: the iso view is framed on the box cut above it; a tall build keeps the
        whole box"""
        self.assertEqual(kr.iso_box(self.job), (380.0, 284.0, 114.0))
        tall = fx.place(self.b, np.eye(3), (200.0, 150.0, 250.0), 2)
        s = v7.pin_settings(pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0))))
        job = kr._Job({}, self.P + [tall], [], [self.a, self.b], s, "x", "x", by="consumer")
        self.assertEqual(kr.iso_box(job), (380.0, 284.0, 380.0))

    def test_copies_are_named_as_in_the_report(self):
        iss = self.issues([dict(rule="INV-gap", part="-", status="FAIL", value="2 parts with a smaller engine gap requirement",
                                expected="engine gap_req >= rule gap", note=f"bookkeeping: {self.A}_1 5<15, {self.B}_1 5<15")])
        self.assertEqual(iss[0]["action"], "bookkeeping: A tile 1 5<15, B cover-plate 1 5<15")
        self.assertNotIn("pa12_hp", iss[0]["what"] + iss[0]["action"])

    def test_edge_row_names_each_part_types_own_copies(self):
        row = dict(rule="P-EDGE", part="-", status="WARN", expected=">= 15 mm for critical / dense parts", note="K15",
                   value=f"2 part(s) in the 10-15 mm band: {self.A}_1 12.0, {self.B}_1 13.0",
                   copies=[f"{self.A}_1", f"{self.B}_1"])
        iss = {i["template"]: i for i in self.issues([row]) if i["rule"] == "P-EDGE"}
        self.assertEqual(iss[self.A]["what"], "1 copy close to a side wall: copy 1 at 12.0 mm (expected >= 15 mm for "
                                              "critical / dense parts)")
        self.assertEqual(iss[self.B]["what"], "1 copy close to a side wall: copy 1 at 13.0 mm (expected >= 15 mm for "
                                              "critical / dense parts)")

    def test_merged_copies_keep_their_values(self):
        rows = [dict(rule="P-CENTER", part=f"{self.A}_{c}", status="WARN", value=f"centre distance {v}",
                     expected="<= 0.35", note="dense", copies=[f"{self.A}_{c}"]) for c, v in ((1, "0.93"), (2, "0.72"))]
        iss = [i for i in self.issues(rows) if i["rule"] == "P-CENTER"]
        self.assertEqual(len(iss), 1)
        self.assertEqual(iss[0]["what"], "copy 1: centre distance 0.93; copy 2: centre distance 0.72 (expected <= 0.35)")
        same = [dict(r, value="centre distance 0.80") for r in rows]
        self.assertEqual([i["what"] for i in self.issues(same) if i["rule"] == "P-CENTER"],
                         ["centre distance 0.80 (expected <= 0.35)"])

    def test_orientation_rule_without_a_fix_points_at_the_tilt(self):
        row = dict(rule="O-DENSE", part=f"{self.A}_1", status="WARN", value="closest box axis 0 deg from vertical",
                   expected=">= 20 deg", note="the rule-book best candidate misses it too", copies=[f"{self.A}_1"])
        i = next(i for i in self.issues([row]) if i["rule"] == "O-DENSE")
        self.assertEqual(i["action"], krm.TILT_ACTION)
        self.assertNotIn("candidate", i["what"] + i["action"])

    def test_row_that_names_its_part_only(self):
        """FLOOR rows carry no copies: the copy, or the part type left out, is read from the row's part field"""
        rows = [dict(rule="FLOOR", part=f"{self.B}_1", status="FAIL", value="could drop 52.1 mm", expected="no "
                     "droppable part when scarce", note=""),
                dict(rule="FLOOR", part=f"{self.A} (x1 unplaced)", status="FAIL", value="its bounding box fits at "
                     "[10, 74, 10] mm", expected="unplaced parts do not fit", note=""),
                dict(rule="B-DENSITY", part="-", status="WARN", value="3 %", expected="8-10 %", note="")]
        got = [(i["rule"], i["kind"], i["template"], i["copies"], i["consumer"]) for i in self.issues(rows)[:3]]
        self.assertEqual(got, [("FLOOR", "build", self.B, [f"{self.B}_1"], fx.BEN),
                               ("FLOOR", "build", self.A, [], fx.ANNA), ("B-DENSITY", "build", None, [], "build")])
        self.assertEqual(kr._issue_part(self.job, self.issues(rows)[0]), "cover-plate · copy 1")
        self.assertEqual(kr._issue_consumer(self.job, self.issues(rows)[1]), "A Anna Muster")


class OperatorReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import knapsack_audit as ka
        cls.tmp = Path(tempfile.mkdtemp(prefix="knapsack_report_v7_"))
        cls.summary, cls.placed, cls.unplaced, cls.templates, cls.s, cls.meta = fx.layout()
        cls.rows = ka.audit(cls.summary, cls.placed, cls.unplaced, cls.templates, cls.s)
        cls.pdf = kr.write_report_pdf(cls.summary, cls.placed, cls.unplaced, cls.templates, cls.s,
                                      cls.tmp / f"{fx.BUILD}_report.pdf", audit=cls.rows, meta=cls.meta)
        cls.info = dict(kr.write_report_pdf.last_info)
        print(f"\nbuild report: {cls.info['pages']} pages in {cls.info['seconds']} s (views {cls.info['views_seconds']} s,"
              f" markers {cls.info['marks_seconds']} s)", file=sys.stderr)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_pages_in_order(self):
        log = self.info["log"]
        heads = [x for x in log if not x.endswith("(continued)")]
        order = ["Overview", "Issues", "Unpacking", "Fused area per height", "Anna Muster", "Ben Beispiel",
                 "Chloé Exemple", "Unassigned files", "Build views", "Parts", "Print-risk areas", "Rule audit",
                 "Rule hierarchy and conflicts", "Holistic layout", "Process advice and pre-slice checklist"]
        pos = [heads.index(x) for x in order]
        self.assertEqual(pos, sorted(pos), heads)
        toc = dict(self.info["toc"])
        self.assertEqual(toc["Overview"], 1)
        self.assertLess(toc["Sorting checklists"], toc["Build views"])     # the checklists before the technical pages
        self.assertEqual(self.info["failed"], [])               # no section (or step before them) raised

    @unittest.skipIf(fx.PDFTOTEXT is None, "pdftotext is not installed")
    def test_page_facts_in_the_pdf_text(self):
        """the written PDF's own text: no section replaced by its error note, and the facts each page is for"""
        import subprocess
        words = lambda x: " ".join(re.sub(r"[^\w.,×/%]+", " ", x).split())    # pdftotext moves the punctuation
        txt = words(fx.pdf_text(self.pdf))
        self.assertNotIn("could not be completed", txt)
        issues = self.info["issues"]
        self.assertIn(f"Issue list {len(issues)} issues", txt)
        lay = subprocess.run([fx.PDFTOTEXT, "-layout", str(self.pdf), "-"], capture_output=True, text=True).stdout
        rows = [int(m.group(1)) for m in re.finditer(r"(?m)^\s*(\d+)\s+(?:✕ FAIL|▲ WARN|\? CHECK|✕ ERROR)\b", lay)]
        self.assertEqual(rows, list(range(1, len(issues) + 1)))    # the list's rows 1..N, in order
        for fact in ("lies in: cover-plate (B) · copy 1", "way out: −Y",           # the unpacking row
                     "1 in a cavity → unpacking step 1",                           # Anna's checklist
                     "NOT IN THIS BUILD: hinge-clip ×1 (not placed)",              # Chloé's checklist
                     "2.10 mm between B cover-plate 1 and C hinge-clip 1",         # the gap pair in the list
                     "Print pages", "Rule hierarchy and conflicts", "Pre-slice checklist"):
            self.assertIn(words(fact), txt)
        lst = txt[txt.index("Issue list"):txt.index("take the parts out in this order")]
        self.assertNotIn("pa12_hp", lst)                            # the list names copies as the report does

    def test_every_anchored_issue_has_one_marker(self):
        issues = self.info["issues"]
        self.assertTrue(issues)
        self.assertEqual([i["n"] for i in issues], list(range(1, len(issues) + 1)))
        drawn = [n for k, v in self.info["drawn_by_view"].items() if k != "chart" for lst in v for n in lst]
        # every issue with a place in the build has a screen position and is drawn exactly once
        placed = [i for i in issues if i["kind"] in ("face", "copy", "pair", "height")]
        self.assertGreaterEqual(len(placed), 12)                   # this layout: gap pairs, copy and face issues, jumps
        for i in placed:
            self.assertIsNotNone(i.get("screen"), (i["n"], i["rule"], i["kind"]))
        self.assertEqual(sorted(drawn), sorted(i["n"] for i in placed))     # across views, overflows and zooms
        for k in ("pair", "copy", "height"):
            self.assertTrue(any(i["kind"] == k for i in placed), k)
        heights = sorted(i["n"] for i in issues if i["kind"] == "height")
        self.assertEqual(sorted(n for lst in self.info["drawn_by_view"]["chart"] for n in lst), heights)
        anchored = sorted(i["n"] for i in issues if i.get("screen") is not None)
        self.assertEqual(sorted(drawn), anchored)
        listed_only = [i for i in issues if i["kind"] in ("build", "unplaced")]
        self.assertTrue(all(i["n"] not in drawn for i in listed_only))
        kinds = {i["kind"] for i in issues}
        self.assertIn("pair", kinds)
        self.assertIn("unplaced", kinds)
        # a pair 14 mm apart in the open (the two spacers, a dense-gap violation) is in view, not 'hidden'
        sp = next(i for i in issues if i["kind"] == "pair" and set(i["pair"]) == {"spacer_1", "spacer_2"})
        self.assertTrue(sp["visible"], sp)
        self.assertIn(sp["view"], ("iso", "top", "front"))
        self.assertNotEqual(sp.get("image"), "hidden")
        gap = next(i for i in issues if i["kind"] == "pair" and set(i["pair"]) == {Path(fx.CUP).stem + "_1",
                                                                                 Path(fx.CLIP).stem + "_1"})
        self.assertAlmostEqual(gap["anchor_mm"][0], 211.05, delta=1.0)    # midway in the 2.1 mm gap
        if any(i["kind"] == "height" for i in issues):
            self.assertIn("chart", self.info["drawn_by_view"])
        for i in issues:                                            # severity first
            self.assertIn(i["severity"], krm.SEVERITIES)
        ranks = [-kr.STATUS_RANK[i["severity"]] for i in issues]
        self.assertEqual(ranks, sorted(ranks))

    def test_consumer_legend_rows(self):
        job = kr._Job(self.summary, self.placed, self.unplaced, self.templates, self.s, "x", "x", by="consumer")
        doc = kr._Doc("x", "footer")
        p = doc.page("t")
        n0 = len(p.ax.texts)
        kr.consumer_legend(doc, p, job, kr.MX, 40.0, kr.CW)
        codes = [t.get_text() for t in p.ax.texts[n0:] if t.get_text() in ("A", "B", "C", "–")]
        self.assertEqual(codes, [r["code"] for r in self.summary["consumers"]])
        self.assertEqual(len(codes), 4)

    def test_time_budget_logged(self):
        self.assertIn("timing", self.info)
        self.assertLess(self.info["seconds"], 60.0)


class ChecklistPagesTest(unittest.TestCase):
    def job(self, n):
        ts, P = [], []
        for k in range(n):
            t = fx.template(f"pa12_hp-Anna_Muster-100001_O1-part{k:02d}.stl", trimesh.creation.box((8.0, 6.0, 4.0)))
            ts.append(t)
            P.append(fx.place(t, np.eye(3), (30.0 + 14.0 * (k % 20), 30.0 + 14.0 * (k // 20), 20.0)))
        s = v7.pin_settings(pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0))))
        return kr._Job({}, P, [], ts, s, "x", "x", by="consumer")

    def test_one_page_for_24_types_two_for_25(self):
        for n, pages in ((24, 1), (25, 2)):
            with self.subTest(n=n):
                doc = kr._Doc("x", "footer")
                kr.page_sorting(doc, self.job(n), dict(issues=[]))
                self.assertEqual(len(doc.pages), pages)


class LogoTest(unittest.TestCase):
    def doc_images(self, doc):
        p = doc.page("t")
        doc.finish()
        return p, [ax for ax in p.fig.axes if ax.images]

    def test_logo_slot(self):
        with tempfile.TemporaryDirectory() as d:
            png = Path(d) / "logo.png"
            import matplotlib.image as mpimg
            img = np.zeros((300, 1200, 4), np.float32)
            img[..., 2] = 0.6
            img[60:240, 100:1100, 3] = 1.0
            mpimg.imsave(str(png), img)
            with mock.patch.dict(os.environ, {"KNAPSACK_LOGO_PLACEHOLDER": "", "KNAPSACK_LOGO": ""}):
                self.assertEqual(kr.logo_path(dict(logo=str(png))), png)          # meta['logo'] comes first
                with mock.patch.dict(os.environ, {"KNAPSACK_LOGO": str(png)}):
                    self.assertEqual(kr.logo_path({}), png)                       # then the environment
                _, ims = self.doc_images(kr._Doc("x", "f", logo=None))
                self.assertEqual(ims, [])                          # no logo: no image
                p, ims = self.doc_images(kr._Doc("x", "f", logo=kr.logo_path(dict(logo=str(png))), company="Example AG"))
                self.assertEqual(len(ims), 1)                       # the header holds the logo
                b = ims[0].get_position()
                self.assertAlmostEqual(b.height * kr.PAGE_H, 7.0, delta=0.3)     # 7 mm high, width by aspect
                self.assertAlmostEqual(b.width * kr.PAGE_W, 28.0, delta=0.5)
            with mock.patch.dict(os.environ, {"KNAPSACK_LOGO_PLACEHOLDER": "1"}):
                p, ims = self.doc_images(kr._Doc("x", "f", logo=None))
                self.assertEqual(ims, [])
                self.assertIn("LOGO", [t.get_text() for t in p.ax.texts])
            with mock.patch.dict(os.environ, {"KNAPSACK_LOGO_PLACEHOLDER": ""}):
                p, _ = self.doc_images(kr._Doc("x", "f", logo=None, company="Example AG"))
                self.assertIn("Example AG", [t.get_text() for t in p.ax.texts])


class TextureTest(unittest.TestCase):
    def test_stripes_only_on_the_textured_item(self):
        m = trimesh.creation.box((40.0, 40.0, 40.0))
        items = [(m, np.eye(3), np.array([30.0, 50.0, 20.0]), (0.2, 0.5, 0.8)),
                 (m, np.eye(3), np.array([90.0, 50.0, 20.0]), (0.2, 0.5, 0.8))]
        cam = kr._Camera(24, -55)
        plain = kr.render_view(items, (120.0, 100.0, 60.0), cam, 0.5, keep=True)
        tex = kr.render_view(items, (120.0, 100.0, 60.0), cam, 0.5, keep=True, item_textures=[0, 1])
        diff = np.abs(plain["img"] - tex["img"]).sum(-1) > 1e-6
        self.assertTrue(diff.any())
        H, W = diff.shape
        sub = tex["cid"].reshape(H, tex["ss"], W, tex["ss"]).transpose(0, 2, 1, 3).reshape(H, W, -1)
        jj, ii = np.nonzero(diff)
        self.assertTrue(np.all((sub[jj, ii] == 1).any(axis=1)))     # every changed pixel holds item 1
        self.assertFalse(np.any(diff[(sub == 0).all(axis=2)]))      # pixels of item 0 alone never change
        self.assertGreater(diff[(sub == 1).all(axis=2)].mean(), 0.2)  # about a third of item 1 is striped


if __name__ == "__main__":
    unittest.main()
