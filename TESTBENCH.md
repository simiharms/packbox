# packbox testbench 3

The testbench packs test jobs with the real engine and audits every finished layout against the rule book
(`packbox_rules`), one or more result rows per rule id. It answers two questions of the owner (requirement 2,
2026-10-17): **where does the code break** (FAIL / ERROR) and **where are the guides ambiguous** (AMBIG, with the
conflict id K* of `packbox_rules.CONFLICTS`).

```
python testbench.py --profile quick                  # smoke test: 6 classes, STL, short budgets (~10 min)
python testbench.py --profile standard --random 8    # every class in STEP / STL / 3MF, goals, HP / shop rules
python testbench.py --profile full                   # + qualities 0.2 / 0.8, every holistic job and trap
python testbench.py PARTS_DIR --profile quick        # your own files too (optional PARTS_DIR/parts.csv)
python testbench.py --profile quick --api            # + smoke test of the app endpoints
python testbench.py --jobs parts,issue,region        # only the checks that do not pack (~20 s)
python packbox_testparts.py -o parts_out             # generate the test parts and verify their analysis
```

Options: `--jobs` (comma list: parts, issue, region, single, holistic, trap, robust, random, api), `--random N`
and `--seed`, `--box X Y Z` (box of single, holistic and robustness jobs; traps use their own boxes), `--workers`
(engine processes per job, default 1), `--no-files` (no preview images), `-o` (output folder).

Output in `-o` (default `testbench_out`): **report.html** (status tiles, the rule x status matrix with level, what is
checked and the sources, every FAIL / ERROR / WARN / AMBIG row sorted by severity with its diagnosis, the job table),
**results.csv** / **results.json** (one row per check: job, part, rule, status, value, expected, note, source),
**jobs.csv** (one row per packing job; `density_pct` is the packing density of the used build height as B-DENSITY
and the report use it, `box_fill_pct` the part volume over the whole box). Exit code 1 when any row is FAIL or ERROR.

## Statuses

| status | meaning |
|---|---|
| FAIL | a hard rule (L0) is broken, or a bug: engine bookkeeping that contradicts the layout, a rule-book function that contradicts itself, an optimizer guarantee that does not hold, a test part the rule book misclassifies |
| ERROR | a check or a packing job raised an exception (traceback in the note); every rule the crashed check owns and had not judged yet gets an ERROR row too (never 'not applicable') |
| WARN | a rule is not met, but the settings allow it (goal mix, quality slider, a rule switched off, the trade-off against a heavier term is named in the note) |
| AMBIG | the guides do not decide: the conflict id (K1-K30) is cited. A conflict the active `rule_priority` resolves (K2, K9) and a tie of the rule book's own weights are INFO |
| PASS | the rule is met |
| INFO | a measurement, a rule that does not apply to this job (with the reason), or a summary key the engine does not report yet |

## Profiles and jobs

| profile | single-part jobs | holistic jobs | traps | formats | budget per stage |
|---|---|---|---|---|---|
| quick | plate, bracket, rod_short, thinwall_box, mushroom, relief_emboss x balanced x q 0.5 x HP | mix, tpu_shop | centre | STL | 4 s, orientation search fast |
| standard | all 16 classes x look / accuracy / mechanical x q 0.5 x HP / shop | mix, floor_always, floor_off, pa12w, tpu_shop, scarce, flat_parallel | centre, plates | STEP, STL, 3MF | 15 s |
| full | all 16 classes x balanced / look / accuracy / mechanical x q 0.2 / 0.8 x HP / shop | all (+ dense_fr, critical) | all | STEP, STL, 3MF | 40 s |

Every job runs with 1 attempt (deterministic), `--workers` processes and the profile's budget for the optimizer,
the cross-section optimizer and the compactor. Single-part jobs take one format per class in turn; the analysis
check (parts) covers every format.

* **parts** - `packbox_testparts` builds each class part with cadquery (STEP exact, STL and 3MF from its
  tessellation) and knows the analysis it must get from its own dimensions and the definitions of
  `packbox_rules.UNDEFINED_TERMS`, not from `analyze()`. A mismatch is a finding about the rule book (the note names
  the cause and the line, see `packbox_testparts.KNOWN_FINDINGS`).
* **issue** - the issue map (`packbox_rules.issue_map`) of class parts in known orientations
  (`packbox_testparts.ISSUE_CASES`): plate flat -> flat top, plate tilted 10 deg -> stair-stepping, bracket with a
  horizontal hole -> hole, thin vertical walls -> thin wall, plate facing Y in PA12W -> tiger stripes (none in PA12),
  picked cosmetic face up -> required face, embossed text up -> face (HP first) / none (shop first, K4), mushroom ->
  flat overhang (none when flipped); plus the consistency with `hp_penalty` (below).
* **region** - face picking (requirement 4) on the engine's own mesh of STEP and STL files.
* **single** - one part per job, audited: every orientation rule of its class in isolation.
* **holistic** - many parts per job, audited: per-part grouping (grouped plates, scattered rods), floor modes,
  materials (PA12, PA12W, TPU, PA12FR), rule priorities, a scarce box, C-PARALLEL, critical parts.
* **trap** - optimizer traps (requirement 3): instances where greedy placement with the centre pull of critical parts
  takes the middle with the first part and leaves no room for the rest; a known layout places everything.
  Skipped with INFO while `packbox_optimizer` is not importable; the job still runs and the INFO row says whether
  greedy placement misses the layout (with the v2.5 engine it places 1 of 2 and 1 of 4 parts: the traps hold).
* **robust** - open mesh, inverted normals, two bodies in one STL, two solids in one STEP, a 2 mm cube (cage), a
  700 mm bar (longer than the 577 mm usable space diagonal of the 5600 box: fits in no orientation; the ROBUST row
  expects it unplaced only when it is longer than the diagonal of the box in use), a bracket exported in inches; all
  that load are packed in one audited job.
* **random** - `--random N` parts of random kinds, sizes, orientations in the file and formats: analysis check plus
  one audited holistic job.
* **api** - in-process app server on a free port: config, upload, part mesh / preview, region, rules, pack, job,
  frames, job geometry, PDF export. An endpoint answering 404 / 501 (a lost route, or a module the app could not
  load: the PDF export answers 501 without packbox_report) is a FAIL; `--lenient` makes it INFO "not implemented:
  skipped" for a partial app. The config check FAILs without the `rulebook` key.

## Checks

Thresholds below are the audit's (`packbox_audit.py`); "weight" is the part's goal-mix weight of the term
(`packbox_rules.part_weights`). An orientation rule that is not met gives WARN when its weight is >= 0.5 for the
part's goals (the note says whether the rule-book best candidate misses it too or which heavier terms it was traded
against), INFO when the weight is lower. Orientation rules are judged once per template and up direction.

### L0 hard constraints and invariants

| id | measured (independently of the engine's bookkeeping) | PASS | WARN | FAIL | sources |
|---|---|---|---|---|---|
| INV-count | placed copies (cage excluded) + unplaced vs. requested; summary `placed` / `requested` | equal, no copy twice | - | a copy missing, duplicated or both placed and unplaced; summary disagrees | PB |
| INV-box | bounds of every placed mesh from R, t (ceiling included); det(R); engine lo / hi | all inside `wall_xy` / `wall_z` / `wall_top` (+-0.001 mm) | - | a part outside; R not a rotation; stale lo / hi | SH 6.2 p19, HP56 p39, HP56 p28 |
| C-BOX | same, per clearance; the clearance settings | inside | a clearance below the guides (10 / 5 / 10 mm) | outside | SH 6.2 p19, HP56 p39, HP56 p28 |
| INV-gap | exact mesh distance (FCL on the audit's own BVH models) of every pair vs. max(gap_i, gap_j), each never below 3 mm (K13); containment (own ray-parity test, no rtree) | every pair >= its requirement | - | a pair too close or one part inside another; engine gap requirement below the rule's | HP56 p5, SH 6.2 |
| C-GAP | the same minimum without the dense rule (part gap or build gap, never below 3 mm, TPU 6 mm); the build gap and every part's own gap | >= 5 mm | a gap setting 3-5 mm (K13) | a pair below its requirement, or a gap setting below 3 mm | HP56 p5, SH 6.2 p19 |
| C-DENSEGAP | nearest neighbour of every dense part (TPU: 6 mm everywhere) | >= dense_gap | dense gap switched off | < dense_gap | HP56 p5 / p7 / p15 / p27, SH 10.2 |
| C-PARALLEL | flat & thin parts, qty >= 4, mechanical share >= 0.5: nearest copy | >= dense_gap | - | closer | HP56 p19 |
| INV-spin | spin-invariant terms of `hp_penalty` (all but longy, tiger; warp for small plates) after 37 / 113 deg about Z | unchanged (+-0.002) | - | changed: bug in the rule book | PB |
| INV-summary | objective J = sum of its terms (within the reporting precision: J 1e-3, terms 1e-4); J_final <= J_greedy; monotone best-J trace; templates list complete; J consistent | consistent | - | inconsistent | PB, DESIGN 3.4-3.8 |
| ISSUES | `issue_map` of every placed part in its final R (INFO: share per problem); consistency with `hp_penalty` | coloured faces (share >= 0.002) imply the term > 0; stair, tiger, top (and thinwall with HP first) > 0 imply coloured faces | - | the two disagree: bug in the rule book | PB, packbox_rules.ISSUES |

### L1 explicit part requirements

| id | measured | PASS | WARN | AMBIG / INFO | sources |
|---|---|---|---|---|---|
| U-FACE | every face role region (`face_role_regions`) in the final R: wrong-facing share and stepping band | region faces the right way, outside the band | otherwise | AMBIG K4 (embossed text), K22 (groove + sealing face), K26 (thin cosmetic panel) | HP56 p7-8, HP56 p10, SH 5.2.1, SH 5.4, SH 12 |
| U-HOLES | hole axes of parts with "holes critical" | <= 10 deg from vertical | otherwise | INFO no holes detected | HP56 p11, SH 5.2.4, SH 5.4 |
| U-LOAD | load axis out of the XY plane | <= 10 deg | otherwise | - | SH 5.1.1, SH 2.2.1, SH 5.4 |
| U-CRIT | XY centre distance (0 = centre, 1 = wall) and bottom height of critical parts | <= 0.35 or better than the others, and lowest quarter, within 5 mm of the floor clearance or lower than the others (no other part: the absolute limits only) | otherwise | - | HP56 p11-12 |
| U-GROUP | grouped families: same up direction, one cluster of neighbours; scattered: spread (INFO) | both | otherwise | - | USER 2026-10-17, HP56 p11 / p17, SH 5.5 |

### L2 / L3 orientation (per template and up direction)

| id | measured on the final R (`hp_penalty` term) | PASS when | AMBIG | sources |
|---|---|---|---|---|
| ORI-optimal | penalty with O-XSEC vs. the best allowed candidate that fits the box (`orientation_penalties`, two-stage) | regret <= quality tolerance 3 (1 - q)^2 + 0.08 (+0.03); FAIL otherwise (note: whether the engine skipped O-XSEC); FAIL when the engine's stored penalty of the orientation index matches neither the exact O-XSEC nor the one the engine used; INFO 'estimated O-XSEC' when it ranked by orientation_penalties' estimate | - | PB, DESIGN 2 |
| AMB | candidates within 0.03 (2 %) of the best with up axes > 25 deg apart and different terms | one clear optimum | AMBIG: tie, the terms pulling apart and a conflict listed by two of their rules; INFO 'rule-book tie' otherwise | CONFLICTS |
| O-STAIR | stair (shallow up x1, down x0.3, 0-1 deg x2) | <= 5 % | - (K12 noted for flat panels) | HP56 p7, p24, SH 5.1.2, 5.2.4 |
| O-CAPIL | top (near-horizontal up-facing area) | <= 10 % | - | HP56 p28, SH 5.2.2, 10.4 |
| O-LAST | last (planar up faces in the top 3 mm) | <= 8 % | - | HP56 p7, p10, p18, p28, p33, SH 5.2.2 / 5.2.5 / 10.5 |
| O-FIRST | first (planar down faces in the bottom 3 mm) | <= 8 % | K3 when no candidate has both a small start and no overhang | HP56 p28-29, SH 5.2.5 |
| O-XSEC | xsec (part's own area profile) | <= 0.05 | - | SH 5.1.4, 8.3.3 / 8.3.4, HP56 p13 |
| O-BLEED | bleed (flat overhang above the base) | <= 5 % | (K3, see O-FIRST) | HP56 p26 |
| O-HEIGHT | height / length | <= lowest candidate + 0.05 | - | HP56 p18-20, SH 5.3 |
| O-WARP | tilt of the thin axis of flat & thin parts | flat (<= 3 deg); small parts also sideways along Y; shop first + flat panel: 3-5 deg | K1 (HP flat vs. SH 3-5 deg) for flat panels, K17 (small thin parts with thin walls) | HP56 p11, p14-17, SH 2.1.1, 5.1.3, 5.4, 11 |
| O-LONG | long axis of thin & long parts; for strips (middle >= 1.5 x thin) the middle / thin axis | long axis horizontal (>= 80 deg) in both modes; HP first a strip on its edge when <= big_part_mm, flat when bigger (<= 10 deg) | INFO K2 'resolved by rule priority' for strips (other variant met or not); INFO K20 for shafts | HP56 p13, p18, SH 5.4, HP17 |
| O-LONGY | share of the long axis along X (every copy) | <= sin 15 deg | - | HP56 p14 |
| O-HOLES | every cylinder / hole cluster axis | <= 10 deg from vertical | (K18 noted) | HP56 p11, p16, SH 5.2.4, 5.4 |
| O-SMALL | area-weighted height of thin regions from the part centre | <= 0 (pointing down) | - | HP56 p7, p10-11, p33 |
| O-THINWALL | thin-wall area within 15 deg of vertical / within 15 deg of horizontal (as issue_map colours them) | HP first: <= 25 % vertical; shop first: >= 75 % horizontal (K9 resolution) | INFO K9 when the other variant disagrees | HP56 p32, p34, SH 3.3, 10.6 |
| O-RIBS | normal of the big flat face of ribbed parts | z >= 0.87 (face up, ribs down) | - | HP56 p14 |
| O-HOLLOW | horizontal area of parts with an enclosed cavity | <= 5 % | - | HP56 p35-36 |
| O-DENSE | angle of the closest box axis to vertical | >= 20 deg | - | HP56 p15, SH 10.3 |
| O-DIAG | deviation of big planar faces from diag_min-diag_max | <= 0.10 | - | SH 5.2.5, 5.4, 10.4, HP56 p8 |
| O-TIGER | PA12S / PA12W: surface facing +-Y (every copy) | <= 5 % | - | HP56 p31 |
| O-MATSURF | PA12W: horizontal down-facing area; PA12FR: horizontal top area | <= 2 % / <= 10 % | - | HP56 p30 |

### Placement and build (L2-L5)

| id | measured | PASS | WARN | FAIL / AMBIG / INFO | sources |
|---|---|---|---|---|---|
| P-CENTER | XY centre distance of parts that want the centre (critical, warpage-prone, dense - not in PA12FR -, thin-walled, tall in Balanced) | <= 0.35 or not worse than the others + 0.05 | otherwise (INFO at quality 0) | INFO list of parts without a centre class | HP56 p7-34, SH 3.3, 10.2 |
| P-EDGE | parts in the band wall_xy .. 15 mm | none | a critical or dense part in the band, or any part in PA12S (lava, HP56 p39) | INFO other parts (soft cost, K15) | HP56 p12, p18, p28, p39 |
| P-LOW | bottom height of warpage-prone, critical and accuracy parts (fraction of the build height) | lowest quarter or lower than the others | otherwise | INFO other parts | HP56 p11, p14, p17-18 |
| P-HOMOG | fused volume per 4 x 3 XY cell (solid voxels of the placed meshes): coefficient of variation | INFO | CV > 0.75 with >= 6 parts | - | HP56 p5-6, p9, SH 10.1 |
| P-JUMPS | fused-area profile per 1 mm from the meshes: rel. change per 1 mm and per 5 mm, near-zero gaps (> 5 mm under 2 % of the mean) | <= 0.40 (0.50 Fast) / 1 mm, <= 0.25 / 5 mm, no gap | violations (K24); INFO the start / end taper | - | HP56 p6, SH 5.1.4, 8.3.2-8.3.4 |
| JUMPS | engine `jumps` (its interior figures `*_interior` / `ok_interior` when reported; older engines' figures include the onset / end) vs. the audit's profile; engine limits; cross-section optimizer before / after | consistent; largest violation not raised | - | FAIL: engine reports ok but the meshes violate by > 0.10; wrong limit; the optimizer raised the largest violation. INFO: key missing | SH 5.1.4, 8.3, DESIGN 3.6 |
| GROUP | grouped families: up direction spread, long warpage-prone parts along Y, neighbour clusters, bottoms span, engine `groups` | <= 2 deg; along Y; one cluster; span <= 2 zstagger + 2 mm | otherwise | INFO engine values / key missing | USER, HP56 p11 / p17, SH 5.5 |
| P-ZSTAGGER | bottom-height difference of XY-neighbouring grouped copies | >= zstagger_mm - 0.5 | otherwise | INFO off / no neighbours / scattered | SH 5.5, 6.3, 11, HP56 p17 |
| P-NOARRAY | copies whose centre x or y lies within 3 mm of another's; stacked copies offset in XY | none (grouped) | aligned grouped copies; dense scattered rows of >= 3 | INFO scattered | HP56 p9, p15, p17 |
| P-FLOOR / FLOOR | scarcity report (s, sc = clip((s - 0.4) / 0.4), floor weight, allowance); drop test: can a part move down (its bounding box fits lower, exact FCL check); unplaced parts whose box fits in free space | scarcity consistent; scarce build without a droppable part; unplaced parts that do not fit | droppable part in a scarce build when only possible (not definite) | FAIL: scarcity numbers inconsistent, definite drop in a scarce build, an unplaced part that fits; INFO relaxed builds (taller allowed) and missing key | USER 2026-10-17, SH 6.3, HP56 p15 / p19 |
| B-DENSITY | part volume / (X Y used height); summary density; fused area per layer in the middle 60 % | INFO | > 20 % with dense parts | AMBIG K5: inside one source's band only; FAIL summary off by > 5 % | HP56 p5 / p15 / p19, SH 6.1, 8.3.2 |
| B-COOLING | advice text vs. the parts: CONFLICT for mechanical + warpage-prone, +50 % cooling, fast cooling, natural cooling, Extract | advice present | advice missing | FAIL: no CONFLICT for mechanical + warpage-prone | HP56 p9, p15, p17, p19-20, p43 |
| B-PROFILE | advice for dense PA12, tall parts in Balanced, thin walls, mechanical + accurate parts | advice present | missing | INFO nothing profile-specific | HP56 p14-16, p33-34, SH 7 |
| B-CAGE | small parts (< cage_volume) inside a cage (measured bounds); cages; fragile parts | every small copy caged | cage switched off | FAIL a small copy outside the cage; INFO cages, fragile parts | HP56 p37, PB |
| B-ENV | not measurable from a layout | - | - | INFO (report checklist) | HP56 p4, p33-35, SH 3 |

### Testbench checks

| id | measured | PASS | FAIL / WARN / INFO | sources |
|---|---|---|---|---|
| PARTS | `analyze` of every test part and format: classes, holes, cavities, watertight, thin share | equal / within the expected range | FAIL with the diagnosis | PB, UNDEFINED_TERMS |
| ISSUE-MAP | `issue_map` of the ISSUE_CASES: expected problems coloured, unexpected ones not; consistency with `hp_penalty` as ISSUES | all | FAIL | PB, packbox_rules.ISSUES |
| REGION | `seed_face` + `segment_region` from the picked point: area, largest angle to the seed normal, share of the part (fillet box: top + fillet bands to 70 deg; chamfer box and pocket: exactly the planar face; sphere: the 70 deg cap; filleted cylinder: disc + torus band) | area in range, angle <= drift + 1 deg, < 60 % of the part | FAIL | USER req. 4, HP56 p7-8 |
| TRAP | parts placed and height in the trap job | all placed, every L0 check PASS | FAIL: the optimizer misses the known layout; INFO skipped (no optimizer, greedy result shown) | USER req. 3, DESIGN 3.5 |
| ROBUST | load of each robustness file (templates, watertight); oversize part unplaced | as expected | FAIL wrong result; WARN load refused with a message | PB |
| LOAD | your folders' files load (watertight) | loads | WARN open mesh; ERROR load failed | PB |
| CRASH | the packing job | no exception (packing and audit time in the value) | ERROR with the traceback | PB |
| API | endpoint status and content (glTF magic, JSON keys, job finishes) | 200 and the content | FAIL wrong answer or 404 / 501 (INFO with --lenient) | DESIGN 4.1 |

## Files

* `packbox_audit.py` - `audit(summary, placed, unplaced, templates, settings)` -> rows; `issue_consistency(t, R,
  prio)`; also used by the PDF report (`packbox_report`).
* `packbox_testparts.py` - parametric test parts (`make`, `all_parts`, `random_parts`, `robust_parts`,
  `region_parts`, `issue_parts`), their expected analysis and `verify`.
* `testbench.py` - jobs, profiles and the report.
