"""end-to-end test of the learning data platform with the real engine: two simulated installs pack their own parts
(learning data logged), label orientation pairs (a simulated user with a hidden preference), rate / flag their runs
and one layout edit, and share them - with consent - through knapsack_share to a local collection server
(knapsack_collect, on a free port). The server merges them into one central store; a model is trained there with the
default plugin, evaluated and documented by its model card; the engine packs with it (Settings.use_learned 'on' with
the central store, and after an install imported and activated the model). About 30 s on one core.

    python -m unittest discover -s test -p "test_learn_e2e.py"
"""
import json
import math
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_collect as kc  # noqa: E402
import knapsack_core as pc  # noqa: E402
import knapsack_learn as kl  # noqa: E402
import knapsack_share as ks  # noqa: E402

TOKEN = "e2e-token-" + "z" * 30
TRUTH = dict(stair=2.5, top=0.6)        # the simulated users' hidden preference over the rule book
FAST = dict(attempts=1, workers=1, orient_level="fast", optimizer_evals=20, optimizer_time=8, cs_time=1, compact_time=1,
            run_time="quick")


def pack(store, files, box, use_learned="off", **kw):
    """a real packing job of (file, qty) into the install's learning store; (summary, placed, unplaced, log)"""
    ts = []
    for f, q in files:
        ts += pc.load_file(REPO / "test" / f, q)
    s = pc.Settings.from_dict(dict(FAST, box=box, learn_dir=str(store.root), use_learned=use_learned, **kw))
    out = Path(store.root).parent / f"out_{len(list(Path(store.root).parent.glob('out_*')))}"
    lines = []
    summary, placed, unplaced = pc.pack(ts, s, out / "build", preview=False, formats=(), log=lines.append)
    return summary, placed, unplaced, lines, s


def truth_pen(w, terms):
    return sum(float(w.get(k, 0.0)) * TRUTH.get(k, 1.0) * float(terms.get(k, 0.0)) for k in kl.ORIENT_TERMS) + \
        3.0 * sum(float(terms.get(k, 0.0)) for k in kl.L1_TERMS)


def label_pairs(store, n, seed):
    """the simulated user labels n pairs of next_pairs: the orientation with the lower hidden-truth penalty wins"""
    done = 0
    for p in kl.next_pairs(store, n, seed=seed):
        rec = store.job(p["job"])
        w = next(q for q in rec["parts"] if q["key"] == p["part"])["weights"]
        a, b = truth_pen(w, p["terms_a"]), truth_pen(w, p["terms_b"])
        if abs(a - b) < 1e-6:
            continue
        kl.label_pair(store, p, "a" if a < b else "b")
        done += 1
    return done


def layout_of(summary):
    rows = [r for r in summary.get("parts") or [] if r.get("placed")]
    return [dict(name=r["part"], template=r["source"], **{k: r[k] for k in kl.EDIT_KEYS}) for r in rows]


class TestJobIds(unittest.TestCase):
    def test_ids_differ_in_the_same_second(self):
        """two installs that log the same parts in the same second (the example job) get different job ids: the server
        keeps the first record of an id and files the second install's labels as foreign"""
        tmp = Path(tempfile.mkdtemp(prefix="kl_ids_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        t = pc.load_file(REPO / "test" / "F_clamp_ring.stl", 1)[0]
        s = pc.Settings.from_dict(dict(box=[220, 180, 140], orient_level="fast", learn_log=False))
        kl.pr.reclassify(t, s)
        pc.Packer(s).orientations(t)
        clock = lambda fmt, *a: "20261019-120000" if "%d-" in fmt else "2026-10-19T12:00:00"
        with mock.patch.object(kl.time, "strftime", clock):
            ids = [kl.job_record({"settings": {}}, [], [t], s, kl.Store(tmp / f"i{k}"), name="parts")["id"]
                   for k in range(3)]
        self.assertTrue(all(i.startswith("20261019-120000-") and kc.ID_RE.fullmatch(i) for i in ids), ids)
        self.assertEqual(len(set(ids)), 3, ids)


class TestRuleBookRecord(unittest.TestCase):
    def test_record_of_a_job_packed_with_a_model(self):
        """a job packed with learned orientation multipliers logs the rule book's build terms: the quality term of
        the record is the sum of part quality x the rule-book penalty of every placed copy (what its candidates
        store), not the penalty the packer used with the model - a model is never trained on its own output"""
        tmp = Path(tempfile.mkdtemp(prefix="kl_rb_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        st = kl.Store(tmp / "learning").ensure()
        st.save_model(dict(rulebook="5.0", bounds=list(kl.BOUNDS), orient={k: 2.0 for k in kl.ORIENT_TERMS}, build={}))
        st.set_active(True)
        summary, placed, unplaced, lines, s = pack(st, [("F_clamp_ring.stl", 2)], [220, 180, 140], use_learned="auto")
        self.assertEqual(summary["learned"]["orient"]["stair"], 2.0)
        rec = st.job(summary["learning_job"])
        part = rec["parts"][0]
        pen = {c["i"]: c["pen"] for c in part["candidates"]}
        q = kl.pr.part_quality(placed[0].template, s)
        rb = sum(q * pen[c["i"]] for c in part["copies"])
        used = sum(q * float(p.template.penalty[p.orient_index]) for p in placed)
        self.assertGreater(used, rb + 0.1)                           # the model doubled the penalties
        b = rec["build"]
        self.assertEqual((len(placed), b["tiers"]["J1"]), (2, 0.0))  # no relaxed copy: quality is q x pen only
        self.assertAlmostEqual(float(b["terms"]["quality"]), rb, places=3)
        self.assertAlmostEqual(float(summary["objective"]["terms_raw"]["quality"]), rb, places=3)
        r = sum(b["terms"].values()) - b["tiers"]["J0"] - b["tiers"]["J1"]
        self.assertAlmostEqual(b["J"], b["tiers"]["J0"] + b["tiers"]["J1"] + 150 * r / (150 + r), places=3)
        self.assertEqual(summary["objective"]["tiers"]["J1_raw"], 0.0)
        # the layout editor reports the same rule-book terms (a layout_edit label keeps them)
        import knapsack_edit as ke
        tl = list({id(p.template): p.template for p in placed}.values())
        ob = ke.EditLayout(placed, unplaced, tl, s, summary=summary).summary([])["objective"]
        self.assertAlmostEqual(float(ob["terms_raw"]["quality"]), rb, places=3)
        self.assertEqual(ob["tiers"]["J1_raw"], 0.0)
        self.assertAlmostEqual(kl._objective(ob)["tiers"]["J1_raw"], 0.0)


    def test_rulebook_penalties(self):
        """pen - sum_k w_k (1 - 1/m_k) term_k, and the lock moves with the best penalty"""
        import types
        t = types.SimpleNamespace(penalty=[1.0, 2.0, 0.3], terms=[dict(stair=0.5), dict(stair=1.0, top=0.5), None],
                                  pen_lock=1.0 + 0.2)
        ctx = types.SimpleNamespace(part=lambda t_: dict(prio=dict(stair=2.0, top=1.0)))   # rule book 1.0 x m 2.0
        pen, lock = pc.rulebook_penalties(t, ctx, dict(stair=2.0, top=1.0, faces=2.0))
        self.assertEqual([round(x, 6) for x in pen], [0.5, 1.0, 0.3])            # a fixed orientation: no terms
        self.assertAlmostEqual(lock, 1.2 - 0.3 + 0.3)
        t.penalty, t.terms = [1.0, 2.0], t.terms[:2]
        pen, lock = pc.rulebook_penalties(t, ctx, dict(stair=2.0))
        self.assertAlmostEqual(lock, 1.2 - 1.0 + 0.5)


class TestEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kl_e2e_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {k: v for k, v in os.environ.items() if k not in ("KNAPSACK_SHARE_URL", "KNAPSACK_SHARE_TOKEN",
                                                                 "KNAPSACK_LEARN_DIR")}
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(ks, "PROGRAM_FILE", self.tmp / "none" / "knapsack_share.json")
        p.start()
        self.addCleanup(p.stop)

    def test_two_installs_to_engine(self):
        central = self.tmp / "central"
        log = []
        srv = kc.make_server(central, TOKEN, port=0, log=log.append)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_address[1]}"

        installs = {}
        plan = dict(
            a=dict(files=[("F_clamp_ring.stl", 2), ("F_upper.stl", 1)], box=[220, 180, 140], quality=0.5,
                   label_parts=["F_upper.stl"], rating=2, reasons=["orientation", "density"],
                   comment="the upper sits badly"),
            b=dict(files=[("F_clamp_ring.stl", 2)], box=[220, 180, 140], quality=0.8, label_parts=["F_lid_stem.stl"],
                   rating=4, reasons=[], comment=""))
        for name, p in plan.items():
            st = kl.Store(self.tmp / name / "learning")
            ks.set_config(st.root, url, TOKEN)                       # the share_url / share_token setting
            summary, placed, unplaced, _, s = pack(st, p["files"], p["box"], quality=p["quality"])
            jid = summary["learning_job"]
            self.assertIsNotNone(st.job(jid), "the packing job is logged as learning data")
            self.assertEqual(len(st.job(jid)["parts"]), len(p["files"]))
            if p["label_parts"]:                                     # 'Label the current parts' of the Learning view
                ts = [t for f in p["label_parts"] for t in pc.load_file(REPO / "test" / f, 1)]
                kl.log_parts(ts, s, name="parts", store=st)
            self.assertGreaterEqual(label_pairs(st, 16, seed=len(name)), 12)
            # the Result step: Rate / flag this run (stored at once), with consent shared
            kl.flag_run(st, jid, rating=p["rating"], reasons=p["reasons"], comment=p["comment"])
            if name == "b":                                          # a layout edit of the Result step
                summary["parts"] = pc.report_rows(placed, unplaced, s)
                orig = dict(parts=layout_of(summary), objective=summary["objective"])
                ed = json.loads(json.dumps(orig))
                ed["parts"][0]["tz"] += 2.0
                ed["objective"]["terms_raw"]["jumps"] = 0.5 * float(ed["objective"]["terms_raw"].get("jumps", 0.0))
                kl.label_layout_edit(st, jid, orig, ed, [dict(copy=ed["parts"][0]["name"], axis="z", mm=2.0)],
                                     note="smoother start")
            self.assertEqual(ks.share_jobs(st.root, [jid], consent=False)["state"], "error")   # never without consent
            r = ks.share_jobs(st.root, all_unsent=True, consent=True,
                              app=dict(knapsack=pc.__version__, rulebook=kl.pr.RULEBOOK_VERSION))
            self.assertEqual(r["state"], "sent", r)
            installs[name] = (st, jid, ks.install_id(st.root))

        # the central store: both installs, parts deduplicated by content, every job and label once
        cs = kc.status(central)
        sa, sb = installs["a"][0], installs["b"][0]
        self.assertEqual(cs["installs"], 2)
        self.assertEqual(cs["jobs"], sa.n_jobs() + sb.n_jobs())
        self.assertEqual(cs["labels"], len(sa.labels()) + len(sb.labels()))
        meshes = {f.name for st in (sa, sb) for f in st.root.joinpath("parts").glob("*.stl")}
        self.assertEqual(cs["parts"], len(meshes))                   # the clamp ring of both installs: stored once
        self.assertLess(cs["parts"], sum(len(list(st.root.joinpath("parts").glob("*.stl"))) for st in (sa, sb)))
        self.assertEqual(cs["submissions"], 2)
        self.assertEqual(cs["labels_by_kind"].get("run_flag"), 2)
        self.assertEqual(cs["labels_by_kind"].get("layout_edit"), 1)
        cst = kl.Store(central)
        for name, (st, jid, iid) in installs.items():
            self.assertEqual(cst.job(jid)["install"], iid)           # provenance: the random install id
        self.assertFalse(any("127.0.0.1" in line for line in log))
        # nothing new: a second share sends nothing
        self.assertEqual(ks.share_jobs(sa.root, all_unsent=True, consent=True)["state"], "nothing")

        # the data scientist's view of the merged store
        ds = kl.dataset(cst)
        n = ds.counts()
        self.assertEqual(n["jobs"], cs["jobs"])
        self.assertEqual(n["flags"], 2)
        self.assertEqual({r["install"] for r in ds.rows("jobs")}, {i[2] for i in installs.values()})
        flags = {r["job_id"]: r for r in ds.rows("flags")}
        self.assertTrue(flags[installs["a"][1]]["reason_orientation"])
        self.assertEqual(n["edits"], 1)

        # train on the central store (default plugin), evaluate, model card
        m = kl.train(cst, log=lambda s_: None)
        self.assertIsNotNone(m, "enough labels for a model")
        self.assertEqual(m["plugin"]["name"], "bradley_terry")
        self.assertTrue(m["orient"])
        self.assertTrue(all(kl.BOUNDS[0] <= v <= kl.BOUNDS[1] for v in m["orient"].values()))
        if "stair" in m["orient"]:                                   # the users dislike stair-stepping more
            self.assertGreaterEqual(m["orient"]["stair"], 1.0)
        card = cst.card(m["version"])
        self.assertEqual(card["data"]["installs"], 2)
        self.assertIn("evaluation", card)
        ev = m["evaluation"]["orient"]
        self.assertGreaterEqual(ev["n"], kl.MIN_PAIRS)

        # the engine reads the model: packing with the central store's newest model ...
        summary, placed, _, lines, _ = pack(cst, [("F_clamp_ring.stl", 1)], [220, 180, 140], use_learned="on",
                                            learn_log=False)
        self.assertEqual(summary["learned"]["version"], m["version"])
        self.assertEqual(summary["learned"]["orient"], m["orient"])
        self.assertTrue(any(f"learned weight multipliers v{m['version']} in use" in x for x in lines))
        self.assertEqual(summary["placed"], 1)
        # ... and on an install that imported and activated it (Settings.use_learned 'auto')
        imp = kl.import_model(sa, central / "model.json")
        sa.set_active(True)
        lw = kl.learned_weights(pc.Settings.from_dict(dict(learn_dir=str(sa.root), use_learned="auto")))
        self.assertEqual((lw["version"], lw["orient"], lw["build"]), (imp["version"], m["orient"], m["build"]))
        self.assertTrue(all(math.isfinite(v) for v in lw["orient"].values()))


if __name__ == "__main__":
    unittest.main()
