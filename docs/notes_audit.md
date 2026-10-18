# Workstream AUDIT - notes for the owner / integrator

## Progress log (newest first)

* run 4 (v4-audit, 2026-10-17) - rule book 4.0 (HP documents and HP partners only)
  * removed: the shop rule priority, O-DIAG, P-ZSTAGGER and the Z-stagger checks, the v3 TPU gap (C-GAP / INV-gap /
    C-DENSEGAP are the same for every material, K31), the face role 'groove' (an unknown role gives an INFO row), the
    retired conflicts K9 / K12 / K22 / K26 / K28 / K29 (an engine report naming one is a FAIL)
  * ORI-lock (new invariant): the orientation lock - every copy's engine penalty <= `t.pen_lock` unless the part is in
    `summary["relaxed_orientation"]` (relaxed: WARN; not relaxed or relax_orientation off: FAIL), `pen_lock` >= the
    best kept penalty + `orient_tol(q)` (0.05 + 1.5 max(0, 1 - 2q)^2), R = orients[orient_index]; then the owner's
    question "did you really avoid stair-stepping?": the O-STAIR share of the chosen orientation vs. the engine's best
    orientation (and the least any candidate allows) per part, and area-weighted over the build
  * ORI-optimal: the v4 tolerance (orient_tol); a relaxed part may be up to the relaxed search's 0.9 above (WARN)
  * P-JUMPS: own profile from the meshes at the slice centres (a slice mean turned the bottoms / tops of parts inside
    the first / last slice into interior jumps - found on a box-shaped profile), `profile_jumps` with the reference
    area of the engine (`area_ref_cm2`) and `knapsack_core.REL_FLOOR` (0.25 until the engine defines it; the
    coordinator's v4 change sets 1.0): rows interior / peaks / onset / finish / gaps against the settings' limits
    (jump_1mm +0.10 Fast, jump_5mm, peak_x; start / finish 1x, 3 mm)
  * JUMPS: the engine's limits = the settings, area_ref in jumps = scarcity = requested volume / H_min of the pre-pack,
    figures vs. the audit's, `ok` vs. its own violations, known violation kinds, the cross-section pass raises neither
    the largest interior violation nor the peak
  * U-GROUP: one row each for orientation (<= 2 deg), neighbourhood (one cluster), level (bottoms within LEVEL_TOL
    1 mm; further levels only when needed - every copy above the base level is tried on the base level with its
    bounding box and every gap -, a similar number per level); GROUP: the engine's levels_mm / per_level / aligned vs.
    the layout; P-NOARRAY on bounding-box centres (as the engine), copies straight above each other
  * B-DENSITY: as SmartStream measures it (HPSS): every printed solid over the build volume up to the highest part;
    HP56 bands only (8-12 %, dense / mechanical 8-10 %, WARN above 20 %); the per-layer row without a band
  * INV-summary: v4 keys (rule_priority hp, zstagger_mm 0, stagger None, relaxed_orientation names parts of the job
    and is empty with relax_orientation off); floor mode 'always': J_final <= J_greedy is judged before the settle
    pass, the settle pass's rise is an INFO row
  * FLOOR: unplaced parts are tried in every orientation within the lock's tolerance, or the relaxed searches' 0.9
    with relax_orientation
  * testbench 4: no rule-priority dimension; scenarios group_plane, group_levels, thermal_ends, jump_limits,
    orient_lock (+ U-LOAD, never exercised before), orient_relax, orient_norelax; tpu without the v3 TPU gap; the
    report counts per rule the isolated / holistic jobs that judged it and lists the rule ids never judged; the
    quick profile judges every rule id
  * test parts: issue cases emboss_up / emboss_down (K4 resolved face down) and plate_tpu; the shop case is gone
* earlier runs (v3): point-in-solid test, 3 mm gap floor, J within the reporting precision, U-CRIT absolute limits,
  AMB only for conflicts that span the rules pulling apart, engine penalties like with like (ORI-optimal), interior
  jump figures, issue-map consistency, test parts and testbench 3 (see git history)

## Findings in files the audit does not own (v4 engine, 7d2a8e3)

| where | finding | reproduction | proposed fix | status at v4 e2a1d71 |
|---|---|---|---|---|
| knapsack_core.py `pack` relaxed search | the relaxed search misses an orientation that makes a copy fit: 7 of 9 plates placed (standing), an eighth fits lying flat on top (FLOOR FAIL: its bounding box is free at z 73 mm with every gap) | `python testbench.py --profile quick --jobs holistic` (orient_relax: 9 plates 80 x 60 x 4, box 90 x 110 x 87, quality 0.8); time budgets: seen in 2 of 4 runs | in the relaxed step, place the left-over copies into the finished layout with the relaxed orientations (greedy fill on top of the locked copies) before searching again | addressed in 8c6446e (leftover copies are tried in the rejected orientations) |
| knapsack_core.py `pack` relaxed search | the relaxed result is kept although it places no more copies: all 7 placed plates move from the locked orientation (standing) to a relaxed one (flat, stacked), still 2 unplaced (J 3097 -> 2895: the height / thermal terms outweigh RELAX_J = 10 per unit above the lock); "a relaxed orientation only where it makes a copy fit" does not hold (ORI-lock WARN 0 of 7 within the lock, ORI-optimal WARN) | the same job, the other 2 of 4 runs | keep the relaxed layout only when it places more copies (compare the unplaced count first), or relax only the copies that did not fit | partly: since 8c6446e kept only when it places more copies; every copy still moves (v4 review AUDIT_DOCS-4) - open |
| knapsack_core.py placement of grouped families | 12 grouped pins blocks in 150 x 110 x 80: 5 base levels (5.1 / 7.0 / 10.0 / 28.0 / 33.0 mm) with [4, 1, 1, 1, 5] copies - not a similar number per level (HP56 p17), three of the levels are copies nested 2-5 mm above the base | holistic group_levels (U-GROUP level WARN) | snap the bottoms of a family to its levels (one plane per level) and fill a level before opening the next; or a stronger balance term | addressed in 8c6446e (level snap for grouped families) |
| knapsack_core.py placement of grouped families | in a roomy box one copy of a grouped family lands away from the others (6 plates, 300 x 220 x 220: five at x 22-78 mm, one at x 211 mm; U-GROUP neighbourhood WARN, 2 clusters); seen once, not in every run | 6 grouped plates + 2 brackets + debossed relief + cone, fast orientation search, optimizer 3 s | a hard neighbourhood for the last copies of a family while space is left next to it | not re-checked |
| knapsack_core.py `settle_pass` (floor mode always) | lowers parts without the thermal terms and doubles J (TPU job: 76.9 -> 151.8, 3 parts lowered 8.9 mm in total): the start of the build becomes big (onset 2.6x) | holistic tpu (floor mode always) | keep a settle move only if it does not raise the onset / peak terms, or judge it with J | addressed in 8c6446e (thermal guard in the settle pass) |
| knapsack_core.py greedy placement with unplaced copies | the budgets do not bound the run time: 9 plates in 100 x 115 x 85 took 101 s (FFT placement 60 s, 365 FFTs) with optimizer 3 s, compaction and cross-section 2 s | the orient_relax job in a 100 x 115 x 85 box | stop trying a copy's orientations once the previous copy of the same part did not fit in them | addressed in 8c6446e (no repeated search for a part whose copy did not fit) |
| knapsack_core.py `objective` docstring, `pack` log line | "group: U-GROUP, P-ZSTAGGER, P-NOARRAY"; the log says "rules hp first" | - | drop P-ZSTAGGER and the rule-priority text | fixed in v4 |
| knapsack.py `--material` help | the TPU help text states the v3 TPU gap (shop-handbook reference removed in v4) (v4: the normal gap) | `python knapsack.py -h` | "TPU (not covered by HP56)" | fixed in v4 ('TPU is not covered by HP56') |
| web/app.js:355, :396 | TPU hint cites K29 and the v3 TPU gap (shop-handbook reference removed in v4); the grouping hint promises a Z-stagger (P-ZSTAGGER) | - | v4 texts: TPU uses the normal gap (K31); grouped copies on one plane, a further level only when needed (U-GROUP) | fixed in v4 |
| knapsack_core.py `jump_terms` | REL_FLOOR is still 0.25 inline at 7d2a8e3; the audit and the report read `knapsack_core.REL_FLOOR` (fallback 0.25) | - | define the module constant REL_FLOOR = 1.0 (coordinator's change) | fixed in v4 (REL_FLOOR = 1.0) |

issue_map vs. hp_penalty: consistent on every test case (17 cases x 2 formats) and on every placed part of the test
jobs.

## Interpretations

* "Similar number per level" (HP56 p17 gives no number): max - min <= max(1, 25 % of the largest level).
* "A further level only when needed": a copy above the base level counts as misplaced when its bounding box fits at
  the base level's height somewhere in free space with every gap (grid search, conservative: the real part fits
  there too). The engine treats the level as a cost (a level beyond the needed ones is a requirement unit of 500 in J,
  J1 = knapsack_core.L1_UNIT level, above every soft term), so this is a WARN.
* Stair-stepping slack: a chosen orientation may step 1 % of the surface more than the best one before it is a WARN
  (the O-STAIR term is rounded to 1e-3).
* The audit's profile samples each part's own area profile at the slice centres of the build (as the rule book's
  profile is defined); its positions come from R and t, not from the engine's profile.
* Testbench run times are time budgets per stage: on a loaded machine the layouts differ from run to run.

## Self-test results (2026-10-17, v4 engine 7d2a8e3)

* `python knapsack_testparts.py`: 328 checks, 0 not PASS (classes, issue map 17 cases x STEP / STL, face regions).
* `python testbench.py --profile quick --random 4 --no-files --box 300 220 220` (247 s, 18 packing jobs): 2360
  checks, FAIL 0, ERROR 0, WARN 158, AMBIG 1, PASS 1204, INFO 997; exit code 0; 51 of 51 rule ids judged (37 in
  isolated, 51 in holistic jobs).
  * WARN worth a look (engine, table above): U-GROUP level group_levels ([4, 1, 1, 1, 5] copies on 5 levels);
    ORI-lock / ORI-optimal orient_relax (every placed plate relaxed, no copy more placed); P-NOARRAY group_plane /
    group_levels (copies on a common x / y line); P-JUMPS 45 rows over the quick jobs (interior jumps with the 0.25
    floor, onset of builds starting with flat parts)
  * AMBIG: K1 for a random flat panel (flat vs. tilted against capillarity, the goal mix decides)
  * an earlier run of the same command (before the quick profile got pa12w, flat_parallel, orient_lock): FAIL 1 -
    FLOOR orient_relax, the unplaced plate that fits flat on top (table above); never judged then: C-PARALLEL,
    U-LOAD, O-TIGER (now covered)
* `knapsack.py --job example_job.json` with short budgets (docs/sample_report.pdf): at 7d2a8e3, before the strict
  orientation lock, 16 / 16 placed only after the relaxed search at 0.9 for all four parts, build height 278 mm.
  Regenerated with the strict lock and the tiered J (v4f-docs, 2026-10-18): 13 / 16 placed (F_upper 1 of 4; the
  relaxed steps get 3 s each at these budgets and fit no further copy), build height 258 mm, J 3075.8 (J0 3000,
  J1 0, Js 75.8). With the default run time Normal the strict lock places 15 / 16 (seeds 0 / 1 / 2).
