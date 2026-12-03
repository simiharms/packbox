"""unit tests of opt-in sharing (knapsack_share), the collection server (knapsack_collect) and the app endpoints of
the Result step's "Rate / flag this run" (POST /api/job/<id>/flag, GET /api/share/status, POST /api/share/send):
consent, the submission zip, the outbox with its retries, the server's token, size limit and checks of hostile zips
(paths, sizes, JSON types, mesh files), provenance by the random install id. No packing: a synthetic store.

    python -m unittest discover -s test -p "test_share*.py"
"""
import hashlib
import io
import json
import os
import shutil
import socket
import stat
import struct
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import knapsack_collect as kc  # noqa: E402
import knapsack_learn as kl  # noqa: E402
import knapsack_share as ks  # noqa: E402

TOKEN = "test-token-" + "x" * 24
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http(method, url, data=None, headers=None):
    """(status, JSON answer) of a request to a local server (never through a proxy)"""
    rq = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with NO_PROXY.open(rq, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as ex:
        body = ex.read()
        try:
            return ex.code, json.loads(body or b"{}")
        except ValueError:
            return ex.code, {"raw": body[:200].decode("latin-1")}


def binary_stl(tris):
    """a binary STL of triangles [[v0, v1, v2], ...] and its store name (the SHA-1 prefix)"""
    b = bytearray(80) + struct.pack("<I", len(tris))
    for t in tris:
        b += struct.pack("<12fH", 0, 0, 1, *[c for v in t for c in v], 0)
    data = bytes(b)
    return data, hashlib.sha1(data).hexdigest()[:16]


def submission(files, install="ab" * 16, consent=True, manifest=None, extra=None):
    """a submission zip (bytes) of {name: bytes} with a manifest that lists them; extra = (ZipInfo, bytes) entries the
    manifest does not list"""
    man = manifest or dict(format=kc.FORMAT, version=kc.FORMAT_VERSION, created="2026-10-19T00:00:00", install=install,
                           app={}, consent=dict(given=consent, version=ks.CONSENT_VERSION),
                           files={n: dict(sha256=hashlib.sha256(b).hexdigest(), size=len(b)) for n, b in files.items()})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(man))
        for n, b in files.items():
            z.writestr(n, b)
        for info, b in extra or ():
            z.writestr(info, b)
    return buf.getvalue()


class Env(unittest.TestCase):
    """a synthetic store, sharing settings isolated from the environment and from a knapsack_share.json"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="ks_test_"))
        cls.demo = kl.demo_store(cls.tmp / "demo", seed=2, jobs=4)
        for f in cls.demo.job_files():                           # local records carry no install id
            rec = json.loads(f.read_text())
            rec.pop("install", None)
            f.write_text(json.dumps(rec))
        lines = [json.loads(x) for x in (cls.demo.root / "labels.jsonl").read_text().splitlines()]
        (cls.demo.root / "labels.jsonl").write_text("".join(json.dumps({k: v for k, v in r.items() if k != "install"}) + "\n"
                                                            for r in lines))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        env = {k: v for k, v in os.environ.items() if k not in ("KNAPSACK_SHARE_URL", "KNAPSACK_SHARE_TOKEN")}
        self._env = mock.patch.dict(os.environ, env, clear=True)
        self._env.start()
        self._prog = mock.patch.object(ks, "PROGRAM_FILE", self.tmp / "no_such_dir" / "knapsack_share.json")
        self._prog.start()

    def tearDown(self):
        self._prog.stop()
        self._env.stop()

    def store(self, name):
        d = self.tmp / name
        if d.exists():
            shutil.rmtree(d)
        shutil.copytree(self.demo.root, d)
        (d / "DEMO").unlink()
        return kl.Store(d)

    def server(self, name="central", max_bytes=kc.LIMITS["body"]):
        root = self.tmp / name
        log = []
        srv = kc.make_server(root, TOKEN, port=0, max_bytes=max_bytes, log=log.append)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv, f"http://127.0.0.1:{srv.server_address[1]}", root, log

    def post(self, base, data, token=TOKEN, ctype="application/zip"):
        hd = {"Content-Type": ctype}
        if token:
            hd["Authorization"] = f"Bearer {token}"
        return http("POST", base + "/submit", data, hd)


class TestConfig(Env):
    def test_off_by_default(self):
        st = self.store("cfg0")
        c = ks.config(st.root)
        self.assertFalse(c["configured"])
        self.assertEqual(c["url"], "")
        self.assertFalse(ks.status(st.root)["configured"])

    def test_env_settings_and_switch(self):
        st = self.store("cfg1")
        os.environ.update(KNAPSACK_SHARE_URL="https://collect.example.org/knapsack", KNAPSACK_SHARE_TOKEN="t" * 20)
        c = ks.config(st.root)
        self.assertTrue(c["configured"])
        self.assertEqual(c["source"], "env")
        self.assertEqual(ks.check_url(c["url"]), "https://collect.example.org/knapsack/submit")
        ks.set_config(st.root, enabled=False)                         # the learning folder's switch wins
        self.assertFalse(ks.config(st.root)["configured"])
        ks.set_config(st.root, enabled=True)
        self.assertTrue(ks.config(st.root)["configured"])
        os.environ["KNAPSACK_SHARE_TOKEN"] = ""
        self.assertIn("token", ks.config(st.root)["error"])
        self.assertFalse(ks.config(st.root)["configured"])

    def test_settings_file_and_url_rules(self):
        st = self.store("cfg2")
        c = ks.set_config(st.root, "http://127.0.0.1:9/", "s" * 20)
        self.assertTrue(c["configured"])
        self.assertEqual(c["source"], "settings")
        self.assertEqual(json.loads((st.root / "share.json").read_text())["share_url"], "http://127.0.0.1:9/")
        with self.assertRaises(ks.ShareError):                       # the token would travel in clear text
            ks.set_config(st.root, "http://collect.example.org/")
        for bad in ("ftp://x.org", "collect.example.org", "https://"):
            with self.assertRaises(ks.ShareError):
                ks.check_url(bad)
        (st.root / "share.json").write_text(json.dumps(dict(share_url="http://evil.example.org", share_token="s" * 20)))
        c = ks.config(st.root)
        self.assertFalse(c["configured"])
        self.assertIn("https", c["error"])

    def test_program_file(self):
        st = self.store("cfg3")
        prog = self.tmp / "prog" / "knapsack_share.json"
        prog.parent.mkdir(exist_ok=True)
        prog.write_text(json.dumps(dict(share_url="https://collect.example.org", share_token="p" * 20)))
        with mock.patch.object(ks, "PROGRAM_FILE", prog):
            c = ks.config(st.root)
            self.assertEqual((c["configured"], c["source"]), (True, "program"))

    def test_install_id(self):
        st = self.store("cfg4")
        self.assertIsNone(ks.install_id(st.root, create=False))
        a = ks.install_id(st.root)
        self.assertRegex(a, r"^[0-9a-f]{32}$")
        self.assertEqual(ks.install_id(st.root), a)                   # stable per install
        self.assertNotEqual(ks.install_id(self.store("cfg5").root), a)


class TestSubmission(Env):
    def test_consent_required(self):
        st = self.store("sub0")
        jid = st.job_files()[0].stem
        for c in (False, None, "yes", 1):
            with self.assertRaises(ks.ShareError):
                ks.build_submission(st.root, [jid], consent=c)
        self.assertFalse((st.root / "outbox").exists())
        r = ks.share_jobs(st.root, [jid], consent=False)
        self.assertEqual(r["state"], "error")
        self.assertFalse((st.root / "outbox").exists())

    def test_zip_contents(self):
        st = self.store("sub1")
        ks.set_config(st.root, "https://collect.example.org", "s" * 20)     # never put into the zip
        jid = st.job_files()[0].stem
        kl.flag_run(st, jid, rating=2, reasons=["thermal"], comment="jumps")
        m = ks.build_submission(st.root, [jid], consent=True, app=dict(knapsack="test"))
        zf = st.root / "outbox" / f"{m['id']}.zip"
        self.assertTrue(zf.exists())
        with zipfile.ZipFile(zf) as z:
            names = set(z.namelist())
            man = json.loads(z.read("manifest.json"))
            labels = [json.loads(x) for x in z.read("labels.jsonl").splitlines()]
            blob = b"".join(z.read(n) for n in names)
        rec = st.job(jid)
        self.assertEqual(names, {"manifest.json", "labels.jsonl", f"jobs/{jid}.json"} |
                         {f"parts/{p['mesh']}.stl" for p in rec["parts"]})
        self.assertNotIn(b"s" * 20, blob)
        self.assertNotIn(str(st.root).encode(), blob)                # no file paths
        self.assertTrue(man["consent"]["given"])
        self.assertEqual(man["consent"]["version"], ks.CONSENT_VERSION)
        self.assertEqual(man["install"], ks.install_id(st.root))
        self.assertEqual(set(man["files"]), names - {"manifest.json"})
        self.assertTrue(labels and all(r["job"] == jid for r in labels))
        self.assertIn("run_flag", {r["kind"] for r in labels})
        self.assertEqual(m["state"], "queued")
        kc.load_source(zf, strict=True)                              # what the server will check
        with self.assertRaises(ks.ShareError):                       # queued already: nothing new
            ks.build_submission(st.root, [jid], consent=True)
        kl.flag_run(st, jid, rating=3)
        m2 = ks.build_submission(st.root, [jid], consent=True)       # only the new label
        self.assertEqual((m2["job_records"], m2["meshes"], len(m2["labels"])), ([], [], 1))

    def test_all_unsent(self):
        st = self.store("sub2")
        m = ks.build_submission(st.root, all_unsent=True, consent=True)
        sent = [r for r in st.labels() if r["kind"] != "adjustment"]     # the editors' adjustment steps stay local
        self.assertTrue(len(sent) < len(st.labels()))
        self.assertEqual(sorted(m["labels"]), sorted(r["id"] for r in sent))
        self.assertEqual(set(m["job_records"]), {r["job"] for r in sent})

    def test_unknown_job_is_nothing(self):
        st = self.store("sub3")
        with self.assertRaises(ks.ShareError):
            ks.build_submission(st.root, ["../jobs/x", "no-such-job"], consent=True)

    def test_private_labels_never_sent(self):
        """a flag saved while sharing was offered and the consent box was not ticked stays on this computer: a later
        consented share of the run (or of everything) does not send it"""
        st = self.store("sub_private")
        jid = st.job_files()[0].stem
        mine = kl.flag_run(st, jid, rating=2, comment="not for the team", private=True)
        ok = kl.flag_run(st, jid, rating=3, comment="ok to share")
        self.assertIs([r for r in st.labels() if r["id"] == mine][0]["private"], True)
        self.assertNotIn("private", [r for r in st.labels() if r["id"] == ok][0])
        for kw in (dict(jobs=[jid]), dict(all_unsent=True)):
            m = ks.build_submission(st.root, consent=True, **kw)
            self.assertIn(ok, m["labels"])
            self.assertNotIn(mine, m["labels"])
            with zipfile.ZipFile(st.root / "outbox" / f"{m['id']}.zip") as z:
                self.assertNotIn(b"not for the team", z.read("labels.jsonl"))
            ks.clear(st.root)


class TestOutbox(Env):
    def test_retry_then_send(self):
        st = self.store("ob0")
        srv, base, central, log = self.server("central_ob0")
        jid = st.job_files()[0].stem
        kl.flag_run(st, jid, rating=1, reasons=["density"])
        ks.set_config(st.root, f"http://127.0.0.1:{free_port()}", TOKEN)     # nobody listens there: offline
        r = ks.share_jobs(st.root, [jid], consent=True)
        self.assertEqual(r["state"], "queued")
        sid = r["submission"]
        box = {m["id"]: m for m in ks._outbox(st.root)}[sid]
        self.assertEqual((box["state"], box["attempts"]), ("queued", 1))
        self.assertTrue(box["last_error"].startswith("network"))
        t0 = time.time()
        self.assertAlmostEqual(box["next_try"], t0 + ks.BACKOFF[0], delta=30)
        f = ks.flush(st.root)                                        # not due yet: waits
        self.assertEqual((f["sent"], f["failed"], f["waiting"]), ([], [], 1))
        f = ks.flush(st.root, now=t0 + 2 * ks.BACKOFF[0])            # due: tried again, the delay doubles
        self.assertEqual(f["failed"], [sid])
        box = {m["id"]: m for m in ks._outbox(st.root)}[sid]
        self.assertEqual(box["attempts"], 2)
        self.assertAlmostEqual(box["next_try"], t0 + 2 * ks.BACKOFF[0] + 2 * ks.BACKOFF[0], delta=30)
        ks.set_config(st.root, base, TOKEN)                          # back online
        self.assertEqual(ks.flush(st.root)["waiting"], 1)            # still waiting for its retry time ...
        f = ks.flush(st.root, force=True)                            # ... or sent now (share retry / Send now)
        self.assertEqual(f["sent"], [sid])
        self.assertEqual(ks._outbox(st.root), [])
        receipt = json.loads((st.root / "sent" / f"{sid}.json").read_text())
        self.assertEqual(receipt["state"], "sent")
        self.assertTrue(receipt["server"]["ok"])
        s = ks.status(st.root)
        self.assertEqual((s["sent"], s["waiting"], s["rejected"]), (1, 0, 0))
        cs = kc.status(central)
        n_job = lambda: len([x for x in st.labels() if x["job"] == jid])
        self.assertEqual((cs["jobs"], cs["installs"], cs["labels"]), (1, 1, n_job()))
        self.assertEqual(cs["labels_by_kind"]["run_flag"], len([x for x in st.labels("run_flag") if x["job"] == jid]))
        self.assertIsNone(ks.share_jobs(st.root, [jid], consent=True)["submission"])   # nothing new
        kl.flag_run(st, jid, rating=2)                               # a new rating: only the label goes
        r = ks.share_jobs(st.root, [jid], consent=True)
        self.assertEqual(r["state"], "sent")
        self.assertEqual(kc.status(central)["labels"], n_job())

    def test_backoff_after_many_attempts(self):
        """the retry delay stays at its longest after any number of attempts (2 ** 1100 is no float)"""
        st = self.store("ob_many")
        jid = st.job_files()[0].stem
        ks.set_config(st.root, f"http://127.0.0.1:{free_port()}", TOKEN)     # offline
        sid = ks.build_submission(st.root, [jid], consent=True)["id"]
        f = st.root / "outbox" / f"{sid}.json"
        m = json.loads(f.read_text())
        m["attempts"] = 1100
        f.write_text(json.dumps(m))
        t0 = time.time()
        r = ks.flush(st.root, force=True, now=t0)
        self.assertEqual(r["failed"], [sid])
        m = json.loads(f.read_text())
        self.assertEqual(m["attempts"], 1101)
        self.assertAlmostEqual(m["next_try"], t0 + ks.BACKOFF[1], delta=1)

    def test_partial_merge_is_reported(self):
        """a submission the server answers 200 but merges only in part (its job id was another install's) is sent,
        and the receipt, flush and status say what the server left out"""
        srv, base, central, _ = self.server("central_part")
        a, b = self.store("part_a"), self.store("part_b")
        jid = a.job_files()[0].stem
        for st in (a, b):
            ks.set_config(st.root, base, TOKEN)
        self.assertEqual(ks.share_jobs(a.root, [jid], consent=True)["state"], "sent")
        kl.flag_run(b, jid, rating=1, comment="b's rating of its own run")
        r = ks.share_jobs(b.root, [jid], consent=True)
        self.assertEqual(r["state"], "sent")
        lost = r.get("not_merged") or {}
        self.assertGreaterEqual(lost.get("labels_foreign_job", 0), 1, r)
        receipt = json.loads((b.root / "sent" / f"{r['submission']}.json").read_text())
        self.assertEqual(receipt["not_merged"], lost)
        self.assertEqual(ks.status(b.root)["partial"], 1)
        self.assertEqual(ks.status(a.root)["partial"], 0)

    def test_not_configured_never_sends(self):
        st = self.store("ob1")
        jid = st.job_files()[0].stem
        ks.build_submission(st.root, [jid], consent=True)
        f = ks.flush(st.root, force=True)
        self.assertEqual((f["configured"], f["sent"], f["failed"], f["waiting"]), (False, [], [], 1))

    def test_wrong_token_retries_bad_zip_is_rejected(self):
        st = self.store("ob2")
        srv, base, central, _ = self.server("central_ob2")
        jid = st.job_files()[0].stem
        ks.set_config(st.root, base, "wrong-token-" + "y" * 20)
        r = ks.share_jobs(st.root, [jid], consent=True)
        box = ks._outbox(st.root)[0]
        self.assertEqual((r["state"], box["state"]), ("queued", "queued"))   # a setting to fix: kept for a retry
        self.assertIn("401", box["last_error"])
        zf = st.root / "outbox" / f"{box['id']}.zip"                 # damaged after it was queued
        with zipfile.ZipFile(zf, "a") as z:
            z.writestr("jobs/extra.json", "{}")
        ks.set_config(st.root, base, TOKEN)
        f = ks.flush(st.root, force=True)
        self.assertEqual(f["rejected"], [box["id"]])
        box = ks._outbox(st.root)[0]
        self.assertEqual(box["state"], "rejected")
        self.assertIn("400", box["last_error"])
        self.assertEqual(ks.flush(st.root, force=True)["rejected"], [])      # never retried
        self.assertEqual(ks.status(st.root)["rejected"], 1)
        self.assertEqual(ks.clear(st.root, rejected_only=True), 1)
        self.assertEqual(ks._outbox(st.root), [])
        self.assertEqual(kc.status(central)["jobs"], 0)


class TestServer(Env):
    def valid(self, st=None):
        st = st or self.store("srv_valid")
        m = ks.build_submission(st.root, [st.job_files()[0].stem], consent=True)
        return (st.root / "outbox" / f"{m['id']}.zip").read_bytes(), st

    def test_token_and_methods(self):
        srv, base, root, log = self.server("c_tok")
        data, _ = self.valid()
        self.assertEqual(http("GET", base + "/health")[0], 200)
        self.assertEqual(http("GET", base + "/status")[0], 401)
        self.assertEqual(http("GET", base + "/status", headers={"Authorization": f"Bearer {TOKEN}"})[0], 200)
        self.assertEqual(self.post(base, data, token=None)[0], 401)
        self.assertEqual(self.post(base, data, token="wrong" + TOKEN)[0], 401)
        self.assertEqual(self.post(base, data, ctype="text/plain")[0], 415)
        self.assertEqual(http("PUT", base + "/submit", data, {"Authorization": f"Bearer {TOKEN}"})[0], 405)
        self.assertEqual(http("POST", base + "/other", data, {"Authorization": f"Bearer {TOKEN}"})[0], 404)
        self.assertEqual(kc.status(root)["jobs"], 0)
        code, d = self.post(base, data)
        self.assertEqual((code, d["ok"], d["duplicate"]), (200, True, False))
        code, d = self.post(base, data)                              # a retry after a lost answer
        self.assertEqual((code, d["duplicate"]), (200, True))
        rec = json.loads(next((root / "submissions").glob("*.json")).read_text())
        self.assertNotIn("127.0.0.1", json.dumps(rec) + "\n".join(log))    # no client address, anywhere
        self.assertEqual(rec["install"], json.loads(zipfile.ZipFile(io.BytesIO(data)).read("manifest.json"))["install"])
        with self.assertRaises(ValueError):
            kc.make_server(root, "short")

    def test_size_limit(self):
        srv, base, root, _ = self.server("c_size", max_bytes=50_000)
        code, d = self.post(base, b"PK" + b"\0" * 60_000)
        self.assertEqual(code, 413)
        rq = urllib.request.Request(base + "/submit", data=b"x", method="POST", headers={
            "Authorization": f"Bearer {TOKEN}", "Content-Type": "application/zip", "Content-Length": "999999999"})
        try:                                                          # a lying Content-Length: refused unread
            with NO_PROXY.open(rq, timeout=30) as r:
                code = r.status
        except urllib.error.HTTPError as ex:
            code = ex.code
        self.assertEqual(code, 413)
        self.assertEqual(list((root / "incoming").iterdir()), [])

    def refused(self, base, data, root, why=""):
        before = sorted(p.name for p in root.parent.iterdir())
        code, d = self.post(base, data)
        self.assertEqual(code, 400, d)
        self.assertIn("refused", d.get("error", ""))
        if why:
            self.assertIn(why, d["error"])
        self.assertEqual(sorted(p.name for p in root.parent.iterdir()), before)     # nothing next to the store
        self.assertEqual(kc.status(root)["jobs"] + kc.status(root)["labels"], 0)
        self.assertEqual(list((root / "incoming").iterdir()), [])
        return d

    def test_hostile_paths(self):
        srv, base, root, _ = self.server("c_paths")
        job = json.dumps(dict(id="j1", parts=[])).encode()
        for name in ("../evil.json", "jobs/../../evil.json", "/tmp/evil.json", "jobs\\..\\evil.json", "jobs/a/b.json",
                     "parts/../x.stl", "jobs/j1.json/", "./labels.jsonl", "jobs/j1.JSON"):
            self.refused(base, submission({name: job}), root)
        link = zipfile.ZipInfo("jobs/j1.json")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.refused(base, submission({}, extra=[(link, b"/etc/passwd")]), root, "symbolic")
        dup = submission({"jobs/j1.json": job}, extra=[(zipfile.ZipInfo("jobs/j1.json"), job)])
        self.refused(base, dup, root, "duplicate")
        self.refused(base, submission({"jobs/j1.json": job}, extra=[(zipfile.ZipInfo("labels.jsonl"), b"")]), root,
                     "manifest")                                     # an entry the manifest does not list
        self.refused(base, b"PK\x03\x04 this is not a zip", root, "zip")
        self.refused(base, submission({"jobs/j1.json": job}, consent=False), root, "consent")
        man = dict(format="something-else", version=1, install="ab" * 16, consent=dict(given=True), files={})
        self.refused(base, submission({}, manifest=man), root, "not a knapsack submission")
        bad = submission({"jobs/j1.json": job})                      # checksum differs from the manifest
        good = submission({"jobs/j1.json": json.dumps(dict(id="j1", parts=[], name="x")).encode()})
        z1, z2 = zipfile.ZipFile(io.BytesIO(bad)), zipfile.ZipFile(io.BytesIO(good))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("manifest.json", z1.read("manifest.json"))
            z.writestr("jobs/j1.json", z2.read("jobs/j1.json"))
        self.refused(base, buf.getvalue(), root, "checksum")

    def test_hostile_sizes(self):
        srv, base, root, _ = self.server("c_sizes")
        self.refused(base, submission({"labels.jsonl": b" " * 20_000_000}), root, "compression ratio")   # a zip bomb
        with mock.patch.dict(kc.LIMITS, json=1000):
            self.refused(base, submission({"jobs/j1.json": json.dumps(dict(id="j1", name="x" * 2000)).encode()}),
                         root, "too large")
        with mock.patch.dict(kc.LIMITS, entries=3):
            self.refused(base, submission({f"jobs/j{i}.json": b"{}" for i in range(4)}), root, "too many")
        z = bytearray(submission({}))                                # a directory that declares 60 000 entries:
        i = z.rfind(b"PK\x05\x06")                                   # refused before zipfile parses it
        z[i + 8:i + 12] = (60_000).to_bytes(2, "little") * 2
        self.refused(base, bytes(z), root, "too many")
        self.refused(base, b"\0" * 200, root, "no end of central directory")
        # zipfile reads the central directory by its size, not by the count of the end record: one that declares 1
        # entry but holds more than the cap is counted (and refused) before zipfile builds an object per entry
        one = struct.pack("<4s6H3I5H2I", b"PK\x01\x02", 20, 20, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0) + b"x"
        for n, cap in ((60, 50), (kc.LIMITS["entries"] + 1, kc.LIMITS["entries"])):
            cd = one * n
            f = self.tmp / f"cd_{n}.zip"
            f.write_bytes(cd + struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, 1, 1, len(cd), 0, 0))
            with mock.patch.dict(kc.LIMITS, entries=cap), \
                    mock.patch.object(kc.zipfile, "ZipFile", side_effect=AssertionError("zipfile parsed it")):
                with self.assertRaises(kc.Bad) as cm:
                    kc.Source(f, strict=True)
                self.assertIn("too many entries", str(cm.exception))
        with mock.patch.dict(kc.LIMITS, entries=50):                    # the same through the server
            self.refused(base, (self.tmp / "cd_60.zip").read_bytes(), root, "too many")
        # the JSON of a submission and its whole content are capped (the server holds one submission's records in
        # memory while it checks and merges them); a learning folder merged locally has the larger caps
        jobs = {f"jobs/j{i}.json": json.dumps(dict(id=f"j{i}", parts=[], pad="x" * 900)).encode() for i in range(3)}
        with mock.patch.dict(kc.LIMITS, submission_json=2500):
            self.refused(base, submission(jobs), root, "too much JSON")
            f = self.tmp / "json_cap.zip"
            f.write_bytes(submission(jobs))
            self.assertEqual(len(kc.load_source(f)["jobs"]), 3)                   # not a submission: merged
        stl, h = binary_stl([[[0, 0, 0], [1, 0, 0], [0, 1, 0]]] * 40)
        with mock.patch.dict(kc.LIMITS, submission_total=len(stl) + 100):
            self.refused(base, submission({f"parts/{h}.stl": stl, "jobs/j1.json": jobs["jobs/j1.json"]}), root,
                         "too large")

    def test_slow_body_dropped(self):
        """a body that trickles in is dropped once it is overdue (min_rate, min_time): it never holds an upload slot"""
        srv, base, root, _ = self.server("c_slow")
        data, _ = self.valid()
        self.assertGreater(len(data), 1000)
        with mock.patch.dict(kc.LIMITS, min_time=0.8, min_rate=1e9):
            with socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=30) as s:
                s.sendall((f"POST /submit HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\n"
                           f"Content-Type: application/zip\r\nContent-Length: {len(data)}\r\n\r\n").encode())
                t0 = time.monotonic()
                for i in range(0, 800, 200):                        # 200 bytes every 0.1 s, then nothing
                    s.sendall(data[i:i + 200])
                    time.sleep(0.1)
                answer = s.recv(4096).decode("latin-1")
                waited = time.monotonic() - t0
        self.assertIn(" 408 ", answer.splitlines()[0])
        self.assertLess(waited, 20)                                 # at the deadline, not after the 60 s read timeout
        self.assertEqual(kc.status(root)["jobs"], 0)
        self.assertEqual(list((root / "incoming").iterdir()), [])
        self.assertEqual(self.post(base, data)[0], 200)                         # a normal upload still works

    def test_slow_body_deadline_capped(self):
        """a large declared body earns no longer deadline than max_time: four slow uploads cannot hold every upload
        slot for Content-Length / min_rate seconds (a 100 MB body: 83 min)"""
        self.assertLessEqual(kc.LIMITS["max_time"], 900)
        srv, base, root, _ = self.server("c_slow_cap")
        data, _ = self.valid()
        with mock.patch.dict(kc.LIMITS, min_time=0.3, min_rate=len(data) / 10, max_time=1.0):   # uncapped: 10 s
            with socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=30) as s:
                s.sendall((f"POST /submit HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\n"
                           f"Content-Type: application/zip\r\nContent-Length: {len(data)}\r\n\r\n").encode())
                t0, step = time.monotonic(), max(1, len(data) // 60)
                s.settimeout(0.05)
                answer = b""
                for i in range(0, len(data), step):                 # the whole body in about 6 s
                    try:
                        s.sendall(data[i:i + step])
                        answer = s.recv(4096)
                    except socket.timeout:
                        pass
                    except OSError:
                        break
                    if answer:
                        break
                    time.sleep(0.1)
                s.settimeout(30)
                answer = (answer or s.recv(4096)).decode("latin-1")
                waited = time.monotonic() - t0
        self.assertIn(" 408 ", answer.splitlines()[0])
        self.assertLess(waited, 4)
        self.assertEqual(kc.status(root)["jobs"], 0)

    def test_one_check_at_a_time(self):
        """submissions are received side by side, but checked and merged one at a time"""
        srv, base, root, _ = self.server("c_serial")
        st = self.store("srv_serial")
        zips = []
        for f in st.job_files()[:3]:
            m = ks.build_submission(st.root, [f.stem], consent=True)
            zips.append((st.root / "outbox" / f"{m['id']}.zip").read_bytes())
        busy, peak, lock = [0], [0], threading.Lock()
        real = kc.load_source

        def slow_load(*a, **k):
            with lock:
                busy[0] += 1
                peak[0] = max(peak[0], busy[0])
            time.sleep(0.3)
            try:
                return real(*a, **k)
            finally:
                with lock:
                    busy[0] -= 1
        codes = []
        with mock.patch.object(kc, "load_source", slow_load):
            ts = [threading.Thread(target=lambda z=z: codes.append(self.post(base, z)[0])) for z in zips]
            for t in ts:
                t.start()
            for t in ts:
                t.join(60)
        self.assertEqual(sorted(codes), [200, 200, 200])
        self.assertEqual(peak[0], 1)
        self.assertEqual(kc.status(root)["submissions"], 3)

    def test_hostile_json(self):
        srv, base, root, _ = self.server("c_json")
        cases = {
            "NaN": b'{"id": "j1", "parts": [], "build": {"J": NaN}}',
            "1e999": b'{"id": "j1", "parts": [], "build": {"J": 1e999}}',
            "deep": b'{"id": "j1", "x": ' + b"[" * 3000 + b"]" * 3000 + b"}",
            "not utf-8": b'{"id": "j1", "name": "\xff\xfe"}',
            "bad id": b'{"id": "../j1", "parts": []}',
            "id differs": b'{"id": "j2", "parts": []}',
            "parts type": b'{"id": "j1", "parts": "all of them"}',
            "settings box": b'{"id": "j1", "parts": [], "settings": {"box": "big"}}',
            "settings object": b'{"id": "j1", "parts": [], "settings": {"material": {"x": 1}}}',
            "jumps": b'{"id": "j1", "parts": [], "build": {"jumps": [1, 2]}}',
            "candidate": b'{"id": "j1", "parts": [{"key": "a", "mesh": "0123456789abcdef", "candidates": [{"i": 0, '
                         b'"R": [[1, 0], [0, 1]]}]}]}',
            "mesh hash": b'{"id": "j1", "parts": [{"key": "a", "mesh": "../../etc/passwd"}]}',
            "terms": b'{"id": "j1", "parts": [], "build": {"terms": {"height": "tall"}}}',
            "array": b'[1, 2, 3]',
            "bool qty": b'{"id": "j1", "parts": [{"key": "a", "mesh": "0123456789abcdef", "qty": true}]}',
        }
        for what, b in cases.items():
            with self.subTest(what):
                self.refused(base, submission({"jobs/j1.json": b}), root)
        job = json.dumps(dict(id="j1", parts=[])).encode()
        labels = {
            "kind": dict(kind="exec", id="l1", job="j1"),
            "rating": dict(kind="run_flag", id="l1", job="j1", rating=7),
            "rating type": dict(kind="build", id="l1", job="j1", rating="5"),
            "reasons": dict(kind="run_flag", id="l1", job="j1", reasons="all"),
            "winner": dict(kind="orient_pair", id="l1", job="j1", part="a", ia=0, ib=1, winner="me"),
            "edit tiers": dict(kind="layout_edit", id="l1", job="j1", source="result", original=dict(parts=[]),
                               edited=dict(parts=[], objective=dict(tiers=[1, 2]))),
            "edit part": dict(kind="layout_edit", id="l1", job="j1", source="result", original=dict(parts=[]),
                              edited=dict(parts=[dict(name="a_1", tx="far")])),
            "label job": dict(kind="run_flag", id="l1", job="../../x", rating=3),
        }
        for what, lab in labels.items():
            with self.subTest(what):
                self.refused(base, submission({"jobs/j1.json": job, "labels.jsonl": json.dumps(lab).encode()}), root)

    def test_hostile_values(self):
        """well-typed records whose values no knapsack writes: out of range, term names that are none, integers beyond
        int64 - refused; an orientation label must name a part and two candidates of its job record"""
        self.assertEqual(kc.ORIENT_TERMS, kl.ORIENT_TERMS)              # the stdlib copies of the term names
        self.assertEqual(kc.L1_TERMS, kl.L1_TERMS)
        import knapsack_core as pc
        self.assertEqual(set(kc.J_TERMS), set(pc.OBJ_W))
        cand = lambda **t: dict(i=0, R=[[1, 0, 0], [0, 1, 0], [0, 0, 1]], terms=t, pen=0.5)
        part = lambda **kw: dict(dict(key="a", mesh="0123456789abcdef", candidates=[cand(stair=0.2)]), **kw)
        jobs = {
            "candidate term 1e308": dict(parts=[part(candidates=[cand(stair=1e308)])]),
            "candidate term name": dict(parts=[part(candidates=[cand(zz_junk=0.1)])]),
            "weight 1e6": dict(parts=[part(weights=dict(stair=1e6))]),
            "weight name": dict(parts=[part(weights=dict(faces=1.0))]),
            "pen": dict(parts=[part(candidates=[dict(cand(stair=0.2), pen=1e9)])]),
            "build terms 1e308": dict(parts=[], build=dict(terms=dict(height=1e308))),
            "build term names": dict(parts=[], build=dict(terms={f"zz_{k:03d}": 0.0 for k in range(390)})),
            "negative term": dict(parts=[], build=dict(terms=dict(jumps=-5.0))),
            "tiers": dict(parts=[], build=dict(tiers=dict(J0=0.0, J1=-1e300))),
            "learned": dict(parts=[], learned=dict(version=1, orient=dict(stair=1e9))),
        }
        for what, rec in jobs.items():
            with self.subTest(what):
                with self.assertRaises(kc.Bad):
                    kc.check_job(dict(rec, id="j1"))
        with self.assertRaises(kc.Bad):
            kc.loads(json.dumps(dict(id="l1", kind="print", job="j1", part="a", copy=2 ** 63, ok=True)).encode())
        kc.loads(json.dumps(dict(copy=2 ** 63 - 1)).encode())
        ok_pair = dict(kind="orient_pair", id="l1", job="j1", part="a", ia=0, ib=1, winner="b")
        edit = lambda **raw: dict(kind="layout_edit", id="l1", job="j1", source="result", original=dict(parts=[]),
                                  edited=dict(parts=[], objective=dict(J=1.0, terms_raw=raw, tiers=dict(J0=0, J1=0))))
        labels = {
            "terms 1e6": dict(ok_pair, terms_a=dict(stair=0.0), terms_b=dict(stair=1e6), weights=dict(stair=1.0)),
            "weights 50": dict(ok_pair, weights=dict(stair=50.0)),
            "term name": dict(ok_pair, terms_a=dict(zz=0.1)),
            "edit terms_raw 1e308": edit(height=1e308, jumps=-1e308),
            "edit term name": edit(zz_junk=0.0),
        }
        for what, lab in labels.items():
            with self.subTest(what):
                with self.assertRaises(kc.Bad):
                    kc.check_label(lab)
        st = self.store("values_ok")                                    # everything knapsack writes passes
        src = kc.load_source(st.root)
        self.assertEqual(src["problems"], [])
        self.assertEqual(len(src["labels"]), len(st.labels()))
        # through the server: an orientation label about a part its job record does not hold is not merged
        srv, base, root, _ = self.server("c_values")
        J = "20261019-120000-cccccc"
        rec = dict(id=J, schema=3, name="j", parts=[part(candidates=[cand(stair=0.0), dict(cand(stair=1.0), i=1)])])
        good = dict(ok_pair, id="l1goodpair01", job=J, part="a", ia=0, ib=1)
        bad = [dict(good, id="l1badpart001", part="p"), dict(good, id="l1badcand001", ib=7),
               dict(good, id="l1samecand01", ib=0)]
        code, d = self.post(base, submission({f"jobs/{J}.json": json.dumps(rec).encode(), "labels.jsonl": "".join(
            json.dumps(x) + "\n" for x in [good] + bad).encode()}))
        self.assertEqual(code, 200, d)
        self.assertEqual((d["merged"]["labels_new"], d["merged"]["labels_bad_part"]), (1, 3))
        self.assertEqual([x["id"] for x in kl.Store(root).labels()], ["l1goodpair01"])

    def test_hostile_meshes(self):
        srv, base, root, _ = self.server("c_mesh")
        tri = [[0, 0, 0], [10, 0, 0], [0, 10, 0]]
        nan, h_nan = binary_stl([[[0, 0, 0], [float("nan"), 0, 0], [0, 1, 0]]])
        far, h_far = binary_stl([[[0, 0, 0], [1e9, 0, 0], [0, 1, 0]]])
        good, h_good = binary_stl([tri])
        ascii_stl = b"solid x\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\n" \
                    b"endfacet\nendsolid x\n" + b" " * 60
        h_ascii = hashlib.sha1(ascii_stl).hexdigest()[:16]
        short = good[:-10]
        h_short = hashlib.sha1(short).hexdigest()[:16]
        for what, (name, b) in {"nan": (h_nan, nan), "range": (h_far, far), "ascii": (h_ascii, ascii_stl),
                                "truncated": (h_short, short), "hash": ("0" * 16, good)}.items():
            with self.subTest(what):
                self.refused(base, submission({f"parts/{name}.stl": b}), root)
        code, d = self.post(base, submission({f"parts/{h_good}.stl": good}))
        self.assertEqual((code, d["merged"]["parts_new"]), (200, 1))

    def test_provenance(self):
        srv, base, root, _ = self.server("c_prov")
        a = self.store("prov_a")
        data, _ = self.valid(a)
        code, d = self.post(base, data)
        self.assertEqual(code, 200)
        ia = ks.install_id(a.root)
        jid = a.job_files()[0].stem
        central = kl.Store(root)
        self.assertEqual(central.job(jid)["install"], ia)
        self.assertTrue(all(r["install"] == ia for r in central.labels()))
        n_lab = len(central.labels())
        # install b labels a's job and claims to be a, in its records: the label is not merged, the job keeps a
        ib = "cd" * 16
        lab = dict(kind="run_flag", id="feedfeed0001", job=jid, rating=1, reasons=[], comment="", install=ia)
        own = dict(id="20261019-000000-bbbbbb", parts=[], install=ia, name="b's job")
        lab2 = dict(kind="run_flag", id="feedfeed0002", job=own["id"], rating=5, reasons=[], comment="", install=ia)
        code, d = self.post(base, submission({f"jobs/{own['id']}.json": json.dumps(own).encode(),
                                              "labels.jsonl": (json.dumps(lab) + "\n" + json.dumps(lab2)).encode()},
                                             install=ib))
        self.assertEqual(code, 200)
        self.assertEqual((d["merged"]["labels_foreign_job"], d["merged"]["labels_new"]), (1, 1))
        self.assertEqual(central.job(own["id"])["install"], ib)       # the manifest's id, not the record's claim
        new = [r for r in central.labels() if r["id"] == "feedfeed0002"]
        self.assertEqual(new[0]["install"], ib)
        self.assertEqual(len(central.labels()), n_lab + 1)
        self.assertEqual(central.job(jid)["install"], ia)
        self.assertEqual(kc.status(root)["installs"], 2)


class TestMergeCli(Env):
    def test_merge_and_status(self):
        import contextlib
        a = self.store("cli_a")
        zf = self.tmp / "cli_a.zip"
        kl.export_zip(a, zf)
        c = self.tmp / "cli_central"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(kc.main(["merge", str(zf), str(a.root), "--dir", str(c), "--install", "ef" * 16]), 0)
            self.assertEqual(kc.main(["status", "--dir", str(c)]), 0)
        st = json.loads(buf.getvalue()[buf.getvalue().index("{"):])
        self.assertEqual((st["jobs"], st["labels"]), (a.n_jobs(), len(a.labels())))   # the second source: duplicates
        self.assertEqual(st["installs"], 1)
        bad = self.tmp / "bad.zip"
        bad.write_bytes(b"not a zip")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(kc.main(["merge", str(bad), "--dir", str(c)]), 1)
        with contextlib.redirect_stdout(io.StringIO()):
            kc.main(["token"])

    def test_merge_conflicting_job_id(self):
        """a label of a source whose job id is stored with another record is about that source's job, not the stored
        one: it is not merged (the first record of an id is kept)"""
        a, b = self.store("cf_a"), self.store("cf_b")
        jid = a.job_files()[0].stem
        rec = json.loads((b.root / "jobs" / f"{jid}.json").read_text())
        rec["build"]["placed"], rec["name"] = 1, "b's own run"           # another run under the same id
        (b.root / "jobs" / f"{jid}.json").write_text(json.dumps(rec))
        lid = kl.flag_run(b, jid, rating=1, comment="b: terrible density")
        other = kl.flag_run(b, b.job_files()[1].stem, rating=4)          # about a job both stores hold alike
        (a.root / "install_id").write_text("aa" * 16)
        (b.root / "install_id").write_text("bb" * 16)
        c = self.tmp / "cf_central"
        ra, rb = kl.merge_stores(c, a, b, log=None)
        self.assertEqual((rb["jobs_conflict"], rb["labels_foreign_job"]), (1, 1))   # b's copied labels: duplicates
        central = kl.Store(c)
        self.assertNotIn(lid, {x["id"] for x in central.labels()})
        self.assertEqual(central.job(jid)["install"], "aa" * 16)
        self.assertFalse([f for f in kl.dataset(central).rows("flags") if f["comment"].startswith("b:")])
        self.assertIn(other, {x["id"] for x in central.labels()})       # a duplicate job's new label is merged
        self.assertEqual(rb["labels_new"], 1)

    def test_merge_submission_zips_by_hand(self):
        """a submission zip merged by hand (knapsack_learn.py merge, knapsack_collect.py merge) follows the server's
        rules: its records take the manifest's install id, and it cannot label another install's jobs"""
        victim_job = "20261019-090000-vvvvvv"
        job = lambda jid, **kw: json.dumps(dict(dict(id=jid, schema=3, name="j", parts=[], build=dict(
            requested=1, placed=1, terms=dict(unplaced=0, quality=1, height=40, jumps=3, homog=1, center=1, low=1,
                                              group=0), tiers=dict(J0=0, J1=0, soft_cap=150))), **kw)).encode()
        victim = submission({f"jobs/{victim_job}.json": job(victim_job)}, install="bb" * 16)
        lab = dict(id="evil00000001", kind="run_flag", job=victim_job, rating=1, reasons=["density"], comment="x",
                   install="bb" * 16)
        mine = "20261019-090000-mmmmmm"
        attacker = submission({f"jobs/{mine}.json": job(mine, install="cc" * 16),
                               "labels.jsonl": (json.dumps(lab) + "\n").encode()}, install="aa" * 16)
        (self.tmp / "victim.zip").write_bytes(victim)
        (self.tmp / "attacker.zip").write_bytes(attacker)
        c = self.tmp / "bh_central"
        rv, ra = kl.merge_stores(c, self.tmp / "victim.zip", self.tmp / "attacker.zip", log=None)
        self.assertEqual((ra["labels_new"], ra["labels_foreign_job"]), (0, 1))
        central = kl.Store(c)
        self.assertEqual(central.job(mine)["install"], "aa" * 16)        # the manifest's, not the one claimed
        self.assertEqual(central.job(victim_job)["install"], "bb" * 16)
        self.assertEqual(central.labels(), [])


class TestAppEndpoints(Env):
    """the app's flag and share endpoints on an in-process server"""

    def setUp(self):
        super().setUp()
        import knapsack_app as app
        self.app = app
        app.stop_share_worker()           # no outbox worker of an earlier in-process server: the test sends itself
        self.st = self.store("app_store")
        self._saved = (app.STATE, app.LEARN_DIR)
        app.STATE = app.State(self.tmp / "app_work")
        app.LEARN_DIR = str(self.st.root)
        self.srv, port = app.bind("127.0.0.1", free_port())
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{port}"
        self.jid = self.st.job_files()[0].stem
        app.STATE.jobs["run1"] = app.new_job(status="done", summary=dict(learning_job=self.jid, placed=3, requested=3))
        app.STATE.jobs["gone"] = app.new_job(status="done", summary=dict(placed=1, requested=1))

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.app.STATE, self.app.LEARN_DIR = self._saved
        super().tearDown()

    def call(self, method, path, body=None, header=True):
        hd = {"Content-Type": "application/json"}
        if header:
            hd["X-Knapsack"] = "1"
        return http(method, self.base + path, None if body is None else json.dumps(body).encode(), hd)

    def test_flag(self):
        code, d = self.call("POST", "/api/job/run1/flag", dict(rating=4, reasons=["density", "bogus"], comment="c"))
        self.assertEqual(code, 200, d)
        self.assertEqual((d["job"], d["share"]["state"]), (self.jid, "local"))
        lab = [r for r in self.st.labels("run_flag") if r["id"] == d["id"]][0]
        self.assertEqual((lab["rating"], lab["reasons"], lab["comment"]), (4, ["density"], "c"))
        self.assertEqual(d["status"]["flags"], len(self.st.labels("run_flag")))
        self.assertFalse((self.st.root / "outbox").exists())
        self.assertEqual(self.call("POST", "/api/job/run1/flag", dict(rating=9))[0], 400)
        self.assertEqual(self.call("POST", "/api/job/run1/flag", {})[0], 400)
        self.assertEqual(self.call("POST", "/api/job/nope/flag", dict(rating=3))[0], 404)
        self.assertEqual(self.call("POST", "/api/job/gone/flag", dict(rating=3))[0], 409)   # not logged, not in memory
        code, _ = http("POST", self.base + "/api/job/run1/flag", json.dumps(dict(rating=3)).encode(),
                       {"Content-Type": "text/plain"})
        self.assertEqual(code, 403)                                  # a cross-site form cannot rate
        code, d = self.call("GET", "/api/learn/jobs")
        self.assertEqual([j["flag"]["rating"] for j in d["jobs"] if j["id"] == self.jid], [4])

    def test_share(self):
        code, d = self.call("GET", "/api/share/status")
        self.assertEqual((code, d["configured"]), (200, False))
        self.assertEqual(self.call("POST", "/api/share/status", {})[1]["configured"], False)
        self.assertTrue(d["what_is_sent"] and d["flag_reasons"])
        code, d = self.call("POST", "/api/job/run1/flag", dict(rating=2, share=True, consent=True))
        self.assertEqual((code, d["share"]["state"]), (200, "off"))  # stored, not sent: no server set up
        self.assertFalse((self.st.root / "outbox").exists())
        srv, base, central, _ = self.server("app_central")
        ks.set_config(self.st.root, base, TOKEN)
        code, d = self.call("POST", "/api/job/run1/flag", dict(rating=2, share=True, consent=False))
        self.assertEqual(d["share"]["state"], "no_consent")
        self.assertFalse((self.st.root / "outbox").exists())
        declined = d["id"]                                           # offered and not consented: never sent
        self.assertIs([r for r in self.st.labels() if r["id"] == declined][0].get("private"), True)
        shareable = lambda job=None: [r for r in self.st.labels() if not r.get("private") and job in (None, r["job"])
                                      and r["kind"] != "adjustment"]       # adjustment steps stay local
        code, d = self.call("POST", "/api/job/run1/flag", dict(rating=1, reasons=["thermal"], share=True, consent=True))
        self.assertEqual((code, d["share"]["state"]), (200, "queued"))
        code, d = self.call("POST", "/api/share/send", {})          # the worker's job, here at once
        self.assertEqual(code, 200)
        self.assertEqual(len(d["flush"]["sent"]), 1)
        self.assertEqual(d["status"]["sent"], 1)
        cs = kc.status(central)
        self.assertEqual(cs["jobs"], 1)
        self.assertEqual(cs["labels"], len(shareable(self.jid)))    # the run's labels, two ratings of this test among
        #                                                              them - not the one saved without consent
        self.assertNotIn(declined, kc.label_ids(central))
        code, d = self.call("POST", "/api/share/send", dict(all=True))
        self.assertEqual(code, 400)                                  # no consent
        code, d = self.call("POST", "/api/share/send", dict(all=True, consent=True))
        self.assertEqual((code, d["share"]["state"]), (200, "queued"))
        self.assertEqual(len(d["flush"]["sent"]), 1)
        self.assertEqual(kc.status(central)["labels"], len(shareable()))
        self.assertNotIn(declined, kc.label_ids(central))
        self.assertEqual(self.call("POST", "/api/share/send", dict(all=True, consent=True))[1]["share"]["state"],
                         "nothing")                                  # the private rating is not 'new to send'
        code, d = self.call("POST", "/api/share/clear", {})
        self.assertEqual((code, d["removed"]), (200, 0))
        self.assertEqual(self.call("GET", "/api/learn/status")[1]["share"]["sent"], 2)


if __name__ == "__main__":
    unittest.main()
