"""API test of the layout editor (knapsack 5 feature 4) on the in-process app server: a packed job, validate (unedited,
collision, out of the box), export blocked while a part is invalid, save refused while invalid, a valid edit saved
(summary.manual_edits, the viewer file, CSV / JSON at once; STEP / 3MF / PDF made again from the edited layout),
reset to the packed layout, a restored job (410), and the training box of the Learning view (layout, viewer file,
validate, save as a label - with knapsack_learn.label_layout_edit when the learning module has it, else 501).

    python -m unittest discover -s test -p "test_edit_api.py"        (about a minute)
"""
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np
import trimesh

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_app as ka  # noqa: E402
import knapsack_learn as kl  # noqa: E402

SETTINGS = dict(run_time="quick", optimize=False, compact=False, cross_section=False, attempts=1, workers=1,
                orient_level="fast", box=[220, 180, 130], seed=0)


class EditApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="knapsack_edit_api_"))
        ka.LEARN_DIR = str(cls.tmp / "learn")
        cls.srv, cls.port = ka.serve(cls.tmp / "work", port=0)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        parts = []
        for name, ext, qty in (("block", (40, 30, 20), 4), ("bar", (120, 12, 8), 1), ("solid", (60, 50, 40), 1), ("cube", (6, 6, 6), 2)):
            data = trimesh.creation.box(ext).export(file_type="stl")
            p = cls.call("POST", f"/api/upload?name={name}.stl", data, ctype="application/octet-stream")[0][0]
            parts.append(dict(uid=p["uid"], qty=qty))
        d = cls.call("POST", "/api/pack", dict(settings=SETTINGS, parts=parts, name="edit_api"))[0]
        cls.job = d["id"]
        t0 = time.time()
        while True:
            j = cls.call("GET", f"/api/job/{cls.job}")[0]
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
        ka.stop_share_worker()            # serve() started the outbox worker: it must not outlive this test's folder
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

    def part(self, res, name):
        return next(p for p in res["parts"] if p["name"] == name)

    def free_move(self, res, name):
        s = SETTINGS
        p = self.part(res, name)
        for a in (0, 1, 2):
            for sg in (1, -1):
                d = [0.0, 0.0, 0.0]
                d[a] = 3.0 * sg
                r = self.V([dict(op="move", part=name, d=d)])
                if r["ok"]:
                    return d, r
        self.skipTest("no free direction")

    def test_1_validate_and_block(self):
        r0 = self.V([])
        self.assertTrue(r0["ok"])
        self.assertAlmostEqual(r0["summary"]["objective"]["J"], self.summary["objective"]["J"], places=3)
        self.assertLess(r0["timing"]["total_ms"], 1000)
        a, b = self.part(r0, "block_1"), self.part(r0, "block_2")
        d = list((np.array(b["lo"]) + b["hi"]) / 2 - (np.array(a["lo"]) + a["hi"]) / 2)
        bad = [dict(op="move", part="block_1", d=d)]
        r = self.V(bad)
        self.assertFalse(r["ok"])
        self.assertEqual(sorted(r["invalid"])[:2], ["block_1", "block_2"])
        # export blocked, save refused while invalid
        e, code = self.call("POST", f"/api/job/{self.job}/export/step", None, expect=409)
        self.assertIn("blocked", e["error"])
        e, code = self.call("POST", f"/api/job/{self.job}/edit/save", dict(moves=bad), expect=409)
        self.assertIn("invalid", e["error"])
        # out of the box
        r = self.V([dict(op="move", part="solid_1", d=[0, 0, -300])])
        self.assertTrue(any("floor clearance" in x for x in self.part(r, "solid_1")["reasons"]))
        # valid again: the block is lifted
        r = self.V([])
        self.assertTrue(r["ok"])
        self.call("GET", f"/api/job/{self.job}/file/csv", raw=True)
        # bad requests
        self.call("POST", f"/api/job/{self.job}/edit/validate", dict(moves=[dict(op="move", part="nope_1", d=[1, 0, 0])]), expect=400)
        self.call("POST", f"/api/job/{self.job}/edit/validate", dict(moves="x"), expect=400)
        self.call("POST", "/api/job/nope/edit/validate", dict(moves=[]), expect=404)
        # no X-Knapsack header and a simple content type: refused like every other POST
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/job/{self.job}/edit/save", data=b"{}", method="POST",
                                     headers={"Content-Type": "text/plain"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=30)
        self.assertEqual(cm.exception.code, 403)

    def test_1b_close_lifts_block(self):
        """an invalid draft blocks the exports and the report downloads (not the 3D view's file); the editor closing
        (Close, a reload, a closed tab: POST edit/close) drops the draft, so the saved layout may be exported again"""
        r0 = self.V([])
        a, b = self.part(r0, "block_1"), self.part(r0, "block_2")
        d = list((np.array(b["lo"]) + b["hi"]) / 2 - (np.array(a["lo"]) + a["hi"]) / 2)
        self.assertFalse(self.V([dict(op="move", part="block_1", d=d)])["ok"])
        self.call("POST", f"/api/job/{self.job}/export/3mf", None, expect=409)
        for k in ("csv", "json"):
            e, _ = self.call("GET", f"/api/job/{self.job}/file/{k}", expect=409)
            self.assertIn("blocked", e["error"])
        self.assertEqual(self.call("GET", f"/api/job/{self.job}/file/glb", raw=True)[0][:4], b"glTF")
        d, _ = self.call("POST", f"/api/job/{self.job}/edit/close", {})
        self.assertTrue(d["ok"])
        self.assertIn(b"block_1", self.call("GET", f"/api/job/{self.job}/file/csv", raw=True)[0])
        self.assertTrue(self.call("POST", f"/api/job/{self.job}/export/3mf", None)[0]["ok"])
        self.call("POST", "/api/job/nope/edit/close", {}, expect=404)

    def test_2_save_and_exports(self):
        r0 = self.V([])
        # the part with the highest x moves +x: the STEP / 3MF envelope grows by the move
        top = max(r0["parts"], key=lambda p: p["hi"][0])
        room = SETTINGS["box"][0] - 10 - 0.05 - top["hi"][0]
        if room < 1.0:
            self.skipTest("no room in +x")
        dx = round(min(room - 0.2, 8.0), 2)
        moves = [dict(op="move", part=top["name"], d=[dx, 0, 0])]
        r = self.V(moves)
        self.assertTrue(r["ok"], r["invalid"])
        before = {k: self.call("POST", f"/api/job/{self.job}/export/{k}", None)[0] for k in ("3mf",)}
        self.assertTrue(before["3mf"]["ok"])
        d, _ = self.call("POST", f"/api/job/{self.job}/edit/save", dict(moves=moves, note="api test"))
        S = d["summary"]
        self.assertEqual(S["manual_edits"]["n_moves"], 1)
        self.assertEqual(S["manual_edits"]["parts"][0]["name"], top["name"])
        self.assertAlmostEqual(S["envelope_mm"][1][0], max(top["hi"][0] + dx, max(p["hi"][0] for p in r0["parts"] if p is not top)), places=2)
        self.assertNotIn("3mf", S["files"])                         # made again from the edited layout when asked
        self.assertIn("packed_json", S["files"])
        j = self.call("GET", f"/api/job/{self.job}")[0]
        self.assertEqual(j["summary"]["manual_edits"]["n_moves"], 1)
        js = json.loads(self.call("GET", f"/api/job/{self.job}/file/json", raw=True)[0])
        self.assertEqual(js["manual_edits"]["moves"], moves)
        csv_txt = self.call("GET", f"/api/job/{self.job}/file/csv", raw=True)[0].decode()
        self.assertIn(top["name"], csv_txt)
        glb = self.call("GET", f"/api/job/{self.job}/file/glb", raw=True)[0]
        self.assertEqual(glb[:4], b"glTF")
        # 3MF: the moved copy's transform
        f, _ = self.call("POST", f"/api/job/{self.job}/export/3mf", None)
        data = self.call("GET", f.get("url"), raw=True)[0]
        z = zipfile.ZipFile(__import__("io").BytesIO(data))
        model = z.read("3D/3dmodel.model").decode()
        names = top["members"] if top.get("cage") else [top["name"]]
        for nm in names:
            item = next(l for l in model.splitlines() if f'partnumber="{nm}"' in l)
            M = [float(x) for x in item.split('transform="')[1].split('"')[0].split()]
            P0 = np.array(r0["parts"][r0["parts"].index(top)]["poses"][nm]).reshape(4, 4)
            np.testing.assert_allclose(M[9:12], P0[:3, 3] + [dx, 0, 0], atol=1e-4)
        # STEP: its envelope grows by the move
        f, _ = self.call("POST", f"/api/job/{self.job}/export/step", None)
        step = self.tmp / "edited.step"
        step.write_bytes(self.call("GET", f["url"], raw=True)[0])
        import cadquery as cq
        bb = cq.importers.importStep(str(step)).val().BoundingBox()
        self.assertAlmostEqual(bb.xmax, S["envelope_mm"][1][0], delta=0.3)
        # PDF: the report says the layout was edited by hand
        f, _ = self.call("POST", f"/api/job/{self.job}/export/pdf", None)
        pdf = self.tmp / "edited.pdf"
        pdf.write_bytes(self.call("GET", f["url"], raw=True)[0])
        if shutil.which("pdftotext"):
            txt = subprocess.run(["pdftotext", str(pdf), "-"], capture_output=True, text=True).stdout
            self.assertIn("edited by hand", " ".join(txt.split()))
        # reset: the packed layout and its own summary again
        d, _ = self.call("POST", f"/api/job/{self.job}/edit/save", dict(moves=[]))
        self.assertNotIn("manual_edits", d["summary"])
        self.assertAlmostEqual(d["summary"]["objective"]["J"], self.summary["objective"]["J"], places=3)
        # the learning data: the reset withdraws the saved edit (a newer layout_edit without moves), so the store no
        # longer teaches that the edited layout beats the packed one
        jid = self.summary.get("learning_job")
        if jid and hasattr(kl, "label_layout_edit"):
            self.assertTrue(d["label"], d.get("label_note"))
            st = kl.Store(ka.LEARN_DIR)
            mine = [x for x in st.labels("layout_edit") if x["job"] == jid and x["source"] == "result"]
            self.assertEqual([x["n_moves"] for x in mine], [1, 0])
            self.assertFalse([r for r in kl._build_rows(st)[0] if r["kind"] == "edit" and r["job"] == jid])

    def test_3_restored_job_cannot_be_edited(self):
        job = ka.STATE.jobs[self.job]
        saved = {k: job.pop(k) for k in ("placed", "edit_layout", "edit_base") if k in job}
        try:
            e, _ = self.call("POST", f"/api/job/{self.job}/edit/validate", dict(moves=[]), expect=410)
            self.assertIn("no longer in memory", e["error"])
        finally:
            job.update(saved)

    def test_4_training_box(self):
        jid = self.summary.get("learning_job")
        self.assertTrue(jid, "the app job is logged as learning data")
        d, _ = self.call("GET", f"/api/learn/job/{jid}/layout")
        self.assertTrue(d["ok"])
        self.assertEqual(d["job"], jid)
        glb = self.call("GET", d["glb"], raw=True)[0]
        self.assertEqual(glb[:4], b"glTF")
        name = d["parts"][0]["name"]
        mv = None
        for a in range(3):
            for sg in (1, -1):
                dd = [0.0, 0.0, 0.0]
                dd[a] = 2.0 * sg
                r = self.call("POST", f"/api/learn/job/{jid}/edit/validate", dict(moves=[dict(op="move", part=name, d=dd)]))[0]
                if r["ok"]:
                    mv = [dict(op="move", part=name, d=dd)]
                    break
            if mv:
                break
        self.assertIsNotNone(mv)
        self.call("POST", f"/api/learn/job/{jid}/edit", dict(moves=[]), expect=400)
        if hasattr(kl, "label_layout_edit"):
            out, _ = self.call("POST", f"/api/learn/job/{jid}/edit", dict(moves=mv, note="hand"))
            self.assertTrue(out["ok"])
        else:                                                # this branch's learning module: fail soft (501)
            out, _ = self.call("POST", f"/api/learn/job/{jid}/edit", dict(moves=mv), expect=501)
            self.assertIn("label_layout_edit", out["error"])
            # with the learning module's function (knapsack 5): the label is stored
            got = []

            def fake(store, job_id, original, edited, moves, note="", source="result"):
                got.append(dict(job=job_id, original=original, edited=edited, moves=moves, note=note, source=source))
                return store.add_label(dict(kind="layout_edit", job=job_id, source=source, original=original,
                                            edited=edited, moves=moves, note=note))
            with mock.patch.object(kl, "label_layout_edit", fake, create=True):
                out, _ = self.call("POST", f"/api/learn/job/{jid}/edit", dict(moves=mv, note="hand"))
            self.assertTrue(out["ok"])
            self.assertEqual(got[0]["source"], "training")
            self.assertEqual(got[0]["moves"], mv)
            self.assertEqual({p["name"] for p in got[0]["original"]["parts"]}, {p["name"] for p in got[0]["edited"]["parts"]})
            self.assertTrue(all(k in got[0]["edited"]["parts"][0] for k in ("rx_deg", "ry_deg", "rz_deg", "tx", "ty", "tz")))
            labs = kl.Store(ka.LEARN_DIR).labels("layout_edit")
            self.assertTrue(any(x.get("id") == out["id"] for x in labs))
        self.call("GET", "/api/learn/job/nope-1/layout", expect=404)

    # ------------------------------------------------------------------ knapsack 6: ratings of any orientation
    @staticmethod
    def q(R):
        return ",".join(repr(float(x)) for x in np.asarray(R, float).ravel())

    def check_rating(self, d):
        """the JSON of a rate endpoint: the rule book's penalty with its rows (L1 terms with weight 3), the face shares
        and (mask=1) the face mask"""
        import base64
        for k in ("penalty", "terms", "explain", "top", "issues", "R", "xsec", "estimate", "allowed", "faces", "ms"):
            self.assertIn(k, d)
        ex = {x["term"]: x for x in d["explain"]}
        self.assertTrue({"faces", "load", "holes", "stair", "xsec"} <= set(ex))
        self.assertEqual(ex["faces"]["weight"], 3.0)
        self.assertEqual([x["contribution"] for x in d["explain"]], sorted((x["contribution"] for x in d["explain"]), reverse=True))
        self.assertAlmostEqual(sum(x["contribution"] for x in d["explain"]), d["penalty"], delta=0.05)
        self.assertEqual({x["key"] for x in d["issues"]}, {i["key"] for i in ka.pr.ISSUES})
        if "mask" in d:
            self.assertEqual(len(base64.b64decode(d["mask"])), 2 * d["faces"])
        return ex

    def test_5_rate_endpoints(self):
        from scipy.spatial.transform import Rotation as Rot
        R = Rot.from_euler("xyz", [30.0, 50.0, 10.0], degrees=True).as_matrix()
        # a part of the Parts step: F_upper.stl, the drag (no mask, no O-XSEC) and the full rating
        data = (Path(__file__).parent / "F_upper.stl").read_bytes()
        uid = self.call("POST", "/api/upload?name=F_upper.stl", data, ctype="application/octet-stream")[0][0]["uid"]
        full = self.call("GET", f"/api/part/{uid}/rate?R={self.q(R)}")[0]
        self.check_rating(full)
        drag = self.call("GET", f"/api/part/{uid}/rate?R={self.q(R)}&mask=0&xsec=0")[0]
        self.assertNotIn("mask", drag)
        self.assertTrue(drag["estimate"] and not drag["xsec"] and full["xsec"] and not full["estimate"])
        t = ka.STATE.parts[uid]
        prio = ka.pc.part_weights(t, ka.request_settings({}))
        self.assertAlmostEqual(full["penalty"], ka.pc.hp_penalty(t, R, prio, with_xsec=True)[0], places=3)
        np.testing.assert_allclose(full["R"], R, atol=1e-9)
        # R as JSON, rounded: projected, the same rating
        js = json.dumps(np.round(R, 6).tolist()).replace(" ", "")
        self.assertAlmostEqual(self.call("GET", f"/api/part/{uid}/rate?R={js}")[0]["penalty"], full["penalty"], places=4)
        # bad rotations: 400; the preview's orientation cache never sees a custom rotation
        n0 = len(ka.STATE.orient_cache)
        for bad in ("1,2,3", "a,b,c,d,e,f,g,h,i", "nan,0,0,0,1,0,0,0,1", "1,0,0,0,1,0,0,0,-1", "0,0,0,0,0,0,0,0,0",
                    "inf,0,0,0,1,0,0,0,1"):
            e, _ = self.call("GET", f"/api/part/{uid}/rate?R={bad}", expect=400)
            self.assertIn("R", e["error"])
        self.assertEqual(len(ka.STATE.orient_cache), n0)
        self.call("GET", f"/api/part/nope/rate?R={self.q(R)}", expect=404)
        # warm timings (the target: < 100 ms while dragging, < 400 ms in full)
        rs = [Rot.random(random_state=k).as_matrix() for k in range(8)]
        for extra, lim in (("&mask=0&xsec=0", 100.0), ("", 400.0)):
            t0 = time.perf_counter()
            for Rk in rs:
                self.call("GET", f"/api/part/{uid}/rate?R={self.q(Rk)}{extra}")
            self.assertLess(1000 * (time.perf_counter() - t0) / len(rs), lim, extra)
        # a packed copy: the job's template and settings; no R = as packed, the editor's own numbers
        r0 = self.V([])
        p = self.part(r0, "block_1")
        d = self.call("GET", f"/api/job/{self.job}/rate?part=block_1")[0]
        self.check_rating(d)
        self.assertAlmostEqual(d["penalty"], p["orient"]["pen_packed"], places=3)
        np.testing.assert_allclose(np.array(d["R_packed"]), np.array(p["poses"]["block_1"]).reshape(4, 4)[:3, :3], atol=1e-6)
        self.assertTrue(d["in_lock"])
        tilt = ka._edit().ROT_AX["x"][90] @ np.array(d["R_packed"])
        dt = self.call("GET", f"/api/job/{self.job}/rate?part=block_1&R={self.q(tilt)}&mask=0")[0]
        rv = self.V([dict(op="rotate", part="block_1", axis="x", deg=90)])
        self.assertAlmostEqual(dt["penalty"], self.part(rv, "block_1")["orient"]["pen"], places=3)
        self.call("GET", f"/api/job/{self.job}/rate?part=nope_1", expect=404)
        self.call("GET", f"/api/job/{self.job}/rate?part=small_parts_cage_1", expect=400)
        self.call("GET", f"/api/job/{self.job}/rate?part=block_1&R=1,0,0", expect=400)
        self.call("GET", "/api/job/nope/rate?part=block_1", expect=404)
        # a logged part (the learning record of this job): a candidate, a copy name, a rotation; its mesh
        jid = self.summary.get("learning_job")
        rec = kl.Store(ka.LEARN_DIR).job(jid)
        part = next(x for x in rec["parts"] if x["name"] == "block")
        ci = part["candidates"][0]["i"]
        d = self.call("GET", f"/api/learn/rate?job={jid}&part={part['key']}&i={ci}")[0]
        self.check_rating(d)
        self.assertEqual((d["part"], d["i"]), (part["key"], ci))
        self.assertAlmostEqual(d["logged"]["pen"], part["candidates"][0]["pen"])
        tb = self.call("GET", f"/api/learn/job/{jid}/layout")[0]
        dc = self.call("GET", f"/api/learn/rate?job={jid}&part=block_1&mask=0")[0]
        self.assertEqual(dc["copy"], 1)
        self.assertAlmostEqual(dc["penalty"], self.part(tb, "block_1")["orient"]["pen_packed"], places=3)
        dr = self.call("GET", f"/api/learn/rate?job={jid}&part=block_1&R={self.q(R)}&xsec=0")[0]
        self.assertTrue(dr["estimate"])
        glb, _ = self.call("GET", f"/api/learn/part.glb?job={jid}&part={part['key']}", raw=True)
        self.assertEqual(glb[:4], b"glTF")
        for bad in (f"job={jid}&part=nope", "job=nope-1&part=block", f"job={jid}&part=block_1&i=999",
                    "job=../x&part=block"):
            self.call("GET", f"/api/learn/rate?{bad}", expect=404)
        self.call("GET", f"/api/learn/rate?job={jid}&part=block_1&R=1,0,0,0,1,0,0,0,-1", expect=400)
        cfg = self.call("GET", "/api/config")[0]
        self.assertTrue(cfg["rate"] and cfg["orient_edit"])
        self.assertIn("orient", cfg["edit_ops"])

    def test_6_orientation_labels(self):
        """'this orientation is better' (the Label tab), the training box save and the Result step's save store
        orient_edit labels; the server rates both sides itself - terms in the request are never read"""
        from scipy.spatial.transform import Rotation as Rot
        jid = self.summary.get("learning_job")
        st = kl.Store(ka.LEARN_DIR)
        part = next(x for x in st.job(jid)["parts"] if x["name"] == "bar")
        R0 = np.asarray(part["candidates"][0]["R"], float)
        R1 = Rot.from_euler("x", 70.0, degrees=True).as_matrix() @ R0
        fake = {k: 9.0 for k in kl.ORIENT_TERMS}
        out, _ = self.call("POST", "/api/learn/orient-edit", dict(job=jid, part=part["key"], R_from=R0.tolist(), R_to=R1.tolist(),
                                                                   winner="to", note="better", terms_from=fake, terms_to=fake,
                                                                   pen_from=0.0, pen_to=0.0))
        a = self.call("GET", f"/api/learn/rate?job={jid}&part={part['key']}&R={self.q(R0)}&mask=0")[0]
        b = self.call("GET", f"/api/learn/rate?job={jid}&part={part['key']}&R={self.q(R1)}&mask=0")[0]
        self.assertAlmostEqual(out["label"]["pen_from"], a["penalty"], places=3)
        self.assertAlmostEqual(out["label"]["pen_to"], b["penalty"], places=3)
        lab = [r for r in st.labels("orient_edit") if r["id"] == out["id"]][0]
        self.assertEqual(lab["source"], "label")
        self.assertIsNone(lab["copy"])
        self.assertNotEqual(lab["terms_to"], {k: 9.0 for k in lab["terms_to"]})
        self.assertAlmostEqual(lab["terms_to"]["long"], b["terms"]["long"], places=3)
        self.assertIn("orient_edits", out["status"])
        for body, code in ((dict(job=jid, part=part["key"], R_from=R0.tolist(), R_to=[[1, 0, 0], [0, 1, 0], [0, 0, -1]]), 400),
                           (dict(job=jid, part=part["key"], R_from=R0.tolist(), R_to=R1.tolist(), winner="b"), 400),
                           (dict(job=jid, part="nope", R_from=R0.tolist(), R_to=R1.tolist()), 404),
                           (dict(job="nope-1", part=part["key"], R_from=R0.tolist(), R_to=R1.tolist()), 404)):
            self.call("POST", "/api/learn/orient-edit", body, expect=code)
        # the training box: a turn about X of a copy that stays valid -> an orientation label with the layout label;
        # with a Z turn after it where the layout allows one (still one label for the copy). The moves are
        # validated as a whole: which turns fit depends on the packed layout, not on this test.
        tb = self.call("GET", f"/api/learn/job/{jid}/layout")[0]
        cands = [[dict(op="rotate", part=p["name"], axis=ax, deg=90)] + spin
                 for z in (True, False) for p in tb["parts"] for ax in ("x", "y")
                 for spin in ([[dict(op="rotate", part=p["name"], deg=90)]] if z else [[]])]
        mv = next((m for m in cands if self.call("POST", f"/api/learn/job/{jid}/edit/validate", dict(moves=m))[0]["ok"]), None)
        if mv is None:
            self.skipTest("no copy can be turned about X / Y in place")
        res, _ = self.call("POST", f"/api/learn/job/{jid}/edit", dict(moves=mv, note="tilted"))
        self.assertEqual([x["part"] for x in res["orient_labels"]], [mv[0]["part"]])
        self.assertIn("1 orientation label stored", res["orient_note"])
        lab = [r for r in st.labels("orient_edit") if r["id"] == res["orient_labels"][0]["id"]][0]
        self.assertEqual((lab["source"], lab["winner"], lab["copy"]), ("training", "to", int(mv[0]["part"].rsplit("_", 1)[1])))
        # the Result step: a turn saved -> an orientation label (source result); a Z turn alone gives none
        # a tilt in place where the packed layout leaves room, else after lifting the copy (a dense layout
        # may have no room for a 90 deg tilt at the copy's height)
        r0 = self.V([])
        cands = [([dict(op="move", part=p["name"], d=[0.0, 0.0, dz])] if dz else []) + [dict(op="rotate", part=p["name"], axis=ax, deg=90)]
                 for dz in (0.0, 30.0, 60.0) for p in r0["parts"] if not p["cage"] for ax in ("x", "y")]
        mv = next((m for m in cands if self.V(m)["ok"]), None)
        self.assertIsNotNone(mv, "no copy of the packed job can be turned about X / Y, in place or lifted")
        if mv:
            d, _ = self.call("POST", f"/api/job/{self.job}/edit/save", dict(moves=mv, orient_labels=False))
            self.assertEqual(d["orient_labels"], [])                                  # unticked: none stored
            self.assertIn("unticked", d["orient_note"])
            self.call("POST", f"/api/job/{self.job}/edit/save", dict(moves=[]))
            d, _ = self.call("POST", f"/api/job/{self.job}/edit/save", dict(moves=mv))
            self.assertEqual([x["part"] for x in d["orient_labels"]], [mv[0]["part"]])
            self.assertTrue(any(x["source"] == "result" and x["id"] == d["orient_labels"][0]["id"] for x in st.labels("orient_edit")))
            counted = lambda: {r["id"] for r in kl._orient_edits(st.labels()) if r["source"] == "result" and r["job"] == jid}
            self.assertEqual(counted(), {d["orient_labels"][0]["id"]})
            spin = [dict(op="rotate", part=mv[0]["part"], deg=180)]                  # a half turn keeps the box
            if self.V(spin)["ok"]:
                d, _ = self.call("POST", f"/api/job/{self.job}/edit/save", dict(moves=spin))
                self.assertEqual(d["orient_labels"], [])
            self.call("POST", f"/api/job/{self.job}/edit/save", dict(moves=[]))      # back to the packed layout
            self.assertEqual(counted(), set())                                         # ... withdraws the turn's label


class AdjustApiTest(unittest.TestCase):
    """every adjustment in an editor as a lesson (6.2): the validate endpoints of the training box and of the Result
    step's editor record each valid, changed layout as a step of the editor session (knapsack_learn kind
    'adjustment'), answer with the count, skip invalid and unchanged layouts, rate a turn beyond a Z spin, derive a
    session when the client sends none, and the Result step records only for a job in the learning data. No packing:
    a hand-made learning record (two blocks) and a Result-step job made from its layout.

        python -m unittest test.test_edit_api.AdjustApiTest
    """

    @classmethod
    def setUpClass(cls):
        import knapsack_edit as ke
        cls.tmp = Path(tempfile.mkdtemp(prefix="knapsack_adjust_api_"))
        ka.LEARN_DIR = str(cls.tmp / "learn")
        st = cls.st = kl.Store(ka.LEARN_DIR).ensure()
        h = st.save_mesh(trimesh.creation.box((40.0, 30.0, 20.0)))
        eye = np.eye(3).tolist()
        cls.jid = "20261203-120000-adjapi"
        st.log_job(dict(
            id=cls.jid, schema=kl.SCHEMA, time="2026-12-03T12:00:00", name="adjust", rulebook="6.2", learned=None,
            settings=dict(box=[220.0, 180.0, 130.0], gap=5.0, quality=0.5, priority="balanced", material="PA12",
                          print_profile="balanced"),
            parts=[dict(key="block", name="block", mesh=h, qty=2, classes=[], dims=[40.0, 30.0, 20.0],
                        weights={k: 0.5 for k in kl.ORIENT_TERMS}, quality=0.5, rules=dict(orientation="auto"),
                        candidates=[dict(i=0, R=eye, terms={}, pen=0.0)],
                        copies=[dict(copy=1, i=0, lo=[30.0, 35.0, 15.0], hi=[70.0, 65.0, 35.0], R=eye, t=[50.0, 50.0, 25.0]),
                                dict(copy=2, i=0, lo=[110.0, 35.0, 15.0], hi=[150.0, 65.0, 35.0], R=eye,
                                     t=[130.0, 50.0, 25.0])])],
            build=dict(requested=2, placed=2)))
        cls.srv, cls.port = ka.serve(cls.tmp / "work", port=0)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        # a Result-step job: the layout of the record (no packing), its learning job the record - and one without
        lay = ke.training_layout(st, cls.jid)
        for jid, key in ((cls.jid, "res_in"), ("20261203-120000-nolearn", "res_out")):
            ka.STATE.jobs[key] = ka.new_job(name="adjust", status="done", edit_layout=lay, export_lock=threading.Lock(),
                                            summary=dict(learning_job=jid, placed=2, requested=2))

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        ka.stop_share_worker()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    call = EditApiTest.__dict__["call"]

    def V(self, path, moves, **meta):
        return self.call("POST", path, dict(moves=moves, **meta))[0]

    def steps(self, session):
        self.assertTrue(ka.wait_adjustments(60.0))
        return [r for r in self.st.labels("adjustment") if r["session"] == session]

    def test_training_box_records_every_valid_change(self):
        path = f"/api/learn/job/{self.jid}/edit/validate"
        r = self.V(path, [], session="tb-1", seq=1)
        self.assertTrue(r["ok"])
        self.assertEqual((r["adjust"]["session"], r["adjust"]["steps"]), ("tb-1", 0))    # the opening layout
        m1 = [dict(op="move", part="block_1", d=[0.0, 5.0, 0.0])]
        self.assertEqual(self.V(path, m1, session="tb-1", seq=2)["adjust"]["steps"], 1)
        self.assertEqual(self.V(path, m1, session="tb-1", seq=3)["adjust"]["steps"], 1)  # unchanged: nothing
        bad = [dict(op="move", part="block_1", d=[80.0, 0.0, 0.0])]                      # into block_2
        r = self.V(path, bad, session="tb-1", seq=4)
        self.assertFalse(r["ok"])
        self.assertEqual(r["adjust"]["steps"], 1)                                         # invalid: not recorded
        tilt = m1 + [dict(op="rotate", part="block_2", axis="x", deg=90)]
        r = self.V(path, tilt, session="tb-1", seq=5)
        self.assertTrue(r["ok"], r.get("invalid"))
        self.assertEqual(r["adjust"]["steps"], 2)
        self.assertEqual(self.V(path, [], session="tb-1", seq=4)["adjust"]["steps"], 2)  # an older request: skipped
        got = self.steps("tb-1")
        self.assertEqual([(s["step"], s["n_moves"], s["source"]) for s in got], [(0, 0, "training"), (1, 1, "training"),
                                                                                 (2, 2, "training")])
        self.assertEqual(got[1]["move"], m1[0])
        self.assertEqual(set(got[1]["objective"]), {"J", "tiers", "terms_raw"})
        turn = got[2]["turn"]                                       # rated on the server, as an orient_edit label
        self.assertEqual((turn["part"], turn["copy"]), ("block", 2))
        lab = kl.label_orient_edit(self.st, self.jid, "block", turn["R_from"], turn["R_to"], copy=2, full=True)
        self.assertEqual((turn["terms_from"], turn["terms_to"]), (lab["terms_from"], lab["terms_to"]))
        self.assertNotIn("turn", got[1])
        # saved: the layout_edit comes after the steps in labels.jsonl (the final state of the session)
        out, _ = self.call("POST", f"/api/learn/job/{self.jid}/edit", dict(moves=tilt, note="kept"))
        ids = [r["id"] for r in self.st.labels()]
        self.assertGreater(ids.index(out["id"]), ids.index(got[-1]["id"]))
        self.assertEqual(kl._adjustments(self.st, self.st.labels())["steps"][got[1]["id"]]["judged"], "kept")
        # no session from the client: one derived per editor and job
        r = self.V(path, [dict(op="move", part="block_2", d=[0.0, 3.0, 0.0])])
        self.assertTrue(r["adjust"]["session"].startswith("auto-"))
        self.assertEqual(self.V(path, [])["adjust"]["session"], r["adjust"]["session"])
        status, _ = self.call("GET", "/api/learn/status")
        self.assertGreaterEqual(status["adjustments"], 2)
        self.assertIn("adjustment_pairs", status)

    def test_turns_resets_and_failures(self):
        """a turn recorded together with the shift that frees it is rated; step 0 (an opening layout with a turn, as
        a saved edit reopened) stores its whole list and rates nothing; the client's reset count is stored; a turn
        that cannot be rated leaves the step recorded without it; a step that cannot be written makes the next one
        store its whole list, so the steps before it still teach"""
        path = f"/api/learn/job/{self.jid}/edit/validate"
        tilt = dict(op="rotate", part="block_2", axis="x", deg=90)
        shift = dict(op="move", part="block_2", d=[0.0, 3.0, 0.0])
        self.assertTrue(self.V(path, [], session="tb-turn", seq=1, resets=0)["ok"])
        r = self.V(path, [tilt, shift], session="tb-turn", seq=2, resets=0)      # one step: the turn, then a shift
        self.assertTrue(r["ok"], r.get("invalid"))
        got = self.steps("tb-turn")
        self.assertEqual((got[1]["add"], got[1]["move"], got[1]["resets"]), ([tilt], shift, 0))
        self.assertEqual((got[1]["turn"]["part"], got[1]["turn"]["copy"]), ("block", 2))
        self.assertTrue(self.V(path, [], session="tb-turn", seq=3, resets=1)["ok"])                   # reset
        self.assertEqual([s["resets"] for s in self.steps("tb-turn")], [0, 0, 1])
        # the Result step opened on a saved edit whose last move is a turn: step 0, no move of its own, no turn
        r = self.V("/api/job/res_in/edit/validate", [tilt], session="res-turn", seq=1)
        self.assertTrue(r["ok"], r.get("invalid"))
        s0 = self.steps("res-turn")[0]
        self.assertEqual((s0["step"], s0["add"], "move" in s0, "turn" in s0), (0, [tilt], False, False))
        # the rating of a turn fails: the step is still recorded, without its turn
        self.V(path, [], session="tb-fail", seq=1)
        with mock.patch.object(kl, "adjustment_turn", side_effect=RuntimeError("no mesh")):
            self.assertEqual(self.V(path, [tilt], session="tb-fail", seq=2)["adjust"]["steps"], 1)
            got = self.steps("tb-fail")
        self.assertEqual((len(got), "turn" in got[1]), (2, False))
        # writing a step fails: the next step stores its whole list - the trail is whole again
        m1 = dict(op="move", part="block_1", d=[0.0, 4.0, 0.0])
        m2 = dict(op="move", part="block_2", d=[0.0, -4.0, 0.0])
        m3 = dict(op="move", part="block_1", d=[0.0, 0.0, 2.0])
        self.V(path, [], session="tb-lost", seq=1)
        self.V(path, [m1], session="tb-lost", seq=2)
        self.assertEqual(len(self.steps("tb-lost")), 2)
        with mock.patch.object(kl, "record_adjustment", side_effect=OSError("disk full")):
            self.V(path, [m1, m2], session="tb-lost", seq=3)
            self.assertTrue(ka.wait_adjustments(60.0))
        self.V(path, [m1, m2, m3], session="tb-lost", seq=4)
        got = self.steps("tb-lost")
        self.assertEqual([(s["step"], s["keep"]) for s in got], [(0, 0), (1, 0), (3, 0)])
        self.assertEqual(kl._trail_states(got)[-1], [m1, m2, m3])
        self.assertEqual(kl._adjustments(self.st, self.st.labels())["steps"][got[1]["id"]]["judged"], "kept")

    def test_result_step_records_for_a_logged_job_only(self):
        r = self.V("/api/job/res_in/edit/validate", [], session="res-1", seq=1)
        self.assertEqual(r["adjust"]["steps"], 0)
        r = self.V("/api/job/res_in/edit/validate", [dict(op="move", part="block_2", d=[0.0, 0.0, 4.0])],
                   session="res-1", seq=2)
        self.assertEqual(r["adjust"]["steps"], 1)
        self.assertEqual([s["source"] for s in self.steps("res-1")], ["result", "result"])
        r = self.V("/api/job/res_out/edit/validate", [dict(op="move", part="block_2", d=[0.0, 0.0, 4.0])],
                   session="res-2", seq=1)
        self.assertTrue(r["ok"])
        self.assertIsNone(r["adjust"])                              # not in the learning data: nothing recorded
        self.assertEqual(self.steps("res-2"), [])


if __name__ == "__main__":
    unittest.main()
