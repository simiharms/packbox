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


if __name__ == "__main__":
    unittest.main()
