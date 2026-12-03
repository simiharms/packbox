"""knapsack 6.2, USER 2026-12-03: the run time scales down for a small job in a roomy box (effort: copies x scarcity), and orientations may be
loosened for the build (LOOSEN): a part's next-best orientations and small tilts, above its lock by at most a band,
charged in J at a price so that a move keeps one only when the whole build gains more. Your own requirements never
loosen; a relaxed copy (fit first) stays relaxed.

    python -m unittest discover -s test -p "test_loosen.py"        (about three minutes)
"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_core as pc  # noqa: E402
import knapsack_rules as pr  # noqa: E402

R_ = REPO / "test" / "rules"


def settings(**kw):
    d = dict(learn_log=False, use_learned="off", seed=0, workers=1, attempts=1, orient_level="fast")
    d.update(kw)
    return pc.Settings.from_dict(d)


class EffortTest(unittest.TestCase):
    def test_effort_scales_down_only(self):
        """a few copies in a roomy box get a fraction of the automatic budgets; a full box of many copies keeps them (6.2:
        more time gave no better layouts on 70 and 150 parts)"""
        small_free, small_full = pc.job_effort(12, 0.0), pc.job_effort(12, 1.0)
        big_full, big_free = pc.job_effort(150, 1.0), pc.job_effort(150, 0.0)
        self.assertLess(small_free[2], small_full[2])
        self.assertLess(small_full[2], big_full[2])
        self.assertLess(big_free[2], big_full[2])
        self.assertEqual(big_full[2], 1.0)
        self.assertAlmostEqual(pc.job_effort(pc.EFFORT_REF, 1.0)[2], 1.0)
        s = settings()
        lo, hi = pc.AUTO_BUDGET["normal"]["optimizer"][1:]
        self.assertLess(pc.auto_budget("optimizer", 0.1, s, small_free[2]), lo)
        self.assertEqual(pc.auto_budget("optimizer", 1e4, s, big_full[2]), hi)
        self.assertEqual(pc.auto_budget("optimizer", 1.0, s), lo)            # effort 1: as before
        self.assertEqual(pc.run_target(s, big_full[2]), pc.RUN_TARGET["normal"])
        self.assertLess(pc.cs_budget(1.0, small_free[0]), pc.cs_budget(1.0, big_full[0]))
        self.assertEqual(pc.cs_budget(1.0, big_full[0]), 15.0)


class SpreadTest(unittest.TestCase):
    def test_target_and_reference(self):
        """SPREAD (USER 2026-12-03, density target 5-8 %): the setting's forms, the reference area and the height a roomy
        build may grow to, the same in the engine and the audit; a scarce build and 'off' as before"""
        import knapsack_audit as pa
        self.assertEqual(pc.spread_target([5, 8]), (0.05, 0.08))
        self.assertEqual(pc.spread_target((0.08, 0.05)), (0.05, 0.08))
        for off in ([], (), None, "off", [0, 0], False):
            self.assertEqual(pc.spread_target(off), (), off)
        self.assertEqual(settings(spread_density=[]).spread_density, ())
        self.assertEqual(settings().spread_density, (0.05, 0.08))
        s = settings()                                                 # 380 x 284 x 380, walls 10
        bx, by = s.box[0], s.box[1]
        vol, H_min = 2.0e6, 100.0                                      # dense when compact: 2 L over 100 mm
        A_c, A_t = vol / H_min, 0.065 * bx * by
        ref, allow = pc.spread_ref(vol, H_min, 0.0, s)
        self.assertAlmostEqual(ref, min(A_c, A_t), places=6)
        H_lo = min(s.box[2] - s.wall_z - s.wall_top, vol / (0.05 * bx * by) - s.wall_z)
        self.assertAlmostEqual(allow, H_lo - H_min, places=6)
        ref1, allow1 = pc.spread_ref(vol, H_min, 1.0, s)                # scarce: the compact reference, no allowance
        self.assertAlmostEqual(ref1, A_c, places=6)
        self.assertEqual(allow1, 0.0)
        self.assertEqual(pc.spread_ref(vol, H_min, 0.0, settings(spread_density=[])), (None, 0.0))
        sparse = pc.spread_ref(1.0e5, 100.0, 0.0, s)                    # already below 5 %: nothing to spread
        self.assertAlmostEqual(sparse[0], 1.0e5 / 100.0, places=6)
        self.assertEqual(sparse[1], 0.0)
        for args in ((vol, H_min, 0.0), (vol, H_min, 0.4), (1.0e5, 50.0, 0.0)):
            self.assertEqual(tuple(round(x, 6) if x is not None else None for x in pc.spread_ref(*args, s)),
                             tuple(round(x, 6) if x is not None else None for x in pa.spread_ref(*args, s)), args)


class LoosenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = settings(box=(220.0, 180.0, 160.0))
        cls.pk = pc.Packer(cls.s, log=None)
        cls.t = pc.load_file(R_ / "tube_60x40.step", 2)[0]
        cls.pk.prepare(cls.t)

    def test_band_and_eligibility(self):
        t, s = self.t, self.s
        self.assertGreater(pc.loose_band(t, s), 0.0)
        self.assertEqual(pc.loose_band(t, settings(loosen="off")), 0.0)
        self.assertGreater(pc.loose_band(t, settings(loosen="more")), pc.loose_band(t, s))
        self.assertGreater(pc.loose_price(s), pc.loose_price(settings(loosen="more")))
        self.assertEqual(pc.loose_price(settings(loosen="off")), 0.0)
        for rules in (dict(orientation="fixed"), dict(orientation="upright"), dict(critical=True), dict(grouping="grouped")):
            u = pc.load_file(R_ / "bracket_holes.step", 2, rules=rules)[0]
            self.pk.prepare(u)
            self.assertEqual(pc.loose_band(u, s), 0.0, rules)
            self.assertEqual(self.pk.add_loose(u), set(), rules)

    def test_loosened_orientations(self):
        t, s = self.t, self.s
        n0 = len(t.orients)
        li = self.pk.add_loose(t)
        self.assertTrue(li, "a tube has next-best orientations and tilts within the band")
        self.assertTrue(any(not pc.in_lock(t, i) for i in li), "and some of them above its lock")
        self.assertLessEqual(len(li), pc.LOOSE_N)
        self.assertEqual(min(li), n0)                                        # appended: earlier indices keep theirs
        band = pc.loose_band(t, s)
        l1 = lambda tm: sum(float((tm or {}).get(k, 0.0)) for k in pr.L1_TERMS)
        l1_best = min(l1(t.terms[i]) for i in range(n0) if pc.in_lock(t, i))
        prio = pr.part_weights(t, s)
        for i in li:
            self.assertLessEqual(float(t.penalty[i]), t.pen_lock + band + 1e-9)
            self.assertLessEqual(l1(t.terms[i]), l1_best + 1e-6)
            self.assertTrue(np.allclose(np.asarray(t.orients[i]) @ np.asarray(t.orients[i]).T, np.eye(3), atol=1e-6))
            self.assertAlmostEqual(pr.hp_penalty(t, t.orients[i], prio, with_xsec=True)[0], float(t.penalty[i]), places=6)
        self.assertIs(self.pk.add_loose(t), li)                              # once per part

    def test_price_in_J(self):
        """a loosened copy pays a soft price in Js (no requirement unit), growing with its excess; the same orientation
        on a relaxed copy (it fitted in no locked one: L0) stays a requirement unit of J1"""
        t, s = self.t, self.s
        li = sorted((i for i in self.pk.add_loose(t) if not pc.in_lock(t, i)), key=lambda i: float(t.penalty[i]))
        ctx = pc.JobContext.default(s)

        def lay(i, turn=None):
            R = np.asarray(t.orients[i], float)
            lo, hi = pc.orient_ext(t, i)
            tr = np.array([60.0, 60.0, 20.0]) - lo
            p = pc.Placement(t, 1, R, tr, 99.0, None, i, lo + tr, hi + tr, 5.0)
            p.turn = turn
            return [p]
        i_lock = int(np.argmin(t.penalty[:t.n_free]))
        J0, _, d0 = pc.objective(lay(i_lock), [], ctx, detail=True)
        Ja, _, da = pc.objective(lay(li[0]), [], ctx, detail=True)
        Jb, _, db = pc.objective(lay(li[-1]), [], ctx, detail=True)
        self.assertEqual(da["J1"], d0["J1"])                                 # soft: no L1 unit
        self.assertTrue(pc.is_loose(lay(li[0])[0]))
        q = max(ctx.part(t)["q"], pc.LOOSE_QMIN)
        ex = float(t.penalty[li[0]]) - t.pen_lock
        extra = da["raw"]["quality"] - d0["raw"]["quality"]
        self.assertAlmostEqual(extra, q * (float(t.penalty[li[0]]) - float(t.penalty[i_lock])) + pc.loose_price(s) * q * ex, places=3)
        if float(t.penalty[li[-1]]) > float(t.penalty[li[0]]) + 1e-6:
            self.assertGreater(db["raw"]["quality"], da["raw"]["quality"])
        relaxed = lay(li[0], turn=dict(stage="test", locked_tried=1, locked_n=1, lo=np.zeros(3), before=[]))
        self.assertFalse(pc.is_loose(relaxed[0]))
        self.assertGreaterEqual(pc.objective(relaxed, [], ctx, detail=True)[2]["J1"], pc.L1_UNIT["relaxed"])
        terms = pc.loose_terms(t, li[0], s)
        self.assertTrue(all(d > 0 and k in pr.ORIENT_TERMS for k, _, d, _ in terms))


class MakeRoomTest(unittest.TestCase):
    def test_left_over_copy_gets_room(self):
        """L0 (USER 2026-12-03: not placing all parts is the absolute last resort): two 85 x 60 x 30 mm blocks fit side by
        side in a 190 x 80 mm floor, but not when the first stands in the middle - make room moves it and places both"""
        import trimesh
        s = settings(box=(210.0, 100.0, 60.0), wall_xy=10.0, wall_z=10.0, wall_top=10.0, gap=5.0, loosen="off",
                     cage_small=False)
        pk = pc.Packer(s, log=None)
        t = pc.Template(name="blk", source="blk.stl", mesh=trimesh.creation.box((85.0, 60.0, 30.0)), qty=2, uid="blk")
        pc.analyze(t)
        pk.prepare(t)
        pk.ctx = ctx = pc.JobContext.default(s)
        i = int(np.argmin(t.penalty[:t.n_free]))
        K = pk.kernel(t, i)[0]
        lo_v, hi_v = np.asarray(pk.in_lo), np.asarray(pk.in_hi)
        abc = (int((lo_v[0] + hi_v[0] - K.shape[0]) // 2), int(lo_v[1]), int(lo_v[2]))     # in the middle of the floor
        res = pk._try(t, i, abc, [], pk.lim_lo, pk.lim_hi, pk.part_gap(t))
        self.assertIsNotNone(res)
        R, tr, d, obj, vlo, vhi, _ = res
        g = pk.part_gap(t)
        first = pc.Placement(t, 1, R, tr, d, obj, i, vlo, vhi, g, tuple(abc), pk.dil_of(g))
        fc = pc.FloorCompactor(pk, [t], [first], [(t, 2)], ctx=ctx)
        self.assertEqual(fc.refill(), 0)                                    # no room as it stands
        added, tries = fc.make_room(max_tries=20)
        self.assertEqual((added, len(fc.placed), fc.unplaced), (1, 2, []))
        a, b = fc.placed
        self.assertTrue(a.hi[0] + 5.0 - 1e-6 <= b.lo[0] or b.hi[0] + 5.0 - 1e-6 <= a.lo[0])   # side by side, gap kept


class LoosenJobTest(unittest.TestCase):
    """a box that the parts fill (scarce, everything fits), packed with loosening 'more' and a 40 s compaction (where a
    tube laid down one step below its best orientation lowered the build by ~13 mm in the owner's check): every loosened
    copy within its band, listed with its price and risks, none counted as relaxed, the audit without a FAIL, the
    reports written; with loosening off a part gets no loosened orientations at all. The compaction is time-budgeted:
    on a slow machine it may loosen nothing - the checks then hold for an empty list."""

    @classmethod
    def setUpClass(cls):
        import knapsack_audit as pa
        tpl = (pc.load_file(R_ / "bracket_holes.step", 8) + pc.load_file(R_ / "tube_60x40.step", 6)
               + pc.load_file(R_ / "block_60.step", 2) + pc.load_file(R_ / "rod_150.step", 3))
        s = settings(box=(220.0, 180.0, 220.0), optimizer_evals=40, run_time="quick", loosen="more", orient_level="normal",
                     compact_time=40.0)
        cls.tmp = Path(tempfile.mkdtemp())
        summ, placed, unplaced = pc.pack(tpl, s, str(cls.tmp / "k"), "tessellated", False, log=lambda m: None, formats=())
        cls.res = (summ, placed, unplaced, pa.audit(summ, placed, unplaced, tpl, s), s, tpl)

    def test_off(self):
        s = settings(box=(220.0, 180.0, 220.0), optimizer_evals=10, run_time="quick", loosen="off")
        tpl = pc.load_file(R_ / "tube_60x40.step", 3)
        with tempfile.TemporaryDirectory() as d:
            summ, placed, _ = pc.pack(tpl, s, str(Path(d) / "k"), "tessellated", False, log=lambda m: None, formats=())
        self.assertEqual((summ["loosened"]["mode"], summ["loosened"]["copies"]), ("off", []))
        self.assertFalse(getattr(tpl[0], "loose_idx", None))
        self.assertFalse(any(pc.is_loose(p) for p in placed))

    def test_more(self):
        summ, placed, unplaced, rows, s, tpl = self.res
        lz = summ["loosened"]
        self.assertEqual(lz["mode"], "more")
        self.assertIn("loosen", summ["compaction"]["moves"])
        names = {c["copy"] for c in lz["copies"]}
        self.assertEqual(names, {p.name for p in placed if pc.is_loose(p)})
        for c in lz["copies"]:
            self.assertGreater(c["excess"], 0.0)
            self.assertLessEqual(c["excess"], lz["band"][c["part"]] + 1e-3)
            self.assertGreater(c["price"], 0.0)
            self.assertTrue(all(tm["risk"] for tm in c["terms"]))
        self.assertFalse(names & set(summ.get("relaxed_orientation") or []))
        bad = [(r["rule"], r["part"], r["note"][:120]) for r in rows if r["status"] in ("FAIL", "ERROR")]
        self.assertEqual(bad, [])
        per = {r["part"]: r for r in summ.get("parts") or [] if r.get("placed")}
        for n in names:
            self.assertTrue(per[n]["loosened"] and not per[n]["relaxed"], n)
        for m in lz["moves"]:                                           # every recorded loosening lowered J
            if "J" in m:
                self.assertLess(m["J"][1], m["J"][0] + 1e-9, m)
        if names:                                                       # the audit says so, as a WARN of ORI-lock
            self.assertTrue(any(r["rule"] == "ORI-lock" and r["status"] == "WARN" and "LOOSEN" in r["note"] for r in rows))

    def test_reports(self):
        import knapsack_report as kr
        summ, placed, unplaced, rows, s, tpl = self.res
        pdf = kr.write_part_report_pdf(summ, placed, unplaced, tpl, s, self.tmp / "parts.pdf", audit=rows)
        self.assertTrue(Path(pdf).stat().st_size > 10_000)
        self.assertNotEqual(kr._loosen_text(summ), "-")


if __name__ == "__main__":
    unittest.main()
