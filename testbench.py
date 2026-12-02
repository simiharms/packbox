#!/usr/bin/env python3
"""
knapsack testbench 4 - packs test jobs and audits every finished layout against the rule book, 1:1 per rule id
(knapsack_audit), isolated (one part per job, scenarios for one rule) and holistic (many parts per job), on parametric
test parts of every rule class (knapsack_testparts) and on your own files.

    python testbench.py --profile quick                  # smoke test: few classes, one format, short budgets
    python testbench.py --profile standard --random 8    # every class and goal, every scenario
    python testbench.py PARTS_DIR --profile quick        # your STEP / STL / 3MF files too (optional parts.csv)
    python testbench.py --profile quick --api            # plus a smoke test of the app endpoints

Jobs (--jobs, default all but api):
  parts    the rule-book analysis of every test part (classes, holes, cavities, thin walls) vs. what was built
  issue    issue map (knapsack_rules.issue_map) of test parts in known orientations, consistent with hp_penalty
  region   face regions (segment_region): stop at sharp edges, do not swallow a smooth part
  single   one part per job: class x goal x quality, audited
  holistic many parts per job and rule scenarios: per-part grouping (one plane, further levels), thermal start /
           finish, orientation lock and relaxed search, floor modes, materials, scarce volume, audited
  trap     optimizer traps: instances with a known better layout that greedy placement misses; traps of the rule
           hierarchy and of grouped levels (job files in test/traps: a plate that must fit, grouped plates on one
           level, grouped rings on no more levels than needed); static checks of the level quota under a 45 deg Z
           spin and of the tiered objective's bounds
  robust   open mesh, inverted normals, multi-body, tiny, oversize, inch-scale: load and pack without a crash
  random   --random N parts of random kinds, sizes, orientations and formats: analysis + one holistic job
  api      the app's endpoints on an in-process server (404 / 501 = FAIL; INFO and skipped with --lenient)

PARTS_DIR/parts.csv sets quantities and part settings (v2 format, plus grouping):
    file,qty,goal,critical,holes_critical,quality,gap,cosmetic,grouping
    bracket.step,4,accuracy,1,1,,,,grouped

Output (folder -o): report.html (rule x status matrix with sources, issues by severity, jobs), results.csv /
results.json (one row per check), jobs.csv. Statuses as in knapsack_audit: FAIL = hard rule broken or a bug, ERROR =
a check or a job raised, WARN = rule not met but allowed by the settings, AMBIG = the guides do not decide (K*),
PASS, INFO = measurement / not applicable. Exit code 1 when any row is FAIL or ERROR.

Learning (knapsack_learn) stays out: no job writes learning data or packs with a learned model (learn_log off,
use_learned off), so the results depend on the code alone and your learning folder gets no test jobs; the app smoke
test keeps its learning folder in OUT/api_work/learning.
"""
from __future__ import annotations

import argparse, csv, html, importlib.util, json, math, os, socket, sys, threading, time, traceback
import urllib.error, urllib.request
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import knapsack_core as pc
import knapsack_audit as pa
import knapsack_testparts as tp
from knapsack_rules import RULE_BY_ID, EMPHASIS_PRESETS

STATUSES = pa.STATUSES
SEVERITY = {s: i for i, s in enumerate(STATUSES)}
# testbench checks besides the audit's rule ids and invariants: id -> (what is checked, sources)
TB_CHECKS = {
    "PARTS": ("Test parts: the rule-book analysis finds the classes, holes, cavities and thin walls that were built",
              ["PB", "knapsack_rules.UNDEFINED_TERMS"]),
    "ISSUE-MAP": ("Issue map of test parts in known orientations: expected problems coloured, none unexpected, "
                  "consistent with hp_penalty", ["PB", "knapsack_rules.ISSUES"]),
    "REGION": ("Picked face region stops at sharp edges and does not swallow a smooth-everywhere part",
               ["USER 2026-10-17 (requirement 4)"] + RULE_BY_ID["U-FACE"]["sources"][:2]),
    "TRAP": ("Optimizer trap: the known better layout is found (all parts placed, height within the known one)",
             ["USER 2026-10-17 (requirement 3)", "DESIGN 3.5"]),
    "HIER-FIT": ("Rule hierarchy trap: a part whose fused-area profile costs a lot (L4) is placed all the same - fitting "
                 "every part (L0) comes first", ["knapsack_rules.LEVELS", "USER 2026-10-17"]),
    "HIER-GROUP": ("Rule hierarchy trap: grouped copies share one level (U-GROUP, L1) against the thermal pull (P-JUMPS, "
                   "L4); the greedy placement too at the strongest floor and thermal genes", ["knapsack_rules.LEVELS",
                                                                                            "USER 2026-10-17", "HP56 p17"]),
    "GROUP-RING": ("Grouped rings: no more base levels than needed - a centred first copy must not block its level",
                   ["USER 2026-10-17", "HP56 p17"]),
    "GROUP-LEVELS": ("Holistic grouped families: base levels vs. the audit's needed count (U-GROUP 'levels vs needed')",
                     ["USER 2026-10-17", "HP56 p17"]),
    "NEST-BOX": ("Cavity nesting: small parts that fit only inside an open box are placed in it, each one able to come "
                 "out after unpacking and listed in summary.nesting; with nest_cavities off they do not fit",
                 ["USER 2026-10-19", "P-NEST"]),
    "NEST-GROUP": ("Precise cavities and grouping: 4 grouped cups fit side by side in an open box only at the tight "
                   "spacing; a second level above the box is possible - one level expected (U-GROUP), every cup nested",
                   ["USER 2026-10-19", "P-NEST", "USER 2026-10-17", "HP56 p17"]),
    "NEST-TUBE": ("Precise cavities: solid pins D16 (dense, 10 mm gap) fit only inside an open tube D50 / 42 with 13 mm "
                  "of room around them - closer than v5's conservative voxel spacing: the packer's spacing (about the "
                  "gap, exact-checked) or the tight search of P-NEST finds the room; with nest_cavities off the tube is "
                  "left out",
                  ["USER 2026-10-19", "P-NEST"]),
    "NEST-CLOSED": ("Cavity nesting: the closed void of a hollow part stays empty (the small parts go on top of it)",
                    ["USER 2026-10-19", "P-NEST"]),
    "NEST-LIP": ("Cavity nesting: no part behind a lip - cups wider than a box's opening never go inside it, every part "
                 "placed (v4 put a cup inside)", ["USER 2026-10-19", "P-NEST"]),
    "NEST-RING": ("Cavity nesting: no ring around a peg - the ring is not threaded onto a spool's shaft, every part "
                  "placed (v4 put it there)", ["USER 2026-10-19", "P-NEST"]),
    "NEST-AUDIT": ("Hand-made layouts: the audit's P-NEST FAILs a cup trapped behind a box's lip and passes it in an "
                   "open box; knapsack_core.detangle_ok gives a direction or None (open box / lip / ring on a shaft); "
                   "three frames linked as a set (no two linked) fail the engine's final check and the audit",
                   ["USER 2026-10-19", "P-NEST"]),
    "QUOTA-SPIN": ("The level quota of a grouped family does not drop when its copies use a 45 deg Z spin (engine "
                   "level_quota, audit level_need)", ["PB", "HP56 p17"]),
    "TIER-BOUNDS": ("Static bounds of the tiered objective: Js < SOFT_CAP < every L1 unit < an unplaced part; the "
                    "placement's saturated thermal pull below a grouped copy's level step", ["knapsack_rules.LEVELS", "PB"]),
    "ROBUST": ("Broken, multi-body, tiny, oversize and inch-scale files load (or fail clearly) and pack", ["PB"]),
    "LOAD": ("Part files load and are analysed", ["PB"]),
    "CRASH": ("The packing job finishes without an exception", ["PB"]),
    "API": ("App endpoints answer on an in-process server", ["DESIGN 4.1"]),
}
ALL_IDS = list(pa.CHECK_IDS) + list(TB_CHECKS)

ALL_KINDS = tuple(tp.KINDS)
PROFILES = {
    # single-part jobs: kinds x goals x qualities; holistic jobs (rule scenarios) and traps by name; formats of the
    # test parts (single jobs use one per kind, in turn); engine: orientation search and the time budget per stage (s)
    "quick": dict(kinds=("plate", "bracket", "rod_short", "thinwall_box", "mushroom", "relief_emboss"),
                  goals=("balanced",), qualities=(0.5,),
                  holistic=("mix", "tpu", "pa12w", "flat_parallel", "group_plane", "group_levels", "thermal_ends",
                            "orient_lock", "orient_relax"),
                  traps=("centre", "hier_fit", "hier_group", "group_ring", "nest_box", "nest_group", "nest_tube", "nest_closed", "nest_lip",
                         "nest_ring"),
                  formats=("stl",), orient="fast", budget=4.0),
    "standard": dict(kinds=ALL_KINDS, goals=("look", "accuracy", "mechanical"), qualities=(0.5,),
                     holistic=("mix", "floor_always", "floor_off", "pa12w", "tpu", "scarce", "flat_parallel", "group_plane",
                               "group_levels", "thermal_ends", "jump_limits", "orient_lock", "orient_relax", "orient_norelax"),
                     traps=("centre", "plates", "hier_fit", "hier_group", "group_ring", "nest_box", "nest_group", "nest_tube", "nest_closed",
                            "nest_lip", "nest_ring"), formats=("step", "stl", "3mf"),
                     orient="normal", budget=15.0),
    "full": dict(kinds=ALL_KINDS, goals=("balanced", "look", "accuracy", "mechanical"), qualities=(0.2, 0.8),
                 holistic=None, traps=None, formats=("step", "stl", "3mf"), orient="normal", budget=40.0),
}
MIX = [("plate", 4, dict(grouping="grouped")), ("bracket", 2, {}), ("rod_short", 2, dict(grouping="scattered")),
       ("mushroom", 1, {}), ("thinwall_box", 1, {})]
HOLISTIC = {
    # name: (parts [(kind, qty, extra part rules)], settings, what the job exercises)
    "mix": (MIX, dict(floor_mode="auto"), "per-part grouping (grouped plates, scattered rods), floor auto, PA12"),
    "floor_always": (MIX, dict(floor_mode="always"), "floor rule always on: low build (the settle pass may raise J)"),
    "floor_off": (MIX, dict(floor_mode="off"), "floor rule off: height free, quality first"),
    "pa12w": ([("plate", 2, {}), ("relief_deboss", 2, {}), ("bracket", 1, {}), ("thinwall_box", 1, {})],
              dict(material="PA12W", print_profile="standard"), "PA12W: tiger stripes, no flat down faces (O-TIGER, O-MATSURF)"),
    "tpu": ([("plate", 2, dict(grouping="grouped")), ("bracket", 2, {}), ("cone", 1, {})],
            dict(material="TPU", floor_mode="always"), "TPU: the normal gap (no TPU gap in v4), horizontal sections (O-MATSURF, K31)"),
    "scarce": ([("dense_block", 4, dict(grouping="grouped")), ("hollow_box", 3, {}), ("plate", 4, {})],
               dict(box=(240.0, 200.0, 130.0)), "scarce volume: floor rule binding, no droppable part left"),
    "dense_fr": ([("dense_block", 3, {}), ("cone", 2, {}), ("sphere", 2, {})], dict(material="PA12FR", print_profile="fast"),
                 "PA12FR: no centre pull for dense parts (K11), Fast profile limits"),
    "flat_parallel": ([("plate", 6, dict(priority="mechanical"))], {}, "C-PARALLEL: >= 4 flat mechanical parts get the dense gap"),
    "critical": ([("bracket", 2, dict(critical=True)), ("plate", 2, {}), ("rod_long", 1, {})], {},
                 "critical parts centred and low (U-CRIT), long rod along Y (O-LONGY)"),
    # ---- scenarios of the v4 rules
    "group_plane": ([("bracket", 6, dict(grouping="grouped")), ("tube", 4, dict(grouping="grouped")), ("sphere", 2, {})],
                    dict(box=(300.0, 220.0, 220.0)), "U-GROUP: two grouped families side by side, bottoms in one plane "
                    "(LEVEL_TOL 1 mm), shuffled XY (P-NOARRAY), one orientation up to Z spins"),
    "group_levels": ([("pins_block", 12, dict(grouping="grouped"))], dict(box=(150.0, 110.0, 80.0)),
                     "U-GROUP: a family that does not fit one level - a further level only when the levels below are full, a "
                     "similar number per level (HP56 p17)"),
    "thermal_ends": ([("ribbed_panel", 1, {}), ("plate", 3, {}), ("cone", 2, {}), ("sphere", 2, {})],
                     dict(box=(300.0, 220.0, 220.0)), "P-JUMPS: start and finish small (first / last 3 mm <= 1x the "
                     "reference area), no peaks, interior jumps; big flat faces"),
    "jump_limits": ([("plate", 3, {}), ("hollow_box", 2, {}), ("cone", 2, {})],
                    dict(box=(300.0, 220.0, 220.0), print_profile="fast", jump_1mm=0.30, jump_5mm=0.20, peak_x=1.3),
                    "P-JUMPS / JUMPS: adjustable knapsack defaults reach the engine (Fast: 1 mm limit +0.10)"),
    "orient_lock": ([("bracket", 2, dict(load_axis=[1.0, 0.0, 0.0])), ("rod_short", 2, {}), ("relief_deboss", 1, {}),
                     ("cone", 1, {})], dict(box=(300.0, 220.0, 220.0), quality=0.8),
                    "ORI-lock: quality 0.8, roomy box - every copy in its best orientation (+ Z spins); U-LOAD"),
    "orient_relax": ([("plate", 9, {})], dict(box=(90.0, 110.0, 87.0), quality=0.8),
                     "ORI-lock: standing plates (the locked orientation) fill the floor, the copies left over fit only "
                     "lying flat on top - the relaxed search (relax_orientation) may change those copies only (no more "
                     "copies above the lock than the locked search left over: summary relaxed_search)"),
    "orient_norelax": ([("plate", 9, {})], dict(box=(90.0, 110.0, 87.0), quality=0.8, relax_orientation=False),
                       "ORI-lock: as orient_relax with relax_orientation off - the copies stay locked, the rest unplaced"),
}
# optimizer traps: two (or four) parts that fit only in one arrangement; greedy placement with the centre pull of
# critical / warpage-prone parts takes the middle with the first one. Box: walls 10 / floor 5 / top 10 mm.
TRAPS = {
    # name: (kind, params, qty, part rules, box, known layout)
    "centre": ("dense_block", dict(A=60.0, B=60.0, C=30.0), 2, dict(critical=True), (153.0, 83.0, 57.0),
               "two critical 60 x 60 x 30 blocks side by side along X (10 mm apart); usable height 42 mm: no stacking, "
               "no standing up"),
    "plates": ("plate", dict(L=100.0, W=80.0, T=4.0), 4, dict(critical=True), (228.0, 188.0, 27.0),
               "four 100 x 80 x 4 plates in a 2 x 2 grid on the floor; usable height 12 mm"),
}
# traps of the rule hierarchy (knapsack_rules.LEVELS: J = J0 + J1 + Js, fitting first) and of grouped levels: job files
# with STL fixtures in test/traps, or built here (group_ring). Deterministic: an evaluation budget, not a time budget
TEST_DIR = Path(__file__).parent / "test"
TRAP_DIR = TEST_DIR / "traps"
TRAP_EVALS = 60
JOB_TRAPS = {
    # name: (check id, job file in TRAP_DIR or None (built here), the known layout)
    "hier_fit": ("HIER-FIT", "hier_fit.json", "all 5 placed in 380 x 284 x 280: the 300 x 240 x 3 plate flat (upright "
                 "only) and four D50 x 260 tubes; the plate's fused-area jumps (L4) must not leave it out (L0)"),
    "hier_group": ("HIER-GROUP", "hier_group.json", "the 4 grouped 100 x 80 x 3 plates side by side on one level, four "
                   "D50 x 200 tubes beside them in 380 x 284 x 380; the greedy placement too at STRATEGIES[4] (floor "
                   "x2.5) and STRATEGIES[10] (thermal x2)"),
    "group_ring": ("GROUP-RING", None, "6 grouped annuli OD 146 / ID 126 / 3 mm (warpage-prone plates, centre pull) "
                   "with 2 lid stems and a lower leg (test/) in 380 x 284 x 380: 2 rings side by side per level, 3 "
                   "levels - a centred first ring leaves 107 mm per side and blocks its level"),
    # P-NEST (USER 2026-10-19): cavities of other parts, only where a part can be taken out after unpacking
    "nest_box": ("NEST-BOX", "nest_box.json", "an open box 120 x 120 x 70 (walls 4 mm, upright) and 4 cups 46 x 46 x 30 "
                 "in 150 x 150 x 100: the cups fit only inside the box (two of them stacked) - all 5 placed, every cup "
                 "comes out upwards; with nest_cavities off they cannot go in"),
    "nest_tube": ("NEST-TUBE", "nest_tube.json", "an open tube D50 / 42 x 200 (upright) and 2 solid pins D16 x 80 (dense: "
                  "10 mm gap) in 75 x 75 x 225: the only room for the pins is inside the tube, 13 mm around them - the "
                  "packer's spacing (10.5 mm here) or the tight search finds it (v5's 12 mm + a voxel closed it); all 3 "
                  "placed, both pins in the tube, coming out at its ends; with nest_cavities off the tube is left out"),
    "nest_group": ("NEST-GROUP", "nest_group.json", "the open box and 4 cups grouped (U-GROUP) in 150 x 150 x 110: side "
                   "by side in the box they keep 6 mm, closer than the packer's spacing, while a second "
                   "level above the box has room - all 5 placed, every cup in the box on one level (v5.0: two levels, "
                   "J1 + 500)"),
    "nest_closed": ("NEST-CLOSED", "nest_closed.json", "a closed hollow box 120 x 120 x 70 (walls 4 mm) and 4 cups in "
                    "150 x 150 x 130: the void would be the lowest room, but it is closed - all 5 placed, the cups on top"),
    "nest_lip": ("NEST-LIP", "nest_lip.json", "a box 120 x 120 x 70 whose top has a 40 x 40 opening and 2 cups 46 x 46 x 30 "
                 "in 150 x 150 x 130: the lowest room for a cup is inside, behind the lip, where it could never come "
                 "out - all 3 placed, no pair that cannot come apart (v4: a cup inside the box)"),
    "nest_ring": ("NEST-RING", "nest_ring.json", "a spool (two discs D60 on a tube shaft D20, 120 mm long) and a ring OD 50 / "
                  "ID 40 / 20 (orientation free) in 144 x 84 x 100: the lowest room for the ring is around the shaft, "
                  "between the discs - both placed, the ring not threaded on the shaft (v4: around the shaft)"),
}
NEST_TRAPS = {"NEST-BOX", "NEST-GROUP", "NEST-TUBE", "NEST-CLOSED", "NEST-LIP", "NEST-RING"}
RING = dict(od=146.0, id=126.0, h=3.0, qty=6, box=(380.0, 284.0, 380.0),
            fillers=(("F_lid_stem.stl", 2), ("F_lower_leg.stl", 1)))
# greedy placements checked besides the packing job: knapsack_optimizer.STRATEGIES indices (None: the seed-0 greedy run
# pack() starts from) - the strongest floor (x2.5) and thermal (x2) genes for the grouped plates, the plain greedy for
# the rings (without the room look-ahead it opens one level per ring)
TRAP_GREEDY = {"hier_group": (4, 10), "group_ring": (None,)}
# holistic jobs with grouped families: the GROUP-LEVELS row when a family has more base levels than the audit's needed
# count - FAIL (expected to hold) or WARN (a known gap: a joint re-placement of more than two copies' levels); a FAIL
# of the audit's joint test (room found) stays a FAIL either way
HOLISTIC_LEVELS = {"group_levels": "FAIL", "group_plane": "WARN"}


# =========================================================================== helpers
def row(job, part, rule, status, value="", expected="", note=""):
    return dict(job=job, part=str(part), rule=rule, status=status, value=str(value), expected=str(expected), note=str(note),
                source="; ".join(TB_CHECKS[rule][1] if rule in TB_CHECKS else pa.sources_of(rule)))


def settings_for(a, prof, **kw):
    """engine settings of a job: deterministic (1 attempt), short budgets of the profile, few workers; no learning
    (no learning data written, no learned model used: the user's learning folder and its activated model stay out)"""
    b = float(prof["budget"])
    d = dict(box=tuple(a.box), orient_level=prof["orient"], attempts=1, workers=a.workers, optimizer_time=b,
             cs_time=max(1.0, b / 2), compact_time=max(1.0, b / 2), learn_log=False, use_learned="off")
    d.update(kw)
    return pc.Settings.from_dict(d)


def settings_text(s):
    return (f"{s.priority_text()} q={s.quality:g} {s.material} {s.print_profile} floor={s.floor_mode} grouping={s.grouping} "
            f"relax={'on' if s.relax_orientation else 'off'} jumps={s.jump_1mm:g}/{s.jump_5mm:g}/{s.peak_x:g} "
            f"box={'x'.join(f'{x:g}' for x in s.box)} {s.orient_level}")


def load_part(part, fmt, qty=1, rules=None):
    """templates of one TestPart file with its rules (plus extra rules) and quantity"""
    r = dict(part.rules); r.update(rules or {})
    ts = pc.load_file(part.files[fmt], qty, "solid", r)
    for t in ts:
        t.qty = qty
    return ts


def optimizer_available():
    return importlib.util.find_spec("knapsack_optimizer") is not None


# =========================================================================== jobs
LAST = {}                                # the layout of the last packing job (run_job): placed, unplaced, summary


def run_job(name, templates, settings, outdir, log, write_files=False, kind="single"):
    """pack, audit, (rows, job row). An exception of the engine gives a CRASH row. The layout stays in LAST."""
    t0 = time.time()
    LAST.clear()
    for t in templates:                                  # fresh caches: every job prepares its own orientations
        t.pts = None; t.kernels = {}; t.profiles = {}
    requested = sum(int(t.qty) for t in templates)
    try:
        summ, placed, unplaced = pc.pack(templates, settings, str(outdir / name / name), "tessellated", preview=write_files,
                                         log=lambda m: None, formats=("png",) if write_files else ())
    except Exception as ex:
        log(f"  {name}: CRASH {type(ex).__name__}: {ex}")
        return [row(name, "-", "CRASH", "ERROR", f"{type(ex).__name__}: {ex}", "no exception",
                    traceback.format_exc()[-1500:])], None
    t1 = time.time()
    LAST.update(placed=placed, unplaced=unplaced, summary=summ)
    rows = [dict(r, job=name) for r in pa.audit(summ, placed, unplaced, templates, settings)]
    rows.append(row(name, "-", "CRASH", "PASS", f"packed in {t1 - t0:.1f} s, audited in {time.time() - t1:.1f} s", "no exception"))
    real = [p for p in placed if p.template.source != pa.CAGE_SOURCE]
    ob, op = summ.get("objective") or {}, summ.get("optimizer") or {}
    cnt = {s: sum(1 for r in rows if r["status"] == s) for s in ("FAIL", "ERROR", "WARN", "AMBIG")}
    mg = summ.get("min_gap_mm")
    jr = dict(job=name, kind=kind, parts=requested, placed=len(real), unplaced=len(unplaced),
              unplaced_parts=", ".join(sorted({t.name for t, _ in unplaced})),
              height_mm=round(float(summ.get("used_height_mm") or 0.0), 1),
              min_gap_mm=round(float(mg), 2) if mg is not None and np.isfinite(mg) else "",
              # packing density as B-DENSITY and the report use it (HPSS): of the build volume up to the highest part
              density_pct=round(100 * float((summ.get("density") or {}).get("used") or 0.0), 2),
              box_fill_pct=round(100 * float(summ.get("fill_ratio") or 0.0), 2), J=ob.get("J", ""),
              optimizer=f"{op.get('method', '')} {op.get('evaluations', '')}".strip(), seconds=round(time.time() - t0, 1),
              fail=cnt["FAIL"] + cnt["ERROR"], warn=cnt["WARN"], ambig=cnt["AMBIG"], settings=settings_text(settings),
              preview=(summ.get("files") or {}).get("png", ""))
    log(f"  {name}: {len(real)}/{requested} placed, {jr['seconds']} s, {jr['fail']} FAIL/ERROR, {cnt['WARN']} WARN")
    return rows, jr


def job_parts_check(parts, formats, log):
    """PARTS rows: knapsack_testparts.verify of every class part in the given formats"""
    sub = []
    for p in parts:
        sub.append(tp.TestPart(p.kind, p.name, {f: v for f, v in p.files.items() if f in formats}, p.expect, p.rules,
                               p.params, p.group, p.note))
    out = []
    for r in tp.verify(sub):
        out.append(row("parts", f"{r['part']}.{r['format']}", "PARTS" if r["check"] != "load" else "LOAD", r["status"],
                       f"{r['check']}: {r['value']}", r["expected"], r["note"]))
    log(f"  parts: {len(out)} checks, {sum(1 for r in out if r['status'] != 'PASS')} not PASS")
    return out


def job_issue(out, formats, log):
    rows = []
    for part in tp.issue_parts(out / "issue", formats):
        for fmt in part.files:
            try:
                for r in tp.check_issue_part(part, fmt):
                    rows.append(row("issue", f"{r['part']}.{fmt}", "ISSUE-MAP", r["status"], f"{r['check']}: {r['value']}",
                                    r["expected"], r["note"]))
            except Exception as ex:
                rows.append(row("issue", f"{part.name}.{fmt}", "ISSUE-MAP", "ERROR", f"{type(ex).__name__}: {ex}", "runs",
                                traceback.format_exc()[-900:]))
    log(f"  issue map: {len(rows)} checks, {sum(1 for r in rows if r['status'] != 'PASS')} not PASS")
    return rows


def job_region(out, log):
    """segment_region from the picked point on the engine's own mesh of each format (STEP tessellated by the core)"""
    rows = []
    for part in tp.region_parts(out / "region"):
        for fmt, path in part.files.items():
            try:
                m = pc.load_file(path, 1)[0].mesh
                st, val, exp = tp.check_region(part, m)
                rows.append(row("region", f"{part.name}.{fmt}", "REGION", st, val, exp, part.note))
            except Exception as ex:
                rows.append(row("region", f"{part.name}.{fmt}", "REGION", "ERROR", f"{type(ex).__name__}: {ex}", "runs",
                                traceback.format_exc()[-900:]))
    log(f"  regions: {len(rows)} checks, {sum(1 for r in rows if r['status'] != 'PASS')} not PASS")
    return rows


def job_robust(a, prof, out, log):
    """load every robustness file; pack all that loaded in one job (the oversize part must come back unplaced)"""
    rows, ts = [], []
    for part in tp.robust_parts(out / "robust"):
        for fmt, path in part.files.items():
            try:
                got = pc.load_file(path, 1)
            except Exception as ex:                       # a clear message is acceptable for a broken file
                rows.append(row("robust", part.name, "ROBUST", "WARN", f"load: {type(ex).__name__}: {ex}", "loads", part.note))
                continue
            e, bad = part.expect, []
            if "templates" in e and len(got) != e["templates"]:
                bad.append(f"{len(got)} templates (expected {e['templates']})")
            if "watertight" in e and bool(got[0].info.get("watertight")) != e["watertight"]:
                bad.append(f"watertight {got[0].info.get('watertight')} (expected {e['watertight']})")
            rows.append(row("robust", part.name, "ROBUST", "FAIL" if bad else "PASS",
                            f"{len(got)} template(s), dims {got[0].info.get('dims')}, classes {got[0].info.get('classes') or '-'}",
                            "loads; " + ", ".join(f"{k} {v}" for k, v in e.items()), "; ".join(bad) or part.note))
            ts += got
    if ts:
        st = settings_for(a, prof)
        res, jr = run_job("robust", ts, st, out / "jobs", log, False, "robust")
        over = [t for t in ts if t.name.startswith("robust_oversize")]
        if jr is not None and over:
            # it must come back unplaced only when it fits in no orientation: longer than the usable space diagonal
            inner = np.array(st.box, float) - [2 * st.wall_xy, 2 * st.wall_xy, st.wall_z + st.wall_top]
            L, diag = float(np.ptp(np.asarray(over[0].mesh.vertices), axis=0).max()), float(np.linalg.norm(inner))
            ok = "robust_oversize" in jr["unplaced_parts"]
            if L > diag:
                rows.append(row("robust", "robust_oversize", "ROBUST", "PASS" if ok else "FAIL",
                                f"unplaced: {jr['unplaced_parts'] or 'none'}",
                                f"the {L:.0f} mm part (usable space diagonal {diag:.0f} mm) is reported unplaced",
                                "" if ok else "a part that fits in no orientation was not reported unplaced"))
            else:
                rows.append(row("robust", "robust_oversize", "ROBUST", "INFO", f"unplaced: {jr['unplaced_parts'] or 'none'}",
                                f"part longer than the usable space diagonal ({diag:.0f} mm)",
                                f"the {L:.0f} mm part fits this box diagonally: no expectation"))
        rows += res
        return rows, jr
    return rows, None


def job_trap(name, a, prof, out, log):
    """the trap job; without knapsack_optimizer the trap is skipped (INFO) and only the greedy result is reported, to
    show the instance is a trap for this engine"""
    kind, params, qty, rules, box, known = TRAPS[name]
    part = tp.make(kind, out / "trap", ("stl",), name=f"trap_{name}", **params)
    ts = load_part(part, "stl", qty, rules)
    # the trap boxes are sized for 6.0's clearances (dense parts 10 mm apart, 5 mm to the floor): 6.1's defaults
    # (15 / 10 mm) would change the instance, not test the optimizer
    s = settings_for(a, prof, box=box, optimizer_time=max(10.0, 2 * float(prof["budget"])), dense_gap=10.0, wall_z=5.0)
    res, jr = run_job(f"trap_{name}", ts, s, out / "jobs", log, False, "trap")
    if jr is None:
        return res, None
    ok = jr["placed"] == qty and jr["unplaced"] == 0
    got = f"{jr['placed']}/{qty} placed, height {jr['height_mm']} mm, optimizer {jr['optimizer'] or '-'}"
    if not optimizer_available():
        res.append(row(f"trap_{name}", part.name, "TRAP", "INFO", got, known,
                       "knapsack_optimizer is not importable yet (DESIGN 3.5): trap skipped; "
                       + ("greedy placement already finds the layout" if ok else "greedy placement misses it: the trap holds")))
        return res, jr
    l0 = [r for r in res if r["rule"] in ("INV-box", "INV-gap", "C-BOX", "C-GAP") and r["status"] == "FAIL"]
    res.append(row(f"trap_{name}", part.name, "TRAP", "PASS" if ok and not l0 else "FAIL", got, known,
                   "" if ok else "the optimizer misses the known better layout (requirement 3)"))
    return res, jr


def load_job(path):
    """(templates, settings dict) of a knapsack job file (knapsack.py --job): part files relative to the job's folder"""
    job = json.loads(Path(path).read_text())
    ts = []
    for it in job["items"]:
        f = Path(it["file"])
        got = pc.load_file(f if f.is_absolute() else Path(path).parent / f, int(it.get("qty", 1)), "solid",
                           it.get("rules") or {}, it.get("name"))
        for t in got:
            t.qty = int(it.get("qty", 1))
        ts += got
    return ts, {k: v for k, v in job.items() if k != "items"}


def ring_job(out):
    """the GROUP-RING job: 6 grouped annuli (an STL generated with trimesh) and the fillers from test/"""
    import trimesh
    out.mkdir(parents=True, exist_ok=True)
    f = out / f"ring_{RING['od']:g}_{RING['id']:g}_{RING['h']:g}.stl"
    m = trimesh.creation.annulus(r_min=RING["id"] / 2, r_max=RING["od"] / 2, height=RING["h"], sections=128)
    m.apply_translation(-m.bounds[0])
    m.export(f)
    ts = pc.load_file(f, RING["qty"], "solid", dict(grouping="grouped"), "ring")
    for t in ts:
        t.qty = RING["qty"]
    for name, qty in RING["fillers"]:
        got = pc.load_file(TEST_DIR / name, qty, "solid", {})
        for t in got:
            t.qty = qty
        ts += got
    return ts, dict(box=RING["box"])


def greedy_layout(templates, settings, strategy):
    """one greedy placement (no optimizer) of the job with a strategy gene, as pack() prepares it: (placed, unplaced)"""
    from knapsack_rules import reclassify
    pk = pc.Packer(settings, log=None)
    for t in templates:
        t.pts = None; t.kernels = {}; t.profiles = {}; t.orients = None; t.ext = {}
        reclassify(t, settings)
        pk.prepare(t)
    ctx, _ = pc.scarcity(templates, settings, None)
    pk.ctx = ctx
    return pk.run(templates, pc.make_orders(templates, settings, 1)[0], seed=0, strategy=strategy)


def level_text(fl):
    return (f"{len(fl['levels'])} level(s) {fl['per_level']} at {', '.join(f'{z:.1f}' for z in fl['levels'])} mm, "
            f"{fl['needed']} needed ({fl['quota']} per level)")


def job_trap_job(name, a, prof, out, log):
    """a trap of JOB_TRAPS: the packing job (audited) and its check row, then the greedy placements of TRAP_GREEDY
    (hier_group: the strongest floor and thermal genes; group_ring: the seed-0 greedy). Without knapsack_optimizer:
    INFO, as job_trap"""
    rid, jf, known = JOB_TRAPS[name]
    job = f"trap_{name}"
    try:
        ts, cfg = load_job(TRAP_DIR / jf) if jf else ring_job(out / "trap")
    except Exception as ex:
        return [row(job, "-", "LOAD", "ERROR", f"{type(ex).__name__}: {ex}", "loads", traceback.format_exc()[-900:])], None
    st = dict(cfg, box=tuple(cfg.get("box") or a.box), optimizer_evals=TRAP_EVALS,
              optimizer_time=max(10.0, 2 * float(prof["budget"])))
    s = settings_for(a, prof, **st)
    res, jr = run_job(job, ts, s, out / "jobs", log, False, "trap")
    if jr is None:
        return res, None
    if rid in NEST_TRAPS:
        if not optimizer_available():
            res.append(row(job, name, rid, "INFO", f"{jr['placed']}/{jr['parts']} placed", known,
                           "knapsack_optimizer is not importable: trap skipped"))
            return res, jr
        return res + nest_trap_rows(rid, job, name, res, jr, ts, st, known, a, prof, out, log), jr
    grouped = [t for t in ts if (t.rules or {}).get("grouping") == "grouped"]
    l0 = [r for r in res if r["rule"] in ("INV-box", "INV-gap", "C-BOX", "C-GAP") and r["status"] == "FAIL"]
    got = f"{jr['placed']}/{jr['parts']} placed, height {jr['height_mm']} mm, J {jr['J']}"
    placed_all = jr["unplaced"] == 0
    if rid == "HIER-FIT":
        ok, why = placed_all, "a part left out: fitting (L0) did not come first"
    else:
        fams, bad = [], []
        for t in grouped:
            fl = pa.family_levels(LAST.get("placed") or [], ts, s, t.name)
            if fl is None:
                continue
            fams.append(f"{t.name} {level_text(fl)}")
            if (len(fl["levels"]) > 1 if rid == "HIER-GROUP" else len(fl["levels"]) > fl["needed"]):
                bad.append(t.name)
        got += "; " + "; ".join(fams)
        ok = placed_all and not bad and bool(fams)
        why = (f"{', '.join(bad)}: more base levels than " + ("one" if rid == "HIER-GROUP" else "needed")
               if bad else "a part left out" if not placed_all else "no grouped family placed")
    if not optimizer_available():
        res.append(row(job, name, rid, "INFO", got, known, "knapsack_optimizer is not importable: trap skipped"))
        return res, jr
    res.append(row(job, name, rid, "PASS" if ok and not l0 else "FAIL", got, known, "" if ok else why))
    import knapsack_optimizer as po
    for k in TRAP_GREEDY.get(name, ()):
        label = f"{name} greedy " + ("(seed 0)" if k is None else f"STRATEGIES[{k}]")
        try:
            pl, un = greedy_layout(ts, s, None if k is None else po.STRATEGIES[k])
            fams = [(t.name, pa.family_levels(pl, ts, s, t.name)) for t in grouped]
            fams = [(n, fl) for n, fl in fams if fl is not None]
            bad = [n for n, fl in fams if (len(fl["levels"]) > 1 if rid == "HIER-GROUP" else len(fl["levels"]) > fl["needed"])]
            res.append(row(job, label, rid, "FAIL" if bad or not fams else "PASS",
                           f"{len(pl)} placed; " + "; ".join(f"{n} {level_text(fl)}" for n, fl in fams),
                           ("one level" if rid == "HIER-GROUP" else "levels <= needed") + " in the greedy placement"
                           + ("" if k is None else f" with the strategy gene {po.STRATEGIES[k]}"),
                           ((f"{', '.join(bad)}: the placement score splits the family (the thermal pull outweighs the "
                             "level step)" if rid == "HIER-GROUP" else f"{', '.join(bad)}: a copy placed without "
                             "looking ahead blocks the room of the next one on its level")
                            if bad else ("no grouped family placed" if not fams else ""))))
        except Exception as ex:
            res.append(row(job, label, rid, "ERROR", f"{type(ex).__name__}: {ex}", "runs", traceback.format_exc()[-900:]))
    return res, jr


NEST_HOST = {"NEST-BOX": "obox", "NEST-GROUP": "obox", "NEST-TUBE": "tube", "NEST-CLOSED": "cbox", "NEST-LIP": "lbox", "NEST-RING": "spool"}
NEST_GUEST = {"NEST-BOX": ("cup", 4), "NEST-TUBE": ("pin", 2)}       # the parts that must lie in the host, how many


def nest_inside(placed, host):
    """{copy name: share} of the copies with at least pc.NEST_SHARE of their surface inside the convex hull of a copy
    of the part host (knapsack_core.nest_share, the measure of summary.nesting and the audit)"""
    out = {}
    for h in [p for p in placed if p.template.name == host]:
        for p in placed:
            if p is h:
                continue
            sh = pc.nest_share(p.template, p.R, p.t, h.template, h.R, h.t)
            if sh >= pc.NEST_SHARE:
                out[p.name] = round(sh, 2)
    return out


def nest_trap_rows(rid, job, name, res, jr, ts, st, known, a, prof, out, log):
    """the row of a P-NEST trap (USER 2026-10-19): every part placed, no L0 row failing (P-NEST: no pair that cannot
    come apart, judged by the audit's exact sweep), and per trap: NEST-BOX every cup inside the open box, NEST-TUBE
    both pins inside the tube (the packer's spacing or the tight search), each listed in summary.nesting; NEST-CLOSED
    no cup in the closed box's hull. NEST-BOX and NEST-TUBE also pack the job with nest_cavities off: the evidence that nesting fits more copies or
    builds lower"""
    summ, placed = LAST.get("summary") or {}, LAST.get("placed") or []
    host = NEST_HOST[rid]
    inside = nest_inside(placed, host)
    listed = sorted(str(r.get("copy")) for r in summ.get("nesting") or []
                    if isinstance(r, dict) and str(r.get("host", "")).rsplit("_", 1)[0] == host and r.get("direction"))
    l0 = [r for r in res if r["rule"] in ("INV-box", "INV-gap", "C-BOX", "C-GAP", "P-NEST") and r["status"] in ("FAIL", "ERROR")]
    got = (f"{jr['placed']}/{jr['parts']} placed, height {jr['height_mm']} mm; in the hull of {host}: "
           f"{', '.join(f'{k} ({v:.0%})' for k, v in sorted(inside.items())) or 'none'}; summary nesting: "
           f"{', '.join(listed) or 'none'}")
    if rid in NEST_GUEST:
        gname, gn = NEST_GUEST[rid]
        guests = sorted(p.name for p in placed if p.template.name == gname)
        ok = jr["unplaced"] == 0 and sorted(inside) == guests and len(guests) == gn and listed == guests
        why = f"the {gname}s are not all placed, nested in the {host} and listed with a direction"
    elif rid == "NEST-GROUP":
        guests = sorted(p.name for p in placed if p.template.name == "cup")
        fam = next((g for g in summ.get("groups") or [] if g.get("template") == "cup"), {})
        lv = fam.get("levels_mm") or []
        j1 = ((summ.get("objective") or {}).get("tiers") or {}).get("J1")
        got += f"; cup levels {lv} ({fam.get('per_level')} per level), J1 {j1}"
        ok = (jr["unplaced"] == 0 and len(guests) == 4 and sorted(inside) == guests and listed == guests
              and len(lv) == 1 and not j1)
        why = "the 4 grouped cups are not all in the box on one level (an extra level: J1)"
    elif rid == "NEST-CLOSED":
        ok, why = jr["unplaced"] == 0 and not inside, "a part in the closed void, or a part left out"
    else:
        ok, why = jr["unplaced"] == 0, "a part left out: the trap has room for every part outside the host"
    if l0:
        why = "L0 rows fail: " + "; ".join(f"{r['rule']} {r['part']} {r['value']}" for r in l0[:3])
    rows = [row(job, name, rid, "PASS" if ok and not l0 else "FAIL", got, known, "" if ok and not l0 else why)]
    if rid in NEST_GUEST:
        ts_off, _ = load_job(TRAP_DIR / JOB_TRAPS[name][1])
        s_off = settings_for(a, prof, **dict(st, nest_cavities=False))
        r_off, j_off = run_job(job + "_off", ts_off, s_off, out / "jobs", log, False, "trap")
        rows += r_off
        if j_off is not None:
            more = (jr["placed"] > j_off["placed"]) or (jr["placed"] == j_off["placed"] and jr["height_mm"] < j_off["height_mm"] - 1.0)
            rows.append(row(job, name + " off", rid, "PASS" if more else "WARN",
                            f"nest_cavities on: {jr['placed']}/{jr['parts']} placed, {jr['height_mm']} mm; off: "
                            f"{j_off['placed']}/{j_off['parts']} placed, {j_off['height_mm']} mm",
                            "nesting places more copies or builds lower", "" if more else "the trap does not show the gain"))
    return rows


def nest_audit(out):
    """NEST-AUDIT, without packing: hand-made layouts of the trap fixtures, judged by the audit's P-NEST check alone -
    a cup behind the lip of a box (the audit must FAIL it), the same cup in the open box (PASS, listed with the
    direction +Z by the engine's nesting_check) - and the contract knapsack_core.detangle_ok on world meshes (the open
    box: a direction, the lip box: None, a ring around the spool's shaft: None)"""
    s = pc.Settings.from_dict(dict(box=(150.0, 150.0, 130.0), gap=5.0, dense_gap=10.0, orient_level="fast", learn_log=False,
                                   use_learned="off"))                 # the fixtures' gaps: dense parts 10 mm (6.0)
    load = lambda f, n: pc.load_file(TRAP_DIR / f, 1, "solid", dict(orientation="upright"), n)[0]
    cup, lip, obox = load("cup_46x46x30.stl", "cup"), load("lip_box_120x120x70_o40.stl", "lbox"), load("open_box_120x120x70.stl", "obox")
    spool, ring = load("spool_D60_d20_L120.stl", "spool"), load("ring_OD50_ID40_H20.stl", "ring")
    I = np.eye(3)

    def place(t, R, tr):                                 # the gap the engine would require (dense parts: dense_gap)
        V = np.asarray(t.mesh.vertices, float) @ R.T + tr
        return pc.Placement(t, 1, R, np.asarray(tr, float), 0.0, None, 0, V.min(0), V.max(0), pc.part_gap(t, s), None, 0)

    def world(p):
        m = p.template.mesh.copy()
        m.apply_transform(np.r_[np.c_[p.R, p.t], [[0, 0, 0, 1]]])
        return m

    rows = []
    # the box's centre at (75, 75), floor at z 10; the cup in the corner of the interior, >= 8 mm from every wall,
    # 6 mm above the floor, 22 mm below the lip (the 40 mm opening is narrower than the 46 mm cup)
    for host, expect in ((lip, "FAIL"), (obox, "PASS")):
        P = [place(host, I, (75.0, 75.0, 10.0)), place(cup, I, (50.0, 50.0, 20.0))]
        nc = pc.nesting_check(P)
        summ = dict(nesting=nc["nested"])
        au = pa._Audit(summ, P, [], [host, cup], s)
        au.c_nest()
        st = [r for r in au.rows if r["rule"] == "P-NEST"]
        fails = [r for r in st if r["status"] == "FAIL"]
        got = "; ".join(f"{r['part']} {r['status']} {r['value']}" for r in st)
        if expect == "FAIL":
            ok = any(r["part"] == "cup_1" and "lbox_1" in r["value"] for r in fails) and nc["trapped"]
            note = "" if ok else "the audit (or the engine's final check) does not find the cup trapped behind the lip"
        else:
            ok = not fails and [(r["copy"], r["host"], r["direction"]) for r in nc["nested"]] == [("cup_1", "obox_1", [0.0, 0.0, 1.0])]
            note = "" if ok else "the cup in the open box is judged trapped, or not listed as nested with +Z"
        rows.append(row("static", f"cup in {host.name}", "NEST-AUDIT", "PASS" if ok else "FAIL", got,
                        f"audit P-NEST {expect}", note))
    # detangle_ok (the contract of the layout editor and the audit): world meshes
    cases = [("cup in the open box", place(cup, I, (50.0, 50.0, 20.0)), place(obox, I, (75.0, 75.0, 10.0)), True),
             ("cup behind the lip", place(cup, I, (50.0, 50.0, 20.0)), place(lip, I, (75.0, 75.0, 10.0)), False)]
    # the ring around the spool's shaft (the shaft along X, the ring's axis along X too: turned 90 deg about Y)
    sp = place(spool, I, (10.0, 40.0, 40.0))
    c_shaft = (np.asarray(sp.lo) + np.asarray(sp.hi)) / 2.0
    Ry = np.array([[0.0, 0.0, 1.0], [0.0, 1.0, 0.0], [-1.0, 0.0, 0.0]])
    rc = ring.mesh.bounds.mean(0) @ Ry.T
    cases.append(("ring around the spool's shaft", place(ring, Ry, c_shaft - rc), sp, False))
    for lab, inner, host, free in cases:
        for fr in (None, [host.R, inner.R]):             # principal axes / the placements' frames (the final check's)
            d = pc.detangle_ok(world(inner), world(host), 5.0, frames=fr)
            ok = (d is not None) == free
            rows.append(row("static", lab + ("" if fr is None else ", frames"), "NEST-AUDIT", "PASS" if ok else "FAIL",
                            f"detangle_ok -> {d}", "a direction" if free else "None (trapped)",
                            "" if ok else "knapsack_core.detangle_ok is wrong"))
    # a rod D16 x 180 in a tube D50 / 42 x 200, both tilted 30 deg about Y: no lattice direction frees the rod (13 mm
    # radial room), only the tube's own axis - the frames path of the final check, of detangle_ok and of the audit
    tube, rod = load("tube_D50_H200.stl", "tube"), load("rod_D16_L180.stl", "rod")
    a = math.radians(30.0)
    Rt = np.array([[math.cos(a), 0.0, math.sin(a)], [0.0, 1.0, 0.0], [-math.sin(a), 0.0, math.cos(a)]])
    c0 = np.array([75.0, 75.0, 100.0])
    pt = place(tube, Rt, c0 - tube.mesh.bounds.mean(0) @ Rt.T)
    pr_ = place(rod, Rt, c0 - rod.mesh.bounds.mean(0) @ Rt.T)
    axis = Rt[:, 2]
    para = lambda d: d is not None and abs(abs(float(np.dot(np.asarray(d, float), axis))) - 1.0) < 1e-3
    d0, d1 = pc.detangle_ok(world(pr_), world(pt), 5.0), pc.detangle_ok(world(pr_), world(pt), 5.0, frames=[pt.R, pr_.R])
    nc = pc.nesting_check([pt, pr_])
    au = pa._Audit(dict(nesting=nc["nested"]), [pt, pr_], [], [tube, rod], s)
    au.c_nest()
    st = [r for r in au.rows if r["rule"] == "P-NEST"]
    nd = [r["direction"] for r in nc["nested"] if r["copy"] == "rod_1" and r["host"] == "tube_1"]
    ok = (para(d0) and para(d1) and not nc["trapped"] and len(nd) == 1 and para(nd[0])
          and not any(r["status"] == "FAIL" for r in st))
    rows.append(row("static", "rod in a tube tilted 30 deg", "NEST-AUDIT", "PASS" if ok else "FAIL",
                    f"detangle_ok -> {d0} / with frames {d1}; nesting_check: {nd or 'not listed'}, trapped "
                    f"{nc['trapped'] or 'none'}; audit " + "; ".join(f"{r['part']} {r['status']}" for r in st),
                    "the tube's axis (+-" + str(np.round(axis, 3).tolist()) + "), audit PASS",
                    "" if ok else "a part that comes out only along its host's own (non-lattice) axis is judged wrong"))
    # three frames linked as a set like Borromean rings (knapsack_testparts.frame_ring): every pair comes apart, the three
    # never do - the engine's final check (nesting_check: not ok, the three stuck) and the audit (a FAIL) must see it
    P3, T3, c3 = [], [], np.array([75.0, 75.0, 65.0])
    for k, R in tp.BORROMEAN_R.items():
        t = pc.Template(name=k, source=k + ".stl", mesh=tp.frame_ring(), qty=1, uid=k)
        pc.analyze(t)
        T3.append(t)
        P3.append(place(t, R, c3))
    nc = pc.nesting_check(P3)
    au = pa._Audit(dict(nesting=nc["nested"]), P3, [], T3, s)
    au.c_nest()
    st = [r for r in au.rows if r["rule"] == "P-NEST"]
    ok = (not nc.get("ok", True) and sorted(nc["stuck"]) == ["fA_1", "fB_1", "fC_1"] and not nc["trapped"]
          and any(r["status"] == "FAIL" and "fA_1" in r["part"] for r in st))
    rows.append(row("static", "three frames linked as a set", "NEST-AUDIT", "PASS" if ok else "FAIL",
                    f"nesting_check: ok {nc.get('ok')}, trapped {nc['trapped'] or 'none'}, stuck {nc['stuck'] or 'none'}; "
                    "audit " + "; ".join(f"{r['part']} {r['status']}" for r in st),
                    "not ok, the three stuck, no pair trapped; audit FAIL",
                    "" if ok else "a set of parts locked together (every pair comes apart) is accepted"))
    return rows


def job_static(out, log):
    """QUOTA-SPIN, TIER-BOUNDS and NEST-AUDIT: checks of the engine and the audit without packing"""
    rows = []
    try:
        for lab, ok, val in pa.tier_bounds() or [("tiers", False, "knapsack_core has no SOFT_CAP / L1_UNIT")]:
            rows.append(row("static", lab, "TIER-BOUNDS", "PASS" if ok else "FAIL", val, lab,
                            "" if ok else "the rule hierarchy is not a hierarchy: a lower tier can pay for a higher one"))
    except Exception as ex:
        rows.append(row("static", "-", "TIER-BOUNDS", "ERROR", f"{type(ex).__name__}: {ex}", "runs", traceback.format_exc()[-900:]))
    try:
        rows += quota_spin(out / "static")
    except Exception as ex:
        rows.append(row("static", "-", "QUOTA-SPIN", "ERROR", f"{type(ex).__name__}: {ex}", "runs", traceback.format_exc()[-900:]))
    try:
        rows += nest_audit(out / "static")
    except Exception as ex:
        rows.append(row("static", "-", "NEST-AUDIT", "ERROR", f"{type(ex).__name__}: {ex}", "runs", traceback.format_exc()[-900:]))
    log(f"  static: {len(rows)} checks, {sum(1 for r in rows if r['status'] != 'PASS')} not PASS")
    return rows


def quota_spin(out):
    """8 grouped 100 x 80 x 3 plates lying flat (test/traps, 'upright': as imported, Z spins only): a 45 deg Z spin
    has a 127 mm square bounding box (2 per level in the grid) against 100 x 80 (9 per level). The quota must come
    from the best of the
    family's locked Z spins: the engine's level_quota at the 45 deg orientation equals the one at 0 deg, and the
    audit's count for copies placed at 45 deg equals the one for copies at 0 deg"""
    from knapsack_rules import reclassify
    from scipy.spatial.transform import Rotation
    n = 8
    s = pc.Settings.from_dict(dict(box=(380.0, 284.0, 380.0), orient_level="fast", learn_log=False, use_learned="off"))
    t = pc.load_file(TRAP_DIR / "plate_100x80x3.stl", n, "solid", dict(grouping="grouped", orientation="upright"),
                     "qplate")[0]
    t.qty = n
    pk = pc.Packer(s, log=None)
    reclassify(t, s)
    pk.prepare(t)
    ctx = pc.JobContext.default(s)
    i = int(np.argmin(t.penalty)) if t.penalty is not None and len(t.penalty) else 0
    R45 = Rotation.from_euler("z", 45, degrees=True).as_matrix() @ np.asarray(t.orients[i], float)
    d = np.abs(np.asarray(t.orients) - R45).max(axis=(1, 2))
    if d.min() < 1e-6:
        j = int(np.argmin(d))
    else:                                   # the 45 deg spin as an orientation of the lock (the candidate's penalty)
        t.orients.append(R45)
        t.penalty = np.r_[t.penalty, t.penalty[i]] if t.penalty is not None else None
        if t.terms is not None:
            t.terms.append(t.terms[i])
        if t.spin_base is not None:
            t.spin_base[len(t.orients) - 1] = i
        j = len(t.orients) - 1
    q0, q45 = pc.level_quota(t, i, ctx, n), pc.level_quota(t, j, ctx, n)
    hv = np.asarray(t.mesh.vertices, float)
    alone = pa.level_need(hv, [R45], n, pc.part_gap(t, s), s.box, s.wall_xy, pc.grid_pitch(s))
    sens = alone[0] < q0[0]                 # the case tests the spin: its bounding box alone holds fewer per level
    rows = [row("static", "engine level_quota", "QUOTA-SPIN", ("PASS" if sens else "WARN") if q45 == q0 else "FAIL",
                f"(per level, levels) at 0 deg {q0}, at 45 deg {q45}; the 45 deg bounding box alone gives {alone}",
                "equal: the best of the family's locked Z spins", "" if q45 == q0 and sens else
                "the 45 deg bounding box alone gives no lower quota: the case does not test the spin" if q45 == q0 else
                "the quota of a spun copy is lower: the family counts more levels as needed and J1 charges too few "
                "(the Z-spin loophole)")]
    # the audit: two copies side by side, once at 0 deg and once at 45 deg (the count does not depend on the layout)
    got = []
    for oi, R in ((i, np.asarray(t.orients[i], float)), (j, R45)):
        V = hv @ R.T
        pl = []
        for c in range(n):
            tr = np.array([s.wall_xy + 5.0 + 150.0 * (c % 2), s.wall_xy + 5.0, s.wall_z + 10.0 * (c // 2)]) - V.min(0)
            pl.append(pc.Placement(t, c + 1, R, tr, 0.0, None, oi, V.min(0) + tr, V.max(0) + tr, pc.part_gap(t, s), None, 0))
        fl = pa.family_levels(pl, [t], s, t.name)
        got.append((fl["quota"], fl["needed"]))
    rows.append(row("static", "audit level_need", "QUOTA-SPIN", "PASS" if got[0] == got[1] else "FAIL",
                    f"(per level, levels) of copies at 0 deg {got[0]}, at 45 deg {got[1]}",
                    "equal: the best of the family's locked Z spins", "" if got[0] == got[1] else
                    "the audit's needed count depends on the spin the copies use"))
    return rows


def holistic_levels(name, ts, s, res):
    """GROUP-LEVELS rows of a holistic job in HOLISTIC_LEVELS: every grouped family's base levels vs. the audit's
    needed count; more levels: the job's status (FAIL, or WARN for a known gap), FAIL when the audit's joint test found
    room (its 'levels vs needed' row)"""
    out = []
    joint = {r["part"].split(":")[0]: r["status"] for r in res if r["rule"] == "U-GROUP" and r["part"].endswith(": levels vs needed")}
    for t in ts:
        if (t.rules or {}).get("grouping") != "grouped":
            continue
        fl = pa.family_levels(LAST.get("placed") or [], ts, s, t.name)
        if fl is None:
            continue
        extra = len(fl["levels"]) > fl["needed"]
        st = "PASS" if not extra else ("FAIL" if joint.get(t.name) == "FAIL" else HOLISTIC_LEVELS[name])
        note = ("" if not extra else "the audit's joint test found room for two levels' copies on one" if st == "FAIL"
                and joint.get(t.name) == "FAIL" else "more levels than needed" if st == "FAIL" else
                "known gap: the split needs a joint re-placement of more than two levels' copies (merge budget)")
        out.append(row(f"holistic_{name}", t.name, "GROUP-LEVELS", st, level_text(fl), "levels <= needed", note))
    return out


# =========================================================================== app smoke test
def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def api_smoke(out, part_file, log, timeout=240.0, lenient=False):
    """the app's endpoints on an in-process server. Every endpoint is part of DESIGN 4.1: 404 / 501 (a lost route, a
    module the app could not load - the PDF export answers 501 without knapsack_report) is a FAIL; lenient=True
    (--lenient, for a partial app) makes it INFO and skips the endpoint."""
    import knapsack_app as app
    rows = []
    work = out / "api_work"
    app.STATE = app.State(work)
    app.LEARN_DIR = str(work / "learning")               # the app's learning folder: inside the output, not the user's
    srv, port = app.bind("127.0.0.1", _free_port())
    app.SERVER = srv
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    def call(method, path, body=None, ctype="application/json"):
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        hdr = {"X-Knapsack": "1", **({"Content-Type": ctype} if data else {})}   # the app refuses requests without it
        rq = urllib.request.Request(base + path, data=data, method=method, headers=hdr)
        try:
            with urllib.request.urlopen(rq, timeout=60) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as ex:
            return ex.code, ex.read(), dict(ex.headers or {})

    def check(label, method, path, body=None, ok=None, expected="200", ctype="application/json"):
        try:
            code, data, hdr = call(method, path, body, ctype)
        except Exception as ex:
            rows.append(row("api", label, "API", "ERROR", f"{method} {path}: {type(ex).__name__}: {ex}", expected))
            return None
        if code in (404, 501):
            rows.append(row("api", label, "API", "INFO" if lenient else "FAIL", f"{method} {path}: {code}", expected,
                            "not implemented: skipped (--lenient)" if lenient else
                            "endpoint missing or its module not loadable (DESIGN 4.1)"))
            return None
        good, note = code == 200, ""
        if good and ok is not None:
            try:
                good, note = ok(data, hdr)
            except Exception as ex:
                good, note = False, f"{type(ex).__name__}: {ex}"
        rows.append(row("api", label, "API", "PASS" if good else "FAIL", f"{method} {path}: {code}, {len(data)} bytes",
                        expected, note if note else ("" if good else data[:300].decode("utf-8", "replace"))))
        return data if good else None

    try:
        js = lambda d: json.loads(d.decode())
        check("config", "GET", "/api/config", ok=lambda d, h: ("rulebook" in js(d), "rulebook " + (
            "present" if "rulebook" in js(d) else "missing (DESIGN 4.1)")))
        up = check("upload", "POST", f"/api/upload?name={Path(part_file).name}", Path(part_file).read_bytes(),
                   ok=lambda d, h: (bool(js(d)) and "uid" in js(d)[0], ""), ctype="application/octet-stream")
        if not up:
            return rows
        uid = js(up)[0]["uid"]
        glb = lambda d, h: (d[:4] == b"glTF", "binary glTF" if d[:4] == b"glTF" else "not a glTF file")
        check("part mesh", "GET", f"/api/part/{uid}/mesh.glb", ok=glb, expected="200 glTF (DESIGN 4.1)")
        check("part preview", "GET", f"/api/part/{uid}/glb", ok=lambda d, h: (d[:4] == b"glTF", "X-Explain " +
                                                                               ("present" if "X-Explain" in h else "missing")))
        check("region", "POST", f"/api/part/{uid}/region", dict(point=[0, 0, 4], normal=[0, 0, 1]),
              ok=lambda d, h: (len(js(d).get("face_ids", [])) > 0, f"{len(js(d).get('face_ids', []))} faces"))
        check("rules", "POST", f"/api/part/{uid}/rules", dict(grouping="grouped", quality=0.6))
        settings = dict(box=[200, 160, 120], attempts=1, workers=1, orient_level="fast", optimizer_time=3, cs_time=2,
                        compact_time=2, learn_log=False, use_learned="off")
        jb = check("pack", "POST", "/api/pack", dict(settings=settings, parts=[dict(uid=uid, qty=2, rules={})], name="api"),
                   ok=lambda d, h: ("id" in js(d), ""))
        if not jb:
            return rows
        jid = js(jb)["id"]
        t0, st = time.time(), "running"
        while time.time() - t0 < timeout and st == "running":
            time.sleep(1.0)
            code, data, _ = call("GET", f"/api/job/{jid}")
            st = js(data).get("status", "?") if code == 200 else f"http {code}"
        rows.append(row("api", "job", "API", "PASS" if st == "done" else "FAIL", f"status {st} after {time.time() - t0:.0f} s",
                        "done", ""))
        check("frames", "GET", f"/api/job/{jid}/frames?since=0",
              ok=lambda d, h: (isinstance(js(d).get("frames"), list), f"{len(js(d).get('frames') or [])} frames"))
        tl = (js(call("GET", f"/api/job/{jid}")[1]).get("summary") or {}).get("templates") or []
        if tl:
            check("job geometry", "GET", f"/api/job/{jid}/geom/{tl[0].get('key')}.glb", ok=glb)
        else:
            rows.append(row("api", "job geometry", "API", "INFO" if lenient else "FAIL", "summary has no templates",
                            "summary templates (DESIGN 3.8)", "job geometry not testable"))
        # the layout editor (v5, knapsack_edit): the packed layout validates with the engine's J; the first copy moved
        # onto the second is invalid and blocks the exports (409) until the layout is valid again
        J0 = (js(call("GET", f"/api/job/{jid}")[1]).get("summary") or {}).get("objective", {}).get("J")
        ev = check("edit validate", "POST", f"/api/job/{jid}/edit/validate", dict(moves=[]), ok=lambda d, h: (
            js(d)["ok"] and abs(js(d)["summary"]["objective"]["J"] - J0) < 1e-3,
            f"J {js(d)['summary']['objective']['J']} (engine {J0}), {js(d)['timing']['total_ms']} ms"))
        if ev and len(js(ev)["parts"]) > 1:
            a, b = js(ev)["parts"][:2]
            d_ = [(b["lo"][k] + b["hi"][k] - a["lo"][k] - a["hi"][k]) / 2 for k in range(3)]
            check("edit collision", "POST", f"/api/job/{jid}/edit/validate", dict(moves=[dict(op="move", part=a["name"], d=d_)]),
                  ok=lambda d, h: (not js(d)["ok"] and a["name"] in js(d)["invalid"], "invalid: " + ", ".join(js(d)["invalid"])))
            code, data, _ = call("POST", f"/api/job/{jid}/export/png")
            rows.append(row("api", "edit export blocked", "API", "PASS" if code == 409 else "FAIL", f"export while invalid: {code}",
                            "409", data[:120].decode("utf-8", "replace")))
            check("edit valid again", "POST", f"/api/job/{jid}/edit/validate", dict(moves=[]), ok=lambda d, h: (js(d)["ok"], ""))
        # v6: the rating of any rotation (knapsack_rules.rate_orientation) - a part of the Parts step while it is turned,
        # a packed copy as packed (the editor's own number), a turn about X in the editor with its orientation row
        R45 = "0.7071067811865476,0,0.7071067811865476,0,1,0,-0.7071067811865476,0,0.7071067811865476"
        check("part rate", "GET", f"/api/part/{uid}/rate?R={R45}&mask=0&xsec=0", ok=lambda d, h: (
            "penalty" in js(d) and {"faces", "load", "holes"} <= {e["term"] for e in js(d)["explain"]},
            f"penalty {js(d).get('penalty')}, top {(js(d).get('top') or {}).get('term')}, {js(d).get('ms')} ms"))
        if ev:
            p0 = next((p for p in js(ev)["parts"] if not p["cage"]), None)
            if p0 is not None:
                check("job rate", "GET", f"/api/job/{jid}/rate?part={p0['name']}", ok=lambda d, h: (
                    abs(js(d)["penalty"] - p0["orient"]["pen_packed"]) < 1e-3,
                    f"{p0['name']}: {js(d)['penalty']} (editor {p0['orient']['pen_packed']})"))
                check("edit tilt", "POST", f"/api/job/{jid}/edit/validate",
                      dict(moves=[dict(op="rotate", part=p0["name"], axis="x", deg=90)]), ok=lambda d, h: (
                          next(p for p in js(d)["parts"] if p["name"] == p0["name"])["tilted"],
                          "orientation now / packed: {pen} / {pen_packed}".format(
                              **next(p for p in js(d)["parts"] if p["name"] == p0["name"])["orient"])))
                check("edit valid after tilt", "POST", f"/api/job/{jid}/edit/validate", dict(moves=[]),
                      ok=lambda d, h: (js(d)["ok"], ""))
        check("export pdf", "POST", f"/api/job/{jid}/export/pdf",
              ok=lambda d, h: ("url" in js(d), js(d).get("url", "")))
        # the part reports (knapsack 6) and their measurement sheet, written together; the CSV has one row per copy
        # and feature
        check("export parts", "POST", f"/api/job/{jid}/export/parts",
              ok=lambda d, h: ("url" in js(d), js(d).get("url", "")))
        # (UTF-8 with a byte-order mark, for Excel)
        sheet = lambda d: d.decode("utf-8-sig", "replace")
        check("measurement sheet", "GET", f"/api/job/{jid}/file/measure", ok=lambda d, h: (
            sheet(d).startswith("job,part,copy,feature,build_axis,designed_mm") and sheet(d).count("\n") > 1,
            f"{sheet(d).count(chr(10)) - 1} rows"))
        # Rate / flag this run (v5): a label in the app's learning folder (inside the output; the job, packed with
        # learning off, is logged first) - never sent: share is not asked for
        check("flag run", "POST", f"/api/job/{jid}/flag", dict(rating=3, reasons=["density"], comment="testbench"),
              ok=lambda d, h: (bool(js(d).get("id")) and js(d)["share"]["state"] == "local", f"label {js(d).get('id')}"))
        check("flag kept", "GET", f"/api/job/{jid}/flag", ok=lambda d, h: (
            (js(d).get("flag") or {}).get("rating") == 3 and (js(d).get("flag") or {}).get("reasons") == ["density"],
            f"after a reload the button shows {js(d).get('flag')}"))
        check("share status", "GET", "/api/share/status", ok=lambda d, h: (
            "configured" in js(d) and bool(js(d).get("what_is_sent")), "set up" if js(d).get("configured") else "off"))
    finally:
        srv.shutdown()
    log(f"  api: {len(rows)} checks, {sum(1 for r in rows if r['status'] in ('FAIL', 'ERROR'))} FAIL/ERROR")
    return rows


# =========================================================================== user folders
def read_manifest(folder: Path):
    f = folder / "parts.csv"
    if not f.exists():
        return {}
    with open(f, newline="") as fh:
        return {r["file"].strip(): r for r in csv.DictReader(fh) if r.get("file")}


def rules_from_row(r):
    rules = {}
    if (r.get("goal") or "").strip() in EMPHASIS_PRESETS:
        rules["priority"] = r["goal"].strip()
    for k in ("critical", "holes_critical"):
        if str(r.get(k, "")).strip().lower() in ("1", "true", "yes", "x"):
            rules[k] = True
    for k in ("quality", "gap"):
        if str(r.get(k, "")).strip():
            rules[k] = float(r[k])
    if (r.get("grouping") or "").strip() in ("build", "grouped", "scattered"):
        rules["grouping"] = r["grouping"].strip()
    if str(r.get("cosmetic", "")).strip():
        rules["cosmetic"] = [[float(x) for x in n.split()] for n in str(r["cosmetic"]).split(";") if n.strip()]
    return rules


def load_folders(folders, log):
    items, rows = [], []
    for folder in folders:
        man = read_manifest(folder)
        for f in sorted(folder.iterdir()):
            if f.suffix.lower() not in pc.SUPPORTED:
                continue
            r = man.get(f.name, {})
            try:
                ts = pc.load_file(f, int(r.get("qty") or 1), "solid", rules_from_row(r))
            except Exception as ex:
                rows.append(row("load", f.name, "LOAD", "ERROR", f"{type(ex).__name__}: {ex}", "loads"))
                continue
            for t in ts:
                t.qty = int(r.get("qty") or 1)
                w = [] if t.mesh.is_watertight else ["mesh not watertight: volume, density and cross-section unreliable"]
                rows.append(row("load", t.name, "LOAD", "WARN" if w else "PASS",
                                f"{t.info['triangles']} tri, {t.info['dims']} mm, classes {t.info['classes'] or '-'}",
                                "loads, analysed", "; ".join(w)))
                items.append(t)
    log(f"  folders: {len(items)} parts")
    return items, rows


# =========================================================================== report
def coverage(results, jobs):
    """{rule id: {isolated: {job}, holistic: {job}}}: the packing jobs in which the audit judged the rule - any row
    but an INFO 'not applicable' one; isolated = single-part jobs, holistic = every other packing job"""
    kind = {j["job"]: j["kind"] for j in jobs}
    out = {}
    for r in results:
        if r["job"] not in kind or (r["status"] == "INFO" and r["value"] == "not applicable"):
            continue
        g = "isolated" if kind[r["job"]] == "single" else "holistic"
        out.setdefault(r["rule"], {"isolated": set(), "holistic": set()})[g].add(r["job"])
    return out


def write_report(outdir, results, jobs, meta):
    outdir.mkdir(parents=True, exist_ok=True)
    keys = ["job", "part", "rule", "status", "value", "expected", "note", "source"]
    with open(outdir / "results.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys); w.writeheader()
        for r in results:
            w.writerow({k: r.get(k, "") for k in keys})
    jkeys = list(jobs[0]) if jobs else ["job"]
    with open(outdir / "jobs.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=jkeys); w.writeheader()
        for j in jobs:
            w.writerow(j)
    (outdir / "results.json").write_text(json.dumps(dict(meta=meta, jobs=jobs, results=results), indent=1, default=str))
    e = html.escape
    cnt = {k: {s: 0 for s in STATUSES} for k in ALL_IDS}
    for r in results:
        cnt.setdefault(r["rule"], {s: 0 for s in STATUSES})[r["status"]] += 1

    def title(k):
        return TB_CHECKS[k][0] if k in TB_CHECKS else pa.title_of(k)

    def src(k):
        return "; ".join(TB_CHECKS[k][1] if k in TB_CHECKS else pa.sources_of(k))

    def lvl(k):
        r = RULE_BY_ID.get(k)
        return f"L{r['level']}" if r else ("inv" if k in pa.INVARIANTS else "tb")
    cov = coverage(results, jobs)
    mrows = "".join(
        f"<tr><td><b>{e(k)}</b></td><td>{lvl(k)}</td><td>{e(title(k))}</td><td class='src'>{e(src(k))}</td>"
        + "".join(f"<td class='n {s.lower()}'>{cnt[k][s] or ''}</td>" for s in STATUSES)
        + "".join(f"<td class='n'>{len(cov.get(k, {}).get(g, ())) or ''}</td>" for g in ("isolated", "holistic")) + "</tr>"
        for k in cnt if sum(cnt[k].values()) or k in ALL_IDS)
    issues = sorted((r for r in results if r["status"] in ("FAIL", "ERROR", "WARN", "AMBIG")),
                    key=lambda r: (SEVERITY[r["status"]], r["rule"], r["job"], r["part"]))
    irows = "".join(f"<tr class='{r['status'].lower()}'><td>{e(r['status'])}</td><td>{e(r['rule'])}</td><td>{e(r['job'])}</td>"
                    f"<td>{e(r['part'])}</td><td>{e(r['value'])}</td><td>{e(r['expected'])}</td><td>{e(r['note'][:500])}</td></tr>"
                    for r in issues)
    jhead = "".join(f"<th>{e(k)}</th>" for k in jkeys if k != "preview") + "<th></th>"
    jrows = "".join("<tr>" + "".join(f"<td>{e(str(j[k]))}</td>" for k in jkeys if k != "preview")
                    + (f"<td><a href='{e(os.path.relpath(j['preview'], outdir))}'>preview</a></td>" if j.get("preview") else "<td></td>")
                    + "</tr>" for j in jobs)
    tot = {s: sum(1 for r in results if r["status"] == s) for s in STATUSES}
    doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>knapsack testbench</title><style>
:root{{--bg:#f6f7f9;--panel:#fff;--ink:#1d2330;--muted:#6b7280;--line:#e3e5ea;--fail:#c2410c;--warn:#a16207;--ambig:#7c3aed;--pass:#15803d}}
@media (prefers-color-scheme:dark){{:root{{--bg:#12151b;--panel:#1a1e26;--ink:#e6e8ec;--muted:#9aa3b2;--line:#2a303b;--fail:#fb923c;--warn:#facc15;--ambig:#c4b5fd;--pass:#4ade80}}}}
body{{font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:var(--bg);color:var(--ink)}}
main{{max-width:1500px;margin:0 auto;padding:20px 16px}} h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:15px;margin:26px 0 8px}}
.muted{{color:var(--muted)}} table{{border-collapse:collapse;width:100%;background:var(--panel);font-size:12.5px}}
th,td{{text-align:left;padding:5px 8px;border-bottom:1px solid var(--line);vertical-align:top}} th{{color:var(--muted);font-weight:600}}
td.n{{text-align:right;font-variant-numeric:tabular-nums}} td.src{{color:var(--muted);font-size:11.5px;max-width:340px}} .wrap{{overflow-x:auto}}
.tiles{{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}} .tile{{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:8px 14px}}
.tile b{{display:block;font-size:20px}} td.fail,tr.fail td:first-child,td.error,tr.error td:first-child{{color:var(--fail);font-weight:700}}
td.warn,tr.warn td:first-child{{color:var(--warn);font-weight:600}} td.ambig,tr.ambig td:first-child{{color:var(--ambig);font-weight:600}}
td.pass{{color:var(--pass)}}</style></head><body><main>
<h1>knapsack testbench</h1><div class="muted">{e(meta['when'])} · profile {e(meta['profile'])} · {meta['n_jobs']} jobs ·
{meta['seconds']:.0f} s · rule book {e(meta['rulebook'])} · engine {e(meta['version'])} · box {e(meta['box'])}</div>
<div class="tiles">{''.join(f"<div class='tile'><b>{tot[s]}</b><span class='muted'>{s}</span></div>" for s in STATUSES)}</div>
<h2>Rules and checks (status counts over all jobs)</h2><div class="wrap"><table><tr><th>id</th><th>level</th><th>what is checked</th>
<th>sources</th>{''.join(f'<th>{s}</th>' for s in STATUSES)}<th>isolated jobs</th><th>holistic jobs</th></tr>{mrows}</table></div>
<p class="muted">isolated / holistic jobs: the single-part jobs and the many-part jobs (scenarios, traps, robust, random) in which the
rule was judged (any row but 'not applicable'). Never judged: {e(', '.join(k for k in pa.CHECK_IDS if not any(cov.get(k, {}).values())) or 'none')}.</p>
<h2>Issues ({len(issues)}, by severity)</h2><div class="wrap"><table><tr><th>status</th><th>rule</th><th>job</th><th>part</th><th>value</th>
<th>expected</th><th>note / diagnosis</th></tr>{irows}</table></div>
<h2>Jobs</h2><div class="wrap"><table><tr>{jhead}</tr>{jrows}</table></div>
<p class="muted">FAIL = hard rule broken or a bug · ERROR = a check or a job raised · WARN = rule not met, allowed by the settings ·
AMBIG = the guides do not decide (conflict K*) · INFO = measurement or not applicable. Every check in results.csv; TESTBENCH.md
describes each id.</p></main></body></html>"""
    (outdir / "report.html").write_text(doc)


# =========================================================================== main
def main(argv=None):
    ap = argparse.ArgumentParser(description="knapsack testbench 4 (rule audit of finished jobs, isolated and holistic)")
    ap.add_argument("folders", nargs="*", help="folders with STEP / STL / 3MF parts (optional parts.csv)")
    ap.add_argument("--profile", choices=list(PROFILES), default="standard")
    ap.add_argument("--jobs", default="parts,issue,region,single,holistic,trap,robust,random",
                    help="comma list of: parts, issue, region, single, holistic, trap, robust, random, api")
    ap.add_argument("--random", type=int, default=0, help="N random parts (kinds, sizes, orientations, formats)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--api", action="store_true", help="also smoke-test the app endpoints (in-process server)")
    ap.add_argument("--lenient", action="store_true", help="api: an endpoint answering 404 / 501 is INFO, not FAIL")
    ap.add_argument("--box", nargs=3, type=float, default=(380, 284, 380), help="box of single / holistic jobs (mm)")
    ap.add_argument("--workers", type=int, default=1, help="engine worker processes per job (default 1)")
    ap.add_argument("--no-files", action="store_true", help="no preview images of the jobs")
    ap.add_argument("-o", "--out", default="testbench_out")
    a = ap.parse_args(argv)
    prof = PROFILES[a.profile]
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    kinds = {k.strip() for k in a.jobs.split(",") if k.strip()} | ({"api"} if a.api else set())
    if a.random:
        kinds.add("random")
    t0 = time.time()
    log = print
    results, jobs = [], []

    def add(res_jr):
        res, jr = res_jr
        results.extend(res)
        if jr:
            jobs.append(jr)
    files = not a.no_files
    log(f"testbench: profile {a.profile}, jobs {', '.join(sorted(kinds))}")
    parts = tp.all_parts(out / "parts", prof["formats"], prof["kinds"]) if kinds & {"parts", "single"} else []
    if "parts" in kinds:
        results += job_parts_check(parts, prof["formats"], log)
    if "issue" in kinds:
        results += job_issue(out, tuple(f for f in ("step", "stl") if f in prof["formats"]) or ("stl",), log)
    if "region" in kinds:
        results += job_region(out, log)
    if "single" in kinds:
        n = len(parts) * len(prof["goals"]) * len(prof["qualities"])
        log(f"testbench: {n} single-part jobs")
        for i, part in enumerate(parts):
            fmt = prof["formats"][i % len(prof["formats"])]
            for g in prof["goals"]:
                for q in prof["qualities"]:
                    name = f"single_{part.kind}_{fmt}_{g}_q{int(100 * q)}"
                    try:
                        ts = load_part(part, fmt)
                    except Exception as ex:
                        results.append(row(name, part.name, "LOAD", "ERROR", f"{type(ex).__name__}: {ex}", "loads"))
                        continue
                    add(run_job(name, ts, settings_for(a, prof, priority=g, quality=q), out / "jobs", log, files, "single"))
    if "holistic" in kinds:
        names = prof["holistic"] or list(HOLISTIC)
        log(f"testbench: {len(names)} holistic jobs")
        made = {}
        for hn in names:
            spec, st, note = HOLISTIC[hn]
            ts = []
            try:
                for kind, qty, rules in spec:
                    if kind not in made:
                        made[kind] = tp.make(kind, out / "holistic", ("stl",), name=f"h_{kind}")
                    ts += load_part(made[kind], "stl", qty, rules)
            except Exception as ex:
                results.append(row(f"holistic_{hn}", "-", "LOAD", "ERROR", f"{type(ex).__name__}: {ex}", "loads"))
                continue
            hs = settings_for(a, prof, **st)
            add(run_job(f"holistic_{hn}", ts, hs, out / "jobs", log, files, "holistic"))
            if hn in HOLISTIC_LEVELS and LAST.get("placed") is not None:
                try:
                    results.extend(holistic_levels(hn, ts, hs, [r for r in results if r["job"] == f"holistic_{hn}"]))
                except Exception as ex:
                    results.append(row(f"holistic_{hn}", "-", "GROUP-LEVELS", "ERROR", f"{type(ex).__name__}: {ex}",
                                       "runs", traceback.format_exc()[-900:]))
        if a.folders:
            ts, rows = load_folders([Path(f) for f in a.folders], log)
            results += rows
            if ts:
                add(run_job("holistic_folders", ts, settings_for(a, prof), out / "jobs", log, files, "holistic"))
    if "trap" in kinds:
        results += job_static(out, log)
        for name in prof["traps"] or list(TRAPS) + list(JOB_TRAPS):
            add(job_trap_job(name, a, prof, out, log) if name in JOB_TRAPS else job_trap(name, a, prof, out, log))
    if "robust" in kinds:
        add(job_robust(a, prof, out, log))
    if "random" in kinds and a.random:
        rp = tp.random_parts(a.random, a.seed, out / "random")
        results += job_parts_check(rp, ("step", "stl", "3mf"), log)
        ts = []
        for p in rp:
            try:
                ts += load_part(p, next(iter(p.files)))
            except Exception as ex:
                results.append(row("random", p.name, "LOAD", "ERROR", f"{type(ex).__name__}: {ex}", "loads"))
        if ts:
            add(run_job(f"random_{a.seed}", ts, settings_for(a, prof), out / "jobs", log, files, "random"))
    if "api" in kinds:
        try:
            pf = tp.make("plate", out / "api", ("stl",), name="api_plate").files["stl"]
            results += api_smoke(out, pf, log, lenient=a.lenient)
        except Exception as ex:
            results.append(row("api", "-", "API", "ERROR", f"{type(ex).__name__}: {ex}", "server starts", traceback.format_exc()[-900:]))
    import knapsack_rules as pr
    meta = dict(when=time.strftime("%Y-%m-%d %H:%M"), profile=a.profile, n_jobs=len(jobs), seconds=time.time() - t0,
                box=" x ".join(f"{x:g}" for x in a.box), version=getattr(pc, "__version__", "?"), rulebook=pr.RULEBOOK_VERSION,
                random=a.random, seed=a.seed)
    write_report(out, results, jobs, meta)
    cov = coverage(results, jobs)
    never = [k for k in pa.CHECK_IDS if not any(cov.get(k, {}).values())]
    if jobs:
        log(f"testbench: {len(pa.CHECK_IDS) - len(never)} of {len(pa.CHECK_IDS)} rule ids judged ("
            f"{sum(1 for k in pa.CHECK_IDS if cov.get(k, {}).get('isolated'))} isolated, "
            f"{sum(1 for k in pa.CHECK_IDS if cov.get(k, {}).get('holistic'))} holistic)"
            + (f"; never judged: {', '.join(never)}" if never else ""))
    tot = {s: sum(1 for r in results if r["status"] == s) for s in STATUSES}
    log(f"testbench: {len(results)} checks " + ", ".join(f"{s} {tot[s]}" for s in STATUSES) + f" -> {out / 'report.html'}"
        f" ({time.time() - t0:.0f} s)")
    return 1 if tot["FAIL"] or tot["ERROR"] else 0


if __name__ == "__main__":
    sys.exit(main())
