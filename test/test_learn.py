"""unit tests of the learning data platform (knapsack_learn): rated / flagged runs, layout-edit labels and their
training pairs, the dataset tables and their documentation, export formats, merge of stores (dedupe, provenance), the
model plugin interface, evaluate and model cards, the command line. No packing: a synthetic store (demo_store) and
hand-made records.

    python -m unittest discover -s test -p "test_learn*.py"
"""
import copy
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import knapsack_learn as kl  # noqa: E402

HAVE_PANDAS = importlib.util.find_spec("pandas") is not None
HAVE_PYARROW = importlib.util.find_spec("pyarrow") is not None


def objective(J0=0.0, J1=0.0, **terms):
    t = dict(unplaced=J0, quality=2.0, height=40.0, jumps=5.0, homog=1.0, center=0.5, low=0.5, group=0.0)
    t.update(terms)
    return dict(J=sum(t.values()), terms_raw=t, tiers=dict(J0=J0, J1=J1, soft_cap=150.0), stages=[{"stage": "x"}])


def layout(dz=0.0):
    return dict(parts=[dict(name="a_1", template="a", rx_deg=0, ry_deg=0, rz_deg=90, tx=10, ty=20, tz=5 + dz),
                       dict(name="a_2", template="a", rx_deg=0, ry_deg=0, rz_deg=0, tx=60, ty=20, tz=5, ok=True)])


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="kl_test_"))
        cls.demo = kl.demo_store(cls.tmp / "demo", seed=1, jobs=14)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def fresh(self, name):
        """a copy of the demo store to change"""
        d = self.tmp / name
        if d.exists():
            shutil.rmtree(d)
        shutil.copytree(self.demo.root, d)
        return kl.Store(d)

    def job_ids(self, st):
        return [f.stem for f in st.job_files()]


class TestFlag(Base):
    def test_flag_run_stores_label(self):
        st = self.fresh("flag")
        jid = self.job_ids(st)[0]
        n0 = len(st.labels("run_flag"))
        lid = kl.flag_run(st, jid, rating=2, reasons=["density", "thermal", "nonsense", "density"], comment="x" * 2000)
        r = [x for x in st.labels("run_flag") if x["id"] == lid][0]
        self.assertEqual(r["job"], jid)
        self.assertEqual(r["rating"], 2)
        self.assertEqual(r["reasons"], ["density", "thermal"])          # unknown dropped, no duplicates
        self.assertEqual(len(r["comment"]), kl.COMMENT_CAP)
        self.assertEqual(r["schema"], kl.SCHEMA)
        self.assertEqual(len(st.labels("run_flag")), n0 + 1)
        lid2 = kl.flag_run(st, jid, reasons="orientation")                 # a single reason as a string
        self.assertEqual([x for x in st.labels("run_flag") if x["id"] == lid2][0]["reasons"], ["orientation"])

    def test_flag_run_validates(self):
        st = self.fresh("flag_bad")
        jid = self.job_ids(st)[0]
        for bad in (0, 6, 2.5, True, "x"):
            with self.assertRaises(ValueError):
                kl.flag_run(st, jid, rating=bad)
        with self.assertRaises(ValueError):
            kl.flag_run(st, jid)                                         # nothing to store
        with self.assertRaises(ValueError):
            kl.flag_run(st, "no-such-job", rating=3)
        with self.assertRaises(ValueError):
            kl.flag_run(st, "../jobs/x", rating=3)                       # never a path
        self.assertIsNotNone(kl.flag_run(st, jid, rating="4"))
        self.assertIsNotNone(kl.flag_run(st, jid, comment="only a comment"))

    def test_flag_ratings_train_build_pairs(self):
        st = kl.Store(self.tmp / "flagpairs")
        ids = []
        for k, (h, j) in enumerate(((40, 2), (60, 6), (50, 4))):
            rec = self.demo.job(self.job_ids(self.demo)[k])
            rec.pop("install", None)                                     # a local store's records: one install
            rec["build"]["terms"] = dict(objective(height=h, jumps=j)["terms_raw"])
            rec["build"]["tiers"] = dict(J0=0.0, J1=0.0, soft_cap=150.0)
            st.log_job(rec)
            ids.append(rec["id"])
        kl.flag_run(st, ids[0], rating=5)
        kl.flag_run(st, ids[1], rating=1)
        kl.flag_run(st, ids[2], reasons=["slow"])                        # no rating: no pair
        kl.label_build(st, ids[2], 3)                                    # a printed build: its own pool
        rows, c = kl._build_rows(st)
        self.assertEqual((c["rated_runs"], c["rated_builds"]), (2, 1))
        flag_rows = [r for r in rows if r["kind"] == "flag"]
        self.assertEqual(len(flag_rows), 1)
        r = flag_rows[0]
        self.assertEqual((r["job"], r["job_b"]), (ids[0], ids[1]))       # the 5 beats the 1
        x = dict(zip(kl.BUILD_TERMS, r["x"]))
        self.assertAlmostEqual(x["height"], 60 - 40)
        self.assertAlmostEqual(x["jumps"], 6 - 2)
        self.assertFalse([r for r in rows if r["kind"] == "build"])      # one printed build: no pair, never mixed
        s = st.stats()
        self.assertEqual((s["flags"], s["flagged_jobs"], s["rated_runs"]), (3, 3, 2))


class TestRatedPairs(Base):
    def test_pairs_within_an_install_and_a_window(self):
        """rated runs pair only within one install (rating scales differ) and each with the next RATED_WINDOW rated
        runs: the pairs grow with N, not N^2; the tables other than 'pairs' never build them"""
        from unittest import mock
        st = kl.Store(self.tmp / "rated_many").ensure()
        base = self.demo.job(self.job_ids(self.demo)[0])
        rng = np.random.default_rng(0)
        n, installs, lines = 240, 4, []
        for i in range(n):
            rec = json.loads(json.dumps(base))
            rec.update(id=f"20261019-{i:06d}-rated0", install=f"{i % installs:032x}")
            rec["build"].update(terms={k: float(rng.uniform(1, 60)) if k in kl.BUILD_TERMS else 0.0 for k in
                                       ("unplaced", "quality", "height", "jumps", "homog", "center", "low", "group")},
                                tiers=dict(J0=0.0, J1=0.0, soft_cap=150.0))
            st.log_job(rec)
            lines.append(json.dumps(dict(id=f"{i:012x}", kind="run_flag", job=rec["id"], rating=int(rng.integers(1, 6)),
                                         reasons=[], comment="", time="2026-10-19T12:00:00", schema=3,
                                         install=rec["install"])))
        (st.root / "labels.jsonl").write_text("\n".join(lines) + "\n")
        rows, c = kl._build_rows(st)
        self.assertEqual(c["rated_runs"], n)
        inst = {r: st.job(r)["install"] for r in {x["job"] for x in rows} | {x["job_b"] for x in rows}}
        self.assertTrue(rows and all(inst[r["job"]] == inst[r["job_b"]] for r in rows))     # never across installs
        self.assertLessEqual(len(rows), n * kl.RATED_WINDOW)
        per = n // installs
        self.assertLessEqual(len(rows), installs * per * (per - 1) // 2)
        with mock.patch.object(kl.TrainingData, "from_store", side_effect=AssertionError("pairs built")):
            ds = kl.dataset(st)
            self.assertEqual(len(ds.rows("jobs")), n)
            self.assertEqual(len(ds.rows("flags")), n)
        self.assertEqual(len(kl.dataset(st).rows("pairs")), len(rows))
        small = kl.Store(self.tmp / "rated_few").ensure()                   # up to RATED_WINDOW + 1 runs: every pair
        for line in lines[:kl.RATED_WINDOW + 1:installs]:
            r = json.loads(line)
            small.log_job(st.job(r["job"]))
            with open(small.root / "labels.jsonl", "a") as fh:
                fh.write(line + "\n")
        rated = [json.loads(x)["rating"] for x in lines[:kl.RATED_WINDOW + 1:installs]]
        self.assertEqual(len(kl._build_rows(small)[0]),
                         sum(1 for i in range(len(rated)) for j in range(i + 1, len(rated)) if rated[i] != rated[j]))


class TestEdit(Base):
    def test_label_layout_edit_and_pair(self):
        st = self.fresh("edit")
        jid = self.job_ids(st)[1]
        lid = kl.label_layout_edit(st, jid, dict(layout(), objective=objective(jumps=6.0)),
                                   dict(layout(10), objective=objective(jumps=3.0, height=42.0)),
                                   moves=[dict(copy="a_1", axis="z", mm=10, junk=object())], note="smoother",
                                   source="training")
        r = [x for x in st.labels("layout_edit") if x["id"] == lid][0]
        self.assertEqual((r["source"], r["n_moves"], r["note"]), ("training", 1, "smoother"))
        self.assertEqual(r["edited"]["parts"][0]["tz"], 15.0)
        self.assertTrue(r["edited"]["parts"][1]["ok"])                    # the editor's small extras are kept
        self.assertNotIn("stages", r["edited"]["objective"])             # the objective is kept small
        self.assertIsNone(r["moves"][0]["junk"])                         # non-JSON values dropped
        p = kl._edit_pair(r)
        x = dict(zip(kl.BUILD_TERMS, p["x"]))                            # edited (a) beats original (b): x = b - a
        self.assertAlmostEqual(x["jumps"], 6.0 - 3.0)
        self.assertAlmostEqual(x["height"], 40.0 - 42.0)
        self.assertEqual(p["y"], 1.0)
        rows, c = kl._build_rows(st)
        self.assertIn(lid, [r_["label"] for r_ in rows if r_["kind"] == "edit"])
        self.assertGreaterEqual(c["edit_pairs"], 1)
        self.assertEqual(c["units"], c["rated_builds"] + c["rated_runs"] + c["edit_pairs"] + c["adjust_units"])

    def test_newest_edit_counts(self):
        """a run edited and saved twice, then reset to the packed layout: only the newest edit of a job and source
        counts - after the reset (an edit without moves) the store teaches nothing about that run"""
        st = self.fresh("edit_newest")
        jid = self.job_ids(st)[3]
        n0 = len(kl._build_rows(st)[0])
        orig = dict(layout(), objective=objective(jumps=6.0))
        kl.label_layout_edit(st, jid, orig, dict(layout(10), objective=objective(jumps=4.0)), [dict(n=1)])
        kl.label_layout_edit(st, jid, orig, dict(layout(20), objective=objective(jumps=3.0)), [dict(n=1), dict(n=2)])
        rows = [r for r in kl._build_rows(st)[0] if r["kind"] == "edit" and r["job"] == jid]
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(dict(zip(kl.BUILD_TERMS, rows[0]["x"]))["jumps"], 6.0 - 3.0)   # the newest edit
        tr = kl.label_layout_edit(st, jid, orig, dict(layout(), objective=objective(jumps=6.0)), [], source="training")
        self.assertEqual(len([r for r in kl._build_rows(st)[0] if r["kind"] == "edit" and r["job"] == jid]), 1)
        kl.label_layout_edit(st, jid, orig, orig, [])                    # the reset of the Result step
        self.assertFalse([r for r in kl._build_rows(st)[0] if r["kind"] == "edit" and r["job"] == jid])
        self.assertEqual(len(kl._build_rows(st)[0]), n0)
        edits = [e for e in kl.dataset(st).rows("edits") if e["job_id"] == jid]
        self.assertEqual([e["pair"] for e in edits], [False, False, False, False])
        self.assertTrue(tr)

    def test_edit_without_a_pair(self):
        st = self.fresh("edit2")
        jid = self.job_ids(st)[0]
        lid = kl.label_layout_edit(st, jid, dict(layout(), objective=objective(J1=200.0)),
                                   dict(layout(5), objective=objective(jumps=1.0)), [])
        r = [x for x in st.labels("layout_edit") if x["id"] == lid][0]
        self.assertIsNone(kl._edit_pair(r))                              # a J1 unit apart: teaches the soft terms nothing
        lid = kl.label_layout_edit(st, jid, dict(layout()), dict(layout(5)), None)   # no objective: no pair
        self.assertIsNone(kl._edit_pair([x for x in st.labels("layout_edit") if x["id"] == lid][0]))
        edits = {e["label_id"]: e for e in kl.dataset(st).rows("edits")}
        self.assertFalse(edits[lid]["pair"])

    def test_edit_validates(self):
        st = self.fresh("edit3")
        jid = self.job_ids(st)[0]
        ok = dict(layout(), objective=objective())
        with self.assertRaises(ValueError):
            kl.label_layout_edit(st, "nope", ok, ok, [])
        with self.assertRaises(ValueError):
            kl.label_layout_edit(st, jid, ok, ok, [], source="elsewhere")
        with self.assertRaises(ValueError):
            kl.label_layout_edit(st, jid, {"parts": [dict(name="a_1", tx="x")]}, ok, [])
        with self.assertRaises(ValueError):
            kl.label_layout_edit(st, jid, {"parts": [dict(name="a_1", rx_deg=0, ry_deg=0, rz_deg=0, tx=float("nan"),
                                                          ty=0, tz=0)]}, ok, [])
        with self.assertRaises(ValueError):
            kl.label_layout_edit(st, jid, ok, "not a layout", [])
        with self.assertRaises(ValueError):
            kl.label_layout_edit(st, jid, ok, ok, "not a list")
        lay = layout()                                                   # a template given as a path: its file name only
        lay["parts"][0]["template"] = "/home/someone/parts/bracket.stl"
        lay["parts"][1]["template"] = "C:\\Users\\someone\\cover.step"
        lid = kl.label_layout_edit(st, jid, dict(lay, objective=objective()), ok, [])
        r = [x for x in st.labels("layout_edit") if x["id"] == lid][0]
        self.assertEqual([p["template"] for p in r["original"]["parts"]], ["bracket.stl", "cover.step"])
        self.assertEqual(r["edited"]["parts"][0]["template"], "a")


class TestHostileLabels(Base):
    """one label cannot poison or wipe a model: training reads an orientation pair's terms from its job record, drops
    rows that are not finite, and the default fit limits how much one pair can weigh"""

    def central(self, name):
        """the two demo installs merged, as on the collection server"""
        c = self.tmp / name
        if c.exists():
            shutil.rmtree(c)
        kl.merge_stores(c, self.demo, kl.demo_store(self.tmp / f"{name}_b", seed=3, jobs=10), log=None)
        return kl.Store(c)

    def hostile_job(self, st, w=20.0, t=10.0):
        """a job record within the collection server's ranges whose candidates differ by t in stair, weight w"""
        import knapsack_collect as kc
        rec = dict(id="20261019-130000-hostil", schema=kl.SCHEMA, name="h", rulebook="5.0", install="cc" * 16,
                   parts=[dict(key="p", name="p", mesh="0123456789abcdef", qty=1, weights=dict(stair=w), candidates=[
                       dict(i=0, R=[[1, 0, 0], [0, 1, 0], [0, 0, 1]], terms=dict(stair=0.0), pen=0.0),
                       dict(i=1, R=[[1, 0, 0], [0, -1, 0], [0, 0, -1]], terms=dict(stair=t), pen=w * t)], copies=[])])
        kc.check_job(rec)
        st.log_job(rec)
        return rec["id"]

    def test_one_label_moves_a_multiplier_a_little(self):
        st = self.central("hl_one")
        before = kl.train(st, log=lambda s: None)["orient"]["stair"]
        jid = self.hostile_job(st)
        lab = dict(kind="orient_pair", job=jid, part="p", mesh="0123456789abcdef", ia=0, ib=1, winner="b",
                   weights=dict(stair=1.0), terms_a=dict(stair=0.0), terms_b=dict(stair=0.1), install="cc" * 16)
        st.add_label(lab)
        x = [r for r in kl._orient_rows(st) if r["job"] == jid][0]["x"]
        self.assertAlmostEqual(float(x[kl.ORIENT_TERMS.index("stair")]), 200.0)   # the record's terms, not the label's
        after = kl.train(st, log=lambda s: None)["orient"]["stair"]
        self.assertLess(abs(after - before), 0.15, (before, after))

    def test_non_finite_rows_are_dropped(self):
        st = self.central("hl_inf")
        before = kl.train(st, log=lambda s: None)["build"]
        jid = self.job_ids(st)[0]
        lay = lambda raw: dict(parts=[dict(name="a_1", rx_deg=0, ry_deg=0, rz_deg=0, tx=0, ty=0, tz=0)],
                               objective=dict(J=1.0, terms_raw=raw, tiers=dict(J0=0.0, J1=0.0)))
        with open(st.root / "labels.jsonl", "a") as fh:                  # as a merge of an older store would add it
            fh.write(json.dumps(dict(id="inf000000001", kind="layout_edit", job=jid, source="training",
                                     original=lay(dict(height=-1e308, jumps=1e308)),
                                     edited=lay(dict(height=1e308, jumps=-1e308)), moves=[], n_moves=0)) + "\n")
        data = kl.TrainingData.from_store(st)
        X, y, o = data.arrays("build")
        self.assertTrue(np.isfinite(X).all() and np.isfinite(o).all())
        self.assertEqual(kl.train(st, log=lambda s: None)["build"], before)


class TestTables(Base):
    def documented(self, name, col):
        for c, *_ in kl.TABLE_DOC[name]:
            if c == col or ("<" in c and col.startswith(c.split("<")[0])):
                return True
        return False

    def test_every_column_documented(self):
        ds = kl.dataset(self.demo)
        counts = ds.counts()
        for name in kl.TABLES:
            self.assertGreater(counts[name], 0, name)
            for r in ds.rows(name):
                for col in r:
                    self.assertTrue(self.documented(name, col), f"{name}.{col} is not in TABLE_DOC")
        md = kl.schema_markdown()
        for name in kl.TABLES:
            self.assertIn(f"### {name}", md)

    def test_docs_in_step(self):
        """docs/LEARNING_DATA.md holds the generated column documentation (python knapsack_learn.py schema)"""
        doc = (Path(__file__).resolve().parents[1] / "docs" / "LEARNING_DATA.md").read_text(encoding="utf-8")
        a, b = "<!-- schema:begin -->", "<!-- schema:end -->"
        self.assertEqual(doc[doc.index(a) + len(a):doc.index(b)].strip(), kl.schema_markdown().strip(),
                         "docs/LEARNING_DATA.md: paste the output of 'python knapsack_learn.py schema' between the markers")

    def test_table_contents(self):
        ds = kl.dataset(self.demo)
        jobs = {r["job_id"]: r for r in ds.rows("jobs")}
        self.assertEqual(len(jobs), 14)
        flags = ds.rows("flags")
        self.assertTrue(all(jobs[f["job_id"]]["flagged"] for f in flags))
        self.assertEqual(sum(1 for r in ds.rows("labels") if r["kind"] == "run_flag"), len(flags))
        cands = ds.rows("candidates")
        best = [c for c in cands if c["best"]]
        self.assertTrue(best and all(abs(c["up_x"] ** 2 + c["up_y"] ** 2 + c["up_z"] ** 2 - 1) < 1e-6 for c in cands))
        cp = ds.rows("copies")[0]
        self.assertIsNotNone(cp["tx"])
        self.assertIsNotNone(cp["rx_deg"])
        pairs = ds.rows("pairs")
        self.assertEqual({p["model"] for p in pairs}, {"orient", "build"})
        self.assertTrue({"orient_pair", "run_flag", "layout_edit"} <= {p["source"] for p in pairs})
        self.assertEqual(len([p for p in pairs if p["model"] == "orient"]), self.demo.stats()["pairs_train"])
        self.assertEqual(len({r["install"] for r in jobs.values()}), 2)

    def test_lists_without_pandas_frames_with(self):
        ds = kl.dataset(self.demo.root)                                  # a folder works too
        self.assertIsInstance(ds.table("jobs", as_frame=False), list)
        if HAVE_PANDAS:
            df = ds.table("candidates")
            self.assertEqual(len(df), len(ds.rows("candidates")))
            self.assertIn("t_stair", df.columns)
        else:
            self.assertIsInstance(ds.table("jobs"), list)
            with self.assertRaises(ImportError):
                ds.table("jobs", as_frame=True)

    def test_export_formats(self):
        ds = kl.dataset(self.demo)
        n = ds.counts()
        for fmt in ("csv", "jsonl"):
            out = self.tmp / f"exp_{fmt}"
            paths = kl.export_tables(ds, out, fmt)
            self.assertEqual(set(paths), set(kl.TABLES))
            schema = json.loads((out / "schema.json").read_text())
            self.assertEqual(set(schema), set(kl.TABLES))
            for name, p in paths.items():
                lines = Path(p).read_text(encoding="utf-8").splitlines()
                if fmt == "csv":
                    import csv
                    with open(p, newline="", encoding="utf-8") as fh:
                        self.assertEqual(sum(1 for _ in csv.DictReader(fh)), n[name], name)
                else:
                    self.assertEqual(len(lines), n[name], name)
                    json.loads(lines[0])
        out = self.tmp / "exp_parquet"
        if HAVE_PYARROW:
            import pyarrow.parquet as pq
            paths = kl.export_tables(ds, out, "parquet", ["jobs", "pairs", "flags"])
            self.assertEqual(pq.read_table(paths["pairs"]).num_rows, n["pairs"])
            self.assertEqual(pq.read_table(paths["flags"]).num_rows, n["flags"])
        else:
            with self.assertRaises(RuntimeError):
                kl.export_tables(ds, out, "parquet")
        with self.assertRaises(ValueError):
            kl.export_tables(ds, out, "xlsx")

    @unittest.skipUnless(HAVE_PYARROW, "needs pyarrow")
    def test_parquet_types_from_the_docs(self):
        """Parquet column types come from TABLE_DOC, not from the data: a column that is None in every row is still
        int / float, so the exports of two installs (or two dates) read as one dataset; an integer beyond int64 is
        exported as missing"""
        import pyarrow as pa
        import pyarrow.dataset as pads
        import pyarrow.parquet as pq
        a = self.fresh("pq_a")                                           # no job packed with a model: all None
        b = self.fresh("pq_b")
        f = b.job_files()[0]
        rec = json.loads(f.read_text())
        rec["learned"] = dict(version=3, orient=dict(stair=1.2), build={})
        f.write_text(json.dumps(rec))
        b.add_label(dict(kind="print", job=rec["id"], part=rec["parts"][0]["key"], copy=2 ** 63, ok=True))
        want = dict(str=(pa.string(),), int=(pa.int64(),), float=(pa.float64(),), bool=(pa.bool_(),))
        for st, name in ((a, "pa"), (b, "pb")):
            paths = kl.export_tables(st, self.tmp / name, "parquet")
            for t in kl.TABLES:
                doc = {c: ty for c, ty, *_ in kl.TABLE_DOC[t]}
                for fld in pq.read_schema(paths[t]):
                    ty = doc.get(fld.name) or next((v for c, v in doc.items() if "<" in c and
                                                    fld.name.startswith(c.split("<")[0])), None)
                    if ty:
                        self.assertIn(fld.type, want[ty], (t, fld.name))
        for t in ("jobs", "labels", "edits", "flags"):
            tbl = pads.dataset([str(self.tmp / x / f"{t}.parquet") for x in ("pa", "pb")]).to_table()
            self.assertEqual(tbl.num_rows, len(kl.dataset(a).rows(t)) + len(kl.dataset(b).rows(t)))
        lv = pads.dataset([str(self.tmp / x / "jobs.parquet") for x in ("pa", "pb")]).to_table().column("learned_version")
        self.assertIn(3, lv.to_pylist())
        copies = pq.read_table(self.tmp / "pb" / "labels.parquet").column("copy").to_pylist()
        self.assertIn(None, copies)


class TestMerge(Base):
    def test_merge_dedupe_and_provenance(self):
        a, b = self.fresh("m_a"), kl.Store(self.tmp / "m_b")
        for f in list(a.job_files())[:3]:                                # b: three of a's jobs ...
            rec = json.loads(f.read_text())
            rec.pop("install", None)
            rec["id"] = rec["id"] + "-b"                                 # ... as its own jobs, the same meshes
            b.log_job(rec)
            kl.flag_run(b, rec["id"], rating=3)
        for p in a.root.joinpath("parts").glob("*.stl"):
            b.ensure(); shutil.copy(p, b.root / "parts" / p.name)
        (b.root / "install_id").write_text("ab" * 16 + "\n")
        c = self.tmp / "m_central"
        rep = kl.merge_stores(c, a, b.root, log=None)
        self.assertEqual(len(rep), 2)
        self.assertTrue(all("error" not in r for r in rep))
        central = kl.Store(c)
        n_mesh = len(list(a.root.joinpath("parts").glob("*.stl")))
        self.assertEqual(len(list(c.joinpath("parts").glob("*.stl"))), n_mesh)        # deduplicated by content
        self.assertEqual(rep[1]["parts_dup"], n_mesh)
        self.assertEqual(central.n_jobs(), a.n_jobs() + 3)
        self.assertEqual(len(central.labels()), len(a.labels()) + 3)
        again = kl.merge_stores(c, a, b, log=None)                       # merging again adds nothing
        self.assertEqual(sum(r["jobs_new"] + r["labels_new"] + r["parts_new"] for r in again), 0)
        self.assertEqual(len(central.labels()), len(a.labels()) + 3)
        b_jobs = [central.job(j) for j in [f.stem for f in central.job_files()] if j.endswith("-b")]
        self.assertTrue(b_jobs and all(r["install"] == "ab" * 16 for r in b_jobs))     # provenance per record
        self.assertTrue(all(r.get("install") for r in central.labels()))
        # a label whose job is in neither store is not merged; a conflicting job id keeps the first record
        d = kl.Store(self.tmp / "m_d")
        rec = central.job(b_jobs[0]["id"]); rec["name"] = "changed"; rec.pop("install")
        d.log_job(rec)
        d.add_label(dict(kind="run_flag", job="20990101-000000-nojob", rating=2, reasons=[], comment=""))
        r = kl.merge_stores(c, d, install="cd" * 16, log=None)[0]
        self.assertEqual((r["jobs_conflict"], r["labels_unknown_job"]), (1, 1))
        self.assertEqual(central.job(b_jobs[0]["id"])["name"], b_jobs[0]["name"])

    def test_export_zip_merges_and_leaves_out_sharing(self):
        st = self.fresh("zip")
        (st.root / "share.json").write_text(json.dumps(dict(share_url="https://x.example", share_token="secret-token")))
        (st.root / "outbox").mkdir()
        (st.root / "outbox" / "x.zip").write_bytes(b"PK")
        z = kl.export_zip(st, self.tmp / "exp.zip")
        names = zipfile.ZipFile(z).namelist()
        self.assertFalse([n for n in names if "share.json" in n or n.startswith("outbox")])
        self.assertIn("labels.jsonl", names)
        rep = kl.merge_stores(self.tmp / "zip_central", z, install="ef" * 16, log=None)[0]
        self.assertEqual(rep["jobs_new"], st.n_jobs())


class Fixed(kl.LearnModel):
    """a test plugin: fixed multipliers, some out of bounds or not learnable"""
    name = "fixed"

    def fit(self, data):
        self.n = {k: data.n(k) for k in data.KINDS}
        return self

    def predict(self, data=None):
        return dict(orient=dict(stair=5.0, warp=0.1, top=1.3, faces=2.0, nope=1.5, xsec=float("nan")),
                    build=dict(jumps=1.5, unplaced=0.5, group=2.0))


class TestPlugins(Base):
    def test_plugin_round_trip(self):
        st = self.fresh("plugin")
        m = kl.train(st, log=lambda s: None, model=Fixed)
        self.assertEqual(m["orient"], dict(stair=2.0, warp=0.5, top=1.3))   # bounded, learnable terms only
        self.assertEqual(m["build"], dict(jumps=1.5))
        self.assertEqual(m["plugin"]["name"], "fixed")
        card = st.card()
        self.assertEqual(card["version"], m["version"])
        self.assertEqual(card["multipliers"]["orient"], m["orient"])
        self.assertIn("never_changed", card)
        st.set_active(True)

        class S:                                                         # what the packer passes in
            learn_dir, use_learned = str(st.root), "auto"
        lw = kl.learned_weights(S)
        self.assertEqual((lw["version"], lw["orient"], lw["build"]), (m["version"], m["orient"], m["build"]))
        kl.register_model(Fixed)
        self.assertIs(kl.model_factory("fixed"), Fixed)
        self.assertIs(kl.model_factory("knapsack_learn:RuleBookModel"), kl.RuleBookModel)
        inst = kl.model_factory(Fixed())()
        self.assertIsInstance(inst, Fixed)
        with self.assertRaises(ValueError):
            kl.model_factory("unknown-model")
        m2 = kl.train(st, log=lambda s: None)                            # the default plugin: a second version
        self.assertEqual(m2["version"], m["version"] + 1)
        self.assertEqual(m2["plugin"]["name"], "bradley_terry")
        self.assertEqual(st.versions()[-2:], [m["version"], m2["version"]])
        self.assertTrue(all(kl.BOUNDS[0] <= v <= kl.BOUNDS[1] for d in (m2["orient"], m2["build"]) for v in d.values()))
        imp = kl.import_model(kl.Store(self.tmp / "imported"), st.root / "model.json")
        self.assertEqual((imp["version"], imp["orient"]), (1, m2["orient"]))

    def test_numpy_numbers(self):
        """a plugin may predict numpy numbers (float32, int64): they are multipliers like Python floats; a value that
        is no number is dropped with a warning, and a model file of the wrong shape never breaks the packer"""
        import numpy as np

        class F32(kl.LearnModel):
            name = "f32"

            def fit(self, data):
                return self

            def predict(self, data=None):
                return dict(orient=dict(stair=np.float32(1.8), top=np.int64(2), warp="0.7"), build=dict(jumps=np.float64(1.6)))
        self.assertEqual(kl.bounded(F32().predict()), dict(orient=dict(stair=1.8, top=2.0), build=dict(jumps=1.6)))
        st, lines = self.fresh("f32"), []
        m = kl.train(st, log=lines.append, model=F32)
        self.assertEqual((m["orient"], m["build"]), (dict(stair=1.8, top=2.0), dict(jumps=1.6)))
        self.assertTrue([x for x in lines if "no usable number for orient.warp" in x], lines)
        (st.root / "model.json").write_text(json.dumps(dict(version=9, orient=[2.0], build="x")))
        st.set_active(True)

        class S:
            learn_dir, use_learned = str(st.root), "auto"
        self.assertEqual(kl.learned_weights(S), dict(version=9, orient={}, build={}))
        self.assertIsNone(st.stats()["model"]["orient"] or None)

    def test_cv_groups_are_job_disjoint(self):
        """cross-validation keeps every build pair of a job in one group: no job of a test fold is in a training fold"""
        c = self.tmp / "cv_central"
        kl.merge_stores(c, kl.demo_store(self.tmp / "cv_a", seed=0, jobs=24), kl.demo_store(self.tmp / "cv_b", seed=1,
                                                                                         jobs=24), log=None)
        data = kl.TrainingData.from_store(kl.Store(c))
        groups = {}
        for r, g in zip(data.rows["build"], data.groups("build")):
            for j in (r["job"], r["job_b"]):
                groups.setdefault(j, set()).add(g)
        self.assertTrue(groups and all(len(g) == 1 for g in groups.values()),
                        {j: g for j, g in groups.items() if len(g) > 1})
        ev = kl.evaluate(kl.Store(c))["build"]
        self.assertEqual(ev["grouped_by"], "group")
        self.assertGreaterEqual(ev["groups"], kl.CV_FOLDS)

    def test_not_enough_data(self):
        st = kl.Store(self.tmp / "empty")
        st.ensure()
        lines = []
        self.assertIsNone(kl.train(st, log=lines.append))
        self.assertIn("20 needed", lines[0])
        self.assertIn("no model trained", lines[0])

    def test_evaluate(self):
        demo = kl.demo_store(self.tmp / "ev_demo", seed=1, jobs=24)     # build pairs only within an install: 50
        ev = kl.evaluate(demo, kl.RuleBookModel)
        for kind in ("orient", "build"):
            e = ev[kind]
            self.assertGreaterEqual(e["n"], kl.CV_MIN)
            self.assertEqual(e["agreement_fit"], e["agreement_rulebook"])
            self.assertEqual(e["agreement_cv"], e["agreement_rulebook"])
            self.assertEqual(e["folds"], kl.CV_FOLDS)
        bt = kl.evaluate(demo)
        self.assertEqual(bt["model"], "bradley_terry")
        o = bt["orient"]
        self.assertIsNotNone(o["agreement_cv"])
        self.assertIn(o["grouped_by"], ("group", "pair"))
        self.assertIn("orient_pair", o["by_source"])
        self.assertTrue({"run_flag", "layout_edit"} <= set(bt["build"]["by_source"]))
        self.assertGreaterEqual(o["agreement_fit"], o["agreement_rulebook"] - 0.05)
        self.assertEqual(kl.evaluate(demo), bt)                     # deterministic


class TestOrientEdit(Base):
    """orient_edit labels (knapsack 6): a part turned by hand; the server rates both orientations again from the stored
    mesh (never the caller's or the logged numbers), MIN_DIFF as for pairs, training moves towards the user's choice,
    the collector and the tables know the kind"""

    def record(self, st, rid="20261101-120000-orient0"):
        """a job record of a flat plate (120 x 80 x 4 mm, mesh stored) with a fake logged candidate (stair 0.9)"""
        import trimesh
        import knapsack_rules as pr
        h = st.save_mesh(trimesh.creation.box((120.0, 80.0, 4.0)))
        w = pr.mix_weights(pr.goal_shares("balanced"))
        rec = dict(id=rid, schema=kl.SCHEMA, time="2026-11-01T12:00:00", name="orient", rulebook=pr.RULEBOOK_VERSION,
                   settings=dict(box=[380.0, 284.0, 380.0], gap=5.0, quality=0.5, priority="balanced", material="PA12",
                                 print_profile="balanced"),
                   learned=None, parts=[dict(key="plate", name="plate", mesh=h, qty=2, classes=["plate"],
                                             dims=[120.0, 80.0, 4.0], weights={k: round(w[k], 4) for k in kl.ORIENT_TERMS},
                                             quality=0.5, rules=dict(orientation="auto"),
                                             candidates=[dict(i=0, R=np.eye(3).tolist(), terms=dict(stair=0.9), pen=9.9)],
                                             copies=[dict(copy=1, i=0, lo=[10.0, 10.0, 5.0], hi=[130.0, 90.0, 9.0],
                                                          R=np.eye(3).tolist(), t=[70.0, 50.0, 7.0])])],
                   build=dict(requested=2, placed=1))
        st.log_job(rec)
        return rid

    @staticmethod
    def rx(deg):
        from scipy.spatial.transform import Rotation as Rot
        return Rot.from_euler("x", deg, degrees=True).as_matrix()

    def store(self, name):
        d = self.tmp / name
        if d.exists():
            shutil.rmtree(d)
        st = kl.Store(d).ensure()
        return st, self.record(st)

    def test_both_sides_rated_on_the_server(self):
        import knapsack_edit as ke
        import knapsack_rules as pr
        st, jid = self.store("oe_server")
        lab = kl.label_orient_edit(st, jid, "plate", np.eye(3), self.rx(70.0), "to", copy=1, source="training",
                                   note="stands better", full=True)
        t, s, rec, part, _ = ke.record_template_cached(st, jid, "plate")
        prio = pr.part_weights(t, s)
        a = pr.rate_orientation(t, np.eye(3), s, prio)
        b = pr.rate_orientation(t, self.rx(70.0), s, prio)
        self.assertEqual(lab["terms_from"], kl._terms_vec(a["terms"]))           # recomputed ...
        self.assertEqual(lab["terms_to"], kl._terms_vec(b["terms"]))
        self.assertNotEqual(lab["terms_from"].get("stair"), 0.9)                 # ... not the logged candidate's
        self.assertAlmostEqual(lab["pen_from"], a["penalty"], places=4)
        self.assertAlmostEqual(lab["pen_to"], b["penalty"], places=4)
        self.assertTrue(lab["learnable"])
        stored = [r for r in st.labels("orient_edit") if r["id"] == lab["id"]][0]
        self.assertEqual((stored["source"], stored["copy"], stored["winner"], stored["mesh"]), ("training", 1, "to", part["mesh"]))
        self.assertEqual(stored["schema"], kl.SCHEMA)
        # a copy name works as the part, and gives the copy
        lab2 = kl.label_orient_edit(st, jid, "plate_1", np.eye(3), self.rx(80.0), full=True)
        self.assertEqual((lab2["part"], lab2["copy"]), ("plate", 1))
        for bad in (dict(part_key="nope"), dict(R_to=[[1, 0, 0], [0, 1, 0], [0, 0, -1]]), dict(R_from=[[1, 0], [0, 1]]),
                    dict(R_to=[[float("nan")] * 3] * 3), dict(winner="a"), dict(source="elsewhere"), dict(copy=7),
                    dict(job_id="nope-1")):
            kw = dict(job_id=jid, part_key="plate", R_from=np.eye(3), R_to=self.rx(70.0), winner="to", copy=None,
                      source="label")
            kw.update(bad)
            with self.assertRaises(ValueError, msg=repr(bad)):
                kl.label_orient_edit(st, **kw)

    def test_min_diff_tie_and_repeats(self):
        st, jid = self.store("oe_mindiff")
        rz = np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
        spin = kl.label_orient_edit(st, jid, "plate", np.eye(3), rz, full=True)   # a Z spin of a plate: nothing
        self.assertLess(spin["d"], kl.MIN_DIFF)
        self.assertFalse(spin["learnable"])
        kl.label_orient_edit(st, jid, "plate", np.eye(3), self.rx(90.0), "tie")
        self.assertEqual(kl._orient_rows(st), [])
        for _ in range(2):                                                        # the same turn saved twice: once
            kl.label_orient_edit(st, jid, "plate", np.eye(3), self.rx(90.0), "to", copy=1, source="result")
        rows = kl._orient_rows(st)
        self.assertEqual([(r["kind"], r["y"]) for r in rows], [("orient_edit", 1.0)])
        kl.label_orient_edit(st, jid, "plate", np.eye(3), self.rx(90.0), "from", copy=1, source="training")
        self.assertEqual(sorted(r["y"] for r in kl._orient_rows(st)), [0.0, 1.0])
        self.assertEqual(st.stats()["pairs_orient_edit"], 2)

    def test_saved_layouts_replace_their_orientation_labels(self):
        """the orientation labels of a saved layout follow their save, as layout_edit does: a later save of the job
        and source replaces them, the packed layout saved again (no moves) withdraws them; the training box counts
        apart from the Result step, a Label-tab turn is not withdrawn by a save"""
        st, jid = self.store("oe_saves")
        lay = dict(layout(), objective=objective())
        tilt = [dict(op="rotate", part="plate_1", axis="x", deg=90)]

        def save(deg, moves=True):
            kl.label_layout_edit(st, jid, lay, lay, tilt if moves else [], source="result")
            return kl.label_orient_edit(st, jid, "plate", np.eye(3), self.rx(deg), "to", copy=1, source="result") \
                if deg else None
        ids = lambda: sorted(r["label"] for r in kl._orient_rows(st) if r["kind"] == "orient_edit")
        a = save(70.0)
        self.assertEqual(ids(), [a])
        b = save(80.0)                                    # saved again with another tilt: the newer label only
        self.assertEqual(ids(), [b])
        save(None, moves=False)                           # the packed layout saved again: withdrawn
        self.assertEqual(ids(), [])
        c = save(75.0)
        self.assertEqual(ids(), [c])
        save(None)                                        # a later save that no longer tilts the copy
        self.assertEqual(ids(), [])
        d = kl.label_orient_edit(st, jid, "plate", np.eye(3), self.rx(65.0), "to", copy=1, source="training")
        e = kl.label_orient_edit(st, jid, "plate", np.eye(3), self.rx(85.0), "to", source="label")
        kl.label_layout_edit(st, jid, lay, lay, [], source="result")
        self.assertEqual(ids(), sorted([d, e]))
        self.assertEqual(st.stats()["pairs_orient_edit"], 2)
        pair = {r["label_id"]: r["pair"] for r in kl.dataset(st).rows("orient_edits")}
        self.assertEqual([pair[x] for x in (a, b, c, d, e)], [False, False, False, True, True])

    def test_labels_that_cannot_rate_what_the_user_saw(self):
        """the L1 offset of an orient_edit must be the one the user saw: a record that lost the part's face roles
        (schema < 4: its candidates carry a U-FACE term, its rules none) and a label whose L1 terms differ from what
        the server showed (seen) are stored as not learnable, with the reason"""
        import knapsack_collect as kc
        st, jid = self.store("oe_lost")
        rec = st.job(jid)
        rec["parts"][0]["candidates"][0]["terms"]["faces"] = 0.4      # the packer scored a face role ...
        jid2 = rec["id"] = "20261101-120000-orient1"                    # ... the record kept none
        st.log_job(rec)
        self.assertTrue(kl.faces_lost(rec["parts"][0]))
        self.assertFalse(kl.faces_lost(st.job(jid)["parts"][0]))
        lost = kl.label_orient_edit(st, jid2, "plate", np.eye(3), self.rx(70.0), full=True)
        self.assertGreaterEqual(lost["d"], kl.MIN_DIFF)
        self.assertFalse(lost["learnable"])
        self.assertIn("face roles", lost["why"])
        ok = kl.label_orient_edit(st, jid, "plate", np.eye(3), self.rx(70.0), full=True,
                                  seen=[lost["terms_from"], lost["terms_to"]])
        self.assertTrue(ok["learnable"])
        self.assertNotIn("why", ok)
        off = kl.label_orient_edit(st, jid, "plate", np.eye(3), self.rx(71.0), full=True,
                                   seen=[dict(faces=0.0), dict(faces=1.0)])
        self.assertFalse(off["learnable"])
        self.assertIn("apart from the job", off["why"])
        self.assertEqual([r["label"] for r in kl._orient_rows(st)], [ok["id"]])
        for lab in st.labels("orient_edit"):
            kc.check_label(lab)
        with self.assertRaises(kc.Bad):
            kc.check_label(dict(off, why=["x"]))
        row = {r["label_id"]: r for r in kl.dataset(st).rows("orient_edits")}
        self.assertEqual((row[off["id"]]["pair"], row[ok["id"]]["pair"]), (False, True))
        self.assertTrue(row[off["id"]]["why"])

    def test_the_model_moves_towards_the_preferred_orientation(self):
        """the user prefers the plate standing (60-83 deg), the rule book flat: after training, the learned penalty
        of the preferred orientations is lower relative to flat than the rule book's"""
        import knapsack_edit as ke
        import knapsack_rules as pr
        st, jid = self.store("oe_train")
        for k in range(24):
            kl.label_orient_edit(st, jid, "plate", np.eye(3), self.rx(60.0 + k), "to")
        self.assertEqual(len(kl._orient_rows(st)), 24)
        t, s, *_ = ke.record_template_cached(st, jid, "plate")
        gap = lambda w: np.mean([pr.hp_penalty(t, self.rx(60.0 + k), w, True)[0] - pr.hp_penalty(t, np.eye(3), w, True)[0]
                                 for k in range(24)])
        rb = gap(pr.part_weights(t, s))
        self.assertGreater(rb, 0)                                                # the rule book prefers flat
        m = kl.train(st, log=lambda x: None)
        self.assertIsNotNone(m)
        self.assertEqual(m["data"]["orient_edit_pairs"], 24)
        self.assertTrue(all(kl.BOUNDS[0] <= v <= kl.BOUNDS[1] for v in m["orient"].values()))
        s2 = copy.copy(s)
        s2.learned_weights = dict(orient=m["orient"])
        self.assertLess(gap(pr.part_weights(t, s2)), rb - 0.01)
        ev = kl.evaluate(st)["orient"]
        self.assertIn("orient_edit", ev["by_source"])

    def test_collector_tables_and_share(self):
        import knapsack_collect as kc
        st, jid = self.store("oe_collect")
        lid = kl.label_orient_edit(st, jid, "plate", np.eye(3), self.rx(75.0), "to", copy=1, source="result")
        lab = [r for r in st.labels() if r["id"] == lid][0]
        kc.check_label(lab)
        for k, v in (("winner", "a"), ("source", "x"), ("R_to", [[1, 0], [0, 1]]), ("terms_to", dict(stair=99.0)),
                     ("mesh", "../x"), ("copy", "1")):
            with self.assertRaises(kc.Bad, msg=k):
                kc.check_label(dict(lab, **{k: v}))
        # merge: a part of the record with its mesh and copy, else labels_bad_part
        bad = [dict(lab, id="bad000000001", mesh="f" * 16), dict(lab, id="bad000000002", copy=9),
               dict(lab, id="bad000000003", part="nope")]
        with open(st.root / "labels.jsonl", "a") as fh:
            fh.write("".join(json.dumps(r) + "\n" for r in bad))
        rep = kl.merge_stores(self.tmp / "oe_central", st, log=None)[0]
        self.assertEqual((rep["labels_new"], rep["labels_bad_part"]), (1, 3))
        central = kl.Store(self.tmp / "oe_central")
        self.assertEqual([r["id"] for r in central.labels("orient_edit")], [lid])
        self.assertEqual(len(kl._orient_rows(central)), 1)
        # the tables
        ds = kl.dataset(central)
        row = ds.rows("orient_edits")[0]
        self.assertEqual((row["label_id"], row["source"], row["copy"], row["pair"]), (lid, "result", 1, True))
        self.assertAlmostEqual(row["up_to_z"], float(self.rx(75.0)[2, 2]), places=5)
        self.assertEqual(row["tt_stair"], lab["terms_to"].get("stair", 0.0))
        self.assertIn("orient_edit", {p["source"] for p in ds.rows("pairs")})
        self.assertIn("orient_edit", {r["kind"] for r in ds.rows("labels")})
        # sharing: the submission zip passes the server's checks with the label in it
        import knapsack_share as ks
        clean = self.tmp / "oe_share"
        if clean.exists():
            shutil.rmtree(clean)
        shutil.copytree(st.root, clean)
        (clean / "labels.jsonl").write_text("".join(json.dumps(r) + "\n" for r in kl.Store(clean).labels()
                                                    if not r["id"].startswith("bad")))
        m = ks.build_submission(clean, [jid], consent=True)
        self.assertIn(lid, m["labels"])
        kc.load_source(clean / "outbox" / f"{m['id']}.zip", strict=True)


def mv(part, dz=0.0, dx=0.0):
    """an editor move of a copy (knapsack_edit.clean_moves)"""
    return dict(op="move", part=part, d=[float(dx), 0.0, float(dz)])


class TestAdjustments(Base):
    """the editors' adjustment trails (6.2, the owner: "learn from every adjustment made in the sand box"): every valid
    validation that changes the layout is a step of its session; a step that adds a move gives a pair judged against
    the session's final state - kept: the layout after it beats the one before, taken back: the opposite, both at a
    reduced weight; a reset ends a segment; a newer saved layout_edit is the final state; the turns as orientation
    pairs; counts, tables, export, merge; a store without trails trains exactly as before"""

    def job_store(self, name):
        """a store with one demo job record and no label: (store, job id, the copy names)"""
        d = self.tmp / name
        if d.exists():
            shutil.rmtree(d)
        st = kl.Store(d)
        rec = self.demo.job(self.job_ids(self.demo)[0])
        st.log_job(rec)
        return st, rec["id"], [f"{p['name']}_{c['copy']}" for p in rec["parts"] for c in p["copies"]]

    def trail(self, st, jid, sid, states, source="training", turns=None):
        """record a session: states = [(moves, objective)] or [(moves, objective, resets: the client's reset count)],
        the first the layout the editor opened with; the label id of every state (None: nothing recorded)"""
        ids = []
        for k, (moves, ob, *rs) in enumerate(states):
            plan, _ = kl.adjustment_plan(st, jid, source, sid, moves, resets=rs[0] if rs else None)
            ids.append(kl.record_adjustment(st, plan, ob, (turns or {}).get(k)) if plan else None)
        return ids

    def judged(self, st, ids):
        steps = kl._adjustments(st, st.labels())["steps"]
        return [steps[i]["judged"] for i in ids]

    def test_recording(self):
        """a step per change: step 0 the opening layout, nothing for the same moves again, the moves as a difference
        to the step before (rebuilt exactly), an older request answered late skipped, the session's cap and the
        store's, a session found again in the store after a restart"""
        st, jid, names = self.job_store("adj_rec")
        a, b = names[0], names[1]
        plan = lambda moves, sid="rec-1", seq=None: kl.adjustment_plan(st, jid, "training", sid, moves, seq)
        p0, info = plan([])
        self.assertEqual((p0["step"], p0["keep"], p0["n_moves"], p0["move"], info["steps"]), (0, 0, 0, None, 0))
        kl.record_adjustment(st, p0, objective())
        self.assertIsNone(plan([])[0])                                   # unchanged: nothing
        m1 = [mv(a, 5)]
        m2 = [mv(a, 5), dict(op="rotate", part=b, axis="x", deg=90)]
        m3 = [mv(a, 10), dict(op="rotate", part=b, axis="x", deg=90), dict(op="orient", part=a, R=np.eye(3).tolist())]
        for moves in (m1, m2, m3, m1):
            p, info = plan(moves)
            kl.record_adjustment(st, p, objective(jumps=4.0))
        self.assertEqual(info["steps"], 4)
        labs = st.labels("adjustment")
        self.assertEqual([(r["step"], r["keep"], r["n_moves"]) for r in labs], [(0, 0, 0), (1, 0, 1), (2, 1, 2),
                                                                               (3, 0, 3), (4, 0, 1)])
        self.assertEqual(labs[3]["add"], m3[:2])                         # the moves before the step's own move
        self.assertEqual(labs[3]["move"], m3[2])
        self.assertNotIn("move", labs[0])
        self.assertEqual(kl._trail_states(labs), [[], m1, m2, m3, m1])
        self.assertEqual(set(labs[1]["objective"]), {"J", "tiers", "terms_raw"})   # small: no compressed terms
        self.assertEqual(labs[1]["source"], "training")
        self.assertEqual(len(st.labels("orient_pair")), 0)              # other kinds never read them
        # the client's request number: an older request answered after a newer one is skipped
        self.assertIsNotNone(plan([mv(b, 3)], "rec-2", seq=5)[0])
        self.assertIsNone(plan([mv(b, 6)], "rec-2", seq=4)[0])
        self.assertIsNotNone(plan([mv(b, 9)], "rec-2", seq=6)[0])
        for bad in (dict(sid="../x"), dict(moves=[dict(op="jump", part=a)])):
            with self.assertRaises(ValueError):
                plan(bad.get("moves", m1), bad.get("sid", "rec-3"))
        with self.assertRaises(ValueError):                              # a session belongs to one job and editor
            kl.adjustment_plan(st, jid, "result", "rec-1", m2)
        # the app restarted: the session is found in the store, numbered on, compared with its last state
        kl._ADJ_SESS.clear()
        self.assertIsNone(plan(m1)[0])
        p, info = plan(m2)
        self.assertEqual((p["step"], p["keep"], info["steps"]), (5, 1, 5))
        # the caps: ADJ_CAP steps per session, ADJ_STORE_CAP per store
        with mock.patch.object(kl, "ADJ_CAP", 2):
            got = [plan([mv(a, k)], "rec-cap") for k in range(5)]
        self.assertEqual([p_ is not None for p_, _ in got], [True, True, True, False, False])
        self.assertTrue(got[-1][1]["capped"])
        with mock.patch.object(kl, "ADJ_STORE_CAP", kl._adj_count(st)):
            p, info = plan([mv(a, 1)], "rec-4")
        self.assertIsNone(p)
        self.assertTrue(info["capped"])

    def test_kept_undone_and_weights(self):
        """kept: the layout after the step beats the one before (x and offset x ADJ_W); taken back: the layout
        before beats the one after (x ADJ_UNDO_W); an undo itself (a layout seen before) gives no pair; a saved
        layout_edit stays a full-weight pair"""
        st, jid, (a, b, *_) = self.job_store("adj_pairs")
        ids = self.trail(st, jid, "pairs-1", [([], objective()), ([mv(a, 5)], objective(jumps=3.0, quality=2.5)),
                                              ([mv(a, 5), mv(b, -4)], objective(jumps=6.0, quality=2.5)),
                                              ([mv(a, 5)], objective(jumps=3.0, quality=2.5))])
        self.assertTrue(all(ids))
        self.assertEqual(self.judged(st, ids), ["", "kept", "undone", ""])
        rows = {r["label"]: r for r in kl._build_rows(st)[0] if r["kind"] == "adjust"}
        self.assertEqual(set(rows), {ids[1], ids[2]})
        x1 = dict(zip(kl.BUILD_TERMS, rows[ids[1]]["x"]))
        self.assertAlmostEqual(x1["jumps"], kl.ADJ_W * (5.0 - 3.0))           # after (3) beats before (5)
        self.assertAlmostEqual(rows[ids[1]]["o"], kl.ADJ_W * (2.0 - 2.5))      # the offset scaled with it
        x2 = dict(zip(kl.BUILD_TERMS, rows[ids[2]]["x"]))
        self.assertAlmostEqual(x2["jumps"], kl.ADJ_UNDO_W * (6.0 - 3.0))      # before (3) beats after (6)
        self.assertEqual((rows[ids[1]]["w"], rows[ids[2]]["w"], rows[ids[1]]["y"]), (kl.ADJ_W, kl.ADJ_UNDO_W, 1.0))
        self.assertEqual({r["group"] for r in rows.values()}, {jid})
        kl.label_layout_edit(st, jid, dict(layout(), objective=objective(jumps=5.0)),
                             dict(layout(10), objective=objective(jumps=3.0)), [mv(a, 5)], source="result")
        edit = [r for r in kl._build_rows(st)[0] if r["kind"] == "edit"][0]
        self.assertAlmostEqual(dict(zip(kl.BUILD_TERMS, edit["x"]))["jumps"], 5.0 - 3.0)   # full weight
        self.assertNotIn("w", edit)
        pairs = kl.dataset(st).rows("pairs")
        self.assertEqual(sorted(p["weight"] for p in pairs), [kl.ADJ_UNDO_W, kl.ADJ_W, 1.0])
        self.assertEqual({p["source"] for p in pairs}, {"adjustment", "layout_edit"})

    def test_reset_ends_a_segment(self):
        """moves before a reset are judged against the state just before it - not all taken back; one move back to
        none is an undo"""
        st, jid, (a, b, *_) = self.job_store("adj_reset")
        ids = self.trail(st, jid, "reset-1", [([], objective()), ([mv(a, 5)], objective(jumps=4.0)),
                                              ([mv(a, 5), mv(b, 3)], objective(jumps=3.5)), ([], objective()),
                                              ([mv(a, dx=7)], objective(jumps=4.5))])
        self.assertEqual(self.judged(st, ids), ["", "kept", "kept", "", "kept"])
        steps = kl._adjustments(st, st.labels())["steps"]
        self.assertEqual([steps[i]["reset"] for i in ids], [False, False, False, True, False])
        ids = self.trail(st, jid, "reset-2", [([], objective()), ([mv(a, 5)], objective(jumps=4.0)), ([], objective())])
        self.assertEqual(self.judged(st, ids), ["", "undone", ""])
        rows = kl.dataset(st).rows("adjustments")
        self.assertEqual([r["reset"] for r in rows].count(True), 1)

    def test_merged_moves_and_the_same_tier(self):
        """the editor merges a part's consecutive shifts into one move: a step that changes it is judged by where the
        part ends up (further on: kept; back to its start: taken back); a step into another J1 is judged but gives
        no build pair (the tier rule)"""
        st, jid, (a, *_) = self.job_store("adj_merge")
        ids = self.trail(st, jid, "merge-1", [([], objective()), ([mv(a, 5)], objective(jumps=4.0)),
                                              ([mv(a, 10)], objective(jumps=3.0))])
        self.assertEqual(self.judged(st, ids), ["", "kept", "kept"])
        ids = self.trail(st, jid, "merge-2", [([], objective()), ([mv(a, 5)], objective(jumps=4.0)), ([], objective())])
        self.assertEqual(self.judged(st, ids), ["", "undone", ""])
        ids = self.trail(st, jid, "tier-1", [([], objective()), ([mv(a, dx=3)], objective(J1=200.0, jumps=1.0))])
        steps = kl._adjustments(st, st.labels())["steps"]
        self.assertEqual((steps[ids[1]]["judged"], steps[ids[1]]["build"]), ("kept", False))

    def test_a_newer_saved_edit_is_the_final_state(self):
        """the newest saved layout_edit of the job and source, saved after the session's last step, is its final
        state (the packed layout saved again: the moves are taken back); an older one, or another source's, is not"""
        st, jid, (a, *_) = self.job_store("adj_saved")
        lay = dict(layout(), objective=objective())
        kl.label_layout_edit(st, jid, lay, lay, [], source="training")      # before the session: not newer
        ids = self.trail(st, jid, "saved-1", [([], objective()), ([mv(a, 5)], objective(jumps=4.0))])
        self.assertEqual(self.judged(st, ids), ["", "kept"])
        kl.label_layout_edit(st, jid, lay, lay, [], source="result")         # another editor
        self.assertEqual(self.judged(st, ids), ["", "kept"])
        kl.label_layout_edit(st, jid, lay, lay, [], source="training")      # the packed layout saved again
        self.assertEqual(self.judged(st, ids), ["", "undone"])
        kl.label_layout_edit(st, jid, lay, dict(layout(5), objective=objective()), [mv(a, 5)], source="training")
        self.assertEqual(self.judged(st, ids), ["", "kept"])

    def test_a_later_session_save_is_not_the_final_state(self):
        """a layout_edit saved from a later opening of the same job and editor (after another session recorded a step)
        is not an earlier session's final state - its own save is, also when a later session saved too"""
        st, jid, (a, b, *_) = self.job_store("adj_later")
        lay = dict(layout(), objective=objective())
        s1 = self.trail(st, jid, "later-1", [([], objective()), ([mv(a, 5)], objective(jumps=4.0))])
        s2 = self.trail(st, jid, "later-2", [([], objective()), ([mv(b, 3)], objective(jumps=4.5))])
        kl.label_layout_edit(st, jid, lay, dict(layout(), objective=objective(jumps=4.5)), [mv(b, 3)], source="training")
        self.assertEqual(self.judged(st, s1 + s2), ["", "kept", "", "kept"])    # s1 closed unsaved: its own last state
        # each session saved its own layout: each is judged against its own save
        s3 = self.trail(st, jid, "later-3", [([], objective()), ([mv(a, 7)], objective(jumps=4.0))])
        kl.label_layout_edit(st, jid, lay, dict(layout(7), objective=objective(jumps=4.0)), [mv(a, 7)], source="training")
        s4 = self.trail(st, jid, "later-4", [([], objective()), ([mv(b, 2)], objective(jumps=4.5))])
        kl.label_layout_edit(st, jid, lay, lay, [], source="training")              # s4 saved the packed layout
        self.assertEqual(self.judged(st, s3 + s4), ["", "kept", "", "undone"])

    def test_counted_resets(self):
        """the client counts its resets: the moves going back to none after an invalid layout in between (two undos)
        is no reset, a reset merged with the next move still is; a reset undone at the next step ends nothing; steps
        without the count keep the old rule"""
        st, jid, (a, b, *_) = self.job_store("adj_counted")
        rot = dict(op="rotate", part=a, axis="x", deg=90)
        # T (invalid, not recorded), a shift that frees it, then Ctrl+Z twice: back to none - taken back, no reset
        ids = self.trail(st, jid, "count-1", [([], objective(), 0), ([rot, mv(a, dx=30)], objective(jumps=7.0), 0),
                                              ([], objective(), 0)])
        self.assertEqual(self.judged(st, ids), ["", "undone", ""])
        rows = [r for r in kl._build_rows(st)[0] if r["kind"] == "adjust"]
        self.assertEqual([(r["label"], r["w"]) for r in rows], [(ids[1], kl.ADJ_UNDO_W)])
        self.assertAlmostEqual(dict(zip(kl.BUILD_TERMS, rows[0]["x"]))["jumps"], kl.ADJ_UNDO_W * (7.0 - 5.0))
        self.assertEqual([r["resets"] for r in st.labels("adjustment") if r["session"] == "count-1"], [0, 0, 0])
        # without the count the same trail reads as a reset (the old rule, for steps recorded without it)
        ids = self.trail(st, jid, "count-2", [([], objective()), ([rot, mv(a, dx=30)], objective(jumps=7.0)),
                                              ([], objective())])
        self.assertEqual(self.judged(st, ids), ["", "kept", ""])
        # a reset (count up), its request merged with the next move: a new segment
        ids = self.trail(st, jid, "count-3", [([], objective(), 0), ([mv(a, 5)], objective(jumps=4.0), 0),
                                              ([mv(a, 5), mv(b, 3)], objective(jumps=3.5), 0),
                                              ([mv(b, dx=4)], objective(jumps=4.5), 1)])
        steps = kl._adjustments(st, st.labels())["steps"]
        self.assertEqual([steps[i]["reset"] for i in ids], [False, False, False, True])
        self.assertEqual(self.judged(st, ids), ["", "kept", "kept", ""])
        # a reset undone before the next step was sent (the count up, all the moves still there): no reset
        ids = self.trail(st, jid, "count-4", [([], objective(), 0), ([mv(a, 5)], objective(jumps=4.0), 0),
                                              ([mv(a, 5), mv(b, 3)], objective(jumps=3.5), 1)])
        self.assertEqual(self.judged(st, ids), ["", "kept", "kept"])
        # reset, then Ctrl+Z: the reset is undone, the moves before it count once
        ids = self.trail(st, jid, "count-5", [([], objective(), 0), ([mv(a, 5)], objective(jumps=4.0), 0),
                                              ([mv(a, 5), mv(b, 3)], objective(jumps=3.5), 0), ([], objective(), 1),
                                              ([mv(a, 5), mv(b, 3)], objective(jumps=3.5), 1)])
        self.assertEqual(self.judged(st, ids), ["", "kept", "kept", "", ""])
        steps = kl._adjustments(st, st.labels())["steps"]
        self.assertFalse(any(steps[i]["reset"] for i in ids))
        self.assertEqual(sum(steps[i]["build"] for i in ids), 2)
        row = {r["label_id"]: r for r in kl.dataset(st).rows("adjustments")}[ids[3]]
        self.assertEqual((row["resets"], row["reset"]), (1, False))

    def test_the_same_layout_by_other_moves(self):
        """a layout is known by the parts' poses, not by the moves list: a turn and its opposite (or an orientation back
        to the packed one) is the layout seen before - taken back once, as Ctrl+Z on the turn"""
        st, jid, (a, *_) = self.job_store("adj_poses")
        r90, r270 = dict(op="rotate", part=a, axis="x", deg=90), dict(op="rotate", part=a, axis="x", deg=270)
        ids = self.trail(st, jid, "poses-1", [([], objective()), ([r90], objective(jumps=7.0)), ([r90, r270], objective())])
        undo = self.trail(st, jid, "poses-2", [([], objective()), ([r90], objective(jumps=7.0)), ([], objective())])
        self.assertEqual(self.judged(st, ids), self.judged(st, undo))
        self.assertEqual(self.judged(st, ids), ["", "undone", ""])
        rows = [r for r in kl._build_rows(st)[0] if r["kind"] == "adjust"]
        self.assertEqual(sorted(r["label"] for r in rows), sorted([ids[1], undo[1]]))
        R0 = np.asarray(kl._record_R0(st.job(jid))[a])
        back = dict(op="orient", part=a, R=R0.tolist())                         # 'back to the initial orientation'
        ids = self.trail(st, jid, "poses-3", [([], objective()), ([mv(a, 4)], objective(jumps=4.0)),
                                              ([mv(a, 4), r90], objective(jumps=7.0)),
                                              ([mv(a, 4), back], objective(jumps=4.0))])
        self.assertEqual(self.judged(st, ids), ["", "kept", "undone", ""])
        keys = kl._layout_keys(*(lambda labs: (labs, kl._trail_states(labs)))(
            [r for r in st.labels("adjustment") if r["session"] == "poses-3"]), kl._record_R0(st.job(jid)))
        self.assertEqual((keys[0], keys[1] == keys[3], keys[2] == keys[1]), (frozenset(), True, False))

    def test_step_zero_and_a_lost_step(self):
        """step 0 (the layout the editor opened with, maybe a saved edit's moves) stores its whole list and no move of
        its own; a step that was planned but not written (adjustment_lost) makes the next step store its whole list,
        so the trail - and the pairs of the steps before - are kept"""
        st, jid, (a, b, *_) = self.job_store("adj_lost")
        rot = dict(op="rotate", part=b, axis="x", deg=90)
        p0, _ = kl.adjustment_plan(st, jid, "result", "lost-0", [mv(a, 5), rot])
        self.assertEqual((p0["step"], p0["keep"], p0["add"], p0["move"]), (0, 0, [mv(a, 5), rot], None))
        kl.record_adjustment(st, p0, objective())
        lab = st.labels("adjustment")[-1]
        self.assertEqual((lab["add"], "move" in lab), ([mv(a, 5), rot], False))
        self.assertEqual(kl._trail_states([lab]), [[mv(a, 5), rot]])
        row = {r["label_id"]: r for r in kl.dataset(st).rows("adjustments")}[lab["id"]]
        self.assertEqual((row["op"], row["turned"]), ("", False))
        # step 2 planned, never written (the app's worker failed): step 3 stores its whole list
        plan = lambda moves: kl.adjustment_plan(st, jid, "training", "lost-1", moves)[0]
        kl.record_adjustment(st, plan([]), objective())
        kl.record_adjustment(st, plan([mv(a, 5)]), objective(jumps=4.0))
        lost = plan([mv(a, 5), mv(b, 3)])
        kl.adjustment_lost(st, "lost-1")
        p3 = plan([mv(a, 5), mv(b, 3), mv(a, dx=2)])
        self.assertEqual((lost["step"], p3["step"], p3["keep"], p3["move"]), (2, 3, 0, None))
        ids = [kl.record_adjustment(st, p3, objective(jumps=3.0))]
        labs = [r for r in st.labels("adjustment") if r["session"] == "lost-1"]
        self.assertEqual(kl._trail_states(labs)[-1], [mv(a, 5), mv(b, 3), mv(a, dx=2)])
        self.assertEqual(self.judged(st, [labs[1]["id"]] + ids), ["kept", ""])     # step 1 still teaches
        p4 = plan([mv(a, 5), mv(b, 3), mv(a, dx=2), mv(b, dx=-1)])
        self.assertEqual((p4["keep"], p4["move"]), (3, mv(b, dx=-1)))              # a difference again

    def test_leverage_cap_from_full_weight_rows(self):
        """many small adjustment pairs do not lower the leverage cap of the rated builds, runs and saved edits: the
        cap is taken from the full-weight rows (and still applied to every row)"""
        st = self.fresh("adj_lev")
        f = st.root / "labels.jsonl"
        f.write_text("".join(line + "\n" for line in f.read_text().splitlines() if '"kind":"adjustment"' not in line))
        jid = self.job_ids(st)[0]
        rec = st.job(jid)
        a = f"{rec['parts'][0]['name']}_{rec['parts'][0]['copies'][0]['copy']}"
        t = dict(rec["build"]["terms"])
        ob = lambda t: dict(J=sum(t.values()), terms_raw=dict(t), tiers=dict(J0=0.0, J1=0.0, soft_cap=150.0))
        states = [([], ob(t))]
        for k in range(1, 121):                                  # 120 kept 1 mm nudges, each a little better
            t = dict(t, height=t["height"] - 0.01)
            states.append(([mv(a, k)], ob(t)))
        self.trail(st, jid, "lev-1", states)
        data = kl.TrainingData.from_store(st)
        rows = data.rows["build"]
        X, y, o = data.arrays("build")
        full = kl._full_weight(rows)
        self.assertEqual(int((~full).sum()), sum(1 for r in rows if r["kind"] == "adjust"))
        self.assertGreater(int((~full).sum()), 100)
        Xs, _ = kl._leverage(X, o, ref=full)
        np.testing.assert_allclose(Xs[full], X[full])            # no rated build / run / edit scaled down
        Xa, _ = kl._leverage(X, o)                                # (the quantile over all rows would)
        self.assertLess(float((np.abs(Xa[full]).max(1) / np.abs(X[full]).max(1)).min()), 0.5)
        X2 = np.vstack([X, 1000 * X[:1]])                         # an outlier is still capped
        self.assertLess(float(np.abs(kl._leverage(X2, np.append(o, 0.0), ref=np.append(full, True))[0][-1]).max()),
                        float(np.abs(X2[-1]).max()) / 10)
        with mock.patch.object(kl, "_leverage", wraps=kl._leverage) as lev:     # the model passes the mask
            kl.BradleyTerryModel().fit(data.only("build"))
        np.testing.assert_array_equal(lev.call_args.kwargs["ref"], full)

    def test_one_session_counts_once_and_stays_together_in_cv(self):
        """one editor session is one unit towards MIN_BUILDS however many steps it has, and cross-validation never
        splits its pairs into training and test folds (with nothing else to test against: no agreement_cv)"""
        st, jid, (a, *_) = self.job_store("adj_one")
        states = [([], objective())] + [([mv(a, k)], objective(jumps=5.0 - 0.05 * k, height=40.0 + 0.02 * k))
                                        for k in range(1, 41)]
        self.trail(st, jid, "one-1", states)
        s = st.stats()
        self.assertEqual((s["pairs_adjust"], s["adjust_units"], s["build_units"]), (40, 1, 1))
        self.assertIsNone(kl.train(st, log=lambda x: None))      # one session does not train the build weights
        ev = kl.evaluate(st)["build"]
        self.assertEqual((ev["n"], ev["agreement_cv"], ev["by_source"]["adjustment"]["agreement_cv"]), (40, None, None))
        # with other pairs: those by pair, the session's together in one fold
        data = kl.TrainingData.from_store(st)
        extra = [dict(r, kind="flag", job=f"r{i}", job_b=f"r{i}", group=f"r{i}", label=f"x{i}", w=None)
                 for i, r in enumerate(data.rows["build"][:3])]
        for r in extra:
            r.pop("w")
        mixed = kl.TrainingData(dict(build=data.rows["build"] + extra), st, data.counts)
        folds = []
        orig = kl.TrainingData.take
        with mock.patch.object(kl.TrainingData, "take", autospec=True,
                               side_effect=lambda self_, kind, idx: folds.append(set(idx)) or orig(self_, kind, idx)):
            ev = kl.evaluate(model="rulebook", data=mixed)["build"]
        self.assertEqual((ev["grouped_by"], ev["groups"]), ("pair", 4))
        adj = set(range(40))
        self.assertTrue(all(adj <= tr or not (adj & tr) for tr in folds))   # never split between train and test
        self.assertIsNotNone(ev["agreement_cv"])

    def test_turns_are_rated_and_become_orientation_pairs(self):
        """a step that turns a part beyond a Z spin keeps both orientations rated as an orient_edit label rates them;
        kept, it is an orientation pair 'to beats from' at ADJ_W, taken back 'from beats to' at ADJ_UNDO_W"""
        st = kl.Store(self.tmp / "adj_turn")
        if st.root.exists():
            shutil.rmtree(st.root)
        st.ensure()
        jid = TestOrientEdit.record(self, st)
        Rx = TestOrientEdit.rx(90.0)
        turn = kl.adjustment_turn(st, jid, "plate", np.eye(3), Rx, copy=1)
        lab = kl.label_orient_edit(st, jid, "plate", np.eye(3), Rx, "to", copy=1, source="training", full=True)
        self.assertEqual((turn["terms_from"], turn["terms_to"], turn["copy"], turn["mesh"]),
                         (lab["terms_from"], lab["terms_to"], 1, lab["mesh"]))
        self.assertTrue(turn["learnable"])
        with self.assertRaises(ValueError):
            kl.adjustment_turn(st, jid, "nope", np.eye(3), Rx)
        st._p("labels.jsonl").unlink()                                       # only the trails
        rot = dict(op="rotate", part="plate_1", axis="x", deg=90)
        kept = self.trail(st, jid, "turn-1", [([], objective()), ([rot], objective(quality=1.0))], turns={1: turn})
        undone = self.trail(st, jid, "turn-2", [([], objective()), ([rot], objective(quality=1.0)), ([], objective())],
                            turns={1: turn})
        self.assertEqual(self.judged(st, kept + undone), ["", "kept", "", "undone", ""])
        stored = [r for r in st.labels("adjustment") if r["id"] == kept[1]][0]
        self.assertEqual(stored["turn"]["terms_to"], turn["terms_to"])
        rows = {r["label"]: r for r in kl._orient_rows(st) if r["kind"] == "adjust_turn"}
        self.assertEqual(set(rows), {kept[1], undone[1]})
        w = st.job(jid)["parts"][0]["weights"]
        x, o = kl._pair_x(w, turn["terms_to"], turn["terms_from"])
        np.testing.assert_allclose(rows[kept[1]]["x"], kl.ADJ_W * x)
        np.testing.assert_allclose(rows[undone[1]]["x"], kl.ADJ_UNDO_W * x)
        self.assertEqual((rows[kept[1]]["y"], rows[undone[1]]["y"]), (1.0, 0.0))
        self.assertEqual(rows[kept[1]]["group"], turn["mesh"])
        s = st.stats()
        self.assertEqual((s["pairs_adjust_turn"], s["pairs_train"]), (2, 2))
        row = {r["label_id"]: r for r in kl.dataset(st).rows("adjustments")}[kept[1]]
        self.assertEqual((row["turned"], row["turn_part"], row["turn_pair"], row["op"], row["axis"]),
                         (True, "plate", True, "rotate", "x"))

    def test_counts_status_and_training(self):
        st = self.fresh("adj_counts")
        s = st.stats()
        n = len([r for r in st.labels("adjustment") if r["step"] >= 1])
        self.assertEqual((s["adjustments"], s["adjustment_sessions"]), (n, 5))
        self.assertEqual(s["adjustment_pairs"], s["pairs_adjust"] + s["pairs_adjust_turn"])
        self.assertGreater(s["pairs_adjust"], 0)
        self.assertGreater(s["pairs_adjust_turn"], 0)
        self.assertEqual(s["build_units"], s["rated_builds"] + s["rated_runs"] + s["pairs_edit"] + s["adjust_units"])
        self.assertEqual(s["adjust_units"], len({r["session"] for r in st.labels("adjustment")
                                                 if kl._adjustments(st, st.labels())["steps"][r["id"]]["build"]}))
        self.assertEqual(s["labels"]["adjustment"], len(st.labels("adjustment")))
        data = kl.TrainingData.from_store(st)
        self.assertEqual(data.sources("build").count("adjust"), s["pairs_adjust"])
        self.assertEqual(data.sources("orient").count("adjust_turn"), s["pairs_adjust_turn"])
        m = kl.train(st, log=lambda x: None)
        self.assertEqual((m["data"]["adjustments"], m["data"]["adjust_pairs"], m["data"]["adjust_turn_pairs"]),
                         (n, s["pairs_adjust"], s["pairs_adjust_turn"]))
        self.assertIn("adjustment", m["metrics"]["build"]["by_source"])
        # the training counts every session with an adjustment pair as one unit for the build model (MIN_BUILDS)
        only, jid, (a, *_) = self.job_store("adj_units")
        for k in range(kl.MIN_BUILDS):
            self.trail(only, jid, f"units-{k}", [([], objective()), ([mv(a, k + 1)], objective(jumps=4.0 - 0.1 * k))])
        self.assertEqual(only.stats()["build_units"], kl.MIN_BUILDS)
        m = kl.train(only, log=lambda x: None)
        self.assertIsNotNone(m)
        self.assertIn("jumps", m["build"])

    def test_old_stores_train_exactly_as_before(self):
        """a store without trails (the demo store without its adjustment steps - the steps come from a random stream
        of their own) trains to the numbers knapsack 6.1's code trained it to"""
        st = self.fresh("adj_old")
        f = st.root / "labels.jsonl"
        f.write_text("".join(line + "\n" for line in f.read_text().splitlines() if '"kind":"adjustment"' not in line))
        adj = kl._adjustments(st, st.labels())
        self.assertEqual((adj["build"], adj["orient"], adj["counts"]["sessions"]), ([], [], 0))
        m = kl.train(st, log=lambda x: None)
        self.assertEqual(m["orient"], dict(bleed=1.032, first=1.058, height=1.066, last=1.044, stair=1.091, top=0.962,
                                           warp=0.871, xsec=0.928))
        self.assertEqual(m["build"], dict(center=1.0, height=0.98, homog=0.999, jumps=1.02, low=1.002))
        self.assertEqual((m["metrics"]["orient"]["n"], m["metrics"]["build"]["n"]), (76, 18))
        self.assertAlmostEqual(m["metrics"]["orient"]["agreement_cv"], 0.8421052631578947)
        s = st.stats()
        self.assertEqual((s["adjustments"], s["adjustment_pairs"], s["build_units"]), (0, 0, 17))   # as 6.1 counted

    def test_export_merge_share_and_checks(self):
        """the trails go with an export zip and a merge (by id, with provenance), never with a shared submission;
        the collector checks every field"""
        import knapsack_collect as kc
        import knapsack_share as ks
        st = self.fresh("adj_exp")
        z = kl.export_zip(st, self.tmp / "adj_exp.zip")
        c = self.tmp / "adj_central"
        if c.exists():
            shutil.rmtree(c)
        rep = kl.merge_stores(c, z, install="ad" * 16, log=None)[0]
        self.assertEqual(rep["problems"], [])
        central = kl.Store(c)
        self.assertEqual(sorted(r["id"] for r in central.labels("adjustment")),
                         sorted(r["id"] for r in st.labels("adjustment")))
        self.assertTrue(all(r.get("install") for r in central.labels("adjustment")))     # provenance per record
        a, b = kl._adjustments(st, st.labels()), kl._adjustments(central, central.labels())
        self.assertEqual(a["counts"], b["counts"])
        self.assertEqual(sorted(r["label"] for r in a["build"] + a["orient"]),
                         sorted(r["label"] for r in b["build"] + b["orient"]))
        self.assertEqual(sum(r["labels_new"] for r in kl.merge_stores(c, z, log=None)), 0)   # merged once
        lab = next(r for r in st.labels("adjustment") if r.get("turn"))
        kc.check_label(lab)
        kc.check_label(dict(lab, resets=3))                              # the editor's reset count
        for k, v in (("session", "../x"), ("step", -1), ("keep", "1"), ("source", "label"), ("add", [dict(op="x")]),
                     ("resets", -1), ("resets", True),
                     ("move", dict(op="move", part="a_1", d=[1, 2])), ("objective", dict(J="x")),
                     ("turn", dict(lab["turn"], R_to=[[1, 0], [0, 1]]))):
            with self.assertRaises(kc.Bad, msg=k):
                kc.check_label(dict(lab, **{k: v}))
        # a turn about a part the job does not have is not merged
        bad = dict(lab, id="adjbad000001", turn=dict(lab["turn"], part="nope"))
        with open(st.root / "labels.jsonl", "a") as fh:
            fh.write(json.dumps(bad) + "\n")
        rep = kl.merge_stores(c, st, install="ad" * 16, log=None)[0]
        self.assertEqual(rep["labels_bad_part"], 1)
        # sharing: never sent, also not as a job of its own
        sh = self.tmp / "adj_share"
        if sh.exists():
            shutil.rmtree(sh)
        shutil.copytree(st.root, sh)
        m = ks.build_submission(sh, all_unsent=True, consent=True)
        sent = set(m["labels"])
        self.assertTrue(sent)
        self.assertFalse(sent & {r["id"] for r in kl.Store(sh).labels("adjustment")})
        (sh / "labels.jsonl").write_text("".join(json.dumps(r) + "\n" for r in kl.Store(sh).labels("adjustment")))
        shutil.rmtree(sh / "outbox")
        shutil.rmtree(sh / "sent", ignore_errors=True)
        with self.assertRaises(ks.ShareError):                           # only adjustments: nothing to send
            ks.build_submission(sh, all_unsent=True, consent=True)

    def test_table(self):
        ds = kl.dataset(self.demo)
        rows = ds.rows("adjustments")
        labs = self.demo.labels("adjustment")
        self.assertEqual(len(rows), len(labs))
        self.assertTrue({"kept", "undone"} <= {r["judged"] for r in rows})
        self.assertEqual(sum(r["build_pair"] for r in rows), self.demo.stats()["pairs_adjust"])
        self.assertEqual(sum(j["n_adjustments"] for j in ds.rows("jobs")), len(labs))
        self.assertEqual(sum(j["n_labels"] for j in ds.rows("jobs")), len(self.demo.labels()) - len(labs))
        first = next(r for r in rows if r["step"] == 0)
        self.assertEqual((first["op"], first["judged"], first["n_moves"]), ("", "", 0))
        self.assertIsNotNone(first["term_jumps"])


class TestMisc(Base):
    def test_demo_store_refuses_other_data(self):
        st = self.fresh("notdemo")
        (st.root / "DEMO").unlink()
        with self.assertRaises(ValueError):
            kl.demo_store(st.root, overwrite=True)
        d = kl.demo_store(self.tmp / "demo2", jobs=4)
        kl.demo_store(d.root, jobs=4, overwrite=True)                    # an earlier demo store may be replaced
        with self.assertRaises(ValueError):
            kl.demo_store(d.root, jobs=4)

    def test_next_pairs_parts_take_turns(self):
        """the labelling queue goes round the parts (knapsack 6.1): the first pairs show as many different parts as there
        are, and a part comes back only after every other part with pairs left (one part with many near-equal
        orientations used to fill the queue)"""
        st = self.fresh("turns")
        pairs = kl.next_pairs(st, 10_000, seed=0)
        meshes = [p["mesh"] for p in pairs]
        parts = len(set(meshes))
        self.assertGreater(parts, 2)
        self.assertEqual(len(set(meshes[:parts])), parts)
        left = {m: meshes.count(m) for m in set(meshes)}
        for i, m in enumerate(meshes):
            # every part seen again before m returns: no repeat while another part still has pairs waiting
            if i and m == meshes[i - 1]:
                self.assertEqual([k for k, v in left.items() if v and k != m], [], i)
            left[m] -= 1
        self.assertEqual([p["mesh"] for p in kl.next_pairs(st, 5, seed=0)], meshes[:5])

    def test_next_pairs_prefers_flagged_orientation(self):
        """the pairs of a run flagged for a bad orientation move up the labelling queue; other reasons change nothing"""
        st = self.fresh("np")
        flagged = {r["job"] for r in st.labels("run_flag") if "orientation" in (r.get("reasons") or [])}
        before = kl.next_pairs(st, 10_000, seed=0)
        self.assertGreater(len(before), 10)
        rank = lambda pairs, j: min(i for i, p in enumerate(pairs) if p["job"] == j)
        jid = next(p["job"] for p in reversed(before) if p["job"] not in flagged)     # a late, unflagged job
        kl.flag_run(st, jid, rating=2, reasons=["density"])
        self.assertEqual([(p["job"], p["ia"], p["ib"]) for p in kl.next_pairs(st, 10_000, seed=0)],
                         [(p["job"], p["ia"], p["ib"]) for p in before])
        kl.flag_run(st, jid, reasons=["orientation"])
        after = kl.next_pairs(st, 10_000, seed=0)
        self.assertEqual(len(after), len(before))
        self.assertLess(rank(after, jid), rank(before, jid))

    def test_cli(self):
        import contextlib
        import io
        for argv in (["--dir", str(self.demo.root), "tables"], ["tables", "--dir", str(self.demo.root)]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(kl.main(argv), 0)
            self.assertEqual(json.loads(buf.getvalue())["jobs"], 14)
        st = self.fresh("cli")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            kl.main(["flag", self.job_ids(st)[0], "--rating", "2", "--reason", "thermal", "--dir", str(st.root)])
            kl.main(["share", "status", "--dir", str(st.root)])
            rc = kl.main(["share", "send", "--dir", str(st.root)])       # no --yes: nothing sent
        self.assertEqual(rc, 2)
        self.assertIn("nothing sent", buf.getvalue())
        self.assertFalse((st.root / "outbox").exists())


if __name__ == "__main__":
    unittest.main()
