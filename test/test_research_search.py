"""knapsack 6.4, the research release (2026-12-10; USER 2026-12-10: "go with the research. Implement the research"):
the changes of the research comparison, each behind a module switch, on small synthetic jobs.

  * measurement (research item 1, "measure before changing anything"): bench_seeds.py - several seeds and variants,
    one subprocess per run, median / spread and paired differences - and the optimizer's provenance (summary
    optimizer.provenance: the replica-swap acceptance per temperature pair; which chain, temperature, round, move and
    strategy gene found the winner, or the start layout kept; knapsack_optimizer.PROVENANCE), named in the PDF report

    python -m unittest discover -s test -p "test_research_search.py"
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_optimizer as po  # noqa: E402
import knapsack_report as kr  # noqa: E402
import bench_seeds as bs  # noqa: E402

PDFTOTEXT = shutil.which("pdftotext")


def _small_job():
    """6 grouped discs and 6 blocks: a small job the optimizer improves on in a few rounds"""
    import trimesh
    out = []
    for name, mesh, q, rules in (("disc", trimesh.creation.cylinder(radius=18.0, height=4.0, sections=48), 6,
                                  dict(grouping="grouped")),
                                 ("blk", trimesh.creation.box((30.0, 20.0, 15.0)), 6, {})):
        t = pc.Template(name=name, source=name + ".stl", mesh=mesh, qty=q, uid=name, rules=dict(rules))
        pc.analyze(t)
        out.append(t)
    return out


def _pack(**kw):
    d = dict(learn_log=False, use_learned="off", seed=0, workers=1, attempts=3, orient_level="fast", cage_small=False,
             optimizer_evals=24, box=(140.0, 140.0, 120.0), quality=0.0, compact=False, cross_section=False)
    d.update(kw)
    s = pc.Settings.from_dict(d)
    tpl = _small_job()
    with tempfile.TemporaryDirectory() as tmp:
        summ, placed, unplaced = pc.pack(tpl, s, str(Path(tmp) / "k"), "tessellated", False, log=lambda m: None,
                                         formats=())
    return summ, placed, unplaced, s, tpl


def _layout(placed):
    return sorted((p.name, tuple(np.round(np.asarray(p.lo, float), 4))) for p in placed)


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
        """evaluation mode: the provenance is as reproducible as the layout"""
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
        # the run log's line (knapsack_optimizer.provenance_line)
        line = po.provenance_line(dict(source="optimizer", candidate=2, ladder=[0.01, 0.05, 0.2],
                                       strategy=po.strategy_gene(9), swaps=[dict(T_rank=[0, 1], tried=4, accepted=1)],
                                       origin=dict(chain=2, T_rank=1, round=12, move="gene")))
        self.assertEqual(line, "winner candidate 2 from chain 2 (temperature 1 of 3, 0 = coldest), round 12, move gene, "
                               "strategy 9 (floor x1.0, thermal off, room 1.0); swaps accepted 0-1 1/4")
        self.assertEqual(po.provenance_line(dict(source="start", start="greedy")), "winner the start layout (greedy)")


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


if __name__ == "__main__":
    unittest.main()
