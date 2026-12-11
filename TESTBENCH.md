# knapsack testbench (knapsack 7)

The testbench packs test jobs with the real engine and audits every finished layout against the rule book
(`knapsack_rules`, rule book 6.3: HP documents and HP partners only, and the owner's requirements), one or more result
rows per rule id - every rule 1:1, **isolated** (one part per job, and scenarios that exercise one rule) and
**holistic** (many parts per job). It answers two questions of the owner (requirement 2, 2026-10-17): **where does the
code break** (FAIL / ERROR) and **where are the guides ambiguous** (AMBIG, with the conflict id K* of
`knapsack_rules.CONFLICTS`).

```
python testbench.py --profile quick                  # smoke test: 6 classes, STL, short budgets
python testbench.py --profile standard --random 8    # every class in STEP / STL / 3MF, every scenario
python testbench.py --profile full                   # + every holistic job and trap, longer budgets
python testbench.py PARTS_DIR --profile quick        # your own files too (optional PARTS_DIR/parts.csv)
python testbench.py --profile quick --api            # + the app endpoints and the consumer reports
python testbench.py --profile quick --jobs parts,issue,region   # only the checks that do not pack (with the
                                                     # default profile standard: every class in 3 formats, minutes)
python knapsack_testparts.py -o parts_out             # generate the test parts and verify their analysis
python -m unittest discover -s test -p "test_*.py"   # the unit tests (below)
```

**knapsack 7.** The operator orients the parts, so the testbench packs every part in the orientation of its file (or
its rules `R`) and lets the packer turn it about Z only (`knapsack_v7.coerce_rules`, as the app and the command line
do). The build settings knapsack 7 fixes are pinned in every job (`knapsack_v7.pin_settings`: the goal mix Balanced,
the quality, no learning). What follows from that:

* The orientation rules (O-*) judge the orientation the part has in its file, turned about Z by the packer. A rule
  that is not met is a WARN or an INFO about that orientation, not a fault of the packer.
* ORI-optimal and ORI-lock give an INFO row per part (orientation 'upright': the rule book does not choose). The
  relaxed searches, the loosened orientations and reshape never run.
* The part settings knapsack 7 dropped are never set, so their rules report "not applicable" in every job: U-FACE,
  U-HOLES, U-LOAD, U-CRIT and C-PARALLEL. The audit still has these checks; they are described below. The coverage
  line at the end of a run names the rule ids no job judged.
* Single-part jobs run once per part class (goal Balanced, the pinned quality). The goal and quality variants of the
  6.x profiles and the scenarios orient_lock, orient_relax, orient_norelax, flat_parallel and critical are gone.
* The trap boxes (TRAPS, NEST-TUBE) and the static NEST-AUDIT fixtures keep 6.0's clearances (dense parts 10 mm
  apart, 5 mm to the floor): they are sized for them, and the newer defaults (15 / 10 mm) would change the instance
  instead of testing the engine. The traps `centre` and `plates` were built with critical parts; knapsack 7 drops
  that setting, so they now test the fit alone.

**Unit tests** in `test/` (not part of `testbench.py`; 359 tests in 20 files):

| file | tests | what it covers |
|---|---|---|
| `test_names.py` | 47 | the file-name parser: recognised and unreadable names, extra text before the material, the near-miss detector, the material check, ASCII file names, the build-ID privacy check |
| `test_consumers.py` | 18 | the consumer table: order, code letters, colours and stripes, one name with two orders |
| `test_v7_engine.py` | 25 | the turns about Z, the tilt readout, the coerced part rules and the pinned settings; the decision rule of the release comparison (`tools/bench_v7.py`); packed jobs: every copy keeps its tilt, no orientation search, no learning, and a small part goes into an open host when the build has room (the test knapsack 7.0 waited for) |
| `test_v7_summary.py` | 9 | `knapsack_v7.enrich_summary`: build, consumers, copy fields, the unpacking list, the material check |
| `test_research_place.py` | 21 | the placement of the engine research: the fused-area cost of a candidate position, positions above the build top, and parts in large cavities (which cavities count, a roomy build nests, a nest survives compaction and the cross-section pass, a host moves only with its guests, every nest is listed with its way out, a tilted guest keeps its tilt), the contact term of scarce builds; with every new switch off the placement gives the layout of knapsack 6.3 |
| `test_research_search.py` | 28 | the optimizer of the engine research: where the chosen layout came from (summary `optimizer.provenance`) and its sentence in the report, `bench_seeds.py` (seeds, variants, the knapsack 7 mode, the table), and the four optimizer switches that are off by default (the coarse pose, the diverse finish, the peeks, the temperature ladder); none of them takes a copy out of its turns about Z |
| `test_rulepanel.py` | 44 | the rule-book panel of the part dialog: statuses at known rotations, parity with the audit, highlights, the fit test, speed while dragging, the surface grades |
| `test_report_v7.py` | 21 | the operator report: page order, issue numbering and markers, unpacking, sorting checklists |
| `test_privacy.py` | 22 | the consumer reports: one PDF per consumer, no other consumer's name, number or file on any page, the guard and what it does when it refuses |
| `test_report.py` | 15 | the part reports and the measurement sheet |
| `test_app_v7.py` | 17 | the app's endpoints: consumers, part rules, rule-book panel, pre-check, build ID, packing, the consumer export and its restore after a restart, the removed routes, the launchers, running next to knapsack 6 |
| `test_hygiene.py` | 12 | no real consumer name in a tracked file, a tracked PDF or a commit message |
| `test_orientation_keep.py` | 5 | an orientation set in the part dialog is kept by the packer and the audit |
| `test_engine.py`, `test_layout.py` | 22, 10 | the engine's exact speed-ups, spacing, the slide pass, deadlines and budgets |
| `test_nest.py` | 4 | three frames linked as a set fail the final check and the audit |
| `test_guide.py` | 7 | a job with every part type of HP's build-layout rules, measured directly |
| `test_profile.py`, `test_loosen.py`, `test_reshape.py` | 11, 9, 12 | the 6.x engine work on the fused area per layer, run-time scaling, staggered groups and make room, as far as it applies to parts turned about Z only |

Options: `--jobs` (comma list: parts, issue, region, single, holistic, trap, robust, random, api), `--api` (adds
api), `--lenient`, `--random N` and `--seed`, `--box X Y Z` (box of single, holistic and robustness jobs; traps and
the scenarios that need a particular box use their own), `--workers` (engine processes per job, default 1),
`--no-files` (no preview images), `-o` (output folder). knapsack 7 has no learning: the pinned settings keep it off,
so the results depend on the code alone. `PARTS_DIR/parts.csv` sets quantities and the grouping
(`file,qty,grouping`); the other columns of older files are ignored.

Output in `-o` (default `testbench_out`): **report.html** (status tiles, the rule x status matrix with level, what is
checked, the sources and the number of isolated / holistic jobs that judged the rule, the rule ids never judged, every
FAIL / ERROR / WARN / AMBIG row sorted by severity with its diagnosis, the job table), **results.csv** /
**results.json** (one row per check: job, part, rule, status, value, expected, note, source), **jobs.csv** (one row per
packing job; `density_pct` is the packing density as SmartStream measures it - the part volume over the build volume
up to the highest part, as B-DENSITY and the report use it -, `box_fill_pct` the part volume over the whole box). The
console ends with the coverage line ("N of 53 rule ids judged (... isolated, ... holistic); never judged: ..."). Exit
code 1 when any row is FAIL or ERROR.

## Statuses

| status | meaning |
|---|---|
| FAIL | a hard rule (L0) is broken, or a bug: engine bookkeeping that contradicts the layout, a rule-book function that contradicts itself, an optimizer guarantee that does not hold, a test part the rule book misclassifies |
| ERROR | a check or a packing job raised an exception (traceback in the note); every rule the crashed check owns and had not judged yet gets an ERROR row too (never 'not applicable') |
| WARN | a rule is not met, but the settings allow it (the orientation the part was given, a soft term of J traded against a heavier one - the note names it) |
| AMBIG | the guides do not decide: the conflict id (K*) is cited. A conflict the rule book resolves (K2, K4) and a tie of the rule book's own weights are INFO |
| PASS | the rule is met |
| INFO | a measurement, a rule that does not apply to this job (with the reason), or a summary key the engine does not report |

## Profiles and jobs

| profile | single-part jobs (isolated) | holistic jobs and scenarios | traps | formats | budget per stage |
|---|---|---|---|---|---|
| quick | plate, bracket, rod_short, thinwall_box, mushroom, relief_emboss | mix, tpu, pa12w, group_plane, group_levels, thermal_ends | centre, hier_fit, hier_group, group_ring, nest_box, nest_group, nest_tube, nest_closed, nest_lip, nest_ring | STL | 4 s, turns about Z in 90° steps |
| standard | all 17 classes | mix, floor_always, floor_off, pa12w, tpu, scarce, group_plane, group_levels, thermal_ends, jump_limits | centre, plates, hier_fit, hier_group, group_ring, nest_box, nest_group, nest_tube, nest_closed, nest_lip, nest_ring | STEP, STL, 3MF | 15 s, 45° steps |
| full | all 17 classes | all (+ dense_fr) | all | STEP, STL, 3MF | 40 s, 45° steps |

Every job runs with 1 attempt, `--workers` processes and the profile's time budget for the optimizer, the
cross-section optimizer and the compactor (time budgets: results may differ from run to run on a loaded machine);
the traps of the rule hierarchy, of grouped levels and of cavity nesting (hier_fit, hier_group, group_ring, nest_*) run
with an evaluation budget instead (`optimizer_evals` 60, seed 0): the same layout on any machine. Single-part jobs take one format per class in turn; the analysis check (parts) covers every format.

* **parts** - `knapsack_testparts` builds each class part with cadquery (STEP exact, STL and 3MF from its
  tessellation) and knows the analysis it must get from its own dimensions and the definitions of
  `knapsack_rules.UNDEFINED_TERMS`, not from `analyze()`. A mismatch is a finding about the rule book (the note names
  the cause, see `knapsack_testparts.KNOWN_FINDINGS`).
* **issue** - the issue map (`knapsack_rules.issue_map`) of class parts in known orientations
  (`knapsack_testparts.ISSUE_CASES`): plate flat -> flat top, plate tilted 10 deg -> stair-stepping, bracket with a
  horizontal hole -> hole, thin vertical walls -> thin wall, plate facing Y in PA12W -> tiger stripes (none in PA12),
  picked cosmetic face up -> required face, embossed text up -> face, embossed text down -> none (K4 resolved: face
  down, HP56 p7-8 Fig 4), a TPU plate -> flat top like PA12 (K31), mushroom -> flat overhang (none when flipped);
  plus the consistency with `hp_penalty` (below).
* **region** - face regions (`segment_region`, requirement 4) on the engine's own mesh of STEP and STL files. The
  app of knapsack 7 has no face roles; the rule book's function is still checked.
* **single** - one part per job, audited: every orientation rule of its class in isolation, on the orientation of
  the file.
* **holistic** - many parts per job, audited. The general jobs: per-part grouping (mix: grouped plates, scattered
  rods), floor modes (floor_always: the settle pass may raise J on purpose, INV-summary judges the stage before it),
  materials (pa12w, tpu - the normal gap, no TPU gap in v4 -, dense_fr), a scarce box. The scenarios of the v4
  rules:

  | scenario | parts, settings | rule exercised |
  |---|---|---|
  | group_plane | 6 brackets + 4 tubes grouped, 2 spheres; 300 x 220 x 220 | U-GROUP: side by side, bottoms in one plane (1 mm), one orientation up to Z spins; P-NOARRAY shuffled XY; GROUP engine report; GROUP-LEVELS: more base levels than needed is a WARN (known gap: such a split needs a joint re-placement of more copies than two levels hold), a FAIL only when the audit's joint test finds room |
  | group_levels | 12 pins blocks grouped; 150 x 110 x 80 | U-GROUP: a family that does not fit one level - a further level only when the levels below are full, a similar number per level; GROUP-LEVELS: base levels == the audit's needed count (FAIL otherwise) |
  | thermal_ends | ribbed panel, 3 plates, 2 cones, 2 spheres; 300 x 220 x 220 | P-JUMPS: start and finish small (first / last 3 mm <= 1x the reference area), peaks, interior jumps; JUMPS reference area |
  | jump_limits | 3 plates, 2 hollow boxes, 2 cones; Fast, jump_1mm 0.30, jump_5mm 0.20, peak_x 1.3 | JUMPS: the adjustable limits reach the engine's report (1 mm limit 0.40 with Fast's +0.10) |
* **trap** - optimizer traps (requirement 3): instances where greedy placement takes the middle with the first part
  and leaves no room for the rest; a known layout places everything.
  Skipped with INFO while `knapsack_optimizer` is not importable. Traps of the rule hierarchy
  (`knapsack_rules.LEVELS`; J = J0 + J1 + Js, every selection by (copies unplaced, J)) and of grouped levels, with
  job files and STL fixtures in `test/traps` (group_ring builds its rings with trimesh):

  | trap | job | expected |
  |---|---|---|
  | hier_fit (HIER-FIT) | a 300 x 240 x 3 plate (upright: flat, Z spins only) and 4 tubes D50 x 260; 380 x 284 x 280 | all 5 placed: the plate's fused-area jumps (L4) never leave it out (L0) |
  | hier_group (HIER-GROUP) | 4 grouped plates 100 x 80 x 3 (upright) and 4 tubes D50 x 200; 380 x 284 x 380 | the plates on one level (U-GROUP, L1, before P-JUMPS, L4); the greedy placement alone too at `STRATEGIES[4]` (floor weight x2.5) and `STRATEGIES[10]` (thermal pull x2) |
  | group_ring (GROUP-RING) | 6 grouped annuli OD 146 / ID 126 / 3 mm with 2 F_lid_stem and 1 F_lower_leg (`test/*.stl`); 380 x 284 x 380 | as many base levels as the audit's needed count (2 rings side by side per level: 3), in the packing job and in the seed-0 greedy placement alone - a centred first ring (centre pull of warpage-prone parts) leaves 107 mm per side and blocks its level unless the placement looks ahead (v4 at 5ed1823: greedy [1, 1, 1, 1, 2]) |
  | nest_box (NEST-BOX) | an open box 120 x 120 x 70 (walls 4 mm, upright) and 4 cups 46 x 46 x 30; 150 x 150 x 100 | all 5 placed, every cup nested in the box (`knapsack_core.nest_share` >= 0.5) and listed in summary `nesting` with a direction (+Z); the same job with `nest_cavities` off places fewer copies or builds higher (a second row: the gain of nesting) |
  | nest_group (NEST-GROUP) | the same box and 4 cups, the cups grouped; 150 x 150 x 110 | all 5 placed, every cup nested and listed, the cups on ONE level (summary `groups`, J1 = 0): side by side in the box they keep 6 mm, closer than the packer's spacing, while a second level above the box has room - the grouped copies' tight cavity positions and the level merge at the tight spacing find it (v5.0: two levels, J1 500) |
  | nest_tube (NEST-TUBE) | an open tube D50 / 42 x 200 (upright) and 2 solid pins D16 x 80 (dense: 10 mm gap); 75 x 75 x 225 | all 3 placed, both pins nested in the tube and listed with +-Z: the only room is inside, 13 mm around a pin, which the packer's spacing (v6: about the gap, 10.5 mm here) or the tight cavity search finds (v5's conservative 12 mm + a voxel closed it); with `nest_cavities` off the tube is left out (second row; v4: 2 / 3 as well) |
  | nest_closed (NEST-CLOSED) | a closed hollow box 120 x 120 x 70 (walls 4 mm) and 4 cups; 150 x 150 x 130 | all 5 placed, no cup in the closed void (it would be the lowest room) |
  | nest_lip (NEST-LIP) | a box 120 x 120 x 70 whose top has a 40 x 40 opening and 2 cups 46 x 46 x 30; 150 x 150 x 130 | all 3 placed, no pair that cannot come apart (the audit's P-NEST); the lowest room for a cup is inside, behind the lip (v4: a cup inside) |
  | nest_ring (NEST-RING) | a spool (two discs D60 on a tube shaft D20 / 14, 120 mm long) and a ring OD 50 / ID 40 / 20 (its job file says orientation free; knapsack 7 packs it as in its file, turned about Z); 144 x 84 x 100 | both placed, the ring not threaded on the shaft (the audit's P-NEST; v4: around the shaft) |

  Three checks without packing run with the traps: NEST-AUDIT (hand-made layouts of the nest fixtures: the audit's
  P-NEST must FAIL a cup behind the lip of the box and pass it in the open box, where the engine's `nesting_check`
  lists it with +Z; `knapsack_core.detangle_ok` on world meshes, with and without the placements' frames: a direction
  for the open box, None for the lip box and for a ring around the spool's shaft; a rod D16 x 180 in the tube D50 / 42,
  both tilted 30 deg about Y, comes out only along the tube's own axis - detangle_ok, nesting_check and the audit must
  all find that axis; three frames 120 x 50 x 6 hung like Borromean rings (`knapsack_testparts.frame_ring`: every pair
  comes apart, the three never do) - nesting_check must report them stuck (not ok) and the audit must FAIL them),
  QUOTA-SPIN (8 grouped flat 100 x 80 plates: a 45 deg Z spin has a
  127 mm square bounding box, 2 per level in the grid against 9 - the engine's `level_quota` at the 45 deg
  orientation and the audit's count for copies placed at 45 deg must equal the 0 deg one, the best of the family's
  locked Z spins) and TIER-BOUNDS (`knapsack_audit.tier_bounds()` of the engine's constants).
* **robust** - open mesh, inverted normals, two bodies in one STL, two solids in one STEP, a 2 mm cube (cage), a
  700 mm bar (longer than the 573 mm usable space diagonal of the 5600 box: fits in no orientation; the ROBUST row
  expects it unplaced only when it is longer than the diagonal of the box in use), a bracket exported in inches; all
  that load are packed in one audited job.
* **random** - `--random N` parts of random kinds, sizes, orientations in the file and formats: analysis check plus
  one audited holistic job.
* **api** - in-process app server on a free port, with a build of two consumers of invented names and one file without a
  name (the test plate under two consumer file names and once under its own): config (knapsack 7, no learning or layout flags), upload,
  part mesh / preview, the part rules (only the orientation and the grouping are kept), the rating of a rotation
  (`GET /api/part/<uid>/rate`), the rule-book panel (`GET /api/part/<uid>/rulebook`: a turn of 45° about Y reads as
  a tilt of 45°), the consumers (codes A, B, –), the pre-check, pack with a build ID, job, frames, job geometry, the
  consumers in the summary, the operator report, the part reports with their measurement sheet, and the consumer
  reports: the zip holds one PDF per consumer and one for the file without a name (three in all) and nothing else, a consumer's
  PDF answers on its link, and (with pdftotext installed) no PDF names another consumer or their order number. An
  endpoint answering 404 / 501 is a FAIL; `--lenient` makes it INFO "not implemented: skipped" for a partial app.
  The logo and company name of this server are kept inside the output folder.

## Checks

Thresholds below are the audit's (`knapsack_audit.py`); "weight" is the part's goal-mix weight of the term
(`knapsack_rules.part_weights`). An orientation rule that is not met gives WARN when its weight is >= 0.5 for the
part's goals (the note says whether the rule-book best candidate misses it too or which heavier terms it was traded
against), INFO when the weight is lower. Orientation rules are judged once per template and up direction. Sources
are the rule book's (HP56 pages; HP17, HPDG, HPSS, HP1200, FAM-TPU = HP and partner documents known from search
excerpts only; PB = knapsack default; USER = the owner's decision). The tables describe every check of the audit.
In knapsack 7 the goal mix is Balanced for every part, and the checks of the dropped part settings and of the
orientation lock do not apply (see *knapsack 7* at the top).

### L0 hard constraints and invariants

| id | measured (independently of the engine's bookkeeping) | PASS | WARN | FAIL | sources |
|---|---|---|---|---|---|
| INV-count | placed copies (cage excluded) + unplaced vs. requested; summary `placed` / `requested` | equal, no copy twice | - | a copy missing, duplicated or both placed and unplaced; summary disagrees | PB |
| INV-box | bounds of every placed mesh from R, t (ceiling included); det(R); engine lo / hi | all inside `wall_xy` / `wall_z` / `wall_top` (+-0.001 mm) | - | a part outside; R not a rotation; stale lo / hi | HP56 p39, p28 Fig 25, HP17, PB |
| C-BOX | same, per clearance; the clearance settings | inside | a clearance below 10 mm side walls (HP56 p39) or the floor / ceiling defaults 10 / 10 mm (PB) | outside | HP56 p39, p28, HP17, PB |
| P-NEST | every pair of parts whose bounding boxes overlap (cage contents left out): a straight path along the 26 lattice directions or the two parts' own axes along which the smaller part leaves the other's bounding box, every sample of the exact FCL sweep (`knapsack_core.sweep_clear`, the audit's own BVH models) at least the pair's gap + 0.1 mm; the layout taken apart part by part, one straight move each keeping the gap to the parts still there; summary `nesting` vs. the audit's own nested copies (`nest_share` >= 0.5 of the copy's surface in the convex hull of a larger part): listed with a direction that frees it from its host and a clearance >= the gap | every pair comes apart and the layout part by part; every nested copy listed correctly | - | a pair that cannot come apart (closed in, behind a lip, a ring around a peg); parts locked together as a set (no part of it comes away from the others: three rings linked, no two of them); a nested copy not listed, a listed copy that is not nested, a direction that does not free it | USER 2026-10-19, HP56 p11, PB |
| INV-gap | exact mesh distance (FCL on the audit's own BVH models) of every pair vs. max(gap_i, gap_j), each never below 3 mm (K13); containment (own ray-parity test, no rtree) | every pair >= its requirement | - | a pair too close or one part inside another; engine gap requirement below the rule's | HP56 p5, HPDG, HP1200 |
| C-GAP | the same minimum without the dense rule (part gap or build gap, never below 3 mm; every material alike - no TPU gap in v4, K31); the build gap and every part's own gap | >= 5 mm | a gap setting below 5 mm (HPDG allows 3 mm; a setting below 3 mm is packed with 3 mm, K13) | a pair below its requirement | HP56 p5, HPDG, HP1200 |
| C-DENSEGAP | nearest neighbour of every dense part | >= dense_gap | dense gap switched off | < dense_gap | HP56 p5 / p7 / p16 / p27, HP17 |
| C-PARALLEL | flat & thin parts, qty >= 4, mechanical share >= 0.5: nearest copy | >= dense_gap | - | closer | HP56 p19 |
| INV-spin | spin-invariant terms of `hp_penalty` (all but longy, tiger; warp for small plates) after 37 / 113 deg about Z | unchanged (+-0.002) | - | changed: bug in the rule book | PB |
| INV-summary | objective J = sum of its terms (the contributions to J, within the reporting precision); objective.tiers: J = J0 + J1 + Js, J0 = the unplaced cost x the unplaced parts, J1 = the sum of J1_terms, Js = SOFT_CAP r / (SOFT_CAP + r) < SOFT_CAP, slope = (SOFT_CAP / (SOFT_CAP + r))^2, J1 group >= 500 x the base levels the audit counts beyond the needed ones, the bounds Js < SOFT_CAP < min L1 unit <= max L1 unit < unplaced (the `knapsack_core` constants; INFO for an engine without tiers); optimizer, fitting first: (copies unplaced, J) of the final layout <= the greedy one's (its copies from the trace's first entry; more copies placed may cost a higher J, fewer copies never; floor mode always: the stage before the settle pass, the settle rise is an INFO row), the trace monotone by (unplaced, J); templates list complete; v4 keys: rule_priority hp, zstagger_mm 0, `stagger` None, `relaxed_orientation` names parts of the job and is empty with relax_orientation off | consistent | - | inconsistent | PB, DESIGN 3.4-3.8, knapsack_rules.LEVELS |
| ISSUES | `issue_map` of every placed part in its final R (INFO: share per problem); consistency with `hp_penalty` | coloured faces (share >= 0.002) imply the term > 0; stair, tiger, top and thinwall > 0 imply coloured faces | - | the two disagree: bug in the rule book | PB, knapsack_rules.ISSUES |

### L1 explicit part requirements

| id | measured | PASS | WARN | AMBIG / INFO | sources |
|---|---|---|---|---|---|
| U-FACE | every face role region (`face_role_regions`) in the final R: wrong-facing share and stepping band; debossed text up, every other role down | region faces the right way, outside the band | otherwise (PA12W: a down face must be tilted, K23) | INFO K4 resolved for embossed text (HP56 p7 / Fig 4 down, p11 up); INFO a role rule book 4 does not know (e.g. v3 'groove') | HP56 p7-8 Fig 4, p10, p24 |
| U-HOLES | hole axes of parts with "holes critical" | <= 10 deg from vertical | otherwise | INFO no holes detected | HP56 p11, p16, HP17 |
| U-LOAD | load axis out of the XY plane | <= 10 deg | otherwise | - | USER |
| U-CRIT | XY centre distance (0 = centre, 1 = corner) and bottom height of critical parts | <= 0.35 or better than the others, and lowest quarter, within 5 mm of the floor clearance or lower than the others | otherwise | - | HP56 p11-12 |
| U-GROUP | grouped families, one row each: orientation (up direction spread over the copies), neighbourhood (clusters of copies whose footprints are closer than their own size), level (base levels: bottoms sorted and split where they differ by more than LEVEL_TOL 1 mm; copies per level), levels vs needed (the audit's own needed count, `level_need`: as many copies side by side per level as the usable floor holds in a grid of bounding boxes - footprint + (packer_spacing(gap, p) + 1) x p, the engine's own spacing (`knapsack_core.packer_spacing`), either way round - in the best of the family's locked Z spins: the majority up axis, the copies' own rotations and every orientation of the part's list with that axis within pen_lock; the levels filled evenly; independent of the engine's levels_needed); scattered: spread (INFO) | <= 2 deg; one cluster; one plane (bottoms within 1 mm), or no more levels than needed with a similar number per level (max - min <= max(1, 25 % of the largest)); levels <= needed | otherwise ([2, 2, 1, 1] with 3 needed is a WARN, not 'similar'); levels > needed when the joint test finds no room (the note says which level pairs and heights it tried) | FAIL levels vs needed: the joint exact test finds room - the copies of two under-filled levels (together within one level's quota) re-placed side by side at one bottom height (the two level heights, then the layers between, one pitch apart; never above the higher level, so plates and long thin parts keep the plate limit of P-LOW) from free maps of the floor, every copy exact checked (FCL distance >= the pair's gap rounded up to the packer's dilation, packer_spacing(gap, p) x p, at least gap + 0.1 mm; inside the clearances; no part inside another); 20 s per family | USER 2026-10-17, HP56 p17, p11, p9 |

### L2 / L3 orientation (per template and up direction)

| id | measured on the final R (`hp_penalty` term) | PASS when | AMBIG | sources |
|---|---|---|---|---|
| ORI-optimal | penalty with O-XSEC vs. the best allowed candidate that fits the box (`orientation_penalties`, two-stage) | regret <= the quality tolerance 0.05 + 1.5 max(0, 1 - 2q)^2 (+0.03); WARN for a part in `relaxed_orientation` within the relaxed search's 0.9; FAIL otherwise; FAIL when the engine's stored penalty of the orientation index matches neither the exact O-XSEC nor the one the engine used | - | PB, DESIGN 2 |
| ORI-lock | the engine's orientation lock per part: every copy's penalty `t.penalty[orient_index]` <= `t.pen_lock`, the lock >= best + tolerance, R = orients[orient_index]; for a relaxed part, whether a locked orientation of a relaxed copy fits the final layout (bounding box in free space, every gap); then the O-STAIR share of the chosen orientation vs. the engine's best orientation (and the least any candidate allows), per part and area-weighted over the build | every copy within the lock; stair-stepping <= the best orientation's + 1 % of the surface | a relaxed part with copies above the lock (strict D5: a copy relaxes only when it fits in no locked orientation at its turn - a relaxed search places in its own order, so more copies may relax than the locked search left over; the note names a relaxed copy for which a locked orientation fits the final layout, room that opened after its turn); more stair-stepping than the best (relaxed, or traded within the quality tolerance) | FAIL: a copy above the lock that is not relaxed (or relax_orientation off); strict D5 by the engine's record of each relaxed copy's turn (summary `relaxed_search.turns`): no record of a locked search, a search that did not try every locked candidate, or a locked orientation that fits the final layout while the copy and every copy placed before it still stand where they stood at its turn; bookkeeping | HP56 p7, p24, p11, PB |
| AMB | candidates within 0.03 (2 %) of the best with up axes > 25 deg apart and different terms | one clear optimum | AMBIG: tie, the terms pulling apart and a conflict listed by two of their rules; INFO 'rule-book tie' otherwise | CONFLICTS |
| O-STAIR | stair (shallow up x1, down x0.3, plus x2 for 0-1 deg: x3 up / x2.3 down) | <= 5 % | - (K1 noted for flat parts) | HP56 p7, p24, HP17 |
| O-CAPIL | top (near-horizontal up-facing area) | <= 10 % | - | HP56 p28, HP17 |
| O-LAST | last (planar up faces in the top 3 mm, H/4 for parts below 12 mm) | <= 8 % | - | HP56 p7, p10, p18, p28, p33, HP17 |
| O-FIRST | first (planar down faces in the bottom 3 mm, H/4 below 12 mm) | <= 8 % | K3 when no candidate has both a small start and no overhang | HP56 p28-29 Fig 27, HP17 |
| O-XSEC | xsec (part's own area profile) | <= 0.05 | - | HP56 p6 Fig 2, p13, PB |
| O-BLEED | bleed (flat overhang above the base) | <= 5 % | (K3, see O-FIRST) | HP56 p26 Fig 23 |
| O-HEIGHT | height / length | <= lowest candidate + 0.05 (knapsack 7: the candidates are the part's turns about Z, which all have one height, so every tilt passes; the rule panel of the part dialog compares with the lowest the part can lie) | - | HP56 p18-20 |
| O-WARP | tilt of the thin axis of flat & thin parts | big: flat (<= 3 deg); small: flat or sideways along Y | K17 (small thin parts with thin walls); K1 noted when look & feel tilts a flat part beyond the stair limit | HP56 p11, p14-17, HP17 |
| O-LONG | long axis of thin & long parts; for strips (middle >= 1.5 x thin) the middle / thin axis | long axis horizontal (>= 80 deg); a strip on its edge when <= big_part_mm, flat when bigger (<= 10 deg) | INFO K20 for shafts | HP56 p13-15, p17-18, HP17 |
| O-LONGY | share of the long axis along X (every copy) | <= sin 15 deg | - | HP56 p14 |
| O-HOLES | every cylinder / hole cluster axis | <= 10 deg from vertical | (K18 noted) | HP56 p11, p16, HP17 |
| O-SMALL | area-weighted height of thin regions from the part centre | <= 0 (pointing down) | - | HP56 p7, p10-11, p33 |
| O-THINWALL | thin-wall area within 15 deg of vertical | <= 25 % | (K17 noted) | HP56 p32, p34 |
| O-RIBS | normal of the big flat face of ribbed parts | z >= 0.87 (face up, ribs down) | - | HP56 p14 Fig 11 |
| O-HOLLOW | horizontal area of parts with an enclosed cavity | <= 5 % | - | HP56 p35-36 |
| O-DENSE | angle of the closest box axis to vertical | >= 20 deg (the audit's threshold) | - | HP56 p15 |
| O-RAMP | ramp (the fused area in the part's first and last 3 mm against its size: 0 = an edge or a corner, 1 = a full face; closed meshes only) | <= 0.50; INFO otherwise (a soft rule), with the reason | K32 noted (the build's objective took a low orientation) | HP56 p6, p28-29 Fig 27, USER 2026-12-02 |
| O-TIGER | PA12S / PA12W: surface facing +-Y (every copy) | <= 5 % | - | HP56 p31 |
| O-MATSURF | PA12W: horizontal down-facing area; PA12FR: horizontal top area; TPU: horizontal area up and down (< 5 deg) | <= 2 % / <= 10 % / <= 10 % | (K23, K31 noted) | HP56 p30, FAM-TPU |

### Placement and build (L2-L5)

| id | measured | PASS | WARN | FAIL / AMBIG / INFO | sources |
|---|---|---|---|---|---|
| P-CENTER | XY centre distance of parts that want the centre (critical, warpage-prone, dense - not in PA12FR -, thin-walled, tall in Balanced) | <= 0.35 or not worse than the others + 0.05 | otherwise (INFO at quality 0) | INFO PA12FR dense parts (K11) | HP56 p7-34, HP17 |
| P-EDGE | parts in the band wall_xy .. 15 mm | none | a critical or dense part in the band, or any part in PA12S (lava, HP56 p39) | INFO other parts (soft cost, K15) | HP56 p12, p18, p28, p39, HP17 |
| P-LOW | bottom height of warpage-prone, critical and accuracy parts (fraction of the build height) | lowest quarter (plates) / half or lower than the others | otherwise | INFO dense parts (K10) | HP56 p11, p14, p17-18, HP17 |
| P-HOMOG | fused volume per 4 x 3 XY cell (solid voxels of the placed meshes): coefficient of variation | INFO | CV > 0.75 with >= 6 parts | - | HP56 p5-6, p9 |
| P-JUMPS | fused-area profile from the meshes (each part's own area profile at the slice centres of the build, 1 mm), `profile_jumps`: rows interior (rel. change within 1 mm / 5 mm inside the build, relative to max(A(z), A(z+k), REL_FLOOR x reference area), REL_FLOOR = `knapsack_core.REL_FLOOR`), peaks (A / reference > peak_x), onset / finish (first / last 3 mm > 1x the reference), gaps (> 5 mm below 2 % of the reference); reference area = the engine's `area_ref_cm2` | within the settings' limits (jump_1mm, +0.10 Fast; jump_5mm; peak_x) - knapsack defaults, HP gives no number | a limit exceeded (K24 / K25) | - | HP56 p6 Fig 2, HP17, PB |
| JUMPS | engine `jumps`: limits = the settings, reference area = scarcity's = requested volume / H_min of the pre-pack, interior maxima / peak / onset / finish vs. the audit's, `ok` vs. its own violations, known kinds; cross-section optimizer before / after | consistent; largest interior violation and peak not raised | - | FAIL: engine ok while the meshes violate clearly, ok contradicts its violations, a wrong limit or reference area, the optimizer raised a violation; INFO values differ (sampling) | HP56 p6, HP17, PB, DESIGN 3.6 |
| GROUP | grouped families: engine `groups` (levels_mm, per_level vs. the audit's levels; aligned count; orientation_same; levels_needed vs. the audit's own count), long warpage-prone parts along Y | equal; along Y | long part off Y | FAIL engine report contradicts the layout, or the engine needs more levels than the audit's count (the Z-spin loophole: J1 charges too few levels); a smaller levels_needed is a note | USER, HP56 p11 / p14 / p17 |
| P-NOARRAY | grouped families: pairs whose bounding-box centres share an x or y line within 3 mm, copies straight above each other (footprints overlap, centres closer than max(5 mm, 10 % of the footprint)); scattered: the longest row on one line | none | aligned or stacked grouped copies; dense scattered rows of >= 3 | INFO scattered | HP56 p15 Fig 12, p17, p9 |
| P-FLOOR / FLOOR | scarcity report (s, sc = clip((s - 0.4) / 0.4), floor weight, allowance); drop test: can a part move down (its bounding box fits lower, exact FCL check); unplaced parts whose box fits in free space in an allowed orientation (within the lock's tolerance, or the relaxed searches' 0.9 with relax_orientation) | scarcity consistent; scarce build without a droppable part; unplaced parts that do not fit | droppable part in a scarce build when only possible (not definite) | FAIL: scarcity numbers inconsistent, definite drop in a scarce build, an unplaced part that fits; INFO relaxed builds (taller allowed) and missing key | USER 2026-10-17, HP56 p15 / p19 |
| B-DENSITY | as SmartStream measures it: the volume of every printed solid (cage included) over the platform area x the top of the highest part; summary density; fused area per layer in the middle 60 % | inside 8-12 % (dense / mechanical 8-10 %) | above 20 % | INFO outside the band (advice only); FAIL summary off by > 5 % | HP56 p5 / p16 / p19, HPSS |
| B-COOLING | advice text vs. the parts: CONFLICT for mechanical + warpage-prone, +50 % cooling, fast cooling, natural cooling, Extract | advice present | advice missing | FAIL: no CONFLICT for mechanical + warpage-prone | HP56 p9, p15, p17, p19-20, p43, HP17 |
| B-PROFILE | advice for dense PA12, tall parts in Balanced, thin walls, mechanical + accurate parts | advice present | missing | INFO nothing profile-specific | HP56 p14-16, p33-34 |
| B-CAGE | small parts (< cage_volume) inside a cage (measured bounds); cages; fragile parts | every small copy caged | cage switched off | FAIL a small copy outside the cage; INFO cages, fragile parts | HP56 p37, PB |
| B-ENV | not measurable from a layout | - | - | INFO (report checklist) | HP56 p4, p33-35 |

### Testbench checks

| id | measured | PASS | FAIL / WARN / INFO | sources |
|---|---|---|---|---|
| PARTS | `analyze` of every test part and format: classes, holes, cavities, watertight, thin share | equal / within the expected range | FAIL with the diagnosis | PB, UNDEFINED_TERMS |
| ISSUE-MAP | `issue_map` of the ISSUE_CASES: expected problems coloured, unexpected ones not; consistency with `hp_penalty` as ISSUES | all | FAIL | PB, knapsack_rules.ISSUES |
| REGION | `seed_face` + `segment_region` from the picked point: area, largest angle to the seed normal, share of the part | area in range, angle <= drift + 1 deg, < 60 % of the part | FAIL | USER req. 4, HP56 p7-8 |
| TRAP | parts placed and height in the trap job | all placed, every L0 check PASS | FAIL: the optimizer misses the known layout; INFO skipped (no optimizer) | USER req. 3, DESIGN 3.5 |
| HIER-FIT | trap hier_fit: parts placed | all 5 placed, every L0 check PASS | FAIL a part left out (the fused-area profile won over fitting) | knapsack_rules.LEVELS, USER |
| HIER-GROUP | trap hier_group: the grouped plates' base levels (`knapsack_audit.family_levels`) in the packing job and in a greedy placement at STRATEGIES[4] and STRATEGIES[10] | one level each time, all placed | FAIL a further level (the thermal pull outweighed the level step) | knapsack_rules.LEVELS, USER, HP56 p17 |
| GROUP-RING | trap group_ring: the rings' base levels vs. the audit's needed count, in the packing job and in the seed-0 greedy placement | levels <= needed (3), all placed | FAIL more levels | USER, HP56 p17 |
| GROUP-LEVELS | holistic group_levels and group_plane: every grouped family's base levels vs. the audit's needed count | levels <= needed | group_plane: WARN (known gap); group_levels: FAIL; FAIL whenever the audit's joint test found room | USER, HP56 p17 |
| NEST-BOX / NEST-GROUP / NEST-TUBE / NEST-CLOSED / NEST-LIP / NEST-RING | the P-NEST traps (see trap) | as expected, no L0 row failing (P-NEST included) | FAIL; the comparison of NEST-BOX and NEST-TUBE with `nest_cavities` off: WARN when nesting shows no gain | USER 2026-10-19, P-NEST |
| NEST-AUDIT | hand-made layouts of the nest fixtures, `detangle_ok` (with and without frames) | the audit FAILs the trapped cup, passes the nested one and the rod in the tilted tube; `detangle_ok` gives a direction / None as expected; three frames linked as a set are stuck in `nesting_check` and FAIL in the audit | FAIL | USER 2026-10-19, P-NEST |
| QUOTA-SPIN | the level quota of 8 grouped flat 100 x 80 plates at 0 deg and at a 45 deg Z spin (engine `level_quota`; audit `level_need` through `family_levels`) | equal (8 per level), the 45 deg box alone giving fewer (2) | FAIL lower at 45 deg (the Z-spin loophole); WARN when the case does not test the spin | PB, HP56 p17 |
| TIER-BOUNDS | `knapsack_audit.tier_bounds()` of the engine's SOFT_CAP, L1_UNIT, OBJ_W unplaced, TH_CAP, PLACE_GROUP_W level | Js < SOFT_CAP < min L1 unit; max L1 unit < unplaced; 2 TH_CAP < 3 PLACE_GROUP_W level | FAIL a bound broken | knapsack_rules.LEVELS, PB |
| ROBUST | load of each robustness file (templates, watertight); oversize part unplaced | as expected | FAIL wrong result; WARN load refused with a message | PB |
| LOAD | your folders' files load (watertight) | loads | WARN open mesh; ERROR load failed | PB |
| CRASH | the packing job | no exception (packing and audit time in the value) | ERROR with the traceback | PB |
| API | endpoint status and content (glTF magic, JSON keys, job finishes, the consumer zip and its PDFs) | 200 and the content; one PDF per consumer, none naming another | FAIL wrong answer or 404 / 501 (INFO with --lenient); INFO when pdftotext is missing | DESIGN 4.1 |

## The multi-seed bench

`bench_seeds.py` measures the packing itself, not the rules. It answers one question: does a change of the engine
make the builds better, or is the difference smaller than the spread between two seeds? (The same code once gave a
largest 1 mm change of 85 % on one seed and 16 % on another.) It is a development tool and not part of
`testbench.py`.

* **What it packs.** Built-in jobs of synthetic parts (`mix`, `cavity`, `cavity_scarce`, `scarce`, `clips`,
  `overfull`) or a job file of your own, over several seeds and variants. A variant is the engine as it is (`base`)
  or with switches or settings changed (`name:knapsack_core.CONST=value,s.FIELD=value`). Every run is its own
  process, one after the other.
* **The knapsack 7 mode is the default** (`--mode v7`). Every part is upright in a fixed rotation and turned about
  Z only, with the settings knapsack 7 fixes (`knapsack_v7.coerce_rules`, `pin_settings`). The tilts of a job's
  parts are drawn once per job, never by the seed, so every seed and variant packs the same job. `--mode auto` packs
  with the parts' own rules and the engine's default settings; it is for a 6.x checkout (`--repo`).
* **What it reports.** Per job and variant the median and the spread over the seeds: copies placed, J, build
  height, density, the largest 1 mm and 5 mm jump, the peak, the nested copies, the extra levels of grouped
  families and the run time. Beside them the median difference to the first variant on the same seed, with the
  number of seeds that were better and worse. Every run is one line of `OUT/runs.jsonl`; the table is
  `OUT/table.txt`.
* **The same result on any machine.** The optimizer stops after a number of evaluations (`--evals`, default 200),
  so a seed gives the same optimizer result under any load. Compaction and the cross-section pass keep their time
  budgets; for small effects give them room (`--settings '{"compact_time": 600, "cs_time": 600}'`).

```
python bench_seeds.py --jobs mix,cavity --seeds 0-4 --variant base \
    --variant "nocav:knapsack_core.CAVITY_PREFER=False" -o OUT     # the cavity placement on and off, 5 seeds
python bench_seeds.py --table OUT                                  # the table again
```

`python bench_seeds.py --help` lists every option and job. The results for knapsack 7.0 are in NOTES.md, *What
knapsack 7 changed in the engine*: the first run in the knapsack 7 mode, the cavity placement and the optimizer.

## Files

* `knapsack_audit.py` - `audit(summary, placed, unplaced, templates, settings)` -> rows; `issue_consistency(t, R,
  prio)`; `profile_jumps(A, A_ref, L1, L5, PX)` (the P-JUMPS measure, also used by the PDF report); `orient_tol(q)`;
  `level_need(V, Rs, n, gap, box, wall_xy, pitch)` (the audit's own copies per level and levels needed of a grouped
  family), `family_levels(placed, templates, settings, name)` (a family's base levels and needed count in a layout),
  `tier_bounds()` (the bounds of the tiered J, from the engine's constants).
* `knapsack_testparts.py` - parametric test parts (`make`, `all_parts`, `random_parts`, `robust_parts`,
  `region_parts`, `issue_parts`), their expected analysis and `verify`.
* `testbench.py` - jobs, profiles, scenarios (HOLISTIC), traps (TRAPS, JOB_TRAPS), coverage and the report.
* `bench_seeds.py` - the multi-seed bench (above).
* `tools/bench_v7.py` - the release comparison: the same builds packed by knapsack 6.3 and by knapsack 7, to decide
  the settings knapsack 7 fixes (NOTES.md, *Packing settings against knapsack 6.3*). Its decision rule is tested in
  `test_v7_engine.py`.
* `test/traps/` - the trap jobs hier_fit.json, hier_group.json, nest_box.json, nest_group.json, nest_tube.json, nest_closed.json,
  nest_lip.json and nest_ring.json (knapsack.py `--job` format) and their STL fixtures (plates 300 x 240 x 3 and 100 x 80
  x 3, tubes D50 x 260 and D50 x 200; open, closed and lipped boxes 120 x 120 x 70, a cup 46 x 46 x 30, a spool D60 x
  120, a ring OD 50 / ID 40 / 20, a pin D16 x 80 and a rod D16 x 180, made with cadquery).
