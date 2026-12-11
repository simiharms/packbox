"""
knapsack 7 app (spec 7.4): the endpoints of knapsack_app on an in-process server (port 0, as the testbench does) -
consumers, coerced part rules, the rule-book panel, the pre-check, the build ID check, packing with meta, the consumer
reports' export and their restore after a restart, the removed routes, the config flags, the deleted modules, the
launchers, and running next to knapsack 6 (the shutdown header, bind never stopping a 6.x window).

One small job is packed (three small parts of invented consumers). The rule-book panel and the consumer reports come
from other modules (knapsack_rulepanel, knapsack_report_consumer): while one is missing its endpoint must answer 501;
the export route itself is also tested against a stand-in writer, so its zip, skipped and restore logic is covered
either way.
"""
from __future__ import annotations

import importlib, importlib.util, json, re, shutil, sys, tempfile, threading, time, types, unittest, urllib.error, \
    urllib.request, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import knapsack_app as ka            # noqa: E402

# invented names only (spec: the privacy rule)
NAMES4 = ["pa12_hp-Anna_Muster-100001_O1-bracket.stl", "ultrasint_tpu01_basf-Ben_Beispiel-100002_O1-phone-case-17_original.stl",
          "pa12_hp-Chloé_Exemple-100003_O2-clip.stl", "pa12_hp-Jürgen_Größe-100004_O1-Halter 2.stl"]
PACK = [("pa12_hp-Anna_Muster-100001_O1-bracket.stl", (30, 20, 10)), ("pa12_hp-Ben_Beispiel-100002_O1-pin.stl", (16, 16, 24)),
        ("pa12.stl", (14, 14, 6))]
SETTINGS = dict(box=[150, 120, 100], run_time="quick", optimizer_time=2, compact=False, cross_section=False, attempts=1,
                workers=1, orient_level="fast", seed=0)
BUILD = "test_build_1"
# routes knapsack 7 dropped; {job} and {uid} are filled with a real job and a real part: with made-up ids a route that
# still existed would answer 404 as well (unknown job / part), and the test could not fail
REMOVED_GET = ["/api/learn/status", "/api/share/status", "/api/job/{job}/flag", "/api/job/{job}/rate"]
REMOVED_POST = ["/api/job/{job}/edit/save", "/api/part/{uid}/region", "/api/learn/label", "/api/share/send",
                "/api/job/{job}/flag"]


def stl(size):
    return trimesh.creation.box(size).export(file_type="stl")


class FakeConsumerWriter:
    """a stand-in for knapsack_report_consumer (spec 6.1 contract): one tiny PDF per consumer with a placed copy,
    zipped; the consumers in fail are skipped as the real writer skips a report that failed"""
    def __init__(self, fail=()):
        self.fail = set(fail)
        self.calls = 0

    def module(self):
        m = types.ModuleType("knapsack_report_consumer")
        m.write_consumer_reports = self.write
        return m

    def write(self, summary, placed, unplaced, templates, settings, out_dir, build, audit=None, meta=None, zip_path=None):
        import knapsack_names as kn
        self.calls += 1
        out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
        rows = [r for r in summary.get("consumers") or [] if (r.get("copies_placed") or 0) > 0]
        names = kn.consumer_pdf_names(build, rows)
        files, skipped = [], []
        for r in rows:
            if r.get("key") in self.fail:
                skipped.append(dict(key=r.get("key"), reason="could not be written (see the server log)"))
                continue
            p = out_dir / names[r.get("key")]
            p.write_bytes(b"%PDF-1.4\n% stand-in\n")
            files.append(dict(key=r.get("key"), display=r.get("display"), code=r.get("code"), path=str(p)))
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                z.write(f["path"], Path(f["path"]).name)
        return dict(zip=str(zip_path), files=files, skipped=skipped, seconds=0.0)


class AppV7Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="knapsack_app_v7_"))
        cls.branding0 = ka.BRANDING
        ka.BRANDING = cls.tmp / "branding"
        cls.work = cls.tmp / "work"
        cls.srv, cls.port = ka.serve(cls.work, port=0)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        uids = [cls.upload(n, stl(s))["uid"] for n, s in PACK]
        d, _ = cls.call("POST", "/api/pack", dict(settings=SETTINGS, parts=[dict(uid=u, qty=1) for u in uids],
                                                  meta=dict(build_id=BUILD, printer="Custom box", material_check="warn")))
        cls.job = d["id"]
        t0 = time.time()
        while True:
            j, _ = cls.call("GET", f"/api/job/{cls.job}")
            if j["status"] != "running":
                break
            if time.time() - t0 > 600:
                raise RuntimeError("packing took too long")
            time.sleep(0.5)
        assert j["status"] == "done", j.get("error")
        cls.summary = j["summary"]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        ka.BRANDING = cls.branding0
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def call(cls, method, path, body=None, ctype="application/json", raw=False, expect=200, headers=None, port=None):
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        hdr = {"X-Knapsack": "1", "Content-Type": ctype, **(headers or {})}
        req = urllib.request.Request(f"http://127.0.0.1:{port or cls.port}{path}", data=data, method=method, headers=hdr)
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                code, out = r.status, r.read()
        except urllib.error.HTTPError as e:
            code, out = e.code, e.read()
        if expect is not None and code != expect:
            raise AssertionError(f"{method} {path}: {code} (expected {expect}): {out[:400]!r}")
        if raw:
            return out, code
        try:
            return (json.loads(out) if out else None), code
        except ValueError:
            return out, code

    @classmethod
    def upload(cls, name, data):
        d, _ = cls.call("POST", "/api/upload?name=" + urllib.request.quote(name), data, ctype="application/octet-stream")
        return d[0]

    def clear_parts(self):
        """no uploaded part (the packed job keeps its own copies of its parts)"""
        for p in self.call("GET", "/api/parts")[0]:
            self.call("DELETE", f"/api/part/{p['uid']}")

    # ------------------------------------------------------------------ consumers and part rules
    def test_consumers(self):
        self.clear_parts()
        uids = [self.upload(n, stl((20, 10, 5)))["uid"] for n in NAMES4]
        d, _ = self.call("GET", "/api/consumers?material=PA12")
        self.assertEqual([r["code"] for r in d["consumers"]], ["A", "B", "C", "D"])
        self.assertEqual([r["display"] for r in d["consumers"]], ["Anna Muster", "Ben Beispiel", "Chloé Exemple", "Jürgen Größe"])
        self.assertEqual(d["parts"][uids[0]], "anna muster|100001")
        self.assertEqual(d["material"][uids[1]]["status"], "mismatch")       # a TPU file on a PA12 build
        self.assertEqual(d["material"][uids[0]]["status"], "ok")
        self.assertTrue(all(r["color"].startswith("#") and r["texture"] == 0 for r in d["consumers"]))
        parts = {p["uid"]: p for p in self.call("GET", "/api/parts")[0]}
        self.assertEqual(parts[uids[3]]["file"]["consumer"], "Jürgen Größe")
        self.assertEqual(parts[uids[3]]["file"]["part"], "Halter 2")
        self.assertNotIn("name_hint", parts[uids[3]]["file"])
        # a part with quantity 0 is not in the build's table
        self.call("POST", f"/api/part/{uids[0]}/rules", dict(qty=0))
        d, _ = self.call("GET", "/api/consumers")
        self.assertEqual([r["display"] for r in d["consumers"]], ["Ben Beispiel", "Chloé Exemple", "Jürgen Größe"])
        self.clear_parts()

    def test_rules_coerced(self):
        uid = self.upload("pa12_hp-Anna_Muster-100001_O2-plate.stl", stl((40, 30, 4)))["uid"]
        R = [[1, 0, 0], [0, 0, -1], [0, 1, 0]]
        d, _ = self.call("POST", f"/api/part/{uid}/rules", dict(orientation="fixed", R=R, grouping="grouped", critical=True,
                                                                 quality=0.8, priority="look", gap=9, faces=[{"role": "cosmetic"}],
                                                                 load_axis=[1, 0, 0], holes_critical=True, qty=3))
        self.assertEqual(d["rules"], {"orientation": "upright", "R": R, "grouping": "grouped"})
        self.assertEqual(d["qty"], 3)
        parts = {p["uid"]: p for p in self.call("GET", "/api/parts")[0]}
        self.assertEqual(parts[uid]["rules"], {"orientation": "upright", "R": R, "grouping": "grouped"})
        # the identity is no rotation of the operator; a mirror image is dropped with a warning
        d, _ = self.call("POST", f"/api/part/{uid}/rules", dict(orientation="auto", R=np.eye(3).tolist()))
        self.assertEqual(d["rules"], {"orientation": "upright"})
        d, _ = self.call("POST", f"/api/part/{uid}/rules", dict(R=[[-1, 0, 0], [0, 1, 0], [0, 0, 1]]))
        self.assertEqual(d["rules"], {"orientation": "upright"})
        self.assertIn("mirror", d["warning"])
        self.call("DELETE", f"/api/part/{uid}")

    def test_part_rules_keeps_R(self):
        R = [[0.0, 0.0, 1.0], [0.0, 1.0, 0.0], [-1.0, 0.0, 0.0]]
        for mode in ("fixed", "upright", "auto", "free"):
            r = ka.part_rules({"orientation": mode, "R": R})
            self.assertEqual(r["orientation"], "upright")
            np.testing.assert_allclose(r["R"], R, atol=1e-9)
        self.assertEqual(ka.part_rules({"orientation": "fixed"}), {"orientation": "upright"})
        self.assertEqual(ka.entry_rules({"uid": "x", "qty": 2}), None)
        self.assertEqual(ka.entry_rules({"uid": "x", "rules": {"grouping": "grouped", "critical": True}}),
                         {"orientation": "upright", "grouping": "grouped"})
        self.assertEqual(ka.SETTINGS_GROUPS["part"], ["qty", "grouping"])

    # ------------------------------------------------------------------ rule-book panel and pre-check
    def test_rulebook(self):
        uid = self.upload("pa12_hp-Anna_Muster-100001_O3-rail.stl", stl((120, 12, 8)))["uid"]
        R = "1,0,0,0,0.8660254,-0.5,0,0.5,0.8660254"
        if importlib.util.find_spec("knapsack_rulepanel") is None:
            d, code = self.call("GET", f"/api/part/{uid}/rulebook?R={R}&full=1", expect=501)
            self.assertIn("knapsack_rulepanel", d["error"])
        else:
            d, _ = self.call("GET", f"/api/part/{uid}/rulebook?R={R}&full=1&settings=" + urllib.request.quote(json.dumps(SETTINGS)))
            for k in ("uid", "R", "full", "ms", "tilt", "fits", "counts", "rules", "na", "faces", "mask", "issues"):
                self.assertIn(k, d)
            self.assertAlmostEqual(d["tilt"]["tilt_deg"], 30.0, places=2)
            for r in d["rules"]:
                for k in ("id", "status", "value", "sources", "highlight"):
                    self.assertIn(k, r)
            q, _ = self.call("GET", f"/api/part/{uid}/rulebook?R={R}&full=0")
            self.assertNotIn("mask", q)
            # R travels in R= only: the part's stored rules stay as they were
            self.assertEqual({p["uid"]: p for p in self.call("GET", "/api/parts")[0]}[uid]["rules"], {"orientation": "upright"})
        self.call("GET", f"/api/part/{uid}/rulebook?R=1,2,3", expect=400)
        self.call("DELETE", f"/api/part/{uid}")

    def test_precheck(self):
        self.clear_parts()
        bar = self.upload("pa12_hp-Anna_Muster-100001_O1-bar.stl", stl((500, 20, 20)))["uid"]
        tpu = self.upload("ultrasint_tpu01_basf-Ben_Beispiel-100002_O1-case.stl", stl((30, 30, 10)))["uid"]
        near = self.upload("pa12_hp-Anna_Muster-bracket.stl", stl((30, 20, 10)))["uid"]
        d, _ = self.call("GET", "/api/precheck?settings=" + urllib.request.quote(json.dumps({"material": "PA12"})))
        self.assertEqual([m["uid"] for m in d["material"]], [tpu])
        self.assertIn("TPU", d["material"][0]["text"])
        self.assertEqual([m["uid"] for m in d["near_miss"]], [near])
        self.assertEqual(d["near_miss"][0]["label"], "– bracket")
        self.assertNotIn("Muster", json.dumps(d["near_miss"]))       # the near-miss label carries no name
        if d["unfit"] is None:                                      # knapsack_rulepanel.fits_any missing
            self.assertIn("fits_any", d["unfit_note"])
        else:
            self.assertEqual([u["uid"] for u in d["unfit"]], [bar])
            self.assertGreater(max(d["unfit"][0]["need_mm"]), 360)
            self.assertEqual(d["tight"], [])
        d, _ = self.call("GET", "/api/precheck?material_check=off&settings=" + urllib.request.quote(json.dumps({"material": "PA12"})))
        self.assertEqual(d["material"], [])
        # a block 50 mm tall in a box with 0.3 mm of spare height: the packer's millimetre test lets it through, its
        # grid may not (knapsack_rulepanel.fits_any 'tight'); it is a warning of its own, not an unfit part
        block = self.upload("pa12_hp-Ben_Beispiel-100002_O2-block.stl", stl((60, 40, 50)))["uid"]
        low = urllib.request.quote(json.dumps({"material": "PA12", "box": [380, 284, 70.3]}))
        d, _ = self.call("GET", "/api/precheck?material_check=off&settings=" + low)
        if d["unfit"] is not None:
            self.assertEqual([(u["uid"], u["label"], u["copies"]) for u in d["tight"]], [(block, "B block", 1)])
            self.assertIn("may leave it unplaced", d["tight"][0]["text"])
            self.assertNotIn(block, [u["uid"] for u in d["unfit"]])
            fits = self.call("GET", f"/api/part/{block}/rulebook?full=0&settings=" + low)[0]["fits"]
            self.assertEqual((fits["any_turn"], fits["tight"]), (True, True))
        self.clear_parts()

    # ------------------------------------------------------------------ packing: meta, build ID
    def test_pack_meta(self):
        s = self.summary
        self.assertEqual(s["build"]["id"], BUILD)
        self.assertEqual(s["build"]["printer"], "Custom box")
        self.assertEqual(ka.STATE.jobs[self.job]["name"], BUILD)
        self.assertEqual([r["code"] for r in s["consumers"]], ["A", "B", "–"])
        cons = {r["part"]: r["consumer"] for r in s["parts"]}
        self.assertTrue(all(k is not None for n, k in cons.items() if "Muster" in n or "Beispiel" in n), cons)
        self.assertIn("pa12_1", cons)
        self.assertIsNone(cons["pa12_1"])                            # pa12.stl: no consumer name
        self.assertTrue(Path(s["files"]["json"]).name.startswith(BUILD))
        jd = json.loads(Path(s["files"]["json"]).read_text())
        self.assertEqual(jd["build"]["id"], BUILD)
        # the pinned settings reached the engine
        st = ka.STATE.jobs[self.job]["settings"]
        self.assertFalse(st.learn_log)
        self.assertEqual(st.priority, "balanced")

    def test_build_id_refused(self):
        uid = self.upload("pa12_hp-Chloé_Exemple-100003_O2-clip.stl", stl((20, 10, 5)))["uid"]
        parts = [dict(uid=uid, qty=1)]
        for bid in ("exemple_run", "build_100003", "chloe-1"):
            d, _ = self.call("POST", "/api/pack", dict(settings=SETTINGS, parts=parts, meta=dict(build_id=bid)), expect=400)
            self.assertIn("consumer's name or order number", d["error"])
        d, _ = self.call("POST", "/api/pack", dict(settings=SETTINGS, parts=parts, meta=dict(build_id="no spaces here")), expect=400)
        self.assertIn("1-60 characters", d["error"])
        self.assertIsNone(ka.STATE.busy)
        self.call("DELETE", f"/api/part/{uid}")

    # ------------------------------------------------------------------ the consumer reports
    def _reset_consumer_files(self):
        job = ka.STATE.jobs[self.job]
        files = job["summary"]["files"]
        for k in [k for k in files if k == "consumers" or k.startswith("consumer_")]:
            files.pop(k)
        job["summary"].pop("consumer_reports", None)

    def test_export_consumers_route(self):
        """the export route against a stand-in writer: one consumer forced to fail -> 200 with that consumer in
        skipped and the others in the zip; consumer/<i>.pdf; <stem>_consumers.json; a restart serves the PDFs again"""
        fake = FakeConsumerWriter(fail={"ben beispiel|100002"})
        saved = sys.modules.get("knapsack_report_consumer")
        sys.modules["knapsack_report_consumer"] = fake.module()
        try:
            self._reset_consumer_files()
            d, _ = self.call("POST", f"/api/job/{self.job}/export/consumers")
            self.assertTrue(d["ok"])
            self.assertEqual(d["n"], 2)
            self.assertEqual([(s["code"], s["display"]) for s in d["skipped"]], [("B", "Ben Beispiel")])
            self.assertEqual(sorted(f["i"] for f in d["files"]), ["0", "u"])
            z, _ = self.call("GET", d["url"], raw=True)
            zp = self.tmp / "c.zip"
            zp.write_bytes(z)
            self.assertEqual(sorted(zipfile.ZipFile(zp).namelist()), [f"{BUILD}_Anna_Muster.pdf", f"{BUILD}_unassigned.pdf"])
            pdf, _ = self.call("GET", f"/api/job/{self.job}/consumer/0.pdf", raw=True)
            self.assertTrue(pdf.startswith(b"%PDF"))
            self.call("GET", f"/api/job/{self.job}/consumer/u.pdf", raw=True)
            self.call("GET", f"/api/job/{self.job}/consumer/1.pdf", expect=404)     # Ben's report was skipped
            # a second export answers with the written zip
            d2, _ = self.call("POST", f"/api/job/{self.job}/export/consumers")
            self.assertEqual((d2["seconds"], fake.calls), (0, 1))
            out = Path(ka.STATE.jobs[self.job]["out"])
            idx = json.loads((out.parent / f"{out.stem}_consumers.json").read_text())
            self.assertEqual([f["i"] for f in idx["files"]], ["0", "u"])
            self.assertFalse(any(Path(f["file"]).is_absolute() for f in idx["files"]))
            # restart: load_jobs on the same work folder serves the consumer PDFs again
            old = ka.STATE
            ka.STATE = ka.State(self.work)
            try:
                files = ka.STATE.jobs[self.job]["summary"]["files"]
                self.assertTrue(Path(files["consumers"]).is_file())
                self.assertTrue(Path(files["consumer_0"]).is_file())
                pdf, _ = self.call("GET", f"/api/job/{self.job}/consumer/0.pdf", raw=True)
                self.assertTrue(pdf.startswith(b"%PDF"))
                self.assertEqual(ka.STATE.jobs[self.job]["summary"]["consumer_reports"]["skipped"][0]["code"], "B")
            finally:
                ka.STATE = old
            # every report failing: 500, and nothing is kept
            fake.fail = {"anna muster|100001", "ben beispiel|100002", None}
            self._reset_consumer_files()
            d, _ = self.call("POST", f"/api/job/{self.job}/export/consumers", expect=500)
            self.assertIn("no consumer report", d["error"])
            self.assertNotIn("consumers", ka.STATE.jobs[self.job]["summary"]["files"])
        finally:
            if saved is None:
                sys.modules.pop("knapsack_report_consumer", None)
            else:
                sys.modules["knapsack_report_consumer"] = saved
            self._reset_consumer_files()

    def test_export_consumers_real(self):
        if importlib.util.find_spec("knapsack_report_consumer") is None:
            d, _ = self.call("POST", f"/api/job/{self.job}/export/consumers", expect=501)
            self.assertIn("knapsack_report_consumer", d["error"])
            self.assertFalse(self.call("GET", "/api/config")[0]["consumer_reports"])
            return
        self._reset_consumer_files()
        d, _ = self.call("POST", f"/api/job/{self.job}/export/consumers")
        z, _ = self.call("GET", d["url"], raw=True)
        zp = self.tmp / "real.zip"
        zp.write_bytes(z)
        names = sorted(zipfile.ZipFile(zp).namelist())
        self.assertEqual(names, sorted([f"{BUILD}_Anna_Muster.pdf", f"{BUILD}_Ben_Beispiel.pdf", f"{BUILD}_unassigned.pdf"]))
        pdf, _ = self.call("GET", f"/api/job/{self.job}/consumer/0.pdf", raw=True)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self._reset_consumer_files()

    # ------------------------------------------------------------------ what knapsack 7 removed
    def test_removed_routes(self):
        uid = self.upload("pa12_hp-Anna_Muster-100001_O2-tab.stl", stl((12, 10, 4)))["uid"]
        ids = dict(job=self.job, uid=uid)
        # the ids are real: the routes that stay answer for them
        self.call("GET", "/api/job/{job}".format(**ids), expect=200)
        self.call("GET", "/api/part/{uid}/mesh.glb".format(**ids), raw=True, expect=200)
        for p in REMOVED_GET:
            self.call("GET", p.format(**ids), expect=404)
        for p in REMOVED_POST:
            self.call("POST", p.format(**ids), {}, expect=404)
        self.call("DELETE", f"/api/part/{uid}")

    def test_config(self):
        c, _ = self.call("GET", "/api/config")
        for k in ("learn", "edit", "edit_ops", "orient_edit", "priorities", "orient_rules", "face_role_colors"):
            self.assertNotIn(k, c)
        self.assertTrue(c["v7"])
        self.assertTrue(c["version"].startswith("7."))
        for k in ("consumer_reports", "logo", "turn_steps", "pinned", "rulebook_panel"):
            self.assertIn(k, c)
        self.assertEqual(c["turn_steps"], {"fast": 90.0, "normal": 45.0, "thorough": 15.0})
        # the step the release comparison chose is the browser's default, and a request without one packs with it
        self.assertEqual(c["defaults"]["orient_level"], "fast")
        self.assertEqual(ka.request_settings({}).orient_level, "fast")
        self.assertEqual(ka.request_settings({"orient_level": "normal"}).orient_level, "normal")
        # the text on the pinned settings names the step of each "Turns about Z" level
        self.assertEqual(set(c["pinned_texts"]), set(c["turn_steps"]))
        for lvl, step in c["turn_steps"].items():
            self.assertIn(f"({step:g}° steps)", c["pinned_texts"][lvl])
        self.assertEqual(c["pinned_texts"][c["defaults"]["orient_level"]], c["pinned_text"])   # the default step
        self.assertEqual(c["cage_source"], "(generated cage)")      # the cage keeps its own look in Consumers mode
        self.assertNotIn("priority", c["settings_groups"]["build"])
        self.assertNotIn("relax_orientation", c["settings_groups"]["run"])

    def test_modules_deleted(self):
        for m in ("knapsack_learn", "knapsack_edit", "knapsack_share", "knapsack_collect"):
            self.assertIsNone(importlib.util.find_spec(m), m)
        for f in ("learn.js", "training.js", "editor.js", "feedback.js"):
            self.assertFalse((ROOT / "web" / f).exists(), f)
        idx = (ROOT / "web" / "index.html").read_text()
        for el in ("learn-dlg", "train-dlg", "edit-card", "flag-btn", "pd-tabs", "pd-goal", "priority", "relax", "loosen"):
            self.assertNotIn(f'id="{el}"', idx)

    def test_logo(self):
        import matplotlib.image as mpimg
        self.call("GET", "/api/branding/logo", expect=404)
        p = self.tmp / "logo_in.png"
        mpimg.imsave(p, np.ones((40, 160, 4)))
        d, _ = self.call("POST", "/api/branding/logo", p.read_bytes(), ctype="image/png")
        self.assertEqual((d["width"], d["height"]), (160, 40))
        self.assertTrue(self.call("GET", "/api/config")[0]["logo"])
        png, _ = self.call("GET", "/api/branding/logo", raw=True)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.call("POST", "/api/branding/logo", b"not an image", ctype="image/png", expect=400)
        self.call("DELETE", "/api/branding/logo")
        self.assertFalse(self.call("GET", "/api/config")[0]["logo"])

    # ------------------------------------------------------------------ next to knapsack 6
    def test_launchers_v7(self):
        for f in ("start_knapsack_app.command", "start_knapsack_app.sh", "start_knapsack_app.bat", "pack_dropped_files.bat"):
            t = (ROOT / f).read_text(errors="replace")
            self.assertIsNone(re.search(r"\.knapsack/venv|knapsack\\venv", t), f)
            self.assertNotIn("8765", t, f)
        self.assertIn('VENV="$HOME/.knapsack7/venv"', (ROOT / "start_knapsack_app.command").read_text())
        self.assertIn("knapsack7\\venv", (ROOT / "start_knapsack_app.bat").read_text())
        self.assertIn("knapsack7\\venv", (ROOT / "pack_dropped_files.bat").read_text())
        self.assertIn("8800", (ROOT / "start_knapsack_app.bat").read_text())
        self.assertEqual(ka.DEFAULT_PORT, 8800)

    def test_shutdown_needs_major_header(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), ka.Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        saved = ka.SERVER
        ka.SERVER = srv
        try:
            d, _ = self.call("POST", "/api/shutdown", {}, expect=403, port=port)
            self.assertIn("X-Knapsack-Major", d["error"])
            self.call("GET", "/api/config", port=port)                    # still running
            self.call("POST", "/api/shutdown", {}, headers={"X-Knapsack-Major": "6"}, expect=403, port=port)
            self.call("POST", "/api/shutdown", {}, headers={"X-Knapsack-Major": "7"}, port=port)
            th.join(10)
            self.assertFalse(th.is_alive())
        finally:
            ka.SERVER = saved
            srv.server_close()

    def _fake_knapsack(self, version):
        """a server that answers /api/config like a knapsack of that version and records shutdown requests (it stops
        on one)"""
        seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = json.dumps(dict(app="knapsack", version=version, presets={}, busy=False)).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                seen.append(dict(self.headers))
                self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")
                threading.Thread(target=lambda: (fake.shutdown(), fake.server_close()), daemon=True).start()

        fake = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        return fake, seen

    def test_bind_never_stops_6x(self):
        fake, seen = self._fake_knapsack("6.3")
        port = fake.server_address[1]
        try:
            srv, got = ka.bind("127.0.0.1", port)
            srv.server_close()
            self.assertNotEqual(got, port)
            self.assertEqual(seen, [])
        finally:
            fake.shutdown(); fake.server_close()

    def test_bind_takes_over_7x(self):
        fake, seen = self._fake_knapsack("7.0")
        port = fake.server_address[1]
        try:
            srv, got = ka.bind("127.0.0.1", port)
            srv.server_close()
            self.assertEqual(got, port)
            self.assertEqual(len(seen), 1)
            hd = {k.lower(): v for k, v in seen[0].items()}
            self.assertEqual((hd.get("x-knapsack"), hd.get("x-knapsack-major")), ("1", "7"))
        finally:
            fake.server_close()


if __name__ == "__main__":
    unittest.main()
