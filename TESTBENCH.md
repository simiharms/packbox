# knapsack testbench 5

The testbench packs test jobs with the real engine and audits every finished layout against the rule book
(`knapsack_rules`, rule book 6.0: HP documents and HP partners only, and the owner's requirements), one or more result
rows per rule id - every rule 1:1, **isolated** (one part per job, and scenarios that exercise one rule) and
**holistic** (many parts per job). It answers two questions of the owner (requirement 2, 2026-10-17): **where does the
code break** (FAIL / ERROR) and **where are the guides ambiguous** (AMBIG, with the conflict id K* of
`knapsack_rules.CONFLICTS`), plus the question of the v4 review: **did the packer really avoid stair-stepping?**
(ORI-lock: the stair-stepping share of the chosen vs. the best orientation, per part and over the build).

```
python testbench.py --profile quick                  # smoke test: 6 classes, STL, every rule id, short budgets
python testbench.py --profile standard --random 8    # every class in STEP / STL / 3MF and goal, every scenario
python testbench.py --profile full                   # + qualities 0.2 / 0.8, every holistic job and trap
python testbench.py PARTS_DIR --profile quick        # your own files too (optional PARTS_DIR/parts.csv)
python testbench.py --profile quick --api            # + smoke test of the app endpoints
python testbench.py --profile quick --jobs parts,issue,region   # only the checks that do not pack (~30 s; with the
                                                     # default profile standard: every class in 3 formats, minutes)
python knapsack_testparts.py -o parts_out             # generate the test parts and verify their analysis
python -m unittest discover -s test -p "test_*.py"   # the unit tests (~11 min, below)
```

**New in 6.1:** O-RAMP is judged per part (PASS when the part's start and end areas are at most half of its size; INFO otherwise, with the reason: no orientation in the lock starts small, or K32 - the build's objective took a low orientation). The trap boxes (TRAPS, NEST-TUBE) and the static NEST-AUDIT fixtures keep 6.0's clearances (dense parts 10 mm apart, 5 mm to the floor): they are sized for them, and 6.1's defaults (15 / 10 mm) would change the instance instead of testing the engine.

**New in 5.0** (each is described below):

* **P-NEST** (the audit, every packed layout): every pair of parts whose bounding boxes overlap comes apart along a
  straight path keeping the pair's gap (exact FCL sweep); the engine's `nesting` list is checked against the audit's
  own nested copies. 52 rule ids now (51 in v4).
* **Traps** NEST-BOX, NEST-GROUP, NEST-TUBE, NEST-CLOSED, NEST-LIP, NEST-RING (cavity nesting: used where it can come apart,
  never in a closed cavity, behind a lip or around a peg; the gain against `nest_cavities` off) and **NEST-AUDIT**
  (hand-made layouts: the audit and `knapsack_core.detangle_ok` must find the trapped cup and the way out of a tilted
  tube).
* **api**: the layout editor (validate the packed layout, a collision that blocks the exports with 409, valid again),
  the rating of any rotation (v6: a part while it is turned, a packed copy as the editor rates it, a turn about X in
  the editor), rate / flag the run (`run_flag` label) and the sharing status - 21 endpoint checks.
* **Unit tests** in `test/` (not part of `testbench.py`; 221 in all). New in 6.2: `test_profile.py` (10) - the owner's builds of 2026-12-07: the placement steers by the fused area at quality 0 (a disc family stands up instead of one flat layer), grouped copies staggered within a band (levels as a band, at most the copy height; a 24-copy family on one staggered level with a lower jump cost than one plane; the level room check; old jobs read as one plane), the cross-section pass's height limit and raise price, compaction's stagnation stop, the report's budgets and finish lines; `test_loosen.py` (9) - effort scaling, the spread target and allowance, loosened orientations and their price, make room, a loosening job with its reports; `test_reshape.py` (9) - the owner's flat base plate: reshape tilts it (two side by side too), the cross-section pass's loosened try runs, flat-part tilts, the rating cache, make room's turn records and oversize copies, oversize parts out of the scarcity volume, the spread target's parsing, hand turns vs loosened copies; `test_learn.py` / `test_edit_api.py` - the adjustment trails of the layout editors (recording, kept / undone / reset, weights, the endpoint). New in 6.1: `test_guide.py` (7) - a job with every part type of HP's build-layout rules (RapidMade MJF guide ch. 5) measured directly: gaps, the 15 mm dense gap, walls and the 10 mm floor, long rods low on a staircase, plates, critical parts, the cage, dense parts at an angle and never lined up in rows in one pose, the density advice. `test_engine.ScarcityTest` (1): a part too large for the box does not make the build scarce. New in v6: `test_orientation_keep.py` (5) - the orientation turned in the part popup kept by the packer, the audit, the preview and the app's check of it; `test_engine.py` (22) - the exact
  speed-ups give the same anchors and layouts as v5's search (FFT free space, spectrum caches and their bound, one
  kernel cache per process, lowest anchors per column, the tracked build top, the refill), the same layout for one and
  two workers, the cross-section pass's moves judged by J, the cage's turns (its contents' locks preferred, a cage
  that fits only turned out of them still placed, the editor marking such a turn), deadlines,
  stage budgets, a relaxed step given up at the run-time target, cancel during the finish; `test_layout.py` (10) - one
  packer spacing, the level quota, the safe-spacing fallback, the slide pass, the move at the build top, the
  stagnation stop and the finish on the workers; `test_report.py` (19) - the part reports and the measurement sheet
  (copies and centres, face roles per copy orientation, holes, an edited layout, the CLI flag, the app's export).
  From v5 on: `test_edit.py` (26) and `test_edit_api.py` (7) - the
  layout editor: the unedited layout reproduces the engine's figures, moves, turns (v6: about X / Y, absolute
  orientations, the cage about Z only, a tilt out of the lock, its own O-XSEC, rounded rotations scoring as exact ones),
  the cage as one part, collisions, a part inside a solid, the engine's detangling test and the nested parts as the
  engine lists them, the writers and the audit on an edited layout, the app endpoints (closing the editor lifts the
  export block of an invalid draft; v6: the rate endpoints - shape, 400 on a bad R, warm timings - and the orientation
  labels of the Label tab, a training-box save and a Result-step save) and the training box; `test_nest.py` (5) - three frames linked as a set (every pair comes apart, the three never do) fail the
  engine's final check, the audit and the editor's validation, with and without the engine's take-apart order;
  `test_learn.py` (32; its Parquet test needs pyarrow) - flags, layout-edit labels, orientation edits (v6: rated on
  the server, MIN_DIFF, the model moving towards the preferred orientation, collector and tables),
  the dataset tables, exports, merging, model plugins, evaluation and model cards, hostile labels; `test_share_collect.py` (31) -
  the share client (consent, outbox, retries) and the collection server (token, size and time limits, zip-slip,
  schema and value checks, merging, provenance), the app's flag and share endpoints; `test_learn_e2e.py` (4) - two
  installs pack, label, flag, edit and share to a local collection server, which merges them; a model is trained there
  and packs; job ids of one second differ; a job packed with a model logs rule-book build terms.

Options: `--jobs` (comma list: parts, issue, region, single, holistic, trap, robust, random, api), `--random N`
and `--seed`, `--box X Y Z` (box of single, holistic and robustness jobs; traps and the scenarios that need a
particular box use their own), `--workers` (engine processes per job, default 1), `--no-files` (no preview images),
`-o` (output folder). Every packing job of the testbench runs with `learn_log` off and `use_learned` "off": it never
writes to your learning folder and never uses an activated model, so it judges the plain rule book.

Output in `-o` (default `testbench_out`): **report.html** (status tiles, the rule x status matrix with level, what is
checked, the sources and the number of isolated / holistic jobs that judged the rule, the rule ids never judged, every
FAIL / ERROR / WARN / AMBIG row sorted by severity with its diagnosis, the job table), **results.csv** /
**results.json** (one row per check: job, part, rule, status, value, expected, note, source), **jobs.csv** (one row per
packing job; `density_pct` is the packing density as SmartStream measures it - the part volume over the build volume
up to the highest part, as B-DENSITY and the report use it -, `box_fill_pct` the part volume over the whole box). The
console ends with the coverage line ("N of 52 rule ids judged (... isolated, ... holistic); never judged: ..."). Exit
code 1 when any row is FAIL or ERROR.

## Statuses

| status | meaning |
|---|---|
| FAIL | a hard rule (L0) is broken, or a bug: engine bookkeeping that contradicts the layout, a rule-book function that contradicts itself, an optimizer guarantee that does not hold, the orientation lock broken for a part that is not relaxed, a test part the rule book misclassifies |
| ERROR | a check or a packing job raised an exception (traceback in the note); every rule the crashed check owns and had not judged yet gets an ERROR row too (never 'not applicable') |
| WARN | a rule is not met, but the settings allow it (goal mix, quality slider, a relaxed orientation, a soft term of J traded against a heavier one - the note names it) |
| AMBIG | the guides do not decide: the conflict id (K1-K31) is cited. A conflict the rule book resolves (K2, K4) and a tie of the rule book's own weights are INFO |
| PASS | the rule is met |
| INFO | a measurement, a rule that does not apply to this job (with the reason), or a summary key the engine does not report |

## Profiles and jobs

| profile | single-part jobs (isolated) | holistic jobs and scenarios | traps | formats | budget per stage |
|---|---|---|---|---|---|
| quick | plate, bracket, rod_short, thinwall_box, mushroom, relief_emboss x balanced x q 0.5 | mix, tpu, pa12w, flat_parallel, group_plane, group_levels, thermal_ends, orient_lock, orient_relax | centre, hier_fit, hier_group, group_ring, nest_box, nest_group, nest_tube, nest_closed, nest_lip, nest_ring | STL | 4 s, orientation search fast |
| standard | all 16 classes x look / accuracy / mechanical x q 0.5 | mix, floor_always, floor_off, pa12w, tpu, scarce, flat_parallel, group_plane, group_levels, thermal_ends, jump_limits, orient_lock, orient_relax, orient_norelax | centre, plates, hier_fit, hier_group, group_ring, nest_box, nest_group, nest_tube, nest_closed, nest_lip, nest_ring | STEP, STL, 3MF | 15 s |
| full | all 16 classes x balanced / look / accuracy / mechanical x q 0.2 / 0.8 | all (+ dense_fr, critical) | all | STEP, STL, 3MF | 40 s |

Every job runs with 1 attempt, `--workers` processes and the profile's time budget for the optimizer, the
cross-section optimizer and the compactor (time budgets: results may differ from run to run on a loaded machine);
the traps of the rule hierarchy, of grouped levels and of cavity nesting (hier_fit, hier_group, group_ring, nest_*) run
with an evaluation budget instead (`optimizer_evals` 60, seed 0): the same layout on any machine. Single-part jobs take one format per class in turn; the analysis check (parts) covers every format. The quick profile
judges every rule id at least once.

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
* **region** - face picking (requirement 4) on the engine's own mesh of STEP and STL files.
* **single** - one part per job, audited: every orientation rule of its class in isolation.
* **holistic** - many parts per job, audited. The general jobs: per-part grouping (mix: grouped plates, scattered
  rods), floor modes (floor_always: the settle pass may raise J on purpose, INV-summary judges the stage before it),
  materials (pa12w, tpu - the normal gap, no TPU gap in v4 -, dense_fr), a scarce box, C-PARALLEL (flat_parallel),
  critical parts. The scenarios of the v4 rules:

  | scenario | parts, settings | rule exercised |
  |---|---|---|
  | group_plane | 6 brackets + 4 tubes grouped, 2 spheres; 300 x 220 x 220 | U-GROUP: side by side, bottoms in one plane (1 mm), one orientation up to Z spins; P-NOARRAY shuffled XY; GROUP engine report; GROUP-LEVELS: more base levels than needed is a WARN (known gap: such a split needs a joint re-placement of more copies than two levels hold), a FAIL only when the audit's joint test finds room |
  | group_levels | 12 pins blocks grouped; 150 x 110 x 80 | U-GROUP: a family that does not fit one level - a further level only when the levels below are full, a similar number per level; GROUP-LEVELS: base levels == the audit's needed count (FAIL otherwise) |
  | thermal_ends | ribbed panel, 3 plates, 2 cones, 2 spheres; 300 x 220 x 220 | P-JUMPS: start and finish small (first / last 3 mm <= 1x the reference area), peaks, interior jumps; JUMPS reference area |
  | jump_limits | 3 plates, 2 hollow boxes, 2 cones; Fast, jump_1mm 0.30, jump_5mm 0.20, peak_x 1.3 | JUMPS: the adjustable limits reach the engine's report (1 mm limit 0.40 with Fast's +0.10) |
  | orient_lock | 2 brackets with a load axis, 2 rods, debossed relief, cone; quality 0.8, roomy box | ORI-lock: every copy in its best orientation (+ Z spins); U-LOAD |
  | orient_relax | 9 plates 80 x 60 x 4; 90 x 110 x 87, quality 0.8 | ORI-lock: the standing plates fill the floor, a further plate fits only lying flat on top - the relaxed search (relax_orientation) relaxes a copy only when it fits in no locked orientation at its turn (strict D5); the WARN names a relaxed copy for which a locked orientation fits the final layout |
  | orient_norelax | as orient_relax, relax_orientation off | ORI-lock: the copies stay locked, the rest is unplaced; FLOOR judges the unplaced ones with the lock's tolerance |
* **trap** - optimizer traps (requirement 3): instances where greedy placement with the centre pull of critical parts
  takes the middle with the first part and leaves no room for the rest; a known layout places everything.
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
  | nest_ring (NEST-RING) | a spool (two discs D60 on a tube shaft D20 / 14, 120 mm long) and a ring OD 50 / ID 40 / 20 (orientation free); 144 x 84 x 100 | both placed, the ring not threaded on the shaft (the audit's P-NEST; v4: around the shaft) |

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
  700 mm bar (longer than the 577 mm usable space diagonal of the 5600 box: fits in no orientation; the ROBUST row
  expects it unplaced only when it is longer than the diagonal of the box in use), a bracket exported in inches; all
  that load are packed in one audited job.
* **random** - `--random N` parts of random kinds, sizes, orientations in the file and formats: analysis check plus
  one audited holistic job.
* **api** - in-process app server on a free port: config, upload, part mesh / preview, region, rules, pack, job,
  frames, job geometry, PDF export, rate / flag the run (a label in a learning folder inside the output; nothing is
  sent) and the sharing status. An endpoint answering 404 / 501 is a FAIL; `--lenient` makes it INFO "not
  implemented: skipped" for a partial app. The config check FAILs without the `rulebook` key.
  The layout editor (v5): the packed layout validates with the engine's J, the first copy moved onto the second is
  invalid and blocks the exports (409), the packed layout validates again (`test/test_edit*.py` test the editor fully).
  v6: `GET /api/part/<uid>/rate` (a rotation of 45 deg about Y, without mask and O-XSEC) lists the L1 terms among its
  explain rows, `GET /api/job/<id>/rate` of the first copy as packed equals the editor's `orient.pen_packed`, and a
  turn about X in the editor marks the copy tilted with its orientation row.

## Checks

Thresholds below are the audit's (`knapsack_audit.py`); "weight" is the part's goal-mix weight of the term
(`knapsack_rules.part_weights`). An orientation rule that is not met gives WARN when its weight is >= 0.5 for the
part's goals (the note says whether the rule-book best candidate misses it too or which heavier terms it was traded
against), INFO when the weight is lower. Orientation rules are judged once per template and up direction. Sources
are the rule book's (HP56 pages; HP17, HPDG, HPSS, HP1200, FAM-TPU = HP and partner documents known from search
excerpts only; PB = knapsack default; USER = the owner's decision).

### L0 hard constraints and invariants

| id | measured (independently of the engine's bookkeeping) | PASS | WARN | FAIL | sources |
|---|---|---|---|---|---|
| INV-count | placed copies (cage excluded) + unplaced vs. requested; summary `placed` / `requested` | equal, no copy twice | - | a copy missing, duplicated or both placed and unplaced; summary disagrees | PB |
| INV-box | bounds of every placed mesh from R, t (ceiling included); det(R); engine lo / hi | all inside `wall_xy` / `wall_z` / `wall_top` (+-0.001 mm) | - | a part outside; R not a rotation; stale lo / hi | HP56 p39, p28 Fig 25, HP17, PB |
| C-BOX | same, per clearance; the clearance settings | inside | a clearance below 10 mm side walls (HP56 p39) or the floor / ceiling defaults 5 / 10 mm (PB) | outside | HP56 p39, p28, HP17, PB |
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
| O-HEIGHT | height / length | <= lowest candidate + 0.05 | - | HP56 p18-20 |
| O-WARP | tilt of the thin axis of flat & thin parts | big: flat (<= 3 deg); small: flat or sideways along Y | K17 (small thin parts with thin walls); K1 noted when look & feel tilts a flat part beyond the stair limit | HP56 p11, p14-17, HP17 |
| O-LONG | long axis of thin & long parts; for strips (middle >= 1.5 x thin) the middle / thin axis | long axis horizontal (>= 80 deg); a strip on its edge when <= big_part_mm, flat when bigger (<= 10 deg) | INFO K20 for shafts | HP56 p13-15, p17-18, HP17 |
| O-LONGY | share of the long axis along X (every copy) | <= sin 15 deg | - | HP56 p14 |
| O-HOLES | every cylinder / hole cluster axis | <= 10 deg from vertical | (K18 noted) | HP56 p11, p16, HP17 |
| O-SMALL | area-weighted height of thin regions from the part centre | <= 0 (pointing down) | - | HP56 p7, p10-11, p33 |
| O-THINWALL | thin-wall area within 15 deg of vertical | <= 25 % | (K17 noted) | HP56 p32, p34 |
| O-RIBS | normal of the big flat face of ribbed parts | z >= 0.87 (face up, ribs down) | - | HP56 p14 Fig 11 |
| O-HOLLOW | horizontal area of parts with an enclosed cavity | <= 5 % | - | HP56 p35-36 |
| O-DENSE | angle of the closest box axis to vertical | >= 20 deg (the audit's threshold) | - | HP56 p15 |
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
| API | endpoint status and content (glTF magic, JSON keys, job finishes) | 200 and the content | FAIL wrong answer or 404 / 501 (INFO with --lenient) | DESIGN 4.1 |

## Files

* `knapsack_audit.py` - `audit(summary, placed, unplaced, templates, settings)` -> rows; `issue_consistency(t, R,
  prio)`; `profile_jumps(A, A_ref, L1, L5, PX)` (the P-JUMPS measure, also used by the PDF report); `orient_tol(q)`;
  `level_need(V, Rs, n, gap, box, wall_xy, pitch)` (the audit's own copies per level and levels needed of a grouped
  family), `family_levels(placed, templates, settings, name)` (a family's base levels and needed count in a layout),
  `tier_bounds()` (the bounds of the tiered J, from the engine's constants).
* `knapsack_testparts.py` - parametric test parts (`make`, `all_parts`, `random_parts`, `robust_parts`,
  `region_parts`, `issue_parts`), their expected analysis and `verify`.
* `testbench.py` - jobs, profiles, scenarios (HOLISTIC), traps (TRAPS, JOB_TRAPS), coverage and the report.
* `test/traps/` - the trap jobs hier_fit.json, hier_group.json, nest_box.json, nest_group.json, nest_tube.json, nest_closed.json,
  nest_lip.json and nest_ring.json (knapsack.py `--job` format) and their STL fixtures (plates 300 x 240 x 3 and 100 x 80
  x 3, tubes D50 x 260 and D50 x 200; open, closed and lipped boxes 120 x 120 x 70, a cup 46 x 46 x 30, a spool D60 x
  120, a ring OD 50 / ID 40 / 20, a pin D16 x 80 and a rod D16 x 180, made with cadquery).
