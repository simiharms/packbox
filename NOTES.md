# knapsack 7 — project notes

Notes for the owner: what the viewer leaves out because it costs too much, decisions knapsack had to take where
the guides or the brief leave room, known limits, and open questions. The sections on knapsack 6.x and earlier are
history: they describe features as they were then, and knapsack 7 removed some of them (the first section lists
which). More detail on single parts of the program: `docs/notes_ui.md` (the themes, the colours, the section view),
`docs/notes_report.md` (the report writer up to knapsack 6) and `docs/notes_audit.md`. v3 history, kept for reference
and partly outdated: `docs/notes_engine.md`, the review of v3 with every finding and fix `docs/REVIEW_v3.md` and
the v3 contract `docs/DESIGN_v3.md` (their shop-handbook references are removed; v4 changes: the section "What v4
changed" below). The learning documents (`LEARNING.md`, `docs/LEARNING_DATA.md`) went with the Learning section;
they are in the history of branch `v6`.

## What knapsack 7 changed (2026-12-11)

What the owner asked for (2026-12-10): a simplified version. The operator sets the orientation of every part, with
rings that show the degrees. The playground goes. The rule book is at hand while the orientation is set. The
program's own work is the packing, the compaction and the cross-section. And a better build report: one for the
operator and one per consumer. knapsack 7.0 is built on knapsack 6.3 (commit 03bb25e). It is a separate program,
and 6.x stays usable next to it (README, *Side by side with 6.x*).

**Removed.**

* **The Learning section:** labelled orientations, print feedback, the learned weights and their model page
  (`knapsack_learn.py`, `web/learn.js`, `LEARNING.md`, `docs/LEARNING_DATA.md` and its notebook). Nothing is logged
  for learning and no learned weights are read.
* **The layout editor and the training box** (`knapsack_edit.py`, `web/editor.js`, `web/training.js`): no moves by
  hand after packing. The audit's "edited by hand" rows went with them.
* **Rate / flag and sharing** (`web/feedback.js`, `knapsack_share.py`, the collection server
  `knapsack_collect.py`): they only fed the learning data.
* **The goal mix controls** of the Build step (priority, the three goals, quality) and the Run step's switches for
  relaxed orientations, loosening and the search mode. Their values are fixed (below).
* **Per-part settings other than quantity and grouping:** goal and emphasis, quality, gap, critical, holes critical,
  load axis, face roles, and the orientation modes Auto / Keep / Upright only / Free. A knapsack 6 job file still
  runs; its other part settings are dropped (README, *Old job files*).
* **What went with them:** the tests of the removed modules (`test_learn.py`, `test_learn_e2e.py`,
  `test_share_collect.py`, `test_edit.py`, `test_edit_api.py`), their routes in the app (`test_app_v7.py` checks that
  they are gone), the weights page `docs/rule_weights.html`, and the screenshots and the sample report of 6.x.
* **Switched off, not deleted:** the engine's orientation search with its lock, the relaxed searches, LOOSEN and
  reshape. Every part is upright in the operator's rotation, so they never run (`test_v7_engine.py`: no orientation
  search, no relaxed steps, no learning).

**The part dialog** (`web/popup.js`, `web/rater.js`; README, *The part dialog*).

* Two rings, one for a turn about X and one about Y. While a ring is dragged, a label at the pointer shows the ring
  and the angle (`X +30°`). There is no ring for Z.
* The tilt readout: the angle between the part's CAD +Z and the build's up axis, and which side of the part points
  up (`knapsack_v7.tilt_of`). A turn about Z never changes it, so the dialog, the Result and the reports show the
  same number.
* The packer keeps that tilt. Every part runs as *upright in the operator's rotation* (`knapsack_v7.coerce_rules`),
  and the packer chooses among a fixed set of turns about Z (`knapsack_rules.v7_turns`, ordered by `v7_order`): the
  heading with the smallest footprint and the operator's own heading, each with its quarter turns, in steps of 90°,
  45° or 15°. That is at most 8, 12 or 28 poses per part. A part that fits the box in none of them is reported as
  not placed; the dialog and the pre-check of the Run step warn before packing.

**The rule-book panel** (`knapsack_rulepanel.py`, `web/rulepanel.js`, `GET /api/part/<uid>/rulebook`). Beside the
view it lists every orientation rule that applies to the part, judged in the orientation shown: red, yellow or
green, the measured value, the limits and the source. It follows the rings while they are dragged. A click on a
rule paints the faces the rule concerns. Green is the limit the rule audit of the reports calls PASS (one
exception, O-HEIGHT: see *Open questions*); the red limits are knapsack defaults. RULES.md lists every limit (*Rule
panel limits*).

**The fixed settings** (`knapsack_v7.V7_PINNED`; `pin_settings` applies them in the app, on the command line, in the
testbench and in the benches).

| setting | fixed at | why |
|---|---|---|
| learning (`learn_log`, `use_learned`, `learned_weights`) | off | the Learning section is removed |
| `relax_orientation`, `loosen` | off | both change a part's orientation; the operator's tilt is kept |
| goal mix (`priority`, `emphasis`) | Balanced, no emphasis | knapsack 7 has no goal controls |
| `quality` | 0.5 | chosen by the release comparison below |
| `search` | fast | chosen by the release comparison below |
| `optimize` (the global optimizer) | on | |

The step of the turns about Z is not fixed, but its default is the one the release comparison chose: 90° (`fast`,
`knapsack_v7.V7_DEFAULTS`, in the app and on the command line; `Settings` itself keeps `normal`, which the older tests
and the testbench use). The operator can still choose 45° or 15°.

A job file or a command-line option that sets one of them gets one log line (`knapsack 7: <key> is fixed at
<value>`). Everything else can still be set: the box and the material, the gaps and clearances, the floor rule, the
small-parts cage, parts inside cavities, the spreading of a roomy build, the run time, the step of the turns about
Z, the fused-area limits, grouping with staggered bottoms, compaction and the cross-section pass.

**Consumers from the file name** (`knapsack_names.py`, `knapsack_consumers.py`; README, *File names*). The pattern
is `<material>-<First>_<Last>-<order>_<position>-<part>.<ext>`. A consumer is a name plus an order number. Up to
three fields of extra text before a material knapsack knows are ignored. A file whose name does not fit the pattern
is packed like any other part and is *Unassigned*: these files share one report. A name that looks like a consumer
name but cannot be read is flagged on the card and in the pre-check, and no report prints it. The consumer is read
from the file name every time it is needed (`consumer_of`) and is never stored with the part's analysis, so it
survives a change of the class thresholds.

**The reports** (`knapsack_report.py`, `knapsack_report_marks.py`, `knapsack_report_consumer.py`; README,
*Reports*).

* **The operator report:** the overview, then the issues (each one numbered, with a marker and an arrow in the
  views, in the colour of its severity), the unpacking list, the fused area per height and one sorting checklist per
  consumer. The pages of the 6.x report follow as the technical pages, without its cover and without the sections
  of the removed features.
* **One report per consumer** with that consumer's own parts only, and one shared report for the unassigned files.
  *Consumer reports (ZIP)* in the Result step (`--consumer-reports` on the command line) writes them all with one
  click.
* **The privacy rule:** a consumer report shows nothing of the whole build (no build height, no density, no totals)
  and nothing of another consumer (no name, no order number, no file name, no part, not even in grey). Its issue
  texts are fixed sentences filled with the consumer's own numbers. Before a report is saved, a guard reads every
  text of every page and the PDF properties. When it finds another consumer's data, that report is not written; the
  others are. `test/test_privacy.py` guards the rule, and `test/test_hygiene.py` keeps real names out of the
  repository.

**The engine.** On top of the 6.3 engine came the research of 2026-12-10: small parts go into the large open
cavities of other parts when that does not raise the build, and the optimizer records where its result came from.
The next section has what changed, every measurement and every default.

### Packing settings against knapsack 6.3 (the release comparison)

knapsack 7 fixes the quality and the search mode, and it packs without the relaxed and loosened orientations of
6.x, so the fixed values are measured before the release. `tools/bench_v7.py` packs the same builds on two sides:
with knapsack 6.3 (a checkout of commit 03bb25e, every part upright in the same tilt) and with the knapsack 7 engine
in every combination of search (fast or exact), quality (0 or 0.5) and the step of the turns about Z (90° or 45°):
eight variants. The builds are the testbench's holistic builds and three made for knapsack 7 (40 small parts with random
tilts, 12 long bars, a roomy mixed build with two open hosts), synthetic parts only; per build and seed it records
the copies placed, the used height, the packing density, the P-JUMPS violations, the cross-section score and the
run time. The decision rule: a variant may not place fewer copies than 6.3 on any build; among the others the
lowest mean height wins, within 2 % of it the fewest P-JUMPS violations, then the shortest run time; and if the
chosen variant is more than 3 % worse than 6.3 in mean height or mean density, the release stops and the owner
decides.

**Result (2026-12-11).** 14 builds, seeds 0, 1 and 2, run time *quick* (the automatic budgets of the Quick button), 2
workers, one job at a time: 42 jobs per side, 378 in all, none failed. Height and density "vs 6.3" are the mean over
the builds of each build's mean ratio to its own 6.3 result; P-JUMPS violations are summed over the 42 jobs; run time
is the sum of the jobs' wall times.

| side / variant | jobs | placed / requested | builds with fewer copies than 6.3 | mean height mm | height vs 6.3 | mean density % | density vs 6.3 | P-JUMPS violations | worst / limit | cross-section (J jumps) | run time s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| ref63 | 42 | 495 / 495 | - | 104.2 | 1.000 | 5.08 | 1.000 | 457 | 4.00 | 75.093 | 650 |
| fast-q0-fast | 42 | 495 / 495 | - | 104.5 | 1.002 | 5.07 | 1.000 | 422 | 4.00 | 90.650 | 520 |
| fast-q0-normal | 42 | 495 / 495 | - | 103.6 | 0.992 | 5.14 | 1.012 | 444 | 3.98 | 93.273 | 556 |
| fast-q0.5-fast | 42 | 495 / 495 | - | 103.0 | 0.983 | 5.22 | 1.025 | 418 | 4.00 | 78.316 | 555 |
| fast-q0.5-normal | 42 | 495 / 495 | - | 103.9 | 0.996 | 5.21 | 1.008 | 427 | 3.96 | 80.794 | 612 |
| exact-q0-fast | 42 | 495 / 495 | - | 104.4 | 1.001 | 5.06 | 1.001 | 425 | 4.00 | 91.233 | 514 |
| exact-q0-normal | 42 | 495 / 495 | - | 103.4 | 0.988 | 5.16 | 1.017 | 427 | 3.98 | 92.908 | 593 |
| exact-q0.5-fast | 42 | 495 / 495 | - | 103.2 | 0.988 | 5.26 | 1.021 | 420 | 4.00 | 77.958 | 567 |
| exact-q0.5-normal | 42 | 495 / 495 | - | 104.6 | 1.003 | 5.11 | 1.000 | 418 | 3.96 | 76.021 | 677 |

* Rule 1: every variant placed every copy (495 of 495) on every build and seed.
* Rule 2: the lowest mean height is `fast-q0.5-fast` (0.983 of 6.3); within 2 % of it are six variants, of which
  `fast-q0.5-fast` also has the fewest P-JUMPS violations (418, with `exact-q0.5-normal`, which is outside the 2 %).
* Rule 3: pass. `fast-q0.5-fast` is 1.7 % lower and 2.5 % denser than 6.3, with 8.5 % fewer P-JUMPS violations and
  15 % less run time.

So knapsack 7 packs with fast search at quality 0.5 (`V7_PINNED`, as written before the comparison) and turns parts
about Z in 90° steps by default (`V7_DEFAULTS`; before the comparison the default was 45°).

Per build (mean height over the 3 seeds, `fast-q0.5-fast` against 6.3): lower on `v7_bars12` (40.6 against 52.4 mm),
`thermal_ends` (124.0 / 132.4), `scarce` (93.3 / 99.2), `pa12w` (55.1 / 56.0) and `v7_small40` (80.6 / 81.4); higher
on `dense_fr` (127.0 against 121.1 mm: seed 0 136.3 against 116.0, seeds 1 and 2 equal or lower), `group_levels`
(63.0 / 60.7: seed 0 69 against 58), `group_plane` (106 / 104 on every seed) and `v7_roomy_hosts` (88.4 / 87.7);
equal on the four builds whose height is set by one part (`tpu`, `floor_off`, `floor_always`, `mix`) and on
`jump_limits`. Three seeds at the Quick budgets are a coarse measurement: the variants within 2 % of each other
are not told apart by it, and the release keeps the rule's choice rather than reading more into it.

Reproduce: `python tools/bench_v7.py --ref <6.3 checkout> -o <out> --variants all --seeds 0,1,2 --run-time quick`
(about 1.5 h on 2 workers; the folder keeps finished jobs, so an interrupted run continues).

## What knapsack 7 changed in the engine (research of 2026-12-10)

The owner (2026-12-10): "go with the research. Implement the research. I want it to be especially more aware of part
placement in large cavities etc." The research comparison (knapsack against the packing, levelling and vendor
literature, with its ranked improvements) goes straight into knapsack 7; there is no separate 6.x research release.
Each change sits behind a module switch and is measured over seeds in evaluation mode (`optimizer_evals`, one
worker) in the packing mode of knapsack 7: every part upright with the operator's tilt, turned about Z only, the
settings pinned by `knapsack_v7.pin_settings`. Compaction and the cross-section pass keep their time budgets, so the
J after them can differ by a move between two runs - the optimizer's J beside it does not; for small effects the
bench gives them room (`compact_time` and `cs_time` 600). In 7.0: the cavity-aware placement and the optimizer work.
Not in 7.0: the research items on compaction, cross-section moves and very full builds.

### The bench and the optimizer's provenance

`bench_seeds.py` measures the packing mode of knapsack 7 by default (`--mode v7`): every part gets the rules of
`knapsack_v7.coerce_rules` - upright in the operator's rotation R, turned about Z only - and the settings are those of
`knapsack_v7.pin_settings`, then the variant's (only a variant can change a fixed setting, e.g. `s.quality=0.0`; one
given with `--settings` fails the run). R of a built-in job's part is fixed per job - drawn once from a generator
seeded by the job's name, never by the run's seed - so every seed and variant packs the same job: the hosts of the
cavity jobs keep their opening up (as imported or turned about Z), half of the other parts are tilted by 15-90 deg and
half stay as imported, the cubes of `overfull` stay as imported. Every line of `runs.jsonl` holds the mode and the
parts' tilts, and `--resume` refuses an output folder of the other mode. `--mode auto` is the bench as it was first
written (the parts' own rules, most of them the engine's orientation search; the engine's default settings), for a
6.x checkout. The numbers in the entry below are of that first form (automatic orientations, before the port into
knapsack 7); the entries on the cavity placement and the optimizer are measured in the knapsack 7 mode.

First run in the knapsack 7 mode after the port (seed 0, 60 evaluations, 1 worker, every research switch at its
provisional value; one seed - a check that the mode runs, not a measurement): `cavity` 38 / 38 placed, J 40.3, height
94.0 mm, 7.0 %, 1 mm 66 %, 5 mm 60 %, peak 2.38, 5 copies nested (open box 1, tube 2, bowl 2), 118 s - the optimizer
kept the greedy start (J 43.9), the cross-section pass brought it to 40.3, compaction and the pass were cut by the
clock; `mix` 32 / 32, J 46.0, 61.0 mm, 6.1 %, 1 mm 67 %, 5 mm 72 %, peak 3.70, none nested, 82 s (greedy 52.8,
optimizer 51.1, after the cross-section pass 46.0; nothing cut). The tilts of that run: `cavity` discs and blocks
30 deg, hosts, cubes and pins as imported; `mix` discs and rings 30 deg, clips 60 deg, the rest as imported.

* **Measure before changing: a multi-seed bench and the optimizer's provenance** (research item 1; parallel tempering
  ladders are tuned from swap statistics: Katzgraber 2006, Syed 2022). `bench_seeds.py` packs built-in synthetic jobs
  (`mix`, `cavity` - an open box, a bowl, a tube and a frame with 34 small parts that fit their cavities -,
  `cavity_scarce`, `scarce`, `clips`, `overfull`) or a job file (`templates(pc)`, optional `settings()`) over seeds
  and variants (`name:knapsack_core.CONST=value,s.FIELD=value`), one subprocess per run, one at a time, evaluation
  mode by default, and prints per job and variant the median and IQR (min-max below 5 seeds) of placed, J, height,
  density, the interior 1 mm / 5 mm jumps, peak, nested copies, extra family levels, run time, and the median paired
  difference to the first variant (seeds better / worse); `--repo` measures another checkout. The optimizer records
  (`knapsack_optimizer.PROVENANCE`, on; bookkeeping only) the replica swaps tried / accepted per temperature pair and
  where the winner came from - finish candidate, chain, temperature rank, round, move, strategy gene (floor weight,
  corner bias, thermal multiplier including 0, room look-ahead), placement-policy genes - or the start layout kept;
  summary `optimizer.provenance`, a run-log line, the bench's table and one sentence beside the finish line of the
  report. Proof run (`mix`, `cavity`, seeds 0-1, 60 evaluations, 1 worker, provenance on vs off): the same layouts
  (mix: 32/32, J 22.0 [21.8-22.1], height 73.1 [71.4-74.7] mm, 5.1 %, 1 mm 26 %, 5 mm 29 %, peak 1.37, 118 s, both
  ways; cavity: 38/38, J 47.5 [47.3-47.6], 92.0 mm, 7.1 %, 1 mm 64 %, 5 mm 57 %, peak 2.39, 1 / 4 copies nested, 104
  vs 102 s) except one pair (cavity seed 1: J 47.606 / 47.620): the optimizer's result was identical in all four
  pairs, the cross-section pass was cut by its time budget. Evaluation mode fixes the optimizer only; compaction and
  the cross-section pass keep their time budgets (the bench's column `cut` counts the stages the clock stopped: the
  pass in 6 of 8 proof runs) - for small effects give them room (`--settings '{"compact_time": 600, "cs_time":
  600}'`: cavity seed 1 twice, both passes converged, J 47.598 both times, 149 / 138 s instead of 104 s). First answers: the optimizer beat the start layout in 4 of 4 runs; the winners came from the coldest
  temperature (mix: chain 1, the extent-order start, round 4, insert / gene moves; cavity: chain 0, rounds 5 / 1),
  none from a thermal-0 decode (the open question of 6.3); the middle temperature pair never swapped (0 of 12 tries;
  the outer pairs: mix 2 / 4 and 2 / 4, cavity 0 / 4 and 1 / 4) - a hint that the ladder is too wide in the middle,
  not acted on at two seeds. In the roomy `cavity` job only 1-4 of the 34 small parts went into a cavity: the baseline of the
  cavity work.

### Cavity-aware placement

The owner (2026-12-10): small parts go into the large open cavities of other parts, also when the build is roomy.
6.3 looked into a cavity precisely only for a copy that fitted nowhere else. The code: `knapsack_core`
`CAVITY_PREFER` and its constants, `CAVITY_KEEP`, `CAVITY_J_TOL`, `CAVITY_J_TOL_H`, `DEC_EXACT_RERANK`,
`DEC_ABOVE_TOP`, `DEC_J_WEIGHTS`, `DEC_CONTACT`; tests `test/test_research_place.py` and
`test_v7_engine.CavityTest.test_cavity_when_roomy`, the test knapsack 7.0 waited for.

**What the engine does now.**

* *The decoder* (`Packer.run`, `CAVITY_PREFER`). A large cavity is the space a part encloses along a straight line and
  that stays open behind an opening of at least 30 mm (`cavity_large`; closed voids are solid). A copy that fits a
  large cavity of a placed part - the host at least as large on every axis, half of the copy's voxels in the cavity -
  gets its positions there as candidates beside the open ones: at the packer's spacing, at the safe spacing and at the
  tight one, every one through the exact gap check and the take-apart check. A position in a cavity gets a bonus
  (`CAVITY_W`, smaller for a small copy and in a roomy build, larger snug against the cavity's walls and floor), and
  the copy's height above its host's bottom does not count against it up to the cavity's floor, so a cavity fills from
  its floor. No bonus where the copy's top would be above the run's height target, and none for a thin and long or a
  critical part (the floor rules decide for those). The optimizer's coarse decoder does the same on its grid and tests
  the way out there too. The search uses the part's own poses only: a knapsack 7 part (upright in the operator's
  rotation, turned about Z, no relaxed orientations) nests in one of its Z turns and keeps its tilt.
* *After the decoder* (`CAVITY_KEEP`). J and the costs of the later passes have no term for a nest, so compaction and
  the cross-section pass took nests apart for a fraction of a J point. They now leave a copy that lies in a large
  cavity in a large cavity, and move a host only with its guests, all by the same number of layers - as one
  translation, each copy as it lies, and only when every pair in the group keeps its gap (review of 2026-12-11).
* *The optimizer's choice* (`CAVITY_J_TOL` 3 %, `CAVITY_J_TOL_H` 6 %). Of the layouts within 3 % of the lowest J, and
  of those within 6 % that are not higher than the layout with the lowest J, the one with the most copies in large
  cavities is taken. When that is not the layout with the lowest J, the optimizer's provenance records it
  (`nest_choice`), and the run log and the report say so with both J.
* Every nested copy has its row in summary `nesting` (host, direction, path), `nest_check.order_ok` holds, and
  `enrich_summary` lists it in `unpacking.nested`.

**The 7.0 gate** (spec 2.9) passes: an open box and one small block in a 300 mm box with the pinned settings - the
block lies in the box, the build is no higher than with `nest_cavities` off, the row has a direction and a path, the
unpacking list has it, every copy keeps its tilt. The test fails with `CAVITY_PREFER` or `CAVITY_KEEP` off, and
without the optimizer's choice by nests (both bounds 0).

**Measurement.** `bench_seeds.py` in the knapsack 7 mode, 150 evaluations, one worker, `compact_time` and `cs_time`
600 (no stage was cut by the clock), every layout audited; 51 runs, and 19 more after the review of 2026-12-11 (its
paragraph below). Jobs: `cavity` (roomy: an open box, a bowl, a tube
and a frame with 34 small parts in a 300 x 250 x 200 mm box; discs and blocks tilted by 30 deg), `cavity_scarce` (four
hosts that fill the floor of a 90 mm high box, 26 small parts; cubes tilted by 30 deg), `mix` (32 parts, no large
cavity; discs and rings 30 deg, clips 60 deg). Variants: `base` (the defaults), `nocav` (`CAVITY_PREFER` off), `before
the research` (the engine of branch v7 before the research came in, commit c6138a5, the same bench, mode and
settings), and one switch changed at a time. The rows of one switch on the two cavity jobs were measured before the
6 % bound existed: they are paired with the row `CAVITY_J_TOL_H` 0, the `base` of that time. Mean and [lowest -
highest] over the seeds; "start kept" counts the runs in which no layout of the optimizer beat the first one.

| job | variant | seeds | placed | nested | height mm | J | J first layout | J after optimizer | 1 mm jump % | 5 mm jump % | start kept | run s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| cavity | base | 0-4 | 38 / 38 | 15.6 [14 - 18] | 92.4 [86.0 - 94.0] | 40.06 [34.64 - 41.53] | 45.03 | 44.19 [42.66 - 45.03] | 62 [48 - 66] | 56 [48 - 58] | 3 of 5 | 189 [173 - 233] |
| cavity | nocav | 0-4 | 38 / 38 | 3.0 [1 - 5] | 108.1 [94.7 - 112.0] | 33.84 [30.11 - 39.80] | 51.77 | 43.16 [40.31 - 47.16] | 56 [48 - 69] | 52 [46 - 63] | 0 of 5 | 176 [156 - 199] |
| cavity | before the research | 0-2 | 38 / 38 | 2.3 [2 - 3] | 101.3 [96.0 - 112.0] | 37.04 [30.34 - 40.39] | 43.41 | 42.49 [40.64 - 43.41] | 59 [49 - 64] | 53 [47 - 55] | 2 of 3 | 159 [142 - 194] |
| cavity | `CAVITY_J_TOL_H` 0 | 0-4 | 38 / 38 | 15.4 [14 - 18] | 97.6 [94.0 - 112.0] | 39.53 [31.96 - 41.53] | 45.03 | 43.98 [42.13 - 45.03] | 64 [58 - 66] | 58 [57 - 58] | 3 of 5 | 182 [151 - 211] |
| cavity | `DEC_J_WEIGHTS` on | 0-4 | 38 / 38 | 18.4 [17 - 20] | 88.8 [86.0 - 90.7] | 38.22 [35.07 - 41.67] | 50.01 | 43.55 [41.13 - 44.78] | 54 [46 - 70] | 52 [46 - 69] | 0 of 5 | 175 [147 - 214] |
| cavity | `CAVITY_W` 0.3 | 0-2 | 38 / 38 | 15.7 [12 - 18] | 91.3 [86.0 - 94.0] | 37.38 [33.43 - 39.61] | 43.97 | 41.38 [41.05 - 41.88] | 60 [50 - 65] | 54 [50 - 58] | 0 of 3 | 182 [171 - 190] |
| cavity | `DEC_EXACT_RERANK` off | 0-1 | 38 / 38 | 19.0 | 98.0 [86.0 - 110.0] | 38.83 [34.59 - 43.07] | 52.74 | 44.89 [42.80 - 46.97] | 62 [52 - 71] | 60 [52 - 67] | 0 of 2 | 187 [167 - 208] |
| cavity | `DEC_ABOVE_TOP` off | 0-1 | 38 / 38 | 15.0 | 101.0 [92.0 - 110.0] | 39.76 [38.06 - 41.46] | 44.76 | 43.51 [42.25 - 44.76] | 69 [65 - 72] | 64 [59 - 68] | 1 of 2 | 194 [160 - 229] |
| cavity | `CAVITY_COARSE_WAYOUT` off | 0 | 38 / 38 | 14 | 94.0 | 41.53 | 45.03 | 45.03 | 65 | 57 | 1 of 1 | 169 |
| cavity_scarce | base | 0-2 | 30 / 30 | 21.7 [20 - 24] | 65.1 | 63.56 [63.01 - 63.92] | 69.15 | 66.16 [65.31 - 67.00] | 52 [50 - 55] | 50 [48 - 52] | 0 of 3 | 90 [88 - 94] |
| cavity_scarce | nocav | 0-2 | 30 / 30 | 20.0 | 65.1 | 63.78 [63.75 - 63.80] | 65.10 | 65.08 [65.05 - 65.10] | 54 | 51 | 2 of 3 | 64 [55 - 69] |
| cavity_scarce | before the research | 0-1 | 30 / 30 | 20.0 | 65.1 | 63.80 | 65.10 | 64.97 [64.84 - 65.10] | 54 | 51 | 1 of 2 | 63 [62 - 64] |
| cavity_scarce | `DEC_J_WEIGHTS` on | 0 | 30 / 30 | 20 | 65.1 | 63.01 | 69.15 | 66.16 | 50 | 48 | 0 of 1 | 128 |
| cavity_scarce | `CAVITY_W` 0.3 | 0 | 30 / 30 | 20 | 65.1 | 63.16 | 66.15 | 65.85 | 51 | 49 | 0 of 1 | 89 |
| cavity_scarce | `DEC_EXACT_RERANK` off | 0-1 | 30 / 30 | 22.0 [20 - 24] | 65.1 | 64.43 [63.63 - 65.23] | 69.15 | 66.70 [66.08 - 67.33] | 52 [51 - 53] | 50 [48 - 52] | 0 of 2 | 114 [93 - 135] |
| cavity_scarce | `DEC_ABOVE_TOP` off | 0 | 30 / 30 | 20 | 65.1 | 63.01 | 69.15 | 66.16 | 50 | 48 | 0 of 1 | 108 |
| cavity_scarce | `DEC_CONTACT` on | 0-2 | 30 / 30 | 20.0 | 65.1 | 62.99 [62.73 - 63.19] | 69.16 | 66.10 [65.66 - 66.69] | 51 [50 - 52] | 47 [47 - 48] | 0 of 3 | 123 [102 - 135] |
| cavity_scarce | `CAVITY_COARSE_WAYOUT` off | 0 | 30 / 30 | 20 | 65.1 | 63.01 | 69.15 | 66.16 | 50 | 48 | 0 of 1 | 108 |
| mix | base | 0-2 | 32 / 32 | 0 | 62.7 [61.0 - 63.8] | 45.45 [44.57 - 46.83] | 52.84 | 48.70 [47.46 - 50.79] | 67 | 66 [65 - 68] | 0 of 3 | 125 [109 - 142] |
| mix | nocav | 0 | 32 / 32 | 0 | 63.4 | 46.83 | 52.84 | 50.79 | 67 | 65 | 0 of 1 | 132 |
| mix | before the research | 0-2 | 32 / 32 | 0 | 62.2 [58.3 - 68.3] | 53.32 [53.24 - 53.47] | 55.55 | 54.53 [54.41 - 54.59] | 53 [52 - 56] | 67 [64 - 69] | 0 of 3 | 128 [124 - 130] |
| mix | `DEC_J_WEIGHTS` on | 0-2 | 32 / 32 | 0 | 61.5 [56.7 - 66.8] | 45.02 [44.60 - 45.28] | 51.17 | 49.60 [47.83 - 51.17] | 67 | 66 [64 - 69] | 1 of 3 | 154 [149 - 163] |
| mix | `DEC_EXACT_RERANK` off | 0-2 | 32 / 32 | 0 | 65.6 [59.3 - 70.7] | 42.82 [36.60 - 46.06] | 55.51 | 49.63 [46.44 - 52.10] | 62 [54 - 67] | 64 [53 - 73] | 0 of 3 | 145 [136 - 151] |
| mix | `DEC_ABOVE_TOP` off | 0-2 | 32 / 32 | 0 | 58.9 [55.0 - 65.0] | 50.46 [48.08 - 51.69] | 53.16 | 52.70 [52.36 - 52.99] | 74 [66 - 80] | 69 [67 - 72] | 0 of 3 | 133 [121 - 146] |

The run times are wall times on a machine other jobs shared: the same work took 89 to 128 s (`cavity_scarce` base,
`DEC_J_WEIGHTS` on and `DEC_ABOVE_TOP` off are the same layouts). They say little below 30 %. A variant that is the same
layout as `base` in every number (`CAVITY_COARSE_WAYOUT` off; `DEC_J_WEIGHTS` on and `DEC_ABOVE_TOP` off on the scarce
job; `nocav` on `mix`, which has no host) was not run at further seeds. On the scarce job the 6 % bound changes
nothing (the same three layouts), so its `base` row stands for both.

The terms of J on the roomy job (means of seeds 0-4; before the research seeds 0-2), and the fused-area profile:

| variant | J | height | jumps | homogeneity | centre | jump cost | largest layer x reference | start of the build x reference |
|---|---|---|---|---|---|---|---|---|
| base | 40.06 | 10.28 | 22.79 | 2.76 | 4.07 | 1.56 [1.10 - 1.70] | 2.39 | 1.84 [1.14 - 2.02] |
| nocav | 33.84 | 12.86 | 13.72 | 1.96 | 4.96 | 0.90 [0.59 - 1.59] | 2.23 | 1.29 [1.09 - 2.00] |
| before the research | 37.04 | 11.70 | 19.30 | 2.08 | 3.80 | 1.30 [0.61 - 1.65] | 2.34 | 1.69 [1.04 - 2.01] |
| `CAVITY_J_TOL_H` 0 | 39.53 | 10.99 | 21.83 | 2.69 | 3.86 | 1.49 [0.77 - 1.70] | 2.34 | 1.79 [0.86 - 2.02] |
| `DEC_J_WEIGHTS` on | 38.22 | 10.04 | 20.88 | 2.09 | 5.07 | 1.41 [1.16 - 1.72] | 2.24 | 1.55 [1.21 - 2.06] |

**What the numbers say.**

* *The cavities are used.* In the roomy job 14 to 18 of the 34 small parts lie in a host (1 to 5 without the
  preference, 2 to 3 before the research), in the scarce job 20 to 24 of 26 (20 without). No copy was left out in any
  run.
* *The build is not higher.* On every seed the height with the preference is at most that without it: roomy 94.0 /
  86.0 / 94.0 / 94.0 / 94.0 mm against 110.0 / 112.0 / 94.7 / 112.0 / 112.0 mm, scarce 65.1 mm both ways. Against the
  engine before the research (seeds 0-2): 94 / 86 / 94 mm against 112 / 96 / 96 mm.
* *Every nest comes apart.* The audit of every layout (the 51 and the 14 after the review) has no FAIL row (overlap,
  spacing, trapped copies; smallest gap 5.1 mm at a 5 mm spacing), no copy is trapped or removed by the final check.
  On the roomy job's layout (seeds 0, 2
  and 4) all 14 nests were checked one by one: each has its row with a direction and a path (the shortest 26 mm), the
  engine's own list of guests and the rows are the same 14 copies, `order_ok` holds, `unpacking.nested` has all 14,
  every copy keeps its tilt. `test_every_nest_is_listed_with_its_way_out` keeps that check.
* *The price: J is higher in the roomy job.* J 40.1 against 33.8 without the preference (+6.2, 18 %); per seed +5.2,
  +2.9, +1.7, +11.0, +10.3. The 1 mm and 5 mm jumps are 62 / 56 % against 56 / 52 %. What grows is the jump term
  (+9.1) and homogeneity (+0.8); the height term (-2.6) and the centre term (-0.9) fall. In the scarce job J is the
  same (63.6 against 63.8), in a job without large cavities nothing changes. Against the engine before the research
  the difference is smaller and of both signs: J 39.2 against 37.0 on seeds 0-2 (+11.2, -5.8, +1.1).
* *Where the price comes from.* Not from the guests: with the 3 % bound alone the optimizer found on seed 1 a layout
  with 17 nests that ended at J 32.0, as good as the 31.8 without nests (with the 6 % bound that seed takes a layout
  with 18 nests, which ends 26 mm lower at J 34.6). It comes from where the hosts lie. In 4 of the 5 runs with the
  preference the hosts stand at the bottom of a 94 mm build, and the build starts with the open box's floor: 100 cm2,
  twice the reference area, in the first layers (start 2.0 x; that alone is 0.76 of the jump cost 1.70, the peak term
  another 0.66). Without the preference the usual layout (seeds 1, 3, 4) is spread over 112 mm: small parts on the
  floor, the open box 20 mm above it (start 1.1 x, jump cost 0.6). The first layout is the better one with the
  preference (J 45.0 against 51.8), and after the optimizer the two are level (44.2 against 43.2). The difference
  arises in the passes after it: on the seven layouts that start with the open box's floor they gain 1.6 to 3.8 J, on
  seven of the eight that do not 8 to 11 J, whichever variant the layout came from (`nocav` seed 2 and
  `DEC_J_WEIGHTS` seeds 1 and 4 start with that floor too and end at 38.5 to 40.3). A host with guests is not lifted
  off the floor later: the parts above it are in the way, and a few mm up do not lower the cost (the move of a host
  with its guests happened twice in the 51 runs). So the price is the price of the lower, denser layout and of an
  optimizer that chooses by the J before those passes - a point for the optimizer work, not for the placement.
* *The optimizer is not held back by the cavity terms.* With the preference it kept the first layout in 3 of 5 runs
  of the roomy job because no layout it decoded at full resolution had a lower J (the best 46.0, 48.0 and 51.5
  against 45.0) - the first layout is simply 6.7 J better than without the preference. The choice by nests
  (`CAVITY_J_TOL`) took a layout other than the one with the lowest J in 7 of the 51 runs, 0.4 to 1.5 J above it
  (roomy job, seeds 1 and 3: 17 and 18 nests for 0.4 J). The 6 % bound changes one of the eight runs of the two cavity
  jobs: roomy seed 1, 18 nests for 1.5 J.
* *Tried against the price* (both with the 3 % bound alone). A weaker bonus (`CAVITY_W` 0.3): the roomy job's J 37.4
  against 38.3 on seeds 0-2 (lower on 2 of 3), as many nests there - but in the roomy four-cup test build one cup goes
  into the open box instead of three. Kept at 0.6: the owner asked for the nests. `DEC_J_WEIGHTS` on: see the
  defaults.

**Defaults, each by the measurement.** A switch other than `CAVITY_PREFER` goes on only if the final J is better or
equal on a majority of seeds and jobs and it costs no more than about 10 % run time.

| switch | value | why |
|---|---|---|
| `CAVITY_PREFER` | on | the owner's decision; the build was never higher, no copy lost, every nest comes apart. The roomy job pays 6.2 J for it (see above) |
| `CAVITY_KEEP`, `CAVITY_J_TOL` 0.03 | on | the 7.0 gate fails without the first, and without any choice by nests |
| `CAVITY_J_TOL_H` | 0.06 | review of 2026-12-11: with the 3 % bound alone a whole run left a 46 mm cup beside the open box of a two-part build - the nest costs 3.6 % of J there, and the build with it is 2 mm lower (80.05 against 82.0 mm). 0.06 is the smallest round bound that takes that nest; larger ones were not measured. On the bench the same layout as with 0 in 7 of 8 runs (roomy seeds 0-4, scarce 0-2); roomy seed 1: 18 nests against 17 and 86 against 112 mm for J 34.6 against 32.0. Said plainly: the final J is equal on 7 of 8 and higher on one, so J gives no reason for it. It is on because the owner asked for the nests wherever the build is not raised, and it applies only to a layout that is not higher |
| `CAVITY_W` 0.6, `CAVITY_ROOMY` 0.3, `CAVITY_REF_MM` 40, `CAVITY_SNUG` 0.5 | kept | 0.3 for `CAVITY_W` nests one cup of four instead of three in the roomy test build; the others were not varied - a difference of 1 to 2 J is below the spread between seeds (up to 10 J on the roomy job), and the runs for it were not in the budget |
| `CAVITY_COARSE_WAYOUT` | on | the same layouts with it off on both cavity jobs (their hosts are open, no way out is ever refused); it is the safe side for a host that traps |
| `DEC_EXACT_RERANK` | on | on for the first layout, which does not depend on the seed: its J is 45.0 with the switch against 52.7 without on the roomy job and 52.8 against 55.5 on mix (the same on the scarce job), for about 1 % of a decode. The final J does not decide: without the switch it was higher on 5 of 7 seed pairs (roomy +1.6, +2.6; scarce +0.6, +1.3; mix +1.5) and lower on two of mix (-1.1, -8.4); the seven differences sum to 2.8 J in favour of off, far inside the spread between seeds, and the cavity jobs have two seeds each |
| `DEC_ABOVE_TOP` | on | without it the mix job's J was higher on 3 of 3 seeds (+4.8, +3.5, +6.7; 1 mm jump 74 against 67 %), the roomy cavity job's on 1 of 2 (-0.1, +6.1), the scarce job did not change |
| `DEC_J_WEIGHTS` | off | the data does not decide. J lower on 3 of 5 seeds of the roomy job (-6.0, +6.6, -6.5, +0.6, -1.2) and on 1 of 3 of mix (-2.2, +0.7, +0.2), no change on the scarce job: 4 better, 4 worse. With it the roomy job was lower on every seed (88.8 against 97.6 mm) with 2 to 4 more nests, but its first layout is worse (J 50.0 against 45.0) |
| `DEC_CONTACT` | off | on the scarce job J fell on 3 of 3 seeds, by 0.3 to 0.7 (under 1 %), with 20 nests instead of 20 to 24; the run took about 40 % longer (the optimizer's 160 decodes 60 to 66 s against 34 to 47 s). Off in roomy builds by design |

**Decoder speed.** One greedy decode of `mix` (no large cavity): 6.30 s with `CAVITY_PREFER`, 6.20 s without (the
lowest of three runs each, the same layout): +1.6 %. With large cavities the decode takes longer: the roomy cavity job
19.3 s against 11.7 s (1.65 x), and the scarce job's whole run 90 s against 64 s. That time goes into scoring every
free position instead of the lowest per column (the bonus makes the score not monotone in z) and into the cavity
lookups; it was not reduced.

**Review of 2026-12-11.** What the review of the finished work changed, each with its measurement:

* *A host moved with its guests could end closer to them than the gap.* The cross-section pass posed every member of
  the group again at its voxel anchor and checked it only against the copies outside the group. The slide pass before
  it leaves a free copy up to half a voxel off its anchor, each by its own amount: in a build of an open box and one
  cup the two ended 4.5 mm apart at a 5 mm gap. Now the group moves by one translation, each copy as it lies, checked
  exactly against the copies outside, and a shift is taken only when every pair inside keeps its gap (a level of a
  grouped family too). `base` again after the fix (roomy seeds 0, 1, 3, scarce 0-2): the same layouts number for
  number in 6 of 6 runs, among them roomy seed 1, one of the two runs of the 51 in which a host had moved with its
  guests (the tube, where no gap depends on z).
* *A cup-sized guest stayed outside in a nearly empty build.* See `CAVITY_J_TOL_H` in the defaults;
  `test_cup_sized_guest_through_the_whole_run` holds it. What the 6 % bound means: a nest that costs more than 6 % of
  J, or more than 3 % in a layout that is higher, is still not taken.
* *The research against the engine before it* (the `before the research` rows). `mix`: J lower on 3 of 3 seeds by 6.6
  to 8.7 (45.5 against 53.3; jump cost 2.65 against 3.50), the height the same (62.7 against 62.2 mm) - but the
  largest 1 mm jump is higher (67 % on all three seeds against 52 to 56 %), and so is the count of P-JUMPS violations
  (9 / 10 / 12 against 8 / 8 / 8). Roomy cavity job, seeds 0-2: 14 / 18 / 14 parts in cavities against 3 / 2 / 2, the
  build lower on every seed (94 / 86 / 94 against 112 / 96 / 96 mm), J 39.2 against 37.0 (+11.2, -5.8, +1.1), the
  1 mm jump 65 / 48 / 65 % against 49 / 64 / 64 %. Scarce cavity job, seeds 0-1: J 63.0 / 63.9 against 63.8 / 63.8,
  20 / 24 nests against 20 / 20, the same height; the run takes 86 to 105 s against 62 to 64 s.

**Open.** The owner's call: the roomy job's J with nests (40.1 against 33.8 without the preference, 39.2 against 37.0
before the research on seeds 0-2; the 1 mm jump 62 against 56 %) for a build 16 mm lower with 16 instead of 3 parts in
cavities. `DEC_J_WEIGHTS` on would give lower builds with more nests at about the same J; five seeds do not decide
it. The run time of a build with large cavities (decode 1.65 x) is paid in evaluations when the run has a time
budget.

### Optimizer

The research found one weak point in the optimizer: it searches on a coarse grid and decodes only its best layouts
(eight in the runs below) at full resolution with the exact checks, and in 6.3 a candidate often placed a copy fewer
there than on the coarse grid ("Known limits": 4-19 of 22-24 finish candidates). Four changes against that gap, each
a switch of `knapsack_optimizer`, all **off** in knapsack 7.0 (the measurement below); tests
`test/test_research_search.py`.

* `OPT_EXACT_PEEK`: every 4 rounds the search's best layout so far is decoded at full resolution and kept, so the
  finish chooses among its eight candidates and these.
* `OPT_DIVERSE_FINISH`: the eight finish candidates are chosen to differ (by copies placed and by order, poses and
  strategy over the first three quarters of the order) instead of the eight lowest coarse J.
* `OPT_COARSE_POSE` (`knapsack_core.COARSE_POSE_R`): a copy that finds no place in a full-resolution decode tries the
  pose it had on the coarse grid and the anchors next to it, checked exactly; a candidate that still places fewer
  copies is decoded once more following its coarse layout. In the knapsack 7 mode a copy keeps its tilt there (test
  `V7ModeTest`).
* `OPT_ADAPTIVE_LADDER`: the two middle temperatures of the search follow the swap statistics every 4 rounds, so that
  every neighbouring pair of temperatures swaps about equally often.

**Measurement.** `bench_seeds.py` in the knapsack 7 mode, 150 evaluations, one worker, `compact_time` and `cs_time`
600 (no stage cut by the clock), every layout audited (no FAIL row); 31 runs. Jobs: `mix` (32 parts), `cavity` (the
roomy cavity job, 38 parts), `clips` (29 copies of five parts, the job with the most copies per part). The runs were
made before the 6 % bound of the choice by nests (`CAVITY_J_TOL_H`, cavity entry): with it `cavity` seed 1 ends at
J 34.64, 86.0 mm (43.20 after the optimizer); no other row changes, and no switch touches that choice. The runs
without a switch, per seed:

| job | seed | placed | final J | J after optimizer | J first layout | height mm | 1 mm jump % | 5 mm jump % | winner: coarse J -> full-resolution J | candidates better than the first layout | optimizer s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| mix | 0 | 32 / 32 | 46.83 | 50.79 | 52.84 | 63.4 | 67 | 65 | 55.24 -> 50.79 (-4.45) | 7 of 8 | 72 |
| mix | 1 | 32 / 32 | 44.57 | 47.84 | 52.84 | 61.0 | 67 | 66 | 54.78 -> 47.84 (-6.94) | 7 of 8 | 96 |
| mix | 2 | 32 / 32 | 44.95 | 47.46 | 52.84 | 63.8 | 67 | 68 | 54.33 -> 47.46 (-6.87) | 8 of 8 | 83 |
| cavity | 0 | 38 / 38 | 41.53 | 45.03 | 45.03 | 94.0 | 65 | 57 | first layout kept | 0 of 8 | 76 |
| cavity | 1 | 38 / 38 | 31.96 | 42.13 | 45.03 | 112.0 | 58 | 57 | 47.66 -> 42.13 (-5.53) | 7 of 8 | 87 |
| cavity | 2 | 38 / 38 | 41.53 | 45.03 | 45.03 | 94.0 | 65 | 57 | first layout kept | 0 of 8 | 86 |
| cavity | 3 | 38 / 38 | 41.09 | 42.66 | 45.03 | 94.0 | 66 | 58 | 44.93 -> 42.66 (-2.27) | 8 of 8 | 93 |
| cavity | 4 | 38 / 38 | 41.53 | 45.03 | 45.03 | 94.0 | 65 | 57 | first layout kept | 0 of 8 | 89 |
| clips | 0 | 29 / 29 | 34.48 | 35.52 | 42.97 | 69.5 | 50 | 56 | 35.98 -> 35.52 (-0.46) | 8 of 8 | 259 |
| clips | 1 | 29 / 29 | 31.13 | 39.56 | 42.97 | 69.5 | 59 | 53 | 36.93 -> 39.56 (+2.62) | 8 of 8 | 275 |
| clips | 2 | 29 / 29 | 29.25 | 33.34 | 42.97 | 69.5 | 52 | 46 | 35.01 -> 33.34 (-1.67) | 8 of 8 | 313 |

Each switch on by itself, on `mix` seeds 0-1, `cavity` seeds 0-1 and `clips` seed 0 (5 runs per switch, paired with
the run above of the same job and seed):

| switch on | final layout | what it did in the search | optimizer time x without (mix / cavity / clips) |
|---|---|---|---|
| `OPT_EXACT_PEEK` | the same as without in 5 of 5 runs | 1 to 3 more layouts decoded per run (9 to 11 instead of 8); none of them won | 1.23 / 1.33 / 1.06 |
| `OPT_DIVERSE_FINISH` | the same in 5 of 5 | another finish set in 4 of 5 runs, but the three best full-resolution layouts were the same ones every time | 1.12 / 1.21 / 1.02 |
| `OPT_COARSE_POSE` | the same in 5 of 5 | nothing: no copy was without a place, so no coarse pose was tried (0 uses in 5 runs) | 1.10 / 1.21 / 1.04 |
| `OPT_ADAPTIVE_LADDER` | the same in 5 of 5 | the middle temperatures moved (`mix` seed 0: 0.126 / 0.465 to 0.083 / 0.246); in 1 of 5 runs one finish candidate changed, the winner never | 1.12 / 1.16 / 1.16 |

**What the numbers say.**

* *No switch changed a result.* All 20 runs with a switch end in the layout of the run without it, number for
  number: the same final J, J after the optimizer, height, jumps and copies placed. So the final J is equal on every
  seed and job and better on none.
* *The gap the switches were made for did not occur in the knapsack 7 mode.* Of the 260 candidates decoded at full
  resolution in the 31 runs none placed a copy fewer or lost a rule unit against its coarse decode. A knapsack 7 part
  has at most its Z turns and no relaxed orientations; the copies these jobs place on the coarse grid they also place
  exactly. The full-resolution J of the winner was lower than its coarse J in 7 of the 8 runs with a winner (by 0.5
  to 6.9), higher in one (`clips` seed 1, +2.6).
* *The coarse order says little about the full-resolution order.* The rank correlation of coarse and full-resolution
  J among the eight finish candidates is 0.2 on average (-0.71 to 0.79 over the 11 runs), and the winner was the
  coarse best in none of the 8 runs (rank 2 to 8). Decoding eight candidates and choosing by the full-resolution J is
  what protects the result; `OPT_DIVERSE_FINISH` and `OPT_EXACT_PEEK` widen that set, and here the same layouts won.
* *Time.* A switch does the same work as the run without it (`OPT_COARSE_POSE` and `OPT_DIVERSE_FINISH`: the same
  eight decodes) or a little more (`OPT_EXACT_PEEK`: 1 to 3 decodes of 3 to 5 s each, 24 s on `clips`). The factors
  of 1.02 to 1.21 for the same work are the shared machine, as in the cavity entry; only the peek's extra decodes are
  real cost.
* *The roomy cavity job* keeps its first layout in 3 of 5 seeds: none of the eight candidates was better at full
  resolution (the best 46.0, 48.0, 51.5 against 45.0), and the peeks did not find one either (seed 0: 11 decoded, none
  better). The J that job loses to the nests arises in the passes after the optimizer (cavity entry); no switch here
  addresses that.

**Defaults.** The rule: a switch goes on only if the final J is better or equal on a majority of seeds and jobs with
a real gain somewhere, no copy is lost, and the run takes at most about 10 % longer.

| switch | value | why |
|---|---|---|
| `OPT_EXACT_PEEK` | off | no gain on any of 5 runs (the same layouts), for 1 to 3 more full-resolution decodes per run |
| `OPT_DIVERSE_FINISH` | off | no gain on any of 5 runs (the same layouts) |
| `OPT_COARSE_POSE` (`COARSE_POSE_R` 1) | off | never used in 5 runs: no copy was without a place at full resolution |
| `OPT_ADAPTIVE_LADDER` | off | no gain on any of 5 runs (the same layouts); 19 swap tries per run are few for a schedule |

Said plainly: the data does not show that a switch hurts, it shows that none helps on these three jobs. None of them
is a very full build, where copies are left out and the gap between the grids costs a copy; that case is not part of
7.0. The only place a switch ever changed a result was such a build in the first measurement (the automatic
orientation mode, before the port; `overfull`, 34 cubes of which 3 to 8 stay out, 3 seeds, 200 evaluations):
`OPT_COARSE_POSE` placed one more copy on 2 of 3 seeds, `OPT_EXACT_PEEK` and `OPT_DIVERSE_FINISH` on 1 of 3,
`OPT_ADAPTIVE_LADDER` on none. Those numbers are not of the knapsack 7 mode; they are the reason the code stays in,
behind its switches, for the work on very full builds.

**What the provenance records** (`knapsack_optimizer.PROVENANCE`, on; bookkeeping only, the same layouts with it
off): summary `optimizer.provenance` holds where the returned layout came from - the finish candidate with its coarse
and full-resolution J, the chain, its temperature rank, the round and the move that produced it, its strategy and
placement-policy genes, or `source: start` when the first layout was kept -, every finish candidate with both J, the
swaps tried and accepted per pair of temperatures, the evaluations and accepted moves per chain, and the temperature
ladder (with `OPT_ADAPTIVE_LADDER` also the ladder at the start), and `nest_choice` when the choice by nests took a
layout other than the one with the lowest J (its copies in large cavities, its J and height, and those of the
lowest-J layout). The finish rows mark a layout decoded by a peek (`peek <round>`) or by its coarse poses. The run
log has one line of it, the report one sentence beside the finish line - with the nest choice when there was one,
instead of "no candidate of the search was better" for a first layout kept for its nests -, and `bench_seeds.py`
writes it into `runs.jsonl`.

## What 6.3 changed after the owner's builds of 2026-12-07

Two builds of the owner, two reports. 15:44: 35 parts (frames, covers) at 1.3 % density, the cross-section pass had
raised the build for little - "it used extra z axis space for not much benefit but huge damage ... a good cross
section isnt about lowest possible area fused but most continuous z-diagram without much jumps". 16:46: 150 parts
(12 shapes, families of 30 clips) at quality 0.00, 164 mm, 5.4 %: a 1 mm change of 73 %, a 5 mm change of 66 %, start
and peak 1.96x the reference; 30 clips started on one layer, three flat frames lay on the floor, six holders started
with their flat flanges on one layer. The owner asked whether a part should tilt 25-35 deg when the largest change is
52 %, whether a cross-section algorithm should interject while packing, and then: "wouldnt it help much more to place
identical parts (duplicates) next to each other ... with a little z axis discrepancy to minimize errors across all
duplicates and to optimize z cross section?"

The PDFs hold no meshes: both builds were measured on stand-ins made from the report's sizes, classes, settings and
orientations (scratch scripts, not in the repo): 15:44 - five shapes, 35 copies; 16:46 - twelve shapes, 150 copies,
1311 cm3 (the owner's about 956 cm3), the same box, gaps, walls, quality 0, spread target 5-8 %, per-part grouping,
fixed orientations and quality 1 where the report shows them. Runs on this container (4 cores), one at a time.

* **A sparse build stays compact; continuity judges the cross-section** (15:44). `height_scarcity`: a build whose
  compact height already gives less than the density target's lower end counts its height as scarce (fully at half of
  it) - floor weight, J's height term and the room allowance as in a full box (`JobContext.sch`). Peaks, start and
  finish are judged against the larger of the reference area and the target's middle per layer (`A_pk`): a sparse
  build is judged by its jumps, not pushed up to make small layers smaller. Stand-in: height 151.4 -> 110.7 mm
  (compact 105.7), density 1.63 -> 2.23 %, largest 1 mm change 63 -> 49 %, 5 mm 50 -> 52 %, 112 -> 94 s; peak and
  start pass against the new reference. Rule book K34.
* **The placement steers by the fused area per layer at any quality** (16:46; K35). The decoder's thermal term (the
  change of the build's jump cost - 1 mm / 5 mm jumps, peaks, start - for each candidate orientation and bottom layer)
  existed since 6.0 but ran only for parts with a quality above 0: at the owner's quality 0.00 no part looked at the
  profile (gravity is 0.05 of a box height in a relaxed build, so everything went to the lowest spot, flat parts flat).
  Its weight is now max(part quality, 1 - sch) x goal weight x TH_PLACE_W x the strategy's multiplier: every part in
  a build with room, quality-0 parts fade out as the height becomes scarce (quality keeps its meaning: the lock width
  and the penalty price). Peaks / start against `A_pk` as J. A grouped copy that opens a level judges it with the
  copies that will join it (min(quota, copies left) x its profile; with a stagger band their starts spread over it,
  `ramp_profile`): one clip's step looks harmless, thirty are a 73 % jump. Guards, because the term may now decide
  where the other terms are tiny: above the build top and the relaxed cap a layer costs TH_CAP per TH_GROW_MM (it buys
  at most 10 mm above the compact height + allowance), and a P-LOW / U-CRIT part gets a wall above its band (the
  audit's lowest quarter / half by the bottom); the orientation's lower bound includes the term's best layer (it can
  be negative), so the search does not skip an orientation that fits a dip. Three independent designs (a workflow:
  the term, families, the start) proposed the same weight and the level multiplier; their other ideas - a capacity
  look-ahead for a family's whole level, the decoder on J's own 1 mm grid, the mono-anchor shortcut kept for monotone
  parts, a floor-offset gene - are open.
  Stand-in 16:46, the first layout only (no optimizer: deterministic): 1 mm change 81 -> 32 %, 5 mm 81 -> 57 %, start
  4.0 -> 0.6x, peak 4.0 -> 1.7x, 24 -> 16 violation runs, height 247 -> 232 mm, J 1108 -> 554, 76 -> 65 s. The whole
  run, seed 0 / seed 1 (the optimizer is time-budgeted, so a run varies): 1 mm 92 / 98 -> 31 / 28 %, 5 mm 85 / 98 ->
  52 / 33 %, peak 3.8 / 3.7 -> 1.7 / 2.1x, height 309 / 237 -> 227 / 220 mm, density 3.9 / 5.1 -> 5.3 / 5.5 %, J 1095 /
  1094 -> 558 / 552. A third run of the same code gave 60 / 64 % (the level merge put two 30-copy families close
  together): the families' levels are what remains - see the stagger. Stand-in 15:44 (quality 0.15, height scarce):
  about the same (1 mm 49 -> 45 %, 5 mm 52 -> 52 %, J 29.9 -> 29.7, 94 -> 75 s).
* **The cross-section pass: the allowance over the compact height, height paid for.** Its limit was the layout's own
  top + the allowance: a layout the level merge had raised got a second allowance (stand-in: limit 325 mm, two
  families moved to 268 mm, the build 199 -> 309 mm). Now max(top, wall_z + H_min + allowance). A move that raises the
  build top must lower the pass's cost by CS_RAISE_GAIN (2) x the share of height it adds: the jump cost alone never
  charges a thin tail on top (its windows reach into empty powder and count as the finish), so the owner's 16:46
  build grew 27 mm for three part tips of 5 cm2.
* **Grouped copies staggered** (USER 2026-12-07, K36; setting `group_stagger`, default 10 mm, 0 = one plane as
  before). A family keeps one orientation (up to Z spins) and one neighbourhood; a level holds every copy whose bottom
  lies up to the band above the level's lowest (`family_levels(zb, band)`, no chain), the band at most the copies' own
  height (`family_band`: a level of 4 mm plates could otherwise hold two layers of them). While placing, a copy joins
  its level anywhere in the band (`Packer._level_of`, as `family_levels` assigns) and the thermal term picks the
  height; the copy that opens a level is judged with the copies that will join it on its own layer (a ramp over the
  band looked less crowded and put levels where the family had no room: 7 split levels instead of 4) and opens it only
  where `_level_room` - a greedy fill of the band's layers in its orientation - holds the family's share (LEVEL_ROOM:
  the first layout of the 150-part stand-in went from 4 extra levels to 0). J counts levels by the band, the level
  snap shifts a split level as a whole by whole voxel layers into the target's band, a level merge staggers the merged
  copies in the band again where J gains (`restagger`), the audit checks the band (a job packed before it, without
  the key: one plane). Measured: README of 6.3 (first layout 1 mm 32 -> 20 %, 5 mm 57 -> 50 %, J 554 -> 59; finished,
  seeds 0 / 1, 85 / 16 % and 85 / 33 %, J 70 / 546). The runs vary with the time-budgeted optimizer: the code before the
  second review's fixes gave 15 / 16 % and 27 / 33 % on the same seeds, J 47 / 546; seed 0 now keeps a layout with no
  split family but five families within 15 mm (a 2.4x peak), which J prefers over a split (L1 over L4). A first trial
  that only widened the plane tolerance to 6 mm (it chains: bottoms drift further) gave 10 % / 25 % on one run. Open:
  a decode with the strategy gene's thermal multiplier 0 ignores the profile; whether the optimizer's winners come
  from such decodes is not logged yet.
  A grouped copy may take a Z spin of its family orientation whose own penalty is above the lock (spin-dependent
  terms: long parts along Y) - the engine counts it by its candidate and J charges the excess; the audit's ORI-lock
  called that a broken lock (FAIL), now a WARN naming the excess (the room check made such turns more frequent: a
  copy turns to stay on its level).
* **Reviews.** Two review workflows (four parts, then the fixes; every finding checked by two skeptics), 26 + 7
  findings, all fixed but one (below): the quality-0 gate on the volume's scarcity (not the height's: the 15:44 stand-in now tilts a
  frame 30 deg, 6 mm higher (inside the 10 mm bound), 5 mm change 52 -> 31 %, peak 1.12 -> 0.78x, J 29.9 -> 29.7), the guards as strong as the term's swing
  and the growth guard measured from the cap, the cross-section limit never above the old one and the owner's extra
  height kept, compaction's stall only in time mode (reproducible runs), failed workers in the finish record, the
  report's layout and malformed summaries, the room check's reach, the level snap and merge keeping the stagger,
  K35 / K36 in the conflicts applied, the rating cache not re-rating for the stagger, old summaries read as one
  plane, the wording of the families table, the app and the popup; the guards with one swing per copy (across its
  orientations) and the growth guard per raise with a capped step; a relaxed copy no longer narrows its family's
  band; restagger keeps a merged plate in its P-LOW limit; a finish worker lost in the grace window is 'failed'.
  Not taken: the reviewers' cap of a level's share at what the greedy fill puts on an empty layer (where it stays
  below the bounding-box quota, the room check fails every layer it checks and the opening copy goes up to 8 layers
  higher) - measured, the cap and a skip of the check both split families on the stand-in (J 59 -> 550 / 1058), the
  full share does not; a search over all layers found no room because the decoder's free space lists only the
  lowest anchors of each column and a few above. Known limit.
* **Budgets set by hand; compaction; the optimizer's finish.** The owner's 16:46 run spent 380 s optimizing and 300 s
  compacting for nothing (J 3094.5 -> 3094.5 -> 3094.0). Two investigations (read-only agents): the automatic budgets
  of that job are about 60 s and 6-23 s, so the app had kept hand-set times of 300 s (the browser stores them); 380.0 s
  = the 300 s budget + the 80 s finish reserve, the signature of the finish's full-resolution decodes cut by the budget
  (the decodes run side by side on all cores: the main process's FFTs used every core beside the workers). Now: the
  report's Run time row names budgets set by hand; compaction stops when it has gained nothing real (a voxel layer of
  height, a raw unit of J, a copy placed) for a quarter of its budget (at least 30 s and 8 tries); the finish keeps
  twice the reserve when the workers decode beside the main process, whose FFTs take a fair share of the CPUs; every
  candidate is recorded (coarse J, full J, seconds, decoded / cut / skipped) and the report prints them under the
  convergence chart. Stand-in with the owner's 300 s / 300 s: all 8 candidates decoded (18-20 s each), J 2060 ->
  565, the optimizer done in 276 s, compaction stopped after 75 s, the whole run 425 s (the owner's 847 s). Whether
  the owner's decodes were cut, the next report will say.
* **Answers to the owner's questions, measured.** Does the orientation relaxation help to compress? On these builds
  no: in no run did a copy loosen or relax (the owner's report: "none needed", "no copy"); the box had room (s 0.32),
  so the height came from the allowance and the families' levels, not from fitting. Identical copies side by side
  with a small z offset: yes for the cross-section (above) - the families' synchronized starts were the largest jumps.

## What 6.2 changed (2026-12-03)

The owner: the packing should not take that long when the space is not scarce, should work harder when many parts
are to be packed, should check how bad a small change of orientation is for the global optimisation and the
compression, and may loosen the rules when the whole build gains enough (accepting risks such as elephant skin),
also for a much better cross-section.

* **Effort** (`job_effort`, `auto_budget`, `cs_budget`, `EFFORT_*`): the automatic budgets were fixed bounds
  (optimizer 60-240 s, compaction 20-90 s, cross-section 15-120 s in Normal) for every job. They are now multiplied
  by the job's effort = size x need, at most 1: size = sqrt(copies / 40) within 0.3-1, need = 0.25 + 0.75 x scarcity
  (the cross-section pass: size only - the fused area per layer matters in a roomy box too).
  * "Work harder when many parts must fit" was tried and dropped: a first version let the size factor go up to 2.5
    (budgets and the run-time target up to 2.5x), gave the optimizer a patience of 6 evaluations per copy instead of
    12 rounds (a round of a 70-copy job is 8 evaluations, so it stopped after ~100) and ran small jobs in one
    process. Normal run time, seed 0, 4 cores, one run each: 12 parts in the default box 31 -> 25 s but J 16.6 vs 16.0
    (the single process made 100 optimizer evaluations instead of 868); 70 parts (sc 0.62) 81 -> 121 s, J 58.8 vs
    57.8 (404 evaluations instead of 180, its coarse gains did not survive the full-resolution decode); 150 parts in
    a box that holds ~114 of them 243 -> 580 s and 112 placed instead of 114. More time is not what the big jobs lack:
    the coarse grid's search finds layouts its full-resolution decode does not keep (the optimizer's finish), and
    over-full jobs are decided by the relaxed searches. That is the place to work on next for big jobs.
  * The version kept (budgets scaled down only), against 6.1 back to back: 12 parts 42 -> 27 s (J 16.0 -> 16.6),
    19 parts 48 -> 37 s (J 21.9 -> 21.5); 70 parts 94 s, J 57.85 (6.1: 57.84); 150 parts 302 s, 115 placed (6.1: 114
    in 243 s on a faster run of the machine). About 10-15 s of a small job stay whatever its budgets: rating the
    orientations, the scarcity pre-pack, the first placement and its exact checks.
* **LOOSEN** (`loose_band`, `loose_price`, `is_loose`, `Packer.add_loose`, `FloorCompactor.try_loosen`,
  `CrossSectionOptimizer.relocate(loose=True)`, `objective`, summary `loosened`, rule book K33). Decisions:
  * Only after the searches. The greedy placement decides per copy and would take a loosened orientation for a
    local gain the build never repays, and the optimizer's genes would need them too; the compaction and the
    cross-section pass judge every move by J of the whole build.
  * Only as a second try: after a compaction move of the top copy failed (with its own random numbers), and in the
    cross-section pass when no locked spot lowers the cost. A first version let the loosen move replace a normal
    move and draw from the compaction's random numbers: on a full box (19 parts, 220 x 180 x 220 mm) it ended at a
    worse J than without loosening (64.42 vs 63.19, the build 1.3 mm lower) although every loosening it kept had
    lowered J - the search simply took another path.
  * How bad a small change is: the rule book rates every candidate (O-XSEC included). On the test parts at quality
    0.5, 2-5 deg tilts of the block, rod (about its long axis), tube and bracket rate within or just above their lock;
    the bracket's lock is wide enough for 10 deg; the flat plate is +0.07 at 2 deg, +0.18 at 5 deg and +0.28 at
    10 deg about X (warpage, height); the rod tilted about its short axis +0.17 at 2 deg (O-LONG). Tilts within the
    lock are free and taken mostly by the cross-section pass; at most half of a part's LOOSE_N places go to them.
  * The price: 25 x quality per unit of penalty above the lock (auto), so a quality-0.5 copy 0.1 worse must buy about
    1.25 units of the soft terms - 4-5 mm of a scarce 360 mm build, or most of the fused-area jump cost. In the check
    above a loosen move laid a tube down one step below its best orientation (+0.062: holes not vertical, a bigger
    cross-section) and lowered the build from 202.8 to 190.1 mm. With loosening only as a second try, the same box: off J 63.19, auto 62.98, more
    62.98, all at 187.6 mm (a bracket in a free tilt), and no copy above its lock in either final layout. On the
    over-full test job (19 parts in 220 x 180 x 160 mm) it changed nothing: fitting the copies left over is the relaxed
    searches' work (L0).
  * Never loosened: orientation rules of the user (fixed / upright), grouped families (U-GROUP keeps one orientation),
    critical parts, the cage and its contents, relaxed copies (L0, they stay relaxed); a loosened orientation is never
    worse in the L1 terms (face roles, load axis, critical holes) than the part's best locked one. The gaps (L0) do not
    loosen: elephant skin is named as a risk when the build ends up denser than HP's 8-12 %, not traded for.
  * Open: the price and the band are first calibrations; tell me where a loosened copy printed worse than it was
    worth, or where you would have accepted more.

* **Make room** (`FloorCompactor.make_room`, summary `make_room`; USER 2026-12-03: "not placing all parts is the
  absolute last resort"). The example job left F_upper_4 out in every version; the finished layout had no place for
  it in 2070 orientations (every candidate x 6 turns about Z, the packer's exact search), and the relaxed searches
  never found one - fitting it needs other parts moved, which no stage did for a copy left over (the compaction
  moves the top parts to lower the build). Now each copy left over takes the place of a placed part and 0-4 of its
  nearest neighbours: the copy first (every orientation it has: locked, relaxed, its best rejected ones), then the
  others back in (locked orientations first, a relaxed one only where none fits: strict D5), all packed towards a
  random corner of the floor so the room stays in one piece; kept when every part has a place and J falls. A first
  version without the corner pull failed 40 tries (every try put the copy in the same middle spot); with it the
  example job places all 16 in 3 tries (7 s). Budget: 1.5x the greedy time within 30-180 s x sqrt(copies left),
  past the run-time target (L0 first); evaluation mode 40 tries per copy.
* **Flat parts** (`LOOSE_FLAT_*`; USER 2026-12-03): no small tilts - upright or 30 / 60 deg, band 4x, the tilts at
  2x the price. The test plate (150 x 100 x 3 mm) already stands on edge in its best orientation (O-WARP, O-RAMP);
  lying flat rates +0.90 over its lock, 30 / 60 deg +0.37 to +0.52.
* **SPREAD** (`spread_target`, `spread_ref`, setting `spread_density`, rule book K34; USER 2026-12-03: "most parts are
  pressed to the floor while global optimisation should spread them out", weighing the cross-section against a
  density target of 5-8 %). P-HOMOG's rule already said X, Y and Z, but only XY was measured, and the fused-area
  reference was the compact pre-pack's mean area, so a build pressed to the floor looked normal. With room in the box
  (sc < 1) the reference moves by 1 - sc towards the area per layer of the target's middle density, and the
  cross-section allowance reaches the height of its lower end. Not with floor mode 'always' (floor first whatever
  the room) or a scarce build (sc = 1). mix40 (bracket 16, tube 10, block 6, rod 8; Quick, 60 evaluations, seed 0,
  2 workers): off H 189.0 mm, density 11.1 %, median bottom 79.2 mm, 4 on the floor, peak 230.1 cm2, 67 s; on
  H 297.9 mm, 7.1 %, median bottom 112.7 mm, 2 on the floor, peak 106.5 cm2, 68 s; audit clean both. J is not
  comparable between the two (the reference area differs). small12 (5.5 %, in the band already): identical.

* **Reshape** (`FloorCompactor.reshape_candidates / reshape / _reshape_try`, `RESHAPE_TIME`, `RESHAPE_N`,
  `RESHAPE_XY`; summary `reshape`; USER 2026-12-03, the 47-part log and report build_202612030059: "the parts were
  all pushed to the floor and the global optimizer failed to make a smooth fade"). The report's profile showed one
  238 cm² layer at 8-10 mm - the BigBox base plate (188 x 182 x 7 mm, plate / flat_panel / thin_walls) flat on the
  floor, rated best that way (O-SMALL 0.41, O-RAMP 0.34, O-CAPIL 0.25 at 1.25); everything else stayed below 70 cm².
  Reproduced with CadQuery stand-ins of the job (`test/rules/base_plate_188x182.step`: a 2 mm sheet with a rim, ribs,
  six holes and two cut-outs - also rated best flat, 1.81; upright +2.0 over its lock: holes horizontal, a thin
  vertical wall, warp - outside every band; 30 deg +0.09). Why nothing helped: (1) the cross-section pass's loosened
  second try never ran (`relocate` overwrote `r` before `r is None`; the safe-spacing retry of 9bd3d69, 2026-11-23,
  was dead the same way); (2) with it running, all 203 spots for the tilted plate lay above the lowest quarter (P-LOW
  of plates) - the floor was full; (3) the 30 deg tilts were built on a lock turned 45 deg about Z (259 x 227 mm) and
  could crowd out the other kinds. Fixes: `_box_spin` (the footprint-smallest turn, also for the reserve), one place
  per pose, the flat kinds round robin; `_evaluate`'s P-LOW by the bottom (as the audit's P-LOW); and reshape: the
  copy whose own layer peak exceeds `peak_x` x A_ref, its loosened orientations with an own peak <= max(limit, half),
  every non-critical part over its footprint (+20 mm, below the top of its tallest loosened pose) taken out - 8 or 12
  were not enough on the stand-in job (spots from 134 mm up), all (40 at most) were - the copy placed first with its
  bottom in the lowest quarter, then anywhere, the parts put back (locked, loosened, relaxed tiers); kept when every
  part is back and J falls by J_tol. Before the cross-section pass, which then smooths around it. Reproduction job (CadQuery stand-ins from scratch scripts, Normal, seed 0, 2 workers), committed 6.2 -> now:
  'always' plate flat -> 30 deg on the floor, largest jump 318.7 -> 66.8 cm2, peak 331.9 -> 88.9 cm2, cross-section
  cost 8.34 -> 8.29 vs 1.57 -> 0.16, H 200.8 -> 231.1 mm, 125 / 124 s; 'auto' 323.7 -> 75.5 cm2, 326.0 -> 85.7 cm2,
  H 198.3 -> 229.0 mm, 90 / 87 s (final code; audit clean both). The audit of the 'always' run FAILed FLOOR once: the cross-section pass had lifted
  a 15 mm body to 208 mm and settle kept it there (lowering it raised the start of the fused area above its limit) -
  settle now lists such parts (summary settle.kept_up) and the audit makes that a WARN with the reason.
* **Rating cache** (`RATE_CACHE_N`, `RATE_SKIP`, `rating_key`, `_rating_copy`, `clear_rating_cache`; in
  `Packer.rulebook_candidates`): plain memoisation. Keyed by the refinement's own seed (`geometry_seed`, the mesh where
  it is), digests of the rules, the whole analysis ('_' axes, cylinders, thin faces) and the settings without run
  controls, the quantity and delta. A first version moved the mesh to its own corner and dropped the '_' keys, so
  translated copies of a split assembly would share one rating. The second review showed why that is wrong: trimesh's
  oriented bounding box picks other axes for a symmetric part elsewhere (a 100 x 100 x 5 plate: _long_axis (-1, 0, 0)
  vs (0, -1, 0)), so a copy got penalties its own rule book does not give (audit ORI-optimal FAIL, penalty 0.718 vs
  2.018), and the seed from absolute vertices made a job's result depend on what the process had rated before. Also
  tried and dropped earlier: a translation-free seed and slice heights rounded to 1 nm - the rating still differed
  (0.002-0.03) for moved copies. Scarcity: the pre-pack clones share the job's ratings (copies of the lists); before,
  it rated every part again at the fast level; the oversize test now uses the same orientations (and the level's
  candidates; the audit's too). Side effect: the pre-pack packs with the job's quality-filtered orientations - on the
  stand-in job sc 0.10 -> 0.27 (H_min larger: the fast level's own best list packed tighter). Stand-in job: scarcity
  5.8 -> 2.2 s; its small bodies came from one file per shape (the same position), so they shared ratings there - a
  real split assembly's bodies do not.
* **Floor mode 'always'**: the hint and an advice line (P-FLOOR, K34) when sc < 1.
* **Second review** (reshape, cache, fixes, cross-section; 9 confirmed, 3 refuted): the cache key above; _reinsert's
  loosened tier was empty (it filtered _insert_orients, which never lists loose indices) and a loosened copy taken
  out went back into its lock - two plates side by side: the second stayed flat; now a loosened copy goes back
  loosened first (test TwoPlatesTest); scarcity compared the pre-pack's clones with the oversize list by identity,
  so oversize parts were never out of the volume while the audit excluded them by name (JUMPS reference FAIL);
  training_layout crashed on loose_mult (dict(**{int: ...})); the cross-section run without J per move kept the
  loosening ledger of the moves it undid.
* **Review of the 6.2 diff** (workflow, four parts, adversarial verification; 22 confirmed, 1 refuted - make room in
  evaluation mode has its cap): see the README of 6.3. Test: `test/test_reshape.py` (7 tests then).
* **A measurement flaw of mine**: the scratch scripts that ran pack() with workers=2 had no `__main__` guard, so the
  optimizer's spawned workers re-imported them, re-ran the job and the optimizer never started ("no optimizer chain
  started"). The spreading and make-room numbers first written here came from such runs; re-measured with guarded
  scripts: SPREAD above; make room on example16: 16 / 16 placed (3 tries, 5.6 s; the run 176 s),
  audit without a FAIL, closest pair 5.94 mm. The run-time numbers (prof.py) and LoosenJobTest (workers 1) were not
  affected.

## What 6.1 changed (2026-12-02)

The owner asked for more and better angles - every part starting and ending with a small cross-section, so that
stacked parts keep the build's area per layer smooth - and for everything the RapidMade guide check raised: dense
parts at an angle and not in arrays, long thin parts at the bottom (on a staircase of a few millimetres, the
owner's choice over a single floor layer), 10 mm to the floor and 15 mm between dense parts.

* **O-RAMP** (`knapsack_rules.ramp_term`, `ramp_value`): three slices in each end band against the part's size;
  the token-tilt guard (main faces in their stair band are levelled; thin & long parts are measured lying). K32: the
  quality filter keeps the best orientations with and without O-RAMP, the audit's ORI-optimal accepts either.
  Measured (seed 0, 60 evaluations, the 6.0 defaults, a scratch script): example job jumps -43 % RMS / jump cost
  -48 %, 70 small parts -9 % / -11 %; on 36 long parts O-RAMP alone made the build 22 % taller with worse jumps
  (tubes tilted, rods all starting on the floor) - the reason for the K32 lock and the staircase. With both (final
  6.1, same runs), against 6.0 - example job / 70 small / 36 long / guide job: RMS jumps per 1 mm -85 % / -2 % /
  +2 % / -26 %, the largest jump -92 % / -49 % / +22 % / -29 %, the cross-section pass's thermal score -97 % / +70 % /
  +93 % / -6 %, height +10 % (one more copy placed) / +14 % / 0 / -4 %. The 70 small parts: the largest jump falls
  from 74 to 30 cm² and the root-sum-square of the jumps from 123 to 101 cm², but the build is taller with the same
  volume, so its peak layer stands higher above the mean (peak / mean 1.40 -> 1.81) and the score rises; an earlier
  6.1 snapshot, before the scarcity yield of the staircase (band and stagger scaled by 1 - sc; sc = 0.44 here) and
  the K32 lock fix, scored 0.039 against 6.0's 0.045 and this 0.077, with the rods' starts spread over more layers. The largest jump
  of the 36 long parts is the build's first layer: six standing plates and five rods start on the floor clearance
  (P-JUMPS' onset rule is met: the first 3 mm stay below the reference area). Open: how far the staircase should
  yield in a half-full build (the 70 small parts), and a staircase for every part on the floor, not only the thin &
  long ones.
* **P-NOARRAY for dense parts** (`dense_array_terms`, the placement's `dpeers`): neighbouring copies of a dense
  part with centres on one X / Y line, same pose 1, turned 0.5.
* **P-LOW**: `LONG_BAND` 15 mm, `STAGGER_MM` 2.5 mm, `FLOOR_LONG_OUT` above the band; critical parts `FLOOR_LONG`
  per `FLOOR_REF` 100 mm (the pull per box height was too weak in a build a third of the box high).
* **Scarcity and oversize parts** (`scarcity`): a part too large for the empty box in every orientation its rule
  allows no longer makes the build count as scarce (it did: s = 1, floor first, no height allowance for the
  cross-section pass); summary `scarcity.oversize` names such parts. The audit already ignored them; now the engine
  agrees with it (testbench: the robust job's FLOOR FAIL, a part 12.8 mm above free floor in a "scarce" build that
  used 35 of 360 mm).
* Rule book 6.1 (`RULEBOOK_VERSION`); learning records carry it.

## What v6 changed

The owner's requests of 2026-11-22: a better packing algorithm; part reports for the shop floor (where each copy is
in the build unit, the settings, the faces for special treatment, the warnings, room for the designed and the measured
dimensions); better controls in the learning environment (turn a part to show a better orientation, with the issue bar
following the part). knapsack stays an **internal tool for local use**: the order portal prototype (a separate branch,
never part of knapsack) is dropped, and nothing in v6 is made for customers.

* **Packing engine** (`knapsack_core`, `knapsack_optimizer`): exact speed-ups (the same layouts in less time), a
  voxel spacing of about the gap (`packer_spacing`, with v5's spacing as the fallback where the exact check refuses),
  the slide pass, the finish of the best 8 on the workers, the cross-section pass judged by J, one kernel cache per
  process. The small-parts cage prefers the turns that keep its contents in their orientation locks; the other
  turns stay a fallback where none of those fits (fitting first), charged like a relaxed copy and listed so in the
  summary, the audit and the editor. The numbers: the README of 6.3, *Performance*; the decisions and the long-rod
  regression: *Known limits* below.
* **Part reports** (`knapsack_report.write_part_report_pdf`, `write_measure_csv`): one section per part type; per copy
  its centre, X / Y / Z range, layers, rotation and part axes, locked / relaxed / turned by hand, nesting and cage; the
  faces for special treatment judged per copy orientation with the same function as the audit's U-FACE
  (`knapsack_audit.face_checks`); the audit rows that name the copy; the measurement sheet. Details and limits:
  `docs/notes_report.md`.
* **Turning parts in the learning views** (`web/rater.js`, `web/editor.js`, `web/learn.js`, `web/training.js`): turns
  about X / Y / Z, the rotate gizmo, lay a face on the plate, a ghost of the initial pose, and the live issue bar
  (`GET /api/.../rate`, the rule book's `rate_orientation`). Saved turns are `orient_edit` labels. Details: the
  `LEARNING.md` of 6.x (removed in knapsack 7, like these views).
* **Your orientation from the part popup** (2026-11-30): a turn in the popup is kept on Confirm (rules `R`, orientation mode *Keep*, or *Upright only*: turns about Z from it); `knapsack_rules.allowed_candidates` gives every caller the orientations a part may take. *Auto* and *Free* drop it. A job file can carry it too (`"rules": {"orientation": "fixed", "R": [[...], [...], [...]]}`, the rotation part -> build).
* **Rule book 6.0**: one rating function for any rotation and one angle tolerance (`ANGLE_EPS`) at every limit, used by
  the popup, the editor, the issue bars, the audit and both reports.

## What v5 changed

The owner's four requests of 2026-10-19 and what giving knapsack to customers needs (rating runs, sharing them with
consent, a data platform for the knapsack team's data scientist). No tool of v4 was dropped.

* **Navy theme** (UI): the default look of the whole app; v4's light theme stays behind the theme button. Every
  colour token exists in both themes; body text 14.95:1 on navy, captions 7.62:1, UI parts at least 3:1 (0 WCAG
  failures in both themes); the part, issue, face-role, chart and goal colours were validated again for the navy
  surface (dataviz validator: dark steps on navy pass every check). Structure unchanged: quiet chrome, hairlines, pill
  buttons, serif headings, text tabs.
* **Cross-section** (UI): every part is sliced in the browser at the section height (20-40 ms per million triangles);
  the cut faces are filled in a bright version of the part colour with a thick outline, the bodies below are pale and
  see-through with their edges. The chart <-> section link, the cursor-following section and the pinned section are
  unchanged.
* **Cavity nesting, P-NEST** (engine): smaller parts in the open cavities of larger ones, only where each comes out
  along a straight path keeping the gap - a new L0 rule, checked while placing (voxel test) and exactly at the final
  check (FCL sweep; the whole layout must also come apart part by part, so parts locked together as a set are
  invalid too), judged by the audit and six new trap jobs. A copy that fits nowhere else, and every copy of a grouped
  family, searches the cavities at a tighter spacing; so does the level merge. v4 left cavities open but could not use
  them (its spacing was too wide) and, where it did, had no way-out test (a cup behind a lip, a ring on a shaft).
* **Layout editor and training box** (editor): moves by hand after packing, checked like the final check, with the
  result panel following every move; exports, report and audit use the edited layout; the same editor turns a logged
  build into a training box whose result is a learning label.
* **Rate / flag, sharing, collection server, data platform** (learning): a rating and flags per run as learning
  labels; opt-in sharing with consent per submission and an outbox; `knapsack_collect.py`; dataset tables, exports,
  model plugins, evaluation and model cards in `knapsack_learn.py`, documented in `docs/LEARNING_DATA.md` with a
  notebook (all removed in knapsack 7; they are in the history of branch `v6`).
* **Together** (integration): the result step has one *Review this run* card (edit layout, rate / flag); the nested
  parts are shown in the result panel, the editor and the PDF report; *Parts inside cavities* is a Build-step setting;
  knapsack and its rule book are version 5.0.
* **After the review** (2026-10-19; three reviews - engine, UI, learning - and their fixes, merged into 5.0):
  * engine (E1-E3): the whole layout must come apart part by part - parts locked together as a set (three frames
    hung like Borromean rings, every pair of them comes apart) are invalid in the final check, the layout editor
    (also its draft summary) and the audit; grouped copies and the level merge use the cavities at the tight spacing
    (an open box with four grouped cups: one level, where 5.0 before the review made two); the optimizer's coarse
    decoder no longer tests the way out, which had closed ways the exact test leaves open (Quick placed 14 of 16
    more often than v4);
  * UI (UI-1..UI-8): every part colour slot shows its theme step in the cards and the 3D views (the server's colours
    are 8-bit truncated); closing the editor (or leaving / reloading the page) ends the export block of an unsaved
    invalid draft, and while it holds it covers every download, also by keyboard; unsaved moves are never dropped
    without a word; the training box has the result's view tools; an invalid part is hatched as well as red; the Rate
    / flag dialog keeps its buttons on screen and says, after a saved edit, that it rates the packer's layout;
  * learning (RL-1..RL-13): the collection server and every merge check value ranges, term names and 64-bit
    integers, an orientation label must fit its job record and is scored from it, and one pair cannot outweigh the
    rest - a hostile submission can no longer poison or wipe the central model; merges follow the server's rules
    (install ids, conflicting job ids); rated runs pair within one install and a window in time (pairs grow with N,
    not N²); job ids have a random part; a job packed with a model logs rule-book build terms; only the newest layout
    edit of a run counts (a reset withdraws it); a rating saved without consent is never sent; cross-validation keeps
    a job's build pairs in one fold; Parquet column types come from the documentation; the zip entry count, the
    upload time and the outbox retry delay are bounded.

## What v4 changed

* **Sources:** the shop-handbook rules of v3 are gone. The rules come from HP56 (the 5600 guide, quoted from the PDF)
  and from HP / HP-partner documents (HP tips & tricks 2017 hosted by Cimquest, HP's design guide, SmartStream,
  Forward AM for TPU). Those partner documents could not be opened from here, only search excerpts: RULES.md, the app's rule
  table and the report mark them "excerpt" - please check their wording before you rely on them. Where HP gives no number (fused-area
  limits, floor and top clearance) knapsack uses a labelled default that you can change.
* **Orientation:** from quality 0.5 up every copy keeps the rule-book best orientation that the Parts step shows
  (only rotations about Z vary). Only if copies do not fit, a second search relaxes the orientation of those parts
  (then of all parts). In it a copy takes a relaxed orientation only as a fallback, when it fits in none of the
  locked orientations (with their Z spins) anywhere, and the optimizer's orientation genes choose among the locked
  ones only - so the copies that fit locked keep their orientation. The summary keys `relaxed_orientation` and
  `relaxed_search` (the copies the locked search left over per part, and per relaxed copy its turn: how many of the
  locked candidates its search tried and whether it and the copies before it still stand where they stood) record
  it; the audit fails a relaxed copy whose turn shows a locked orientation it did not try or that fitted then. The
  report lists the relaxed parts.
* **Thermal quality:** the placement itself now avoids peaks, a heavy start and interior jumps of the fused area,
  measured against the job's reference area (part volume / compact height); the build score also wants a small
  finish (HP56 p6; HP17, excerpt). Fitting every part comes first in every comparison: a part that does not fit
  costs 1000 (J0), more than one requirement unit (J1) and the whole soft block, and every selection of a layout
  and every move of the optimizer compares (copies not placed, J), so several J1 units never buy a part either; a
  full-resolution decode leaves a copy out only after every locked candidate orientation (and in a relaxed step the
  relaxed fallback) failed at its turn. The thermal terms are soft terms (Js, all of them together below 150),
  and while placing the thermal term is capped below a grouped copy's level step. The thermal strength is also a
  search gene.
* **Grouping:** per part only. Grouped copies lie side by side with their bottoms in one plane (HP56 p17); a second
  level only when the first is full, with a similar number of copies; later passes move a family only as a whole.
  Each base level beyond those the family's grid quota needs is a requirement unit of J (J1, 500). While placing, a
  copy that opens a level leaves room there for the next copy (room look-ahead, a strategy gene); after compaction
  a level merge re-places two under-filled levels together on one layer. v3's Z-stagger is gone.
* **Build score J:** tiered by the rule hierarchy, J = J0 + J1 + Js: J0 1000 per part that did not fit; J1 your part
  requirements in whole units (500 per extra level of a grouped family, 200 per grouped copy outside the family's up
  axis, 200 + 10 x excess per copy in a relaxed orientation); Js = 150 r / (150 + r) of the sum r of every soft term
  (height, orientation quality, thermal profile, homogeneity, centre, low, the rest of grouping).
* **Run time:** preset Normal (about twice v3's search, up to ~5 min) or Quick (v3's budgets).

## Rendering cost (build view, part dialog)

* **Cavities and fine edges** are drawn with depth shading (ambient occlusion, three.js GTAO, 16 samples) and
  crisp feature edges. The shading is computed once the camera has rested for 180 ms, not while it moves, and not
  in X-ray mode (key **A** switches it). Feature edges stay visible in X-ray.
* **Very large result files** (over 2.5 million triangles) are drawn flat-shaded without feature edges: creased
  normals and edge extraction cost too much there.
* **Section (v5):** the cut faces are computed in the browser for every height you show (20-40 ms per million
  triangles of the parts the plane crosses, once per frame at most; while parts move in the build room at most every
  90 ms). Depth shading pauses while the section is on, because the bodies below the cut are see-through.
* **Issue colours:** only in the Parts step (the colour mode *Issues* of the selected part, and the highlights of
  the rule-book panel in the part dialog). The build room and the result show the layout without them; the operator
  report keeps its print-risk views.
* **Issue map:** one mask for the selected part in the orientation the operator set (about 76 kB per 28 000 faces,
  0.08 s to compute).
* **Rule-book panel:** while a ring is dragged the panel gets a quick rating. O-XSEC and, on meshes above 50 000
  faces, O-RAMP wait for the release of the ring (shown as …); the full rating follows then.
* Lit surfaces make the issue colours look slightly lighter than the legend swatches; the legend labels and the
  hover list carry the meaning, never the colour alone.
* The PDF report draws its part views with its own small rasteriser (matplotlib only, offline): 3-4 s for the
  build views of an 11-part job; the cost grows with the triangle count.

## Decisions knapsack took for v5 (2026-10-19)

Every row is knapsack's own decision where your brief left room - none of them is an HP rule. Tell me which ones to
change.

| topic | decision | decided by | where |
|---|---|---|---|
| Navy is the default | The navy theme opens whatever the operating system's light / dark setting says; v4's grey dark theme is replaced by navy, the light theme of v4 stays behind the theme button. A v4 choice stored under `theme` is not taken over (every browser opens v5 in navy once); the new choice is kept per browser under `knapsack.ui-theme` | knapsack - yours to overrule | `web/style.css`, `web/app.js` |
| Part colours on navy | The engine's palette (the light steps of the dataviz palette) fails the lightness band on navy (orange, yellow, magenta too light), so on navy every part is drawn in the dark step of its slot. The files (STEP, 3MF, GLB, preview, PDF) keep the light steps. The result's GLB colours are shown sRGB-correct (v4 showed them lighter than the part cards) | knapsack - yours to overrule | `viewer.partColor`, `--parts` |
| Section look | Cut face: the part's hue at full chroma, opaque and unlit, outlined by a 3.2 px screen-space line (near-black on light, white on navy). Body below the cut: 62 % (light) / 50 % (navy) towards white, 42 % / 20 % opaque, its feature edges always drawn; above the cut hidden. On navy the cut face and the pale body differ by only 1.8-2.0:1 in luminance; the cut face is told apart by its chroma, its opacity and the white outline. Depth shading pauses while the section is on (see-through bodies). The part popup had no section in v4 and has none now | knapsack - yours to overrule | `web/section.js`, `web/viewer.js` |
| Cavity nesting (P-NEST) | Your requirement: smaller parts in the open cavities of larger ones only where each can be taken out after unpacking. knapsack reads it as an L0 rule on every PAIR of parts whose bounding boxes overlap: a straight path (the 26 lattice directions, or an axis of either part) along which one leaves the other's bounding box keeping the pair's gap; the relation is symmetric, so it is the same test for the part inside and for the host. Closed voids are solid; a cavity behind an opening narrower than 15 mm (`nest_min_cavity_mm`, a knapsack default; HP56 p11 only says small cavities collect powder that must be bead-blasted out) counts as closed. Precise cavities: a copy that fits nowhere at the packer's spacing (v6: about the gap; v5: about 1.5-2 x the gap) searches the cavities of the placed parts at a tight spacing (the voxel dilation one voxel smaller), every position exact-checked; it runs before a copy is relaxed or left out, so it can only fit more copies. A copy of a grouped family scores those positions with its others (its family's level in a box beats a new level above it: an L1 unit), and the level merge tries them when the normal spacing finds no joint layer; other copies keep it as the fallback, so a job without grouped parts pays nothing new. A host is first probed with 256 of the copy's voxels (an exact "no" in milliseconds) before it is correlated. Nesting only adds room: no orientation, grouping or term of J changes. knapsack 7 goes further: a small part is placed in a large open cavity also when the build has room (the engine section above, *Cavity-aware placement*). On by default; the switch and the smallest opening are in the Build step next to the small-parts cage | knapsack - yours to overrule | `P-NEST`, `nesting_check`, `detangle_ok`, `Packer.tight_r` |
| Slide in every floor mode (v6) | After compaction and the level merge every free part (not a grouped copy, not critical; the small-parts cage as one) is lowered as far as the exact gaps allow, or slid towards the nearer side walls and lowered from there, in every floor mode - but only where J does not rise, so `off` and `auto` keep their meaning through J (a part the optimizer left floating to smooth the fused area stays); parts never move up (P-LOW) and keep their orientation. Floor mode `always` keeps its own settle pass at the end | knapsack - yours to overrule | `slide_pass`, `SLIDE` |
| What counts as nested | A copy is listed as nested (summary `nesting`, the result panel, the operator report) when at least half of its surface lies in the convex hull of a larger part whose box overlaps it (`NEST_SHARE` 0.5), with the smallest such host. The way-out test applies to every pair with overlapping boxes, whatever that share | knapsack - yours to overrule | `nest_share`, `NEST_SHARE` |
| Ways out | The 26 lattice directions and the axes of both parts' own frames, with the pair's gap as clearance; a part that only comes out along another direction counts as trapped. The whole layout must also come apart part by part, one straight move each keeping the gap to every part still there whose box overlaps (the axes of the moving part and of the largest one around it): three frames hung like Borromean rings - no two linked, every pair comes apart - are locked together as a set and invalid (L0, since the review of 5.0; before it a diagnostic). The final check leaves the smallest part of such a set out as a last resort, the audit FAILs it (`nest_check.order_ok` / `stuck` / `order`). Two-handed moves (a subassembly taken out together) are not tried | knapsack - yours to overrule | `extraction_dirs`, `take_apart`, `nesting_check` |
| Merge budget | The level merge gets half the packing time, 3-15 s, and at least 10 s (`MERGE_FLOOR`) when a grouped family has 3 or more copies: the testbench's group_levels job (12 grouped pin blocks) needs 4.3 s for its two merges and hit the 3 s floor on a loaded machine (v4 too: 5 levels, 2 needed). It only costs time while a merge is still searching | knapsack - yours to overrule | `merge_levels`, `MERGE_FLOOR` |
| Version | knapsack 5.0 and rule book 5.0 (P-NEST is a new rule); rule book 6.0: one angle tolerance (ANGLE_EPS) for every limit and O-XSEC off the round heights, so an orientation scores slightly apart from 5.0; knapsack 7.0 runs rule book 6.3 | knapsack - yours to overrule | `__version__`, `RULEBOOK_VERSION` |

**Removed in knapsack 7.** This table also held the decisions on features that knapsack 7 no longer has. In short,
for the record (the full rows are in the NOTES.md of 6.3, branch `v6`):

* **Layout editor** (five rows: the moves as a list from the packed layout, the keys and steps, saving an edit,
  edited layouts in the audit, the editor's detangling check). A move by hand was checked like the final check; the
  softer rules were the operator's choice and the audit reported them as "edited by hand".
* **Training box:** a logged build rebuilt from its learning record, to be edited as a learning label.
* **One review card** in the Result step: *Edit layout* and *Rate / flag this run*.
* **Edits and flags as learning data:** a saved edit and a rating became training pairs of the learned weights.
* **Sharing and the collection server:** off by default, consent asked for every submission.
* **Learned multipliers:** the packer read only the multipliers of the learnable terms, clipped to 0.5-2x.

## Decisions knapsack took in v4 (change them if you disagree)

In knapsack 7 the operator sets the orientation. The rows marked *6.x only* describe the automatic orientation
and a part setting that knapsack 7 dropped. Their code is still in the engine, but it never runs.

| topic | decision | where |
|---|---|---|
| Hierarchy | L0 hard constraints > L1 your part requirements (weight 3, any goal) > L2 HP56 > L3 other HP / partner documents (only where HP56 is silent) > L4 thermal / fused-area smoothness > L5 productivity, binding only when the volume is scarce | `knapsack_rules.LEVELS`, RULES.md |
| Orientation lock (6.x only) | quality >= 0.5: the best orientation and its near-ties (0.05) only; below 0.5 the tolerance grows to 1.55 at quality 0. Relaxed searches: 0.35, then 0.9, for copies that fit in no locked orientation; each continues from the best solution so far | `orient_delta`, `RELAX_STEPS` |
| Floor first | Applies by scarcity (`floor_mode auto`): a compact pre-pack measures how full the box is; few parts need not sit on the plate. `always` = floor first whatever the scarcity, with a final settle pass; `off` = never | DESIGN 3.3 |
| Fused-area limits | HP56 p6 asks to avoid drastic changes but gives no number; knapsack defaults: 40 % within 1 mm (50 % Fast), 25 % within 5 mm, peaks above 1.5x the reference area, first / last 3 mm below 1x. Settings `jump_1mm`, `jump_5mm`, `peak_x` | P-JUMPS, K24 |
| Cross-section pass | Its only goal is the thermal profile; it may use extra height only while the volume is free; grouped families move as a whole | DESIGN 3.6 |
| Thin & long parts | HP56 p18 "vertical (sideways)" read as *on its side*: long axis horizontal along Y; a small strip stands on its edge, a big one lies flat | K2, O-LONG |
| Holes / threads critical (6.x only) | An L1 requirement: full weight 3 from 10° of tilt, so a critical bore stays vertical in every goal | U-HOLES |
| Dense part | At least half of the material lies inside walls thicker than `dense_wall` (default 10 mm; HP56 itself names 10, 15 and 15-20 mm in different places) | O-DENSE, UNDEFINED_TERMS |
| Gaps | Default 5 mm (HP56 p5), never below 3 mm (L0; HP's design guide allows 3 mm - excerpt); dense parts 15 mm (10 mm up to 6.0); no TPU special case (HP gives none) | C-GAP, K13 |
| Wall clearances | Side walls 10 mm (HP56 p39: avoid the 10-15 mm edge); floor 10 mm (5 mm up to 6.0) and top 10 mm are knapsack defaults | C-BOX, K15 |
| Build score J | One function judges every layout, tiered by the hierarchy: J = J0 (1000 per part that did not fit) + J1 (your part requirements in whole units) + Js (the soft block: height scaled by scarcity, orientation quality, the thermal profile (20), homogeneity, centre, low, the rest of grouping, compressed below 150). Every selection compares (copies not placed, J) | DESIGN 3.4, `objective` |
| J1 units (2026-10-18) | 500 per base level of a grouped family beyond the levels it needs; 200 per grouped copy outside the family's majority up axis; 200 + 10 (RELAX_J) x the penalty above the lock per copy in a relaxed orientation (outside the lock). Copies above the grid quota on one level ('over') and uneven levels ('balance') stay soft terms inside Js: the grid quota is conservative, and a level holding more copies than the grid says means fewer levels, which is what you want | `L1_UNIT`, `group_terms` |
| Soft block (2026-10-18) | SOFT_CAP 150 (Js = 150 r / (150 + r)), J1 units 200 / 500, a part 1000, the placement's thermal term capped at 2.5 points (under a grouped copy's 9-point level step). `objective.terms_raw` stays uncompressed; the P-JUMPS limits, the report's thermal figures and the cross-section pass use the raw jump terms | `SOFT_CAP`, `TH_CAP` |
| Orientation lock, strict (2026-10-18; 6.x only) | From quality 0.5 every copy keeps the rule-book best orientation (Z spins only); a copy takes a relaxed orientation only as a fallback, when it fits in no locked orientation at its turn. No count-level variant for over-full jobs and no move that re-places locked copies to make room for a leftover: the example job stays at 15 / 16 (see Open questions) | `Packer.run`, D5 |
| Level quota (2026-10-18) | Copies per level from the bounding-box grid (2 rings around the centre per level), the best over the family's locked Z spins; the reference copy is the one whose up axis most copies share | `level_quota`, `family_ref` |
| Level merge (2026-10-18) | Always keeps the hard plate limit: a plate or long thin part goes no higher than the higher of the two levels unless it stays in the lowest quarter of the build (P-LOW, as compaction and the cross-section pass); no switch | `merge_levels` |

## Local vs. global optimum

Packing is NP-hard, so no practical program can promise the global optimum. What knapsack 3 does about it:

* **Search:** parallel tempering over the order of the copies, one orientation gene and one placement-policy gene
  per copy, and a strategy gene (floor weight, corner bias, thermal strength, room look-ahead of grouped copies);
  replica exchange between chains; the best layouts are decoded again at full resolution with the exact gap check,
  then compacted (ruin & recreate), split grouped levels merged, and smoothed by the cross-section pass.
* **Evidence** (testbench trap jobs, built so that greedy placement fails): two critical 60 x 60 x 30 mm blocks in a
  narrow box — greedy 1 of 2 placed, v3 2 of 2 (J 1205 -> 195); two 150 x 100 x 3 mm plates and ten brackets in a
  low box — greedy 9 of 12, v3 12 of 12 with the plates stacked (J 3250 -> 261).
* **Reproducibility:** with a time budget the search ends on the wall clock; `--optimizer-evals N` (job key
  `optimizer_evals`) stops after N evaluations, and the same seed then gives the same layout on any machine.

## Known limits

**knapsack 7.**

* A part that fits the box in no turn about Z in the tilt the operator set is not placed. knapsack 7 has no relaxed
  orientations. The banner of the part dialog and the pre-check of the Run step warn before packing, and the
  operator report lists the copies that were not placed.
* The rule-book panel judges the rules that change with a turn about Z (O-LONGY, O-TIGER and, for a small plate,
  the "on its side along Y" half of O-WARP) at the packer's first turn. The packer may choose another turn; the
  reports show the final one.
* A build with large cavities takes longer to place: one decode of the roomy cavity job takes 1.65 x as long (19.3 s
  against 11.7 s). A run with a time budget pays that in evaluations (*Cavity-aware placement*, decoder speed).
* The loss the four optimizer switches were made for (a copy placed on the coarse grid and lost at full resolution,
  see below) did not occur in the knapsack 7 mode on the three jobs measured. Very full builds were not measured
  (*Optimizer*).
* The limits below that speak of locked, relaxed or loosened orientations were measured with the automatic
  orientation of 6.x, which knapsack 7 switches off. They are kept because the engine under it is the same.

**From 6.x and earlier.**

* Voxel spacing (v6). Up to v5 the exact packer kept about 8-10 mm between parts for a 5 mm gap (conservative voxel
  dilation, as in v2). v6 dilates by about the gap (`packer_spacing`: ceil(gap / voxel - 0.5) voxels; the same
  function sets the level quota, the audit's level count and joint test, the coarse decoder's expected spacing and,
  one voxel less, the tight cavity search) and lets the exact check refuse the poses that come too close: nearest
  gaps 5.1-5.6 mm for 5 mm. Its cost is more exact checks per part; an orientation whose positions fail the gap check
  twice also gets the positions at v5's spacing (the copy is never left out where v5's spacing has room - without
  that fallback a full box lost copies: long36 greedy 28 of 36, small70 57 of 70). The way-out test's shortcut
  (NEST_MARGIN) keeps v5's radius, which its proof needs. The optimizer's coarse decoder (2x voxel) and the scarcity
  pre-pack keep v5's spacing, rounded up: the spacing the exact packer reaches in a full box, where its exact check
  refuses the closest poses. With the packer's nominal spacing they promised copies the full-resolution decode could
  not place (fleet40's big parts; the testbench's holistic_orient_relax 7 of 9 instead of 8). The cross-section
  pass's grids hold the packer's spacing too: on long36 most of its exact checks failed (49 of 56 and 31 of 46 at
  seeds 0 / 1; v5.0 0 of 10 and 0 of 22) and pack() undid what it moved, so a part whose spots fail is searched
  again at v5's spacing, and every move is judged by J as well (v5's pass without that runs from the same start
  too, ending at its lowest J along the way; the lower J of the two is kept).
* Thermal profile at v6's spacing (P-JUMPS; the bench's long36: 8 + 12 rods with a 10 mm gap, 6 plates, 10 tubes,
  300 evaluations). The scarcity context is the same as v5.0's (sc 0, so J is comparable), the build is lower (seeds
  0 / 1 / 2: 128.7 / 105.1 / 126.1 -> 105.1 / 105.1 / 114.9 mm) but J is higher at seeds 0 and 1 (21.91 / 21.79 ->
  23.73 / 23.81; seed 2 23.01 -> 21.79): at the tighter spacing the greedy run lays more rods side by side on the
  floor (largest layer 1.79 x the reference area, the first 3 mm 1.32 x: the P-JUMPS peak and onset limits 1.5 / 1.0
  are broken), the optimizer's candidates decode worse than that greedy layout at full resolution, so it is kept, and
  no later stage lowers those rods: P-LOW keeps them in the lowest quarter and no spot there passes the exact gap
  check. v5.0 reached the same greedy profile, and its optimizer's layout let compaction and the cross-section pass
  fix it (peak 1.31 / 1.34 x). Open; the audit's P-JUMPS rows show it (WARN).
* **Why v4 seemed never to nest parts** (investigated for P-NEST, 2026-10-19). v4's voxel model already kept open
  cavities free: the hole fill closes only voids with no voxel path to the outside, the FFT placement (FreeSpace),
  the coarse decoder (pooled kernels), compaction and the cross-section pass all use those kernels, and the
  placement score likes the low positions a cavity offers. But (1) every part is stamped dilated by
  ceil((gap + 0.75 pitch) / pitch) voxels, and the kernels cover the voxels the surface touches, so a part keeps about
  1.5-2 x the gap from its host on every side (example box, 2.53 mm voxels: 7.6-10 mm for 5 mm; 150 mm boxes, 1.5 mm
  voxels: 12-13.5 mm for the 10 mm of a dense part) - a cavity must be that much wider than the part on both sides;
  (2) the optimizer's coarse decoder (2x the voxel) loses another voxel per side; (3) long & thin and plate parts are
  placed first (HP56), often before the hosts; (4) the example job's parts are 140-200 mm, too large for each other's
  cavities. Where a cavity was wide enough v4 did nest - with no way-out test, so it also put parts behind lips,
  threaded rings onto shafts (the trap jobs nest_lip and nest_ring) and interlocked two F_lower_leg copies in its
  own seed-0 greedy of the example job.
* **Cavity nesting** (P-NEST; knapsack 7 added the placement into large cavities, which changes what is said
  below about when a cavity is searched and about the coarse decoder: *Cavity-aware placement*). Limits of v5's
  test: a part that comes out only along a direction that is neither a
  lattice direction nor an axis of one of the two parts counts as trapped; the voxel stage is conservative (a free
  way that the gap dilation hides is swept with FCL only when no lattice direction is free at all); the whole layout
  must come apart with one straight move per part (a layout that only comes apart with a two-handed move, a
  subassembly taken out together, counts as locked - stricter than needed, never looser); placing checks pairs only,
  so a set locked together is caught by the final check, which leaves a part out (never seen in the testbench or the
  example job). The optimizer's coarse decoder does not test the way out (`NEST_COARSE` off): on its 2x grid with
  pooled kernels it closed the ways out of the example job's legs and uppers even without the gap, and the search lost
  layouts the exact test accepts (Quick, 24 evaluations, seeds 0 / 1 / 2: 14 / 14 / 14 of 16 with it, 14 / 15 / 15
  without; v4 15 / 15 / 15, but its seed-0 layout has an F_upper that cannot be taken out of an F_lower_leg); every
  layout it proposes is decoded exactly before it counts. Parts in tight cavities cost exact sweeps (a few ms to 0.1 s
  each). The tight cavity search runs for a
  copy that fits nowhere at the normal spacing and for every copy of a grouped family, and only in exact decodes (and
  the level merge): the optimizer's coarse decoder does not see that room, so a job where nesting needs a different
  order of the parts (hosts first) finds it only when a full-resolution decode uses that order (4 tubes and 8 pins in
  150 x 150 x 225: the greedy places a tube in the centre, the optimizer then prefers 3 tubes and 8 pins outside).
  A part that takes a cavity first is not moved for a grouped family that would need it: the open box with 4 grouped
  cups and the small-parts cage of 3 cubes still ends on two cup levels (the cage sits in the box's fourth corner; the
  level merge moves only the family's copies); without the cage all four cups go in the box on one level.
  Run time (example job, time mode, 1 worker, seed 0, 2026-10-19, a shared machine under load, v4 and v5 back to
  back): Quick v4 166 / 203 s, v5 170 / 172 s; Normal v4 307 / 313 s, v5 312 / 315 s; 14-15 of 16 placed either way.
  P-NEST's share of a run (after the review): voxel way-out tests in the exact decodes 3-4 s, FCL sweeps 2-4 s, the
  cavity search 0.6-1.5 s (a host is probed before it is correlated; 1.2-2.6 s before), the final check 1-1.8 s
  (about 0.4 s of it the part-by-part test) - inside the automatic budgets, which end on the clock.
* **Example job in time mode (v5.0, 2026-10-19, 1 worker, seed 0, a loaded machine):** Normal 15 / 16 in 294 s;
  Quick 15 / 16 in one of three runs (143 s, one F_upper copy relaxed) and 14 / 16 in the other two (156 / 158 s,
  F_upper_3 and F_upper_4 left out). The review traced it to the coarse decoder's way-out test (above), not to the
  time budget: with 24 evaluations (reproducible) v5.0 placed 14 on seeds 0 / 1 / 2 where v4 placed 15. Since that
  test is off (2026-10-19, Quick, time mode, seeds 0 / 1 / 2, this branch and v4 back to back): 15 / 15 / 15 of 16 in
  150 / 152 / 146 s, v4 15 / 15 / 14 in 152 / 143 / 152 s; every one of these layouts passes the final detangling
  check. Earlier v4 layouts do not always: v4's 15 / 16 with 24 evaluations on seed 0, and two of its 14 / 16 runs in
  time mode, have an F_upper that cannot be taken out of an F_lower_leg. Final 5.0 (branch v5 with every review fix,
  2026-10-19, time mode, 1 worker, one run after the other): Quick seeds 0 / 1 / 2 placed 15 / 15 / 14 of 16 in
  148 / 149 / 155 s, Normal seed 0 15 / 16 in 296 s; every layout passes the final detangling check (43-51 pairs, none
  trapped, none locked as a set), none has a nested part. Seed 2's 14 is the coarse / exact gap below: its relaxed
  step's optimizer reached 15 / 16 on the coarse grid (20 evaluations in the first optimizer, 52 in the step), the
  full-resolution decode did not keep it - the spread v4 shows as well (15 / 15 / 14 back to back).
  `--optimizer-evals N` makes a run reproducible; Normal is the default.
* Compaction can overrun its time budget by up to ~40 % (one ruin & recreate move re-places several parts).
* The optimizer's coarse decoder (2x coarser grid, voxel check only, expected gaps) can place more copies than the
  full-resolution decode of the same solution, which tries every locked orientation of a copy before it leaves the
  copy out; the finish decodes only the best few candidates again, so such a layout can be missed. Measured
  (1 worker): the example job, seed 0, time mode - the first finish candidate places 15 copies on the coarse grid
  and 14 at full resolution, the second 15 in both; job2, seed 1, 400 evaluations - three candidates that place
  every copy on the coarse grid leave one out at full resolution, and the relaxed 0.9 step then finds a 15 / 15
  layout with no copy relaxed. (In earlier v4 builds a full-resolution decode tried only a copy's gene and the
  best few locked orientations; most of the copies lost there - job2, seed 0: 14 / 15, now 15 / 15 - were lost to
  that limit, not to the coarse grid.) v6 (the coarse decoder at v5's spacing, the finish decoding the best 8):
  still so on the full jobs - 300 evaluations, seed 0, 2 workers: the 16-part example 8 of 24 finish candidates
  place one copy fewer at full resolution than on the coarse grid (4 of 8 in the first, locked search), fleet40 7 of
  22 (all in the relaxed searches), the 110-copy box 7 of 22; others place one more (1 / 2 / 10); seeds 1 / 2: 4-19
  of 22-24 (the example job's seed 2, which places 14 / 16: 18 of 22). The rounding fix removed it only for the 20
  big fleet40 copies it was measured on.
* Short optimizer budgets (30 s) give only a few rounds on big jobs; most of the gain then comes from compaction
  and the cross-section pass. The automatic optimizer budget is twice the greedy time, clipped to 60-240 s (run time
  Normal), or the greedy time clipped to 20-180 s (Quick); see the README of 6.3, *Performance*.
* The print-risk views of the PDF report show the orientation of a part's first copy.
* The testbench's standard profile takes about an hour on one worker, the full one longer: run them on demand,
  not on every change.

## Open questions

* **Weights:** the goal weights of every rule term (`TERM_WEIGHTS`) and of the build score (`OBJ_W`) are first
  calibrations against the test parts. In knapsack 7 the rule weights no longer choose an orientation: they decide
  which rules the rule-book panel may show in red and how the HP penalty adds up. The build score still judges
  every layout. Tell me where a real build comes out wrong and which rule should have won.
* **Partner documents:** the HP17 / HPDG / HPSS / Forward AM statements are search excerpts. If you can upload
  those PDFs, knapsack can quote them by page like HP56.
* **P-LOW against P-JUMPS inside the soft block:** 'low' weighs 2, the thermal profile 20, so J alone would move
  plates to the top of a build (a level merge without the plate limit put grouped rings at 337-357 mm in the tests).
  Today only the movement limits of compaction, the cross-section pass and the level merge keep P-LOW (L2) above
  P-JUMPS (L4). Should P-LOW get its own tier or a hard rule?
* **Real-capacity quota:** the grid quota (bounding boxes side by side) allows 2 clamp rings per level; 3 fit in
  reality with a 3.2 mm margin. Keep the grid (recommended: a margin the packer actually reaches) or count the real
  capacity?
* **Closeness in Z for quota-1 families:** a family whose copies cannot share a level (quota 1, e.g. job2's
  F_lower_leg on 4 levels at 5 / 41 / 122 / 160 mm) has no term that keeps its levels close together. Add one?

The two questions of 6.x on over-full jobs and the orientation lock are gone: knapsack 7 has no relaxed
orientations. What is open for very full builds is in the list below.

### For knapsack 7

The open points of this release. Each one names the default in use now.

The engine (numbers and tables: *Cavity-aware placement* and *Optimizer* above):

* **The price of nests in a roomy build - your decision.** With the cavity preference the roomy test job ends at
  J 40.1 against 33.8 without it (+18 %; per seed +5.2, +2.9, +1.7, +11.0, +10.3), and its largest 1 mm jump is
  62 % against 56 %. For that the build is 16 mm lower, with 16 instead of 3 small parts in cavities. Against the
  engine before the research J is 39.2 against 37.0 on three seeds. Default: the preference is on
  (`CAVITY_PREFER`); *Parts inside cavities* off in the Build step switches it off for a build.
* **The 6 % bound** (`CAVITY_J_TOL_H`). A layout with more parts in cavities is taken when its J is within 6 % of
  the lowest J and it is not higher (within 3 % when it is higher). The bound came late, from one two-part build
  and eight bench runs. It changed one of the eight (roomy job, seed 1: +2.7 J, 26 mm lower, one more nest). J
  alone gives no reason for it, and larger bounds were not measured. Default: 0.06; 0 gives the behaviour before
  it.
* **`DEC_J_WEIGHTS` is undecided.** With it the roomy job's build was lower on 5 of 5 seeds (88.8 against 97.6 mm)
  with 2 to 4 more nests. But the final J was better on 4 seed pairs and worse on 4, and the first layout is worse
  (J 50.0 against 45.0). Default: off.
* **The four optimizer switches are off because they changed nothing here** (`OPT_EXACT_PEEK`,
  `OPT_DIVERSE_FINISH`, `OPT_COARSE_POSE`, `OPT_ADAPTIVE_LADDER`). All 20 runs with one switch on ended in the
  layout of the run without it. They were measured on three jobs, and none of these is a very full build. So off
  means no gain here, not that they are useless. Default: all four off; the code stays in.
* **A larger 1 mm jump on the mix job than before the research.** J is lower on 3 of 3 seeds (45.5 against 53.3),
  but the largest 1 mm jump is 67 % against 52 to 56 %, and the P-JUMPS violations are 9 / 10 / 12 against
  8 / 8 / 8. The release comparison against 6.3 (first section) should look at that. Default: the research
  placement is on.
* **Research left out of 7.0:** the items on compaction, on cross-section moves and on very full builds. A copy
  that does not fit a very full build is reported as not placed, as before. Default: compaction and the
  cross-section pass work as in 6.3, except that they keep a nest (`CAVITY_KEEP`).

The product:

* **Build ID:** is there a build or job number of your own system that the reports should show? Default: an
  editable build ID, filled with `build_<date>_<time>` in local time.
* **The leading field of a file name:** is the extra text before the material (the README's example starts with
  `beb5aadf-1-`) your volume number? Default: no - up to three such fields are ignored and noted on the part card,
  and the reports call the field after the name (`100001_O1`) the volume number.
* **One person with two orders:** should they get one report? Default: two consumers and two reports, because two
  different people can share a name and must not see each other's parts.
* **A wrong consumer** (a typo in the file name, or no name). Default: rename the file and upload it again; the
  app has no field for the consumer.
* **Logo and company name:** the logo file and the exact spelling of the company name are still placeholders.
  Default: none is built in; the reports are written without them until you set them (Build ▸ Advanced, or
  `--logo` and `--company`), and the sample reports show a placeholder logo.
* **Reports for external customers:** should a consumer report that leaves the company be trimmed further (the
  rule ids, the HP page references, the knapsack line in the header and the footer)? Default: they are printed.
* **A consumer whose whole name is one ordinary word.** When that word also stands on the pages of another
  consumer's report (the test uses "May"), the privacy guard takes it for that consumer's name and stops the
  report: the PDF is not written, the Consumers card says that the privacy check stopped it because of a one-word
  name or a number, and the other reports are written. It fails safe, but a harmless report is missing. Default:
  left so; rename the file so that the name has two words.
* **O-HEIGHT in the panel and in the audit.** The rule-book panel compares the part's height with the lowest the
  part can lie in any orientation. The audit compares a placed copy with the part's own turns about Z, which all
  have one height, so it passes every tilt. The panel can therefore show yellow where the audit says PASS. Default:
  left so; the panel is there to tell you when a tilt stands the part taller than needed.
* **Copy labels in the views.** The tables of the operator report name a copy with its consumer code (`A3` =
  consumer A, copy 3), but the views carry only the numbered issue markers, so a copy from a list cannot be found
  in a picture by its label. Default: not drawn; the parts table gives every copy's centre and Z range.
