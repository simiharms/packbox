"""unit tests of the part reports (knapsack 6, knapsack_report.write_part_report_pdf / write_measure_csv): a small packed
job (a STEP bracket with holes, three copies; a block, two copies), the PDF read back with pdftotext (every copy name,
the centre coordinates of each copy, the section headings, a hole-diameter row, the measurement form), the measurement
CSV, summary-only / empty / odd inputs without an ERROR section, the new report_rows keys and the audit's copies lists,
the CLI flag, and the app's export. Review cases: an inside fillet or a slot end is no hole (STEP and STL alike), the
cage's contents get no close-gap warning, the CLI tries the part reports when the build report fails, the sheet of
placements without bounds, no words drawn over each other (captions, legends into the footer), no page of the
measurement sheet without its rows, a part that keeps its imported orientation shows its tilt (not 'locked').

    python -m unittest discover -s test -p "test_report.py"        (about a minute)
"""
import csv
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import trimesh

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_report as kr  # noqa: E402

FAST = dict(run_time="quick", optimize=False, compact=False, cross_section=False, attempts=1, workers=1,
            orient_level="fast", use_learned="off", learn_log=False, seed=0)
BOX = (220.0, 180.0, 130.0)
PDFTOTEXT = shutil.which("pdftotext")


def bracket(tmp, qty=3):
    """the test-part bracket (STEP: exact hole radii) with a datum role on its bottom face, given by face ids"""
    import knapsack_testparts as tp
    part = tp.make("bracket", tmp, formats=("step",))
    t = pc.load_file(part.files["step"], qty=qty, rules=dict(holes_critical=True))[0]
    m = t.mesh
    bottom = np.flatnonzero((m.face_normals @ [0, 0, -1] > 0.99) & (m.triangles_center[:, 2] < m.bounds[0][2] + 0.01))
    t.rules["faces"] = [dict(role="datum", point=m.triangles_center[bottom[0]].tolist(), normal=[0, 0, -1],
                             face_ids=bottom.tolist())]
    pc.analyze(t)
    return t


def pack(tmp):
    s = pc.Settings.from_dict(dict(FAST, box=BOX))
    blk = pc.Template(name="block", source="block.stl", mesh=trimesh.creation.box((40.0, 30.0, 20.0)), qty=2, uid="block")
    pc.analyze(blk)
    ts = [bracket(tmp), blk]
    summ, placed, unplaced = pc.pack(ts, s, Path(tmp) / "job" / "build", preview=False, formats=(), log=lambda m: None)
    tl, ids = [], set()
    for t in list(ts) + [p.template for p in placed]:
        if id(t) not in ids:
            ids.add(id(t))
            tl.append(t)
    return summ, placed, unplaced, tl, s


def text_of(pdf, layout=True):
    out = subprocess.run([PDFTOTEXT] + (["-layout"] if layout else []) + [str(pdf), "-"], capture_output=True,
                         text=True, check=True).stdout
    return out


def centre(p):
    return (np.asarray(p.lo, float) + np.asarray(p.hi, float)) / 2


@unittest.skipIf(PDFTOTEXT is None, "pdftotext is not installed")
class PartReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="knapsack_report_"))
        cls.summ, cls.placed, cls.unplaced, cls.tl, cls.s = pack(cls.tmp)
        cls.pdf = kr.write_part_report_pdf(cls.summ, cls.placed, cls.unplaced, cls.tl, cls.s, cls.tmp / "job_parts.pdf",
                                           title="report test")
        cls.info = dict(kr.write_part_report_pdf.last_info)
        cls.csv = kr.write_measure_csv(cls.summ, cls.placed, cls.unplaced, cls.tl, cls.s, kr.measure_csv_path(cls.pdf),
                                       title="report test")
        cls.txt = text_of(cls.pdf)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def parts(self):
        return [p for p in self.placed if p.template.source != pc.CAGE_SRC]

    # ------------------------------------------------------------------ the PDF
    def test_copies_and_their_centres(self):
        self.assertEqual(len(self.parts()), 5, "the job places every copy")
        lines = self.txt.splitlines()
        for p in self.parts():
            self.assertIn(p.name, self.txt)
            c = centre(p)
            vals = [f"{x:.1f}" for x in c]
            row = [ln for ln in lines if p.name in ln and all(v in ln for v in vals)]
            self.assertTrue(row, f"no row with {p.name} and its centre {vals}")
            lo, hi = np.asarray(p.lo, float), np.asarray(p.hi, float)
            self.assertIn(f"{lo[0]:.1f} - {hi[0]:.1f}", row[0])
            first = int(np.floor(lo[2] / 0.08 + 1e-6)) + 1
            self.assertIn(f"{first} - ", row[0])

    def test_sections_and_headings(self):
        self.assertGreaterEqual(self.info["pages"], 5)
        self.assertEqual(self.info["parts"], 2)
        self.assertEqual(self.info["copies"], 5)
        for h in ("PART REPORTS", "Coordinate frame", "Position in the build", "Settings used", "Warnings",
                  "bracket: measurements", "block: measurements", "Measured", "Inspector", "Signature", "FRONT"):
            self.assertIn(h, self.txt, h)
        self.assertNotIn("could not be completed", self.txt)
        self.assertLess(self.info["seconds"], 60)
        # the cover's table points at the sections (page numbers filled in)
        self.assertNotRegex(self.txt, r"\{m?pg:\d+\}")
        self.assertNotIn("Faces for special treatment", self.txt)      # knapsack 7: no face roles

    def test_hole_rows_and_measure_csv(self):
        self.assertRegex(self.txt, r"Hole diameter \(x2\).*\b8\.00\b")
        # UTF-8 with a byte-order mark, so that Excel opens it by double-click with '°' and '±' intact
        self.assertEqual(Path(self.csv).read_bytes()[:3], b"\xef\xbb\xbf")
        with open(self.csv, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(list(rows[0].keys()), list(kr.MEASURE_FIELDS))
        feats = {}
        for r in rows:
            feats.setdefault(r["part"], set()).add(r["feature"])
            self.assertEqual(r["measured_mm"], "")
            self.assertEqual(r["deviation_mm"], "")
        n_br = sum(1 for p in self.parts() if p.template.name == "bracket")
        n_bl = sum(1 for p in self.parts() if p.template.name == "block")
        self.assertEqual(len(rows), n_br * len(feats["bracket"]) + n_bl * len(feats["block"]))
        hole = [r for r in rows if r["part"] == "bracket" and r["feature"].startswith("Hole diameter")]
        self.assertTrue(hole and all(abs(float(r["designed_mm"]) - 8.0) < 0.01 for r in hole))
        self.assertEqual({r["copy"] for r in hole}, {p.name for p in self.parts() if p.template.name == "bracket"})
        L = [r for r in rows if r["part"] == "block" and r["feature"].startswith("Length L")]
        self.assertTrue(L and all(abs(float(r["designed_mm"]) - 40.0) < 0.05 and r["build_axis"] for r in L))

    # ------------------------------------------------------------------ odd inputs
    def test_summary_only_empty_and_odd_inputs(self):
        cases = {
            "summary_only": (dict(self.summ, per_part=[dict(name="bracket", requested=3, placed=3)]), [], [], [], None),
            "empty": ({}, [], [], [], None),
            "odd": (dict(settings="x", nesting=5, jumps=[1], per_part="x", templates=[None, 3], advice=7), [], [], [], {}),
            "unplaced_only": ({"requested": 2, "placed": 0}, [], [(self.tl[0], 1), (self.tl[0], 2)], self.tl[:1], self.s),
            "odd_with_parts": (dict(self.summ, nesting=[dict(copy="block_1", host=None, direction="x")],
                                    jumps=dict(violations=[dict(z_mm="a"), dict(z_mm=10.0, kind="1mm")])),
                               self.placed, self.unplaced, self.tl, self.s),
        }
        for name, (summ, placed, unplaced, tl, s) in cases.items():
            with self.subTest(name):
                pdf = kr.write_part_report_pdf(summ, placed, unplaced, tl, s, self.tmp / f"{name}.pdf")
                txt = text_of(pdf)
                self.assertNotIn("could not be completed", txt, name)
                kr.write_measure_csv(summ, placed, unplaced, tl, s, self.tmp / f"{name}_measure.csv")
        self.assertIn("bracket", text_of(self.tmp / "summary_only.pdf"))
        self.assertIn("not placed", text_of(self.tmp / "unplaced_only.pdf"))

    def test_parts_filter(self):
        pdf = kr.write_part_report_pdf(self.summ, self.placed, self.unplaced, self.tl, self.s, self.tmp / "only.pdf",
                                       parts=["block"])
        txt = text_of(pdf)
        self.assertIn("block_1", txt)
        self.assertNotIn("bracket: measurements", txt)

    # ------------------------------------------------------------------ data behind it
    def test_report_rows_new_keys(self):
        rows = pc.report_rows(self.placed, self.unplaced, self.s)
        for r, p in zip(rows, self.placed):
            for k in ("part", "tx", "matrix", "nearest_part_mm", "hp_terms", "part_settings"):
                self.assertIn(k, r)
            np.testing.assert_allclose(r["lo_mm"], p.lo, atol=1e-3)
            np.testing.assert_allclose(r["centre_mm"], centre(p), atol=1e-3)
            np.testing.assert_allclose(r["size_mm"], np.asarray(p.hi) - np.asarray(p.lo), atol=1e-3)
            self.assertEqual(r["layers"][0], int(np.floor(float(p.lo[2]) / 0.08 + 1e-6)) + 1)
            self.assertIsInstance(r["in_lock"], bool)
            self.assertIsInstance(r["relaxed"], bool)
            self.assertNotIn("face_ids", r["part_settings"])
            if p.template.name == "bracket":
                self.assertEqual(len(r["face_roles"]), 1)
                self.assertEqual(set(r["face_roles"][0]), {"role", "area_mm2", "normal_build", "tilt_deg", "ok"})
                self.assertIn('"datum"', r["part_settings"])
            else:
                self.assertEqual(r["face_roles"], [])
        files = pc.write_outputs(self.placed, self.unplaced, self.tl, self.s, self.tmp / "out" / "build", dict(self.summ),
                                 preview=False, formats=(), log=lambda m: None)
        with open(files["csv"]) as f:
            head = next(csv.reader(f))
        for k in ("matrix", "lo_mm", "face_roles", "layers"):
            self.assertNotIn(k, head)
        self.assertIn("gap_margin_mm", head)
        js = json.loads(Path(files["json"]).read_text())
        self.assertIn("lo_mm", js["parts"][0])

    def test_audit_rows_name_their_copies(self):
        import knapsack_audit as ka
        rows = ka.audit(self.summ, self.placed, self.unplaced, self.tl, self.s)
        names = {p.name for p in self.placed}
        face = [r for r in rows if r["rule"] == "U-FACE" and r["status"] in ("PASS", "WARN")]
        self.assertTrue(face)
        for r in face:
            self.assertTrue(set(r["copies"]) <= names and all(c.startswith("bracket_") for c in r["copies"]))
        covered = set()
        for r in rows:
            if r["rule"] == "ORI-optimal" and r.get("copies"):
                covered |= set(r["copies"])
        self.assertEqual(covered, {p.name for p in self.parts()})

    def test_hole_radii_in_analyze(self):
        t = next(p.template for p in self.parts() if p.template.name == "bracket")
        holes = t.info["_holes"]
        self.assertEqual(len(holes), 3)
        self.assertTrue(all(abs(h["radius_mm"] - 4.0) < 1e-3 for h in holes))
        m = pc.Template(name="b2", source="b.stl", mesh=t.mesh.copy())     # the mesh alone: measured on the facets
        pc.analyze(m)
        self.assertEqual(len(m.info["_holes"]), 3)
        self.assertTrue(all(abs(h["radius_mm"] - 4.0) < 0.05 for h in m.info["_holes"]))

    def test_cli_flag(self):
        out = self.tmp / "cli"
        stl = self.tmp / "cube.stl"
        trimesh.creation.box((30.0, 20.0, 10.0)).export(str(stl))
        r = subprocess.run([sys.executable, str(REPO / "knapsack.py"), f"{stl}:2", "--box", *map(str, BOX), "--run-time",
                            "quick", "--optimizer", "off", "--compact", "off", "--cross-section", "off", "--workers", "1",
                            "--formats", "3mf", "--no-preview", "--quiet", "-o", str(out / "c"),
                            "--report-parts", str(out / "c_parts.pdf")], capture_output=True, text=True, timeout=600,
                           env=dict(__import__("os").environ, KNAPSACK_LEARN_DIR=str(self.tmp / "learn")))
        self.assertEqual(r.returncode, 0, r.stdout[-800:] + r.stderr[-800:])
        self.assertTrue((out / "c_parts.pdf").exists())
        with open(out / "c_measure.csv", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual({r_["copy"] for r_ in rows}, {"cube_1", "cube_2"})


def boxes_job(tmp, parts, box):
    """a FAST pack of simple parts [(name, mesh, qty[, rules])] in box: summary, placed, unplaced, templates (with the
    cage), s"""
    s = pc.Settings.from_dict(dict(FAST, box=box))
    ts = []
    for name, mesh, qty, *rules in parts:
        t = pc.Template(name=name, source=name + ".stl", mesh=mesh, qty=qty, uid=name)
        t.rules = dict(rules[0]) if rules else {}
        pc.analyze(t)
        ts.append(t)
    summ, placed, unplaced = pc.pack(ts, s, Path(tmp) / name / "build", preview=False, formats=(), log=lambda m: None)
    return summ, placed, unplaced, list(ts) + [p.template for p in placed if all(p.template is not t for t in ts)], s


def overlapping_words(pdf):
    """[(page, word, word)]: words of about the same size whose boxes overlap (pdftotext -bbox) - captions or labels
    drawn over each other"""
    html = subprocess.run([PDFTOTEXT, "-bbox", str(pdf), "-"], capture_output=True, text=True, check=True).stdout
    out = []
    for i, pg in enumerate(html.split("<page ")[1:], 1):
        ws = [(float(a), float(b), float(c), float(d), w) for a, b, c, d, w in re.findall(
            r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)</word>', pg)]
        for j, a in enumerate(ws):
            for b in ws[j + 1:]:
                ha, hb = a[3] - a[1], b[3] - b[1]
                if max(ha, hb) > 1.4 * min(ha, hb):              # a heading and the small line above it
                    continue
                if min(a[2], b[2]) - max(a[0], b[0]) > 0.8 and min(a[3], b[3]) - max(a[1], b[1]) > 0.5 * min(ha, hb):
                    out.append((i, a[4], b[4]))
    return out


def page_texts(pdf):
    """the text of each page (pdftotext ends every page with a form feed)"""
    return [x for x in text_of(pdf, layout=False).split("\f") if x.strip()]


def section_of(txt, part):
    """the text of one part's section, its pages up to the next part's (pdftotext without -layout)"""
    m = re.search(r"PART (\d+) OF \d+\s+" + re.escape(part) + r"\n", txt)
    assert m, f"no section of {part}"
    j = txt.find(f"PART {int(m.group(1)) + 1} OF", m.end())
    return txt[m.start():j if j > 0 else None]


@unittest.skipIf(PDFTOTEXT is None, "pdftotext is not installed")
class PartReportCasesTest(unittest.TestCase):
    """findings of the review: fillets are no holes, the cage's gap, the CLI with a failing build report, the
    measurement sheet of placements without bounds, the layout of captions, legends and the sheet's pages, the wording
    of the orientation"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="knapsack_report_cases_"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_fillet_is_no_hole(self):
        try:
            import cadquery as cq
        except ImportError:
            self.skipTest("cadquery is not installed")
        L = (cq.Workplane("XY").box(60, 40, 6, centered=(False, False, False))
             .union(cq.Workplane("XY").box(6, 40, 50, centered=(False, False, False))))
        L = L.edges("|Y").edges(cq.selectors.NearestToPointSelector((6, 20, 6))).fillet(3.0)     # inside corner
        plate = (cq.Workplane("XY").box(80, 40, 8).faces(">Z").workplane().pushPoints([(-25, 0), (25, 0)]).hole(10)
                 .faces(">Z").workplane().slot2D(20, 6).cutThruAll())                          # two holes, a slot
        for name, shape, want in (("lbr", L, []), ("plate", plate, [10.0, 10.0])):
            step = self.tmp / f"{name}.step"
            cq.exporters.export(shape, str(step))
            t = pc.load_file(str(step), qty=1)[0]
            pc.analyze(t)
            stl = self.tmp / f"{name}.stl"
            t.mesh.export(str(stl))
            m = pc.load_file(str(stl), qty=1)[0]
            pc.analyze(m)
            for tt, tol in ((t, 1e-3), (m, 0.05)):
                got = sorted(2 * h["radius_mm"] for h in tt.info["_holes"])
                self.assertEqual(len(got), len(want), (name, tt.source, tt.info["_holes"]))
                self.assertTrue(all(abs(a - b) < tol for a, b in zip(got, want)), (name, got))
            feats = [f["feature"] for f in kr.part_features(None, t, [])]
            self.assertEqual(any(f.startswith("Hole diameter") for f in feats), bool(want), feats)

    def test_cage_copies_no_close_gap_warning(self):
        summ, placed, unplaced, tl, s = boxes_job(self.tmp, [
            ("pin", trimesh.creation.cylinder(radius=2.0, height=14.0), 6), ("washer", trimesh.creation.box((8.0, 8.0, 2.0)), 5),
            ("block", trimesh.creation.box((40.0, 30.0, 20.0)), 2)], (220.0, 180.0, 130.0))
        caged = [p for p in placed if (p.template.info or {}).get("in_cage") and p.template.source != pc.CAGE_SRC]
        if not caged:
            self.skipTest("no small-parts cage in this pack")
        txt = text_of(kr.write_part_report_pdf(summ, placed, unplaced, tl, s, self.tmp / "cage_parts.pdf"), layout=False)
        flat = re.sub(r"\s+", " ", txt)
        self.assertRegex(flat, r"small.parts cage")
        for name in {p.template.name for p in caged}:
            sec = re.sub(r"\s+", " ", section_of(txt, name))
            self.assertNotIn("Check the powder between them", sec, name)      # packed at the cage gap by design
            self.assertNotIn("below the required", sec, name)

    def test_cli_tries_both_reports(self):
        import os
        from unittest import mock
        import knapsack
        stl = self.tmp / "cube.stl"
        trimesh.creation.box((30.0, 20.0, 10.0)).export(str(stl))
        out = self.tmp / "cli_fail"

        def boom(*a, **k):
            raise RuntimeError("simulated failure of the build report")
        args = [f"{stl}:2", "--box", *map(str, BOX), "--run-time", "quick", "--optimizer", "off", "--compact", "off",
                "--cross-section", "off", "--workers", "1", "--formats", "3mf", "--no-preview", "--quiet", "-o",
                str(out / "c"), "--report-pdf", str(out / "c_report.pdf"), "--report-parts", str(out / "c_parts.pdf")]
        import contextlib
        import io
        said = io.StringIO()
        with mock.patch.object(kr, "write_report_pdf", boom), contextlib.redirect_stdout(said), \
                mock.patch.dict(os.environ, {"KNAPSACK_LEARN_DIR": str(self.tmp / "learn")}):
            rc = knapsack.main(args)
        self.assertIn("the PDF report failed", said.getvalue())
        self.assertEqual(rc, 3)                                  # one report failed: 3, and 3 wins over 2
        self.assertFalse((out / "c_report.pdf").exists())
        self.assertTrue((out / "c_parts.pdf").exists())           # the other one is written all the same
        self.assertTrue((out / "c_measure.csv").exists())

    def test_measure_rows_without_bounds(self):
        import copy
        tmp = self.tmp / "spun"
        summ, placed, unplaced, tl, s = pack(tmp)
        # the bracket copies tilted alike (one up direction) with other Z spins, by hand (t kept)
        c, sn = np.cos(np.radians(20.0)), np.sin(np.radians(20.0))
        Rx = np.array([[1.0, 0, 0], [0, c, -sn], [0, sn, c]])
        qs = []
        for k, p in enumerate(placed):
            q = copy.copy(p)
            if q.template.name == "bracket":
                a = np.radians(90.0 * k)
                Rz = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1.0]])
                q.R = Rz @ Rx @ np.asarray(p.R, float)
            q.lo = q.hi = None                                     # placements without bounds (built by hand)
            qs.append(q)
        rows = kr.measure_rows(summ, qs, unplaced, tl, s)
        ext = [r for r in rows if r["feature"].startswith("Extent along")]
        self.assertEqual(len(ext), 3 * len(placed))               # every copy's X / Y / Z extents
        self.assertTrue(all(float(r["designed_mm"]) > 0 for r in ext))
        self.assertTrue(all(r["note"].startswith("source: ") for r in rows))
        hole = [r for r in rows if r["feature"].startswith("Hole diameter")]
        self.assertTrue(hole and all("B-rep, exact" in r["note"] for r in hole))
        txt = re.sub(r"\s+", " ", text_of(kr.write_part_report_pdf(summ, qs, unplaced, tl, s, tmp / "spun_parts.pdf",
                                                                   audit=[]), layout=False))
        self.assertNotIn("could not be completed", txt)
        import knapsack_v7 as v7
        for q in qs:                                             # every copy's tilt (the operator's) is on the page
            self.assertIn(f"{v7.tilt_of(q.R)['tilt_deg']:.1f}°", txt)

    def test_sheet_pages_captions_and_wording(self):
        # eight copies (two measurement tables), a plate that keeps its imported orientation, a plate spun about Z
        m = trimesh.creation.box((22.0, 16.0, 10.0))
        down = np.flatnonzero(m.face_normals @ [0, 0, -1] > 0.99).tolist()
        summ, placed, unplaced, tl, s = boxes_job(self.tmp, [
            ("box8", m, 8, dict(faces=[dict(role="cosmetic", face_ids=down)])),
            ("plate", trimesh.creation.box((80.0, 60.0, 4.0)), 2, dict(orientation="fixed"))], (220.0, 180.0, 130.0))
        pdf = kr.write_part_report_pdf(summ, placed, unplaced, tl, s, self.tmp / "sheet_parts.pdf", audit=[])
        self.assertEqual(overlapping_words(pdf), [])             # no caption or label over another one
        pages = page_texts(pdf)
        sheet = [x for x in pages if "box8: measurements" in x]
        self.assertGreaterEqual(len(sheet), 1)
        for x in sheet:                                          # no page of the sheet without its feature rows
            self.assertIn("Length L", x)
        last = next(x for x in sheet if "Inspector" in x)
        self.assertIn("#8", last)                                # the sign-off comes with the last table
        sec = re.sub(r"\s+", " ", section_of(text_of(pdf, layout=False), "plate"))
        self.assertIn("as imported", sec)                        # its tilt, not the rule book's lock
        self.assertNotIn("locked", sec)
        # a flat part spun about Z: the angle reads 'from X' as in every other case
        t = next(x for x in tl if x.name == "plate")
        a = np.radians(17.0)
        Rz = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1.0]])
        self.assertEqual(kr._axes_text(t, Rz), "long axis 17° from X, thin axis up")
        self.assertEqual(kr._copies_text([1, 2, 3, 4, 7, 8], 10), "#1-#4, #7, #8")
        # the settings lists reserve their real height (a long cooling advice ran into the footer)
        doc = kr._Doc("job", "footer", label="part reports")
        pg = doc.page("t")
        items = [("Cooling", "natural cooling +50 % extra time for warpage-prone parts (a, b, c); no fast cooling. " * 2),
                 ("Layer", "0.08 mm (the layer numbers of this report; the printer's setting decides)")]
        y = kr.kv_list(pg, kr.MX, 50.0, 86.0, items, size=7.0, key_w=27.0)
        self.assertAlmostEqual(y - 50.0, kr._kv_h(doc.ty, 86.0, items, 7.0, 27.0), places=6)


SETTINGS = dict(run_time="quick", optimize=False, compact=False, cross_section=False, attempts=1, workers=1,
                orient_level="fast", box=list(BOX), seed=0)


@unittest.skipIf(PDFTOTEXT is None, "pdftotext is not installed")
class PartReportApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import knapsack_app as ka
        cls.ka = ka
        cls.tmp = Path(tempfile.mkdtemp(prefix="knapsack_report_api_"))
        if hasattr(ka, "LEARN_DIR"):                             # knapsack 6.x app: keep its learning data out
            ka.LEARN_DIR = str(cls.tmp / "learn")
        cls.srv, cls.port = ka.serve(cls.tmp / "work", port=0)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        parts = []
        for name, ext, qty in (("block", (40, 30, 20), 3), ("bar", (120, 12, 8), 1)):
            data = trimesh.creation.box(ext).export(file_type="stl")
            p = cls.call("POST", f"/api/upload?name={name}.stl", data, ctype="application/octet-stream")[0][0]
            parts.append(dict(uid=p["uid"], qty=qty))
        cls.job = cls.call("POST", "/api/pack", dict(settings=SETTINGS, parts=parts, name="report_api"))[0]["id"]
        t0 = time.time()
        while True:
            j = cls.call("GET", f"/api/job/{cls.job}")[0]
            if j["status"] != "running":
                break
            if time.time() - t0 > 600:
                raise RuntimeError("packing took too long")
            time.sleep(0.5)
        assert j["status"] == "done", j.get("error")

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        getattr(cls.ka, "stop_share_worker", lambda: None)()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def call(cls, method, path, body=None, ctype="application/json", raw=False, expect=200):
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{cls.port}{path}", data=data, method=method,
                                     headers={"X-Knapsack": "1", "Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                code, out = r.status, r.read()
        except urllib.error.HTTPError as e:
            code, out = e.code, e.read()
        if expect is not None and code != expect:
            raise AssertionError(f"{method} {path}: {code} (expected {expect}): {out[:400]!r}")
        return out if raw else (json.loads(out) if out else None), code

    def test_export_parts(self):
        cfg = self.call("GET", "/api/config")[0]
        self.assertTrue(cfg["parts_report"])
        d, _ = self.call("POST", f"/api/job/{self.job}/export/parts", None)
        self.assertTrue(d["ok"])
        self.assertEqual(d["url"], f"/api/job/{self.job}/file/parts")
        pdf = self.call("GET", d["url"], raw=True)[0]
        self.assertEqual(pdf[:4], b"%PDF")
        (self.tmp / "api_parts.pdf").write_bytes(pdf)
        txt = text_of(self.tmp / "api_parts.pdf")
        for nm in ("block_1", "block_2", "block_3", "bar_1"):
            self.assertIn(nm, txt)
        m, _ = self.call("POST", f"/api/job/{self.job}/export/measure", None)
        self.assertEqual(m["seconds"], 0)                       # written with the part reports
        sheet = self.call("GET", m["url"], raw=True)[0].decode("utf-8-sig")
        self.assertTrue(sheet.startswith(",".join(kr.MEASURE_FIELDS)))
        self.assertIn("block_3", sheet)
        # both PDFs share one audit of the job
        p, _ = self.call("POST", f"/api/job/{self.job}/export/pdf", None)
        self.assertTrue(p["ok"])
        job = self.ka.STATE.jobs[self.job]
        self.assertIsNotNone(job.get("audit_rows"))


if __name__ == "__main__":
    unittest.main()
