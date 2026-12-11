"""knapsack 7, the research of 2026-12-10 (USER 2026-12-10: "go with the research. Implement the research"):
the changes of the research comparison, each behind a module switch, on small synthetic jobs.

  * measurement (research item 1, "measure before changing anything"): bench_seeds.py - several seeds and variants,
    one subprocess per run, median / spread and paired differences, in the packing mode of knapsack 7 (every part
    upright in a rotation fixed per job, the settings knapsack 7 fixes) - and the optimizer's provenance (summary
    optimizer.provenance: the replica-swap acceptance per temperature pair; which chain, temperature, round, move and
    strategy gene found the winner, or the start layout kept; knapsack_optimizer.PROVENANCE), named in the PDF report

  * the coarse / full-resolution gap of the optimizer (research item 10): the search's best decoded at full
    resolution every few rounds (OPT_EXACT_PEEK), a diverse finish set (OPT_DIVERSE_FINISH), the coarse pose of a
    copy the full-resolution decode would lose, checked exactly (OPT_COARSE_POSE, Packer.run hints), temperatures from
    the swap statistics (OPT_ADAPTIVE_LADDER)

The packed jobs are in the packing mode of knapsack 7 (knapsack_v7.coerce_rules, pin_settings): every part upright in
the operator's rotation, turned about Z only - the orientation gene spans the part's poses in the order of
knapsack_rules.v7_turns / v7_order, and no switch may take a copy out of them (V7ModeTest).

    python -m unittest discover -s test -p "test_research_search.py"
"""
import json
import shutil
import types
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from scipy.spatial.transform import Rotation

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_optimizer as po  # noqa: E402
import knapsack_report as kr  # noqa: E402
import knapsack_rules as pr  # noqa: E402
import knapsack_v7 as v7  # noqa: E402
import bench_seeds as bs  # noqa: E402

PDFTOTEXT = shutil.which("pdftotext")


def _rot(seq, *deg):
    return Rotation.from_euler(seq, deg, degrees=True).as_matrix()


def _small_job():
    """6 grouped discs tilted by 60 deg and 6 blocks tilted by 30 deg and turned by 20 deg, with the rules of knapsack 7
    (every part upright in the operator's rotation R): a small job the optimizer improves on in a few rounds"""
    import trimesh
    out = []
    for name, mesh, q, rules in (("disc", trimesh.creation.cylinder(radius=18.0, height=4.0, sections=48), 6,
                                  dict(grouping="grouped", R=_rot("x", 60.0).tolist())),
                                 ("blk", trimesh.creation.box((30.0, 20.0, 15.0)), 6,
                                  dict(R=_rot("xz", 30.0, 20.0).tolist()))):
        t = pc.Template(name=name, source=name + ".stl", mesh=mesh, qty=q, uid=name, rules=v7.coerce_rules(rules))
        pc.analyze(t)
        out.append(t)
    return out


def _pack(**kw):
    """the small job packed as knapsack 7 packs (the settings it fixes: knapsack_v7.pin_settings), evaluation mode"""
    d = dict(seed=0, workers=1, attempts=3, orient_level="fast", cage_small=False, optimizer_evals=24,
             box=(140.0, 140.0, 120.0), compact=False, cross_section=False)
    d.update(kw)
    s = v7.pin_settings(pc.Settings.from_dict(d))
    tpl = _small_job()
    with tempfile.TemporaryDirectory() as tmp:
        summ, placed, unplaced = pc.pack(tpl, s, str(Path(tmp) / "k"), "tessellated", False, log=lambda m: None,
                                         formats=())
    return summ, placed, unplaced, s, tpl


def _layout(placed):
    return sorted((p.name, tuple(np.round(np.asarray(p.lo, float), 4))) for p in placed)


def _base(t):
    """the operator's rotation of a part (rules 'R'; as imported without one)"""
    B = pr.base_rotation(t.rules)
    return np.eye(3) if B is None else B


def _off_tilt(placed):
    """the copies that do not stand in one of their part's poses - the turns about Z of the operator's rotation
    (Packer.orientations), so R[2] is the operator's: knapsack 7 keeps the tilt"""
    return [p.name for p in placed
            if not np.allclose(np.asarray(p.R)[2], _base(p.template)[2], atol=1e-9)
            or not any(np.allclose(p.R, R, atol=1e-9) for R in p.template.orients)]


class ProvenanceTest(unittest.TestCase):
    """research item 1: the optimizer says where its winner came from (knapsack_optimizer.PROVENANCE)"""

    @classmethod
    def setUpClass(cls):
        cls.summ, cls.placed, cls.unplaced, cls.s, cls.tpl = _pack()

    def test_provenance_in_summary(self):
        opt = self.summ["optimizer"]
        pv = opt["provenance"]
        json.dumps(pv)                                         # plain data: the JSON report holds it
        self.assertIn(pv["source"], ("optimizer", "start"))
        self.assertEqual(pv["start"], "greedy")
        self.assertEqual(pv["search"], "first")
        self.assertEqual(len(pv["ladder"]), opt["chains"])
        self.assertEqual(pv["ladder"], sorted(pv["ladder"]))
        st = pv["strategy"]
        self.assertEqual(set(st), {"index", "floor_weight", "corner_x", "corner_y", "thermal", "room"})
        self.assertEqual(pc.strategy_fields(po.STRATEGIES[st["index"]])[3], st["thermal"])
        self.assertEqual(len(pv["policies"]), len(pc.PLACE_POLICIES))
        self.assertEqual(sum(pv["policies"]), self.summ["requested"])
        # every finish candidate with its origin; its numbers are the finish rows'
        rows = opt["finish"]["rows"]
        self.assertEqual([c[0] for c in pv["candidates"]], [r[0] for r in rows])
        self.assertEqual([c[6] for c in pv["candidates"]], [r[1] for r in rows])
        self.assertEqual([c[7] for c in pv["candidates"]], [r[2] for r in rows])
        for c in pv["candidates"]:
            self.assertTrue(0 <= c[1] < opt["chains"] and 0 <= c[2] < opt["chains"] and c[3] >= 0, c)
            self.assertIn(c[4], ("start",) + tuple(m for m, _ in po.MOVES))
        if pv["source"] == "optimizer":
            o = pv["origin"]
            self.assertEqual(pv["candidate"], [r[0] for r in rows if r[2] == pv["J_full"]][0])
            self.assertLessEqual(o["round"], opt["rounds"])
            self.assertEqual(o["T"], pv["ladder"][o["T_rank"]])
            self.assertLess(pv["J_full"], pv["J_start"])
        else:
            self.assertIsNone(pv["candidate"])
        # the replica swaps per neighbouring pair of the ladder (coldest first), one try per pair every other round
        self.assertTrue(pv["swaps"])
        for sw in pv["swaps"]:
            self.assertEqual(sw["T_rank"][1], sw["T_rank"][0] + 1)
            self.assertTrue(0 <= sw["forced"] <= sw["accepted"] <= sw["tried"] <= opt["rounds"], sw)
        self.assertEqual(sum(c["evaluations"] for c in pv["chains"]), opt["evaluations"])
        self.assertEqual(sorted(c["T_rank"] for c in pv["chains"]), list(range(opt["chains"])))

    def test_same_seed_same_provenance(self):
        """evaluation mode: the provenance is as reproducible as the layout (the packing mode of knapsack 7: every
        copy in one of its part's poses, the operator's tilt kept)"""
        self.assertEqual(self.summ["placed"], self.summ["requested"])
        self.assertEqual(_off_tilt(self.placed), [])
        summ2, placed2, _, _, _ = _pack()
        self.assertEqual(_layout(placed2), _layout(self.placed))
        self.assertEqual(summ2["optimizer"]["provenance"], self.summ["optimizer"]["provenance"])

    def test_switch_off_changes_nothing_else(self):
        """PROVENANCE off: no key, the same search and layout (bookkeeping only)"""
        try:
            po.PROVENANCE = False
            summ2, placed2, _, _, _ = _pack()
        finally:
            po.PROVENANCE = True
        self.assertNotIn("provenance", summ2["optimizer"])
        self.assertEqual(_layout(placed2), _layout(self.placed))
        self.assertEqual(summ2["objective"]["J"], self.summ["objective"]["J"])
        self.assertEqual(summ2["optimizer"]["finish"]["rows"][0][:3], self.summ["optimizer"]["finish"]["rows"][0][:3])
        self.assertEqual(kr._provenance_text(summ2["optimizer"]), "")

    @unittest.skipIf(PDFTOTEXT is None, "pdftotext is not installed")
    def test_report_names_the_winner(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = kr.write_report_pdf(self.summ, self.placed, self.unplaced, self.tpl, self.s, Path(tmp) / "r.pdf",
                                      audit=[])
            txt = subprocess.run([PDFTOTEXT, str(pdf), "-"], capture_output=True, text=True, check=True).stdout
        self.assertIn("Winner:", " ".join(txt.split()))
        self.assertIn("replica swaps accepted", " ".join(txt.split()))


class ProvenanceTextTest(unittest.TestCase):
    """the report's sentence beside the finish line, robust to summaries without the key"""

    def test_old_summaries(self):
        for opt in (dict(), dict(provenance=None), dict(provenance="junk"), dict(provenance=dict(source="?")),
                    dict(method="restarts", chains=4)):
            self.assertEqual(kr._provenance_text(opt), "")
        self.assertEqual(kr._provenance_text(None), "")

    def test_winner_sentences(self):
        g = dict(index=9, floor_weight=1.0, corner_x=0.04, corner_y=0.02, thermal=0.0, room=1.0)
        txt = kr._provenance_text(dict(provenance=dict(
            source="optimizer", candidate=2, ladder=[0.01, 0.05, 0.2, 0.9], strategy=g,
            origin=dict(chain=2, T_rank=1, round=12, move="gene", chain_start="shuffled order"),
            swaps=[dict(tried=10, accepted=3), dict(tried=9, accepted=5), dict(tried=10, accepted=0)])))
        self.assertIn("candidate #2", txt)
        self.assertIn("chain 3", txt)
        self.assertIn("temperature 2 of 4", txt)
        self.assertIn("round 12 by a gene move", txt)
        self.assertIn("strategy 9", txt)
        self.assertIn("thermal off", txt)                         # tmul 0: no thermal term while placing
        self.assertIn("3/10, 5/9, 0/10", txt)
        txt = kr._provenance_text(dict(provenance=dict(
            source="optimizer", candidate=1, ladder=[0.1, 0.2], strategy=dict(g, index=0, thermal=None),
            origin=dict(chain=1, T_rank=1, round=0, move="start", chain_start="extent order"))))
        self.assertIn("from its start (extent order)", txt)
        self.assertIn("thermal default", txt)
        txt = kr._provenance_text(dict(provenance=dict(source="start", start="greedy", strategy=dict(g, index=0))))
        self.assertTrue(txt.startswith("Winner: the greedy layout"), txt)
        self.assertIn("no candidate of the search was better", txt)
        txt = kr._provenance_text(dict(provenance=dict(source="start", start="previous best")))
        self.assertIn("previous search's best", txt)
        # the choice by nests took a layout other than the one with the lowest J: said, with both J - for the start
        # layout instead of 'no candidate was better' (a candidate with a lower J existed)
        nc = dict(candidate=None, nested=3, J=66.1, nested_lowest_J=0, lowest_J=65.4, tolerance=0.03)
        txt = kr._provenance_text(dict(provenance=dict(source="start", start="greedy", nest_choice=nc)))
        self.assertIn("taken for its 3 copies in large cavities, J 66.10 against the lowest 65.40", txt)
        self.assertNotIn("no candidate of the search was better", txt)
        txt = kr._provenance_text(dict(provenance=dict(source="optimizer", candidate=6, nest_choice=dict(nc, nested=1))))
        self.assertIn("candidate #6 - taken for its 1 copy in large cavities", txt)
        self.assertEqual(kr._provenance_text(dict(provenance=dict(source="optimizer", candidate=6, nest_choice="junk"))),
                         "Winner: candidate #6.")
        # the run log's line (knapsack_optimizer.provenance_line)
        line = po.provenance_line(dict(source="optimizer", candidate=2, ladder=[0.01, 0.05, 0.2],
                                       strategy=po.strategy_gene(9), swaps=[dict(T_rank=[0, 1], tried=4, accepted=1)],
                                       origin=dict(chain=2, T_rank=1, round=12, move="gene")))
        self.assertEqual(line, "winner candidate 2 from chain 2 (temperature 1 of 3, 0 = coldest), round 12, move gene, "
                               "strategy 9 (floor x1.0, thermal off, room 1.0); swaps accepted 0-1 1/4")
        self.assertEqual(po.provenance_line(dict(source="start", start="greedy")), "winner the start layout (greedy)")
        self.assertEqual(po.provenance_line(dict(source="start", start="greedy", nest_choice=nc)),
                         "winner the start layout (greedy); taken for 3 copies in large cavities, J 66.1 against the "
                         "lowest 65.4")


class BenchTest(unittest.TestCase):
    """bench_seeds.py: its CLI, its jobs and its table (the runs themselves: the bench's own proof run)"""

    def test_seeds_and_variants(self):
        self.assertEqual(bs.parse_seeds("0-4"), [0, 1, 2, 3, 4])
        self.assertEqual(bs.parse_seeds("0-2,9,1"), [0, 1, 2, 9])
        self.assertEqual(bs.parse_seeds("7"), [7])
        self.assertEqual(bs.parse_variant("base"), dict(name="base", attrs=[], settings={}))
        v = bs.parse_variant('x:knapsack_core.TH_PLACE_W=0.0,opt.BEST_K=4,s.spread_density=(0.05, 0.08),'
                             's.floor_mode="always",settings.run_time=quick')
        self.assertEqual(v["name"], "x")
        self.assertEqual(v["attrs"], [["knapsack_core", "TH_PLACE_W", 0.0], ["knapsack_optimizer", "BEST_K", 4]])
        self.assertEqual(v["settings"], dict(spread_density=(0.05, 0.08), floor_mode="always", run_time="quick"))
        for bad in ("x:TH_PLACE_W=0", "x:knapsack_core.TH_PLACE_W", "x:numpy.pi=3", "core.X=1", ":core.X=1"):
            with self.assertRaises(ValueError):
                bs.parse_variant(bad)

    def test_jobs(self):
        n = dict(mix=32, cavity=38, cavity_scarce=30, scarce=46, clips=58, overfull=34)
        self.assertEqual(set(n), set(bs.JOBS))
        for job in bs.JOBS:
            tpl, st = bs.job_templates(job, pc)
            self.assertEqual([(t.name, t.qty) for t in bs.job_templates(job, pc, "auto")[0]],
                             [(t.name, t.qty) for t in tpl], job)             # both modes: the same parts and copies
            self.assertEqual(sum(t.qty for t in tpl), n[job], job)
            self.assertLessEqual(sum(t.qty for t in tpl), 60, job)
            self.assertTrue(all(t.mesh.is_watertight for t in tpl), job)
            pc.Settings.from_dict(st)
        tpl, _ = bs.job_templates("cavity", pc)
        self.assertEqual(bs.cap_copies(tpl, 20), 38)
        self.assertLessEqual(sum(t.qty for t in tpl), 20)
        self.assertTrue(all(t.qty >= 1 for t in tpl))
        self.assertEqual(bs.cap_copies(tpl, 0), sum(t.qty for t in tpl))
        # the open box: 100 x 100 x 55 with 5 mm walls and floor - its volume the outer box less the cavity
        ob = next(t for t in bs.job_templates("cavity", pc)[0] if t.name == "obox").mesh
        self.assertAlmostEqual(ob.volume, 100 * 100 * 55 - 90 * 90 * 50, delta=1.0)
        self.assertEqual([round(x, 3) for x in ob.extents], [100.0, 100.0, 55.0])

    def test_jobs_in_v7_mode(self):
        """mode v7 (the default): every part upright in a rotation fixed per job, hosts with their opening up, the
        other parts a mix of tilted and as imported, the grouping kept; mode auto: the parts' own rules"""
        hosts = ("obox", "bowl", "tube", "frame")
        for job in bs.JOBS:
            tpl, _ = bs.job_templates(job, pc)
            again, _ = bs.job_templates(job, pc, "v7")
            for t, u in zip(tpl, again):
                self.assertEqual(t.rules, u.rules, (job, t.name))             # fixed per job: no seed in it
                self.assertEqual(t.rules, v7.coerce_rules(t.rules), (job, t.name))
                self.assertEqual(t.rules["orientation"], "upright", (job, t.name))
                self.assertLessEqual(set(t.rules), {"orientation", "R", "grouping"}, (job, t.name))
                R = np.asarray(t.rules.get("R", np.eye(3)), float)
                self.assertTrue(np.allclose(R @ R.T, np.eye(3), atol=1e-8) and np.linalg.det(R) > 0.99, (job, t.name))
                self.assertAlmostEqual(t._bench_tilt, np.degrees(np.arccos(np.clip(R[2, 2], -1, 1))), places=3)
                if job.startswith("cavity") and t.name in hosts:              # the opening stays up: a Z turn at most
                    self.assertTrue(np.allclose(R[2], [0.0, 0.0, 1.0], atol=1e-9), (job, t.name))
            free = [t for t in tpl if not (job.startswith("cavity") and t.name in hosts)]
            tilted = [t for t in free if t._bench_tilt > 1.0]
            if job == "overfull":
                self.assertEqual(tilted, [], job)                             # the cubes stay as imported
            else:
                self.assertEqual(len(tilted), len(free) // 2, job)
                self.assertTrue(all(t._bench_tilt in bs.V7_TILTS for t in tilted), job)
        grouped = lambda mode: sorted(t.name for t in bs.job_templates("mix", pc, mode)[0]
                                      if t.rules.get("grouping") == "grouped")
        self.assertEqual(grouped("v7"), ["disc", "plate"])
        self.assertEqual(grouped("auto"), ["disc", "plate"])
        auto = {t.name: t.rules for t in bs.job_templates("cavity", pc, "auto")[0]}
        self.assertEqual((auto["obox"], auto["frame"], auto["cube"]),
                         (dict(orientation="upright"), dict(orientation="fixed"), {}))
        with self.assertRaises(ValueError):
            bs.job_templates("mix", pc, "v8")
        # a job file's templates keep their own rotation; every other rule goes
        B = [[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]]
        own = [types.SimpleNamespace(name="a", rules=dict(orientation="auto", R=B, quality=1.0, grouping="grouped")),
               types.SimpleNamespace(name="b", rules=None)]
        self.assertEqual(bs.v7_rules(own), dict(a=90.0, b=0.0))
        self.assertEqual(own[0].rules, dict(orientation="upright", R=B, grouping="grouped"))
        self.assertEqual(own[1].rules, dict(orientation="upright"))

    def test_settings_of_a_run(self):
        """mode v7: the settings knapsack 7 fixes over the job's and --settings, the variant's over them; mode auto:
        nothing fixed"""
        var = lambda **kw: dict(name="x", attrs=[], settings=kw)
        spec = dict(mode="v7", seed=3, workers=1, evals=40, settings=dict(compact_time=600), variant=var())
        st = dict(quality=0.0, search="exact", box=(100.0, 100.0, 100.0))
        d = bs.run_settings(spec, st, pc)
        for k, v in v7.V7_PINNED.items():
            self.assertEqual(d[k], v, k)
        self.assertEqual((d["seed"], d["workers"], d["optimizer_evals"], d["compact_time"], d["learn_log"]),
                         (3, 1, 40, 600, False))
        s = v7.pin_settings(pc.Settings.from_dict(dict(st, seed=3, workers=1, optimizer_evals=40, compact_time=600)))
        self.assertEqual(vars(pc.Settings.from_dict(d)), vars(s))             # what every v7 path packs with
        d = bs.run_settings(dict(spec, variant=var(quality=0.0, nest_cavities=False)), st, pc)
        self.assertEqual((d["quality"], d["nest_cavities"], d["search"]), (0.0, False, v7.V7_PINNED["search"]))
        with self.assertRaises(ValueError):                    # a fixed one in --settings would measure nothing
            bs.run_settings(dict(spec, settings=dict(quality=0.0)), st, pc)
        with self.assertRaises(AttributeError):
            bs.run_settings(dict(spec, variant=var(no_such_field=1)), st, pc)
        d = bs.run_settings(dict(spec, mode="auto", settings=dict(quality=0.25)), st, pc)
        self.assertEqual((d["quality"], d["search"], d["use_learned"]), (0.25, "exact", "off"))

    def test_resume_keeps_one_mode(self):
        """--resume into an output folder of the other mode is refused (a record without a mode is of mode auto);
        with the same mode the runs it holds are skipped, and the table names the mode"""
        import contextlib, io
        with tempfile.TemporaryDirectory() as d:
            run = dict(job="mix", seed=0, variant="base", placed=32, J=20.0, height=70.0)
            args = ["--jobs", "mix", "--seeds", "0", "--resume", "-o", d]
            for rec_mode, cli_mode, ok in ((None, "v7", False), ("auto", "v7", False), ("v7", "auto", False),
                                           (None, "auto", True), ("v7", "v7", True)):
                rec = dict(run, **({"mode": rec_mode} if rec_mode else {}))
                Path(d, "runs.jsonl").write_text(json.dumps(rec) + "\n")
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    if ok:
                        self.assertEqual(bs.main(args + ["--mode", cli_mode]), 0)          # nothing left to run
                    else:
                        with self.assertRaises(SystemExit):
                            bs.main(args + ["--mode", cli_mode])
                if ok:
                    self.assertIn(f"packing mode: {cli_mode}", Path(d, "table.txt").read_text())
                    self.assertEqual(json.loads(Path(d, "bench.json").read_text())["mode"], cli_mode)
                else:
                    self.assertIn("holds runs of mode", err.getvalue())
                self.assertEqual(len(bs.read_runs(Path(d, "runs.jsonl"))), 1)              # untouched either way
        self.assertEqual(bs.modes_of([dict(mode="v7"), dict()]), ["auto", "v7"])

    def test_table(self):
        recs = []
        for seed, (a, b) in enumerate([(10.0, 8.0), (12.0, 13.0), (11.0, 9.0)]):
            recs.append(dict(job="mix", seed=seed, variant="base", J=a, placed=30, height=100.0 + seed))
            recs.append(dict(job="mix", seed=seed, variant="new", J=b, placed=30, height=100.0 + seed))
        recs.append(dict(job="mix", seed=3, variant="new", error="timeout"))
        tab = bs.table(recs)
        c = tab["mix"]["new"]
        self.assertEqual((c["n"], c["failed"]), (3, 1))
        self.assertEqual((c["J"]["median"], c["J"]["lo"], c["J"]["hi"], c["J"]["kind"]), (9.0, 8.0, 13.0, "range"))
        self.assertEqual(c["J"]["diff"], -2.0)                    # paired: -2, +1, -2
        self.assertEqual((c["J"]["better"], c["J"]["worse"]), (2, 1))
        self.assertEqual(c["height"]["diff"], 0.0)
        self.assertIsNone(tab["mix"]["base"]["J"]["diff"])
        txt = bs.table_text(tab)
        self.assertIn("== mix", txt)
        self.assertIn("9.0 [8.0-13.0]", txt)
        self.assertIn("-2.0 (2/1)", txt)
        self.assertEqual(bs.spread([1, 2, 3, 4, 5]), (3, 2.0, 4.0, "IQR"))
        self.assertEqual([bs._fmt("{:.0f}", 2.5), bs._fmt("{:.0f}", 3.0), bs._fmt("{:.0f}", 101.2), bs._fmt("{:.1f}", 2.25)],
                         ["2.5", "3", "101", "2.2"])
        self.assertEqual(bs.spread([None]), (None, None, None, "-"))
        # where the winners came from, per job x variant
        pv = lambda **kw: dict(optimizer=dict(provenance=kw))
        recs = [dict(job="cavity", seed=0, variant="base", **pv(source="optimizer", strategy=dict(index=9, thermal=0.0),
                                                                 origin=dict(chain=2, T_rank=1, round=4, move="gene"),
                                                                 swaps=[dict(T_rank=[0, 1], tried=2, accepted=1)])),
                dict(job="cavity", seed=1, variant="base", **pv(source="start", start="greedy",
                                                                 strategy=dict(index=0, thermal=None),
                                                                 swaps=[dict(T_rank=[0, 1], tried=2, accepted=0)])),
                dict(job="cavity", seed=2, variant="base", optimizer=dict())]
        txt = bs.provenance_text(recs)
        self.assertIn("cavity / base: the optimizer won 1/2", txt)
        self.assertIn("seed 0: c2 T1 r4 gene s9/th0", txt)
        self.assertIn("seed 1: start (greedy) s0/th-", txt)
        self.assertIn("swaps accepted 0-1 1/4", txt)
        self.assertEqual(bs.provenance_text(recs[2:]), "")

    def test_run_metrics_of_an_old_summary(self):
        """a summary without the newer keys (another checkout's engine) still gives a record"""
        rec = bs.run_metrics(dict(requested=3, placed=2, unplaced=["a_1"], objective=dict(J=5.0)), [], [], 1.0, pc)
        self.assertEqual((rec["placed"], rec["unplaced"], rec["J"], rec["nested"], rec["levels_extra"]),
                         (2, 1, 5.0, 0, 0))
        self.assertIsNone(rec["optimizer"]["provenance"])
        self.assertEqual(rec["time_cut"], 0)
        rec = bs.run_metrics(dict(compaction=dict(stopped_by="converged"), cross_section=dict(stopped_by="time")),
                             [], [], 1.0, pc)
        self.assertEqual((rec["time_cut"], rec["time_cut_stages"]), (1, ["cross_section"]))
        json.dumps(rec)


GAP_SWITCHES = ("OPT_EXACT_PEEK", "OPT_DIVERSE_FINISH", "OPT_COARSE_POSE", "OPT_ADAPTIVE_LADDER", "PEEK_EVERY",
                "LADDER_EVERY")


def _cubes():
    """4 cubes of 30 mm (fixed orientation) and 3 pins in a small box: a direct decode places all 7"""
    import trimesh
    out = []
    for name, mesh, q, rules in (("cube", trimesh.creation.box((30.0, 30.0, 30.0)), 4, dict(orientation="fixed")),
                                 ("pin", trimesh.creation.cylinder(radius=6.0, height=30.0, sections=24), 3, {})):
        t = pc.Template(name=name, source=name + ".stl", mesh=mesh, qty=q, uid=name, rules=dict(rules))
        pc.analyze(t)
        out.append(t)
    return out


class CoarsePoseTest(unittest.TestCase):
    """research item 10c (knapsack_optimizer.OPT_COARSE_POSE): a copy that finds no place in an exact decode tries
    the pose it had in the coarse decode (Packer.run hints) on the fine grid - only through the exact checks"""

    @classmethod
    def setUpClass(cls):
        cls.s = pc.Settings.from_dict(dict(box=(120.0, 120.0, 80.0), learn_log=False, use_learned="off", quality=0.0,
                                           gap=5.0, wall_xy=10.0, wall_z=5.0, wall_top=5.0, cage_small=False))
        cls.tpl = _cubes()
        cls.pk = pc.Packer(cls.s, log=None)
        for t in cls.tpl:
            cls.pk.prepare(t)
        cls.order = [0, 0, 0, 0, 1, 1, 1]
        cls.A = cls.pk.run(cls.tpl, cls.order, seed=0)
        cls.hints = {(cls.tpl.index(p.template), p.copy): (p.orient_index, p.R, p.t) for p in cls.A[0]}
        cls.B = cls.pk.run(cls.tpl, cls.order, seed=1)                  # another corner bias: another layout
        cls.hints1 = {(cls.tpl.index(p.template), p.copy): (p.orient_index, p.R, p.t) for p in cls.B[0]}

    def near(self, pl, ref):
        """the same copies, each within COARSE_POSE_R voxels of its anchor in ref (the best-scored anchor near the hint
        that the exact check accepts: often one voxel closer than the voxel spacing allowed)"""
        a = {p.name: np.array(p.abc) for p in ref}
        self.assertEqual(sorted(p.name for p in pl), sorted(a))
        for p in pl:
            self.assertLessEqual(int(np.abs(np.array(p.abc) - a[p.name]).max()), pc.COARSE_POSE_R, p.name)

    def run_(self, **kw):
        self.pk.timing.clear()
        return self.pk.run(self.tpl, self.order, seed=0, **kw)

    def test_hints_place_what_the_search_left_out(self):
        """max_verify 0: the search verifies no position and leaves every copy out; with the poses of a decode as
        hints every copy is placed through them, at the same anchors, and the layout passes the exact checks"""
        self.assertEqual(len(self.A[0]), 7)
        pl, un = self.run_(max_verify=0)
        self.assertEqual((len(pl), len(un)), (0, 7))
        pl, un = self.run_(max_verify=0, hints=self.hints)
        self.assertEqual((len(pl), len(un)), (7, 0))
        self.assertEqual(self.pk.timing.get("coarse_pose_placed_n"), 7)
        self.near(pl, self.A[0])
        for i, a in enumerate(pl):
            for b in pl[i + 1:]:
                self.assertGreaterEqual(pc.dist(a.obj, b.obj), 5.0)
        self.assertTrue(pc.nesting_check(pl)["ok"])
        # a hint names its orientation by the rotation: a stale index is looked up by R
        h = {k: (99, R, tr) for k, (i, R, tr) in self.hints.items()}
        self.assertEqual(len(self.run_(max_verify=0, hints=h)[0]), 7)

    def test_hint_never_skips_the_exact_check(self):
        """a hint on an occupied spot (cube 2 sent to cube 1's pose) is refused by the exact gap check: the copy is
        left out, the others are placed"""
        bad = dict(self.hints)
        bad[(0, 2)] = self.hints[(0, 1)]
        pl, un = self.run_(max_verify=0, hints=bad)
        self.assertEqual([(t.name, c) for t, c in un], [("cube", 2)])
        self.assertEqual(len(pl), 6)

    def test_no_effect_when_the_search_places(self):
        """the hints only act on a copy the search would leave out: a normal decode is unchanged by them"""
        pl, un = self.run_(hints=self.hints)
        self.assertEqual([(p.name, p.abc) for p in pl], [(p.name, p.abc) for p in self.A[0]])
        self.assertIsNone(self.pk.timing.get("coarse_pose_n"))

    def test_follow_reproduces_the_coarse_layout(self):
        """follow: every copy tries its hinted pose first - a decode with another corner bias (seed 1), which alone
        puts the cubes elsewhere, reproduces the hinted layout"""
        pl1, _ = self.pk.run(self.tpl, self.order, seed=1)
        self.assertNotEqual(sorted((p.name, p.abc) for p in pl1), sorted((p.name, p.abc) for p in self.A[0]))
        pl, un = self.pk.run(self.tpl, self.order, seed=1, hints=self.hints, follow=True)
        self.assertEqual(len(un), 0)
        self.near(pl, self.A[0])

    def test_rescue_decode(self):
        """knapsack_optimizer._rescued: a decode that places fewer copies than the coarse one is decoded once more
        following the coarse layout, and that one counts when it is better - here a build whose centre pull puts the
        first cube in the middle (one cube placed) against hints of four cubes in the corners"""
        s = pc.Settings.from_dict(dict(pc.asdict(self.s), quality=0.5))
        tpl = _cubes()[:1]
        pk = pc.Packer(s, log=None)
        pk.prepare(tpl[0])
        order = [0, 0, 0, 0]
        pl0, _ = pk.run(tpl, order, seed=0)
        hints = {k: v for k, v in self.hints.items() if k[0] == 0}
        pl, un, how = po._rescued(pk, tpl, order, [0] * 4, 0, None, None, hints, 4)
        if len(pl0) < 4:                                      # the centre pull leaves cubes out without the hints
            self.assertEqual(how, "coarse poses")
        self.assertEqual((len(pl), len(un)), (4, 0))
        for i, a in enumerate(pl):
            for b in pl[i + 1:]:
                self.assertGreaterEqual(pc.dist(a.obj, b.obj), 5.0)
        pl, un, how = po._rescued(pk, tpl, order, [0] * 4, 0, None, None, None, 4)   # no hints: the plain decode
        self.assertEqual((len(pl), how), (len(pl0), None))

    def test_rescue_on_a_lost_tier(self):
        """_rescued: a decode that places as many copies as the coarse one but is a tier worse (J more than SOFT_CAP
        above the coarse J: a rule unit of J1 the coarse layout kept - the soft terms differ by less between the grids)
        is decoded once more following the coarse layout, every copy at its hinted pose first; within SOFT_CAP of the
        coarse J it is not, and the plain decode stands"""
        J0 = pc.objective(*self.A, self.pk.ctx)[0]
        self.pk.timing.clear()
        pl, un, how = po._rescued(self.pk, self.tpl, self.order, None, 0, None, None, self.hints1, 7, J0 + 1.0)
        self.assertIsNone(self.pk.timing.get("coarse_pose_n"))          # nothing lost: no second decode
        self.assertEqual(([(p.name, p.abc) for p in pl], how), ([(p.name, p.abc) for p in self.A[0]], None))
        pl, un, how = po._rescued(self.pk, self.tpl, self.order, None, 0, None, None, self.hints1, 7,
                                  J0 - pc.SOFT_CAP - 1.0)
        self.assertEqual(self.pk.timing.get("coarse_pose_n"), 7)       # followed: every copy tried its coarse pose
        self.assertEqual(len(pl), 7)
        if how == "coarse poses":                                       # the followed layout counts only if better
            self.near(pl, self.B[0])
            self.assertLess(pc.objective(pl, un, self.pk.ctx)[0], J0 - 1e-9)
        else:
            self.assertIsNone(how)
            self.assertEqual([(p.name, p.abc) for p in pl], [(p.name, p.abc) for p in self.A[0]])
        for i, a in enumerate(pl):
            for b in pl[i + 1:]:
                self.assertGreaterEqual(pc.dist(a.obj, b.obj), 5.0)


class V7ModeTest(unittest.TestCase):
    """the optimizer in the packing mode of knapsack 7 (every part upright in the operator's rotation, turned about Z
    only): the orientation gene of a part spans its poses in the order of knapsack_rules.v7_turns / v7_order - the gene
    move draws them with 0.7^rank, the smallest footprint most often - and the coarse pose of a copy
    (OPT_COARSE_POSE, Packer.run hints) is taken only in one of these poses: the operator's tilt stays"""

    @classmethod
    def setUpClass(cls):
        cls.s = v7.pin_settings(pc.Settings.from_dict(dict(box=(140.0, 140.0, 120.0), cage_small=False)))
        import trimesh
        cls.tpl = _small_job()
        flat = pc.Template(name="flat", source="flat.stl", mesh=trimesh.creation.box((30.0, 20.0, 15.0)), qty=2,
                           uid="flat", rules=v7.coerce_rules({}))          # as imported: half of its turns are one pose
        pc.analyze(flat)
        cls.tpl.append(flat)
        cls.pk = pc.Packer(cls.s, log=None)
        for t in cls.tpl:
            cls.pk.prepare(t)

    def test_genes_in_the_order_of_the_turns(self):
        """gene_choices: every distinct pose of the part once (two turns with one voxel kernel are one gene), in the
        order of v7_order, the smallest footprint first; every pose keeps the operator's tilt"""
        for t in self.tpl:
            B = _base(t)
            want = [R for R in pr.v7_order(t, pr.v7_turns(t, B, self.s.orient_level), pc.part_weights(t, self.s), B=B)
                    if self.pk._fits(t, R)]
            self.assertEqual(len(t.orients), len(want), t.name)
            for R, X in zip(t.orients, want):
                self.assertTrue(np.allclose(R, X, atol=1e-9) and np.allclose(R[2], B[2], atol=1e-9), t.name)
            ch = po.gene_choices(t, self.pk)
            kern = [self.pk.kernel(t, i)[3] for i in range(len(t.orients))]
            self.assertEqual([kern[i] for i in ch], list(dict.fromkeys(kern)), t.name)
            self.assertEqual((ch, ch[0]), (sorted(ch), 0), t.name)
        self.assertEqual(len(po.gene_choices(self.tpl[1], self.pk)), 12)       # the tilted block: 45 deg steps and the
        self.assertEqual(len(po.gene_choices(self.tpl[2], self.pk)), 4)        # operator's quarter turns; as imported: 4

    def test_gene_move_draws_by_rank(self):
        """Chain._neighbour, the gene move: a pose is drawn with 0.7^rank in the order of the part's turns"""
        prob = po.Problem(self.tpl, self.pk.ctx, pk=self.pk)
        ch = prob.choices[1]
        chain = po.Chain.__new__(po.Chain)                       # the move alone: no decoder
        chain.prob, chain.rng = prob, __import__("random").Random(5)
        blk = [c for c, ti in enumerate(prob.tmpl) if ti == 1]
        chain.sol = po.Solution(range(len(prob.tmpl)), [prob.choices[ti][-1] for ti in prob.tmpl], 0)
        n = dict.fromkeys(ch, 0)
        with mock.patch.object(po, "MOVES", (("gene", 1.0),)):
            for _ in range(1500):
                kind, sol, k = chain._neighbour()
                for c in blk:
                    if sol.genes[c] != chain.sol.genes[c]:
                        n[sol.genes[c]] += 1
        tot = sum(n.values())
        w = [0.7 ** r for r in range(len(ch) - 1)]               # the current gene (the last rank) is drawn again
        self.assertGreater(tot, 400)
        for r in range(4):
            self.assertAlmostEqual(n[ch[r]] / tot, w[r] / sum(w), delta=0.06, msg=f"rank {r}: {n}")
        self.assertGreater(n[ch[0]], n[ch[1]])
        self.assertGreater(n[ch[1]], n[ch[3]])

    def test_coarse_pose_keeps_the_tilt(self):
        """Packer.run hints with tilted parts: a copy the search leaves out (max_verify 0) takes the pose of the
        hinted decode, one of its part's poses; a hint in a rotation that is not one of them (the part lying flat) is
        not used - that copy is left out"""
        order = [0] * 6 + [1] * 6
        A = self.pk.run(self.tpl, order, seed=0)
        self.assertEqual(len(A[0]), 12)
        hints = {(self.tpl.index(p.template), p.copy): (p.orient_index, p.R, p.t) for p in A[0]}
        self.pk.timing.clear()
        pl, un = self.pk.run(self.tpl, order, seed=0, max_verify=0, hints=hints)
        self.assertEqual((len(pl), len(un), self.pk.timing.get("coarse_pose_placed_n")), (12, 0, 12))
        self.assertEqual(_off_tilt(pl), [])
        a = {p.name: np.array(p.abc) for p in A[0]}
        for p in pl:
            self.assertLessEqual(int(np.abs(np.array(p.abc) - a[p.name]).max()), pc.COARSE_POSE_R, p.name)
        bad = dict(hints)
        bad[(1, 2)] = (hints[(1, 2)][0], _rot("z", 20.0), hints[(1, 2)][2])
        pl, un = self.pk.run(self.tpl, order, seed=0, max_verify=0, hints=bad)
        self.assertEqual([(t.name, c) for t, c in un], [("blk", 2)])
        self.assertEqual(_off_tilt(pl), [])


class DiverseFinishTest(unittest.TestCase):
    """research item 10b (OPT_DIVERSE_FINISH): the finish set distinct by copies placed and by order / genes /
    strategy (knapsack_optimizer._diverse, _prefix)"""

    def setUp(self):
        self.prob = types.SimpleNamespace(tmpl=[0, 0, 1, 1, 2, 2, 3, 3], skey=list(range(len(po.STRATEGIES))))
        self.L = 8

    def entry(self, J, placed, seq, strat=0, genes=None, pol=None):
        b = (J, list(seq), genes or [0] * self.L, strat, 50.0, placed, [], pol or [0] * self.L, (0, 0.1, 1, 1, "swap"))
        return (J, po._bkey(self.prob, b), b)

    def test_prefix(self):
        a = self.entry(1.0, 8, range(8))
        self.assertEqual(po._prefix(a[1], a[1]), 8)
        self.assertEqual(po._prefix(a[1], self.entry(1.0, 8, [0, 1, 2, 3, 4, 6, 5, 7])[1]), 5)
        self.assertEqual(po._prefix(a[1], self.entry(1.0, 8, range(8), strat=3)[1]), 0)       # another strategy
        self.assertEqual(po._prefix(a[1], self.entry(1.0, 8, range(8), genes=[0, 0, 1] + [0] * 5)[1]), 2)
        self.assertEqual(po._prefix(a[1], self.entry(1.0, 8, range(8), pol=[0] * 7 + [2])[1]), 7)
        # identical copies swapped decode alike (the key holds templates, not copy ids)
        self.assertEqual(po._prefix(a[1], self.entry(1.0, 8, [1, 0, 2, 3, 4, 5, 6, 7])[1]), 8)

    def test_choice(self):
        pool = [self.entry(1.0, 8, range(8)),
                self.entry(1.1, 8, [0, 1, 2, 3, 4, 6, 5, 7]),   # first change at 5 of 8 (DIV_TAIL 0.25: near from 6)
                self.entry(1.2, 8, range(8), pol=[0] * 6 + [1, 0]),   # first change at 6: a near-duplicate of the best
                self.entry(1.3, 8, [2, 3, 0, 1, 4, 5, 6, 7]),   # differs at once
                self.entry(1.4, 8, range(8), strat=4),          # another strategy
                self.entry(0.9, 7, range(8), strat=5)]          # one copy fewer on the coarse grid
        pool.sort(key=lambda e: (-e[2][5], e[0]))
        old = (po.DIV_TAIL, po.DIV_LOWER)
        try:
            po.DIV_TAIL, po.DIV_LOWER = 0.25, 1
            got = [e[0] for e in po._diverse(pool, 4, self.L)]
            self.assertEqual(got, [1.0, 1.1, 1.3, 0.9])          # the best, distinct ones, the best of 7 placed
            got = [e[0] for e in po._diverse(pool, 5, self.L)]
            self.assertEqual(got, [1.0, 1.1, 1.3, 1.4, 0.9])
            got = [e[0] for e in po._diverse(pool, 6, self.L)]  # the near-duplicate fills the last slot
            self.assertEqual(got, [1.0, 1.1, 1.2, 1.3, 1.4, 0.9])
            self.assertEqual(len(po._diverse(pool, 20, self.L)), len(pool))
            self.assertEqual([e[0] for e in po._diverse(pool, 1, self.L)], [1.0])   # the best, always
            self.assertEqual(po._diverse([], 4, self.L), [])
            po.DIV_LOWER = 0
            self.assertEqual([e[0] for e in po._diverse(pool, 4, self.L)], [1.0, 1.1, 1.3, 1.4])
        finally:
            po.DIV_TAIL, po.DIV_LOWER = old

    def test_report_names_the_peeks(self):
        txt = kr._finish_text(dict(finish=dict(rows=[[1, 10.0, 11.0, 2.0, "decoded"],
                                                     [2, 10.5, 10.2, 2.0, "decoded", "peek 4"]])))
        self.assertIn("2 of 2 best layouts", txt)
        self.assertIn("1 of them during the search", txt)
        self.assertNotIn("during the search", kr._finish_text(dict(finish=dict(rows=[[1, 1.0, 2.0, 1.0, "decoded"]]))))
        txt = kr._finish_text(dict(finish=dict(rows=[[1, 2000.0, 1001.0, 2.0, "decoded", "coarse poses"],
                                                     [2, 10.5, 10.2, 2.0, "decoded", "peek 4, coarse poses"]])))
        self.assertIn("2 following their coarse layout", txt)


class GapSwitchesTest(unittest.TestCase):
    """research item 10 end to end: every gap switch on (peeks and ladder updates every round), evaluation mode -
    the peeks join the finish's choice, the ladder follows the swaps, the layout is the same in two processes"""

    @classmethod
    def setUpClass(cls):
        cls.old = {k: getattr(po, k) for k in GAP_SWITCHES}
        try:
            cls.on()
            cls.summ, cls.placed, _, _, _ = _pack(optimizer_evals=110, attempts=4)
        finally:
            cls.off()

    @classmethod
    def on(cls):
        for k in GAP_SWITCHES[:4]:
            setattr(po, k, True)
        po.PEEK_EVERY = po.LADDER_EVERY = 1

    @classmethod
    def off(cls):
        for k, v in cls.old.items():
            setattr(po, k, v)

    def test_peeks_join_the_finish(self):
        opt = self.summ["optimizer"]
        fin = opt["finish"]
        rows = fin["rows"]
        peeks = [r for r in rows if len(r) > 5 and r[5].startswith("peek")]
        self.assertGreaterEqual(opt["rounds"], 3)
        self.assertTrue(peeks)
        self.assertEqual(fin["peeks"], len(peeks))
        self.assertEqual((fin["candidates"], fin["decoded"]), (len(rows), len(rows)))
        for r in peeks:
            self.assertEqual(r[4], "decoded")
            self.assertTrue(1 <= int(r[5].split()[1].strip(",")) < opt["rounds"], r)
        self.assertEqual([r[0] for r in rows], list(range(1, len(rows) + 1)))
        self.assertEqual(peeks, rows[len(rows) - len(peeks):])              # after the finish's candidates
        # the choice is among all of them: the best full-resolution J (every copy placed here) or the start layout
        self.assertEqual(self.summ["placed"], self.summ["requested"])
        self.assertAlmostEqual(opt["J_optimizer"], min([opt["J_greedy"]] + [r[2] for r in rows]), delta=2e-3)
        pv = opt["provenance"]
        self.assertEqual(len(pv["candidates"]), len(rows))
        if pv["source"] == "optimizer":                 # the gap of the winner: its J on both grids, as its finish row
            self.assertEqual([pv["J_coarse"], pv["J_full"]], rows[pv["candidate"] - 1][1:3])
        self.assertEqual(_off_tilt(self.placed), [])    # knapsack 7: no switch takes a copy out of its part's poses

    def test_ladder_follows_the_swaps(self):
        pv = self.summ["optimizer"]["provenance"]
        a, b = pv["ladder_start"], pv["ladder"]
        self.assertEqual(len(a), len(b))
        self.assertEqual((a[0], a[-1]), (b[0], b[-1]))           # the coldest and the hottest stay
        self.assertEqual(b, sorted(b))
        self.assertNotEqual(a, b)
        for x, y in zip(sorted(self.summ["optimizer"]["temperatures"]), b):   # every chain on a ladder rung
            self.assertAlmostEqual(x, y, delta=1e-3 + 1e-3 * y)

    def test_two_processes_same_layout(self):
        """evaluation mode: the peeks (beside the workers' round) and the ladder do not depend on the processes"""
        try:
            self.on()
            summ2, placed2, _, _, _ = _pack(optimizer_evals=110, attempts=4, workers=2)
        finally:
            self.off()
        self.assertEqual(_layout(placed2), _layout(self.placed))
        f1, f2 = self.summ["optimizer"]["finish"], summ2["optimizer"]["finish"]
        self.assertEqual([r[:3] + r[4:] for r in f2["rows"]], [r[:3] + r[4:] for r in f1["rows"]])
        self.assertEqual(summ2["optimizer"]["provenance"]["ladder"], self.summ["optimizer"]["provenance"]["ladder"])
        self.assertGreater(f2["processes"], 1)


if __name__ == "__main__":
    unittest.main()
