"""unit tests of the part reports (knapsack 6, knapsack_report.write_part_report_pdf / write_measure_csv): a small packed
job (a STEP bracket with holes and a datum face role set through face ids, three copies; a block, two copies), the PDF
read back with pdftotext (every copy name, the centre coordinates of each copy, the section headings, the role with its
PASS / WARN, a hole-diameter row, the measurement form), the measurement CSV, an edited layout (a move through
knapsack_edit moves the printed coordinates), summary-only / empty / odd inputs without an ERROR section, the new
report_rows keys and the audit's copies lists, the CLI flag, and the app's export (ok, 409 while the edit draft is
invalid, dropped by a saved edit).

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
        for h in ("PART REPORTS", "Coordinate frame", "Position in the build", "Settings used",
                  "Faces for special treatment", "Warnings", "bracket: measurements", "block: measurements",
                  "Measured", "Inspector", "Signature", "FRONT", "No faces marked for special treatment"):
            self.assertIn(h, self.txt, h)
        self.assertNotIn("could not be completed", self.txt)
        self.assertLess(self.info["seconds"], 60)
        # the cover's table points at the sections (page numbers filled in)
        self.assertNotRegex(self.txt, r"\{m?pg:\d+\}")

    def test_face_role_judged_per_copy(self):
        import knapsack_audit as ka
        t = next(p.template for p in self.parts() if p.template.name == "bracket")
        flat = re.sub(r"\s+", " ", text_of(self.pdf, layout=False))
        self.assertIn("Datum / sealing face (down)", flat)
        import knapsack_rules as rb
        lim = rb.stair_limits(self.s.material, self.s.print_profile)
        for p in self.parts():
            if p.template is not t:
                continue
            fc = ka.face_checks(t, p.R, self.s.material, lim)
            self.assertEqual(len(fc), 1)
            self.assertIn(fc[0]["reason"][:24], flat)
            self.assertIn("PASS" if fc[0]["ok"] else "WARN", flat)

    def test_hole_rows_and_measure_csv(self):
        self.assertRegex(self.txt, r"Hole diameter \(x2\).*\b8\.00\b")
        with open(self.csv, newline="") as f:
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

    def test_edited_layout_moves_the_coordinates(self):
        import knapsack_edit as ke
        lay = ke.EditLayout(self.placed, self.unplaced, self.tl, self.s, summary=self.summ)
        res = lay.validate([])
        name = "block_1"
        p0 = next(p for p in res["parts"] if p["name"] == name)
        moves = None
        for a in (0, 1, 2):
            for sg in (1, -1):
                d = [0.0, 0.0, 0.0]
                d[a] = 3.0 * sg
                if lay.validate([dict(op="move", part=name, d=d)])["ok"]:
                    moves = [dict(op="move", part=name, d=d)]
                    break
            if moves:
                break
        if not moves:
            self.skipTest("no free direction")
        S, placed, _ = lay.build(moves, final=True)
        S.pop("_trapped", None)
        pdf = kr.write_part_report_pdf(S, placed, lay.unplaced, self.tl, self.s, self.tmp / "edited_parts.pdf")
        txt = text_of(pdf)
        q = next(p for p in placed if p.name == name)
        c_new, c_old = centre(q), (np.asarray(p0["lo"]) + np.asarray(p0["hi"])) / 2
        self.assertAlmostEqual(float(np.abs(c_new - c_old).max()), 3.0, places=3)
        row = [ln for ln in txt.splitlines() if name in ln and all(f"{x:.1f}" in ln for x in c_new)]
        self.assertTrue(row, f"the moved copy's new centre {np.round(c_new, 1)} is not printed")
        self.assertNotIn("could not be completed", txt)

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
        with open(out / "c_measure.csv") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual({r_["copy"] for r_ in rows}, {"cube_1", "cube_2"})


SETTINGS = dict(run_time="quick", optimize=False, compact=False, cross_section=False, attempts=1, workers=1,
                orient_level="fast", box=list(BOX), seed=0)


@unittest.skipIf(PDFTOTEXT is None, "pdftotext is not installed")
class PartReportApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import knapsack_app as ka
        cls.ka = ka
        cls.tmp = Path(tempfile.mkdtemp(prefix="knapsack_report_api_"))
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
        cls.ka.stop_share_worker()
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

    def V(self, moves, expect=200):
        return self.call("POST", f"/api/job/{self.job}/edit/validate", dict(moves=moves), expect=expect)[0]

    def test_export_parts(self):
        cfg = self.call("GET", "/api/config")[0]
        self.assertTrue(cfg["parts_report"])
        self.assertEqual(set(cfg["face_role_labels"]), set(cfg["face_role_colors"]))
        # an invalid draft of the layout editor blocks the export (409); valid again, the export works
        r0 = self.V([])
        a, b = [p for p in r0["parts"] if p["name"] in ("block_1", "block_2")]
        d = list((np.array(b["lo"]) + b["hi"]) / 2 - (np.array(a["lo"]) + a["hi"]) / 2)
        self.assertFalse(self.V([dict(op="move", part=a["name"], d=d)])["ok"])
        e, _ = self.call("POST", f"/api/job/{self.job}/export/parts", None, expect=409)
        self.assertIn("blocked", e["error"])
        self.assertTrue(self.V([])["ok"])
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
        sheet = self.call("GET", m["url"], raw=True)[0].decode()
        self.assertTrue(sheet.startswith(",".join(kr.MEASURE_FIELDS)))
        self.assertIn("block_3", sheet)
        # both PDFs share one audit of the job
        p, _ = self.call("POST", f"/api/job/{self.job}/export/pdf", None)
        self.assertTrue(p["ok"])
        job = self.ka.STATE.jobs[self.job]
        self.assertIsNotNone(job.get("audit_rows"))
        # a saved edit drops them: made again from the edited layout
        r0 = self.V([])
        top = max(r0["parts"], key=lambda q: q["hi"][0])
        room = BOX[0] - 10 - 0.05 - top["hi"][0]
        if room < 1.0:
            self.skipTest("no room in +x")
        moves = [dict(op="move", part=top["name"], d=[round(min(room - 0.2, 5.0), 2), 0, 0])]
        S = self.call("POST", f"/api/job/{self.job}/edit/save", dict(moves=moves))[0]["summary"]
        for k in ("parts", "measure", "pdf"):
            self.assertNotIn(k, S["files"])
        self.assertNotIn("audit_rows", job)
        d, _ = self.call("POST", f"/api/job/{self.job}/export/parts", None)
        self.assertGreater(d["seconds"], 0)


if __name__ == "__main__":
    unittest.main()
