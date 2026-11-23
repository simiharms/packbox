# ENGINE workstream notes (knapsack_core.py, knapsack_optimizer.py, knapsack.py)

*v3 history.* These notes describe the engine of knapsack 3. v4 changed several of the things below: the automatic
budgets (`knapsack_core.AUTO_BUDGET`, README "Performance"), no TPU-specific gap, no Z-stagger pass, grouped
copies on one plane, the orientation lock with relaxed searches and the thermal placement term. For v4 see
`NOTES.md` ("What v4 changed") and `docs/notes_audit.md`.

## Progress log
* done (run 1, untested WIP): 3.1 settings, 3.2 grouping terms + stagger pass + `groups`, 3.3 scarcity pre-pack,
  3.4 objective J, 3.5 optimizer (parallel tempering, coarse decoder, prefix cache, best-K, full re-decode),
  3.6 cross-section objective = jump cost, 3.7 placement terms, 3.8 frames, 3.10 OBJECTIVE_DOC.
* done (run 2): 3.9 CLI flags incl. `--report-pdf` (lazy import of knapsack_report; a missing module prints a message).
* done (run 2): the WIP code runs end to end; fixes:
  - decoder grids (optimizer chains, scarcity pre-pack) imitate the exact packer's expected gap (`Packer.approx`):
    with their own conservative dilation (2 extra coarse voxels) the decoder could not fit example_job (coarse
    J 2268 = 2 unplaced vs. 16/16 at full resolution); with r = 0 it was too optimistic (coarse 223 -> full 354);
  - best-K keeps solutions with distinct J only (equal J = same layout, wasted full-resolution decodes);
  - relaxed builds: above H_cap = compact height + allowance (DESIGN 3.3) growing the build costs as much as in a
    scarce build (greedy raise term and J height term) - before, a 9-part job in a 250 mm box grew a 184 mm tower;
  - 'place' frames carry `best` {J: null, height_mm, placed}; the progress estimate includes the optimizer budget.
* done (run 2): self-tests (a)-(d), see below. in progress: (e) timing of example_job.json with default settings.
* next: nothing open in the contract; see "open points".

## Self-tests (run 2, machine shared with 3 other agents, load average 3-4 on 4 cores)
Jobs in the scratchpad (`dbg/*.json`), run through `knapsack_core.pack` with frames on; "slack" = smallest
(FCL distance - required gap) over all part pairs.
* (a) test/job_rules.json, `--optimizer-time 30`, 2 workers: 11/11 (greedy 10/11), slack +3.5 mm, inside the box,
  J greedy 1611.7 -> optimizer 637.3 -> final 579.1, 62 s wall (< 90 s).
  example_job.json, `--optimizer-time 30`, 2 workers: 16/16, slack +3.1 mm, J 249.0 -> optimizer 248.5 -> final
  226.6, 226 s wall (greedy 111 s of it under contention).
* (b) trap: box 300 x 250 x 52, two plate_150x100x3 + 10 bracket_holes, quality 0.3, floor always: greedy lays the
  plates flat and fits 9/12 (J 3250.6); the optimizer stacks the plates (same XY, z 7 / 19) and fits 12/12 at 44 mm
  (J 262.2), 548 evaluations in 17 rounds of 40 s. With a 75 mm box (all fit) J 244.3 -> 195.1.
* (c) scarcity: 3 parts in 380 x 284 x 380: s 0.17, sc 0.00, floor weight 0.30, allowance 15 mm; the parts are
  staggered in Z (build 95 mm, compact 61 mm). 10 block_60 in 200 x 200 x 150: s 1.0 (8 left out), sc 1.00.
* (d) 6 grouped bracket_holes + 3 tubes: same orientation (Z spins 0 / 180), Z-stagger met (shop-handbook reference removed in v4), 0 stagger
  violations, 0 aligned centres, J 150.2 -> 99.2.

## Notes for the integrator
* The jumps term dominates J on most builds (job_rules: 471 of 579; example_job: 114 of 227): every part bottom
  and top is a 1 mm and five 5 mm violations (rel = 1 against an empty layer), so a flat plate costs ~6 x 20 = 120.
  That follows the DESIGN 3.4 formula and weight 20. It also makes the optimizer trade height for a smoother
  profile in relaxed builds (trap job in a 150 mm box: J 244 -> 142 but 57 -> 89 mm). If the owner wants the height to
  weigh more, lower `OBJ_W["jumps"]` (knapsack_core) - OBJECTIVE_DOC follows automatically.
* Deviation from the 3.4 formula: the height term has a second part above H_cap (see progress log). DESIGN 3.3 says
  the allowance is used by the objective but 3.4 does not say how; this is my reading.
* The exact packer keeps ~8-10 mm between parts for a 5 mm gap (dilation ceil((gap + 0.75 pitch) / pitch) voxels,
  v2 behaviour; the nearest distances in the logs are 8-10 mm). A smaller radius with the FCL check as the guarantee
  would pack denser but needs more verifications per part - not changed (risk), worth a separate test. (Done in v6:
  `packer_spacing`, see NOTES.md "Known limits" and README "How it works".)
* Compaction overshoots its budget by up to ~40 % (one ruin & recreate move re-places several parts at full
  resolution; job_rules: 10 s budget, 12-14 s).
* The optimizer's round time is ~0.3-0.5 s per decode per process (2x pitch, forced orientations, 1-4 FFT pairs per
  copy); short budgets (30 s) give only 3-5 rounds on example_job, so most of its gain there comes from compaction
  and the cross-section stage. The v3 auto budget was clip(greedy time, 20, 180) s (v4: `AUTO_BUDGET`).

## Review fixes (branch v3-fix-engine)
Self-tests on the shared 4-core machine, small jobs and short budgets (scripts in the fix scratchpad).
* ENGINE-1 (crash with >= 65 copies): the prefix cache keeps every stride-th state only; a change before the first
  kept one now decodes from scratch. 70 spheres D20 in 200 x 200 x 150 (pitch 2, optimizer 20 s): before ValueError
  out of pack (exit 1); after 70/70, J greedy 209.5 -> optimizer 203.5 -> final 167.9.
* ENGINE-5: pack() keeps the exact-checked greedy layout when the optimizer raises (summary.optimizer: method
  'none', error). Inside optimize a failed or dead worker drops its chains and the search goes on; an error in the
  search stops it and the best layouts found so far are still decoded. Injected faults: optimize raises -> greedy kept;
  Chain.step raises after 30 steps -> J 298.3 -> 257.6 from the layouts found so far; worker killed in round 2 -> its
  chain dropped, 32 rounds with the other one.
* ENGINE-2 / TRAP-1: placement-policy gene per copy (knapsack_core.PLACE_POLICIES: pull / band multiplier 1, 0 or 0.4,
  or an anchor corner of the free floor; ANCHOR_W 0.5). J still charges the full centre / band cost. Moves that give
  the same solution key are not decoded. trap_centre (two critical 60 x 60 x 30 blocks, 153 x 83 x 57, optimizer 6 s):
  before 1/2 placed, J 1205.2 (1034 evaluations, one distinct layout); after 2/2 placed (x 10.2 and 81.6), optimizer
  J 203.0, found 0.2 s into the search. Stacked plates (self-test b, 300 x 250 x 52, walls 5/3/3, 20 s): before
  greedy 9/12 J 3250.6 -> 12/12 J 262.4; after 9/12 J 3249.4 -> 12/12 J 261.1 (plates stacked, z 4 / 16).
* ENGINE-3 / JUMPS-1: jump_terms reports interior windows (worst_in, max1_in, max5_in) and the taper windows that
  reach into the empty powder (worst_end) apart. The cross-section guard rejects a move that raises either. Cage job
  (4 small cubes + 1 plate): old guard 1 move, interior worst 0.508 -> 0.570; new guard 0 moves. 8-part mix: 0.322 ->
  0.142 either way. summary.jumps: taper runs have kind 'taper' (+ window), new max_rel_1mm_interior /
  max_rel_5mm_interior, ok on the interior and the gaps, z_mm inside the build.
* ENGINE-4: Packer._real_xsec gives every candidate that can pass the quality filter its real O-XSEC (fast penalty
  order, lower bound pruning, cache per z row). trap_centre kept penalty 1.689 -> 1.528 (= rule book); thinwall_box
  85 of 121 kept penalties differed, now 0. Cost (10 parts, orient normal): orientations 0.7 -> 1.3 s, greedy 4.2 ->
  4.7 s, because more candidates pass the filter with their real (lower) cross-section term.
* ENGINE-7 / TRACE-1: optimizer.trace is full-resolution J only (greedy, then each better candidate of the finish),
  so it never rises; optimizer.trace_coarse is the coarse decoder's best J per round, starting with the greedy
  solution on the coarse grid. Stage J of the compaction is objective() to 3 decimals.
* ENGINE-6: exact determinism per seed with a time budget is not possible (the rounds depend on speed and load).
  Settings.optimizer_evals / --optimizer-evals > 0 stops the search after that many evaluations (whole rounds) and
  decodes every best candidate: 8 parts, 120 evaluations, seed 3 -> the same layout with 1 process, 1 process next to
  a busy core and 2 processes. The wall clock is then only a safety cap (5 x the budget, stopped_by 'time cap'). A
  time-budget run replays with optimizer_evals = its optimizer.evaluations (8 s run, 74 evaluations: same layout).
  summary.optimizer has seed, stopped_by and evaluations_budget. Compaction and the cross-section pass stay
  time-bounded: the whole build is reproducible when their stopped_by is 'converged'. (v6: the cross-section pass
  runs twice, with J per move and along its path; with an evaluation budget each run has a budget of its own, and
  the summary's stopped_by is 'time' when either run was cut or the second could not start - runs_stopped_by has
  both.)
* ENGINE-8: worker start-up bounded by the search time (a late worker is dropped), the search leaves the expected
  full decode (greedy time without the orientation ranking, at most half the budget) for the finish, no round starts
  that would end after the search time, the greedy solution is not decoded again, later candidates are skipped once
  the budget is spent. 2 processes, 3 s budget: 9.9 s (review) -> 2.9 s. 70 spheres, 20 s: 16.9 s.
* ENGINE-9: the scarcity pre-pack places without quality terms (orientations still pass the job's quality filter).
  trap_centre: s 1.00 / sc 1.00 (one part left out) -> s 0.74 / sc 0.85, floor weight 5.11, allowance 1 mm.
* RULES-4: GAP_MIN 3 mm for the build gap and the cage gap (Settings.from_dict) and every part gap
  (Packer.part_gap); pack() logs each clamp. The v3 TPU gap (shop-handbook reference removed in v4) and the dense gap stay on top.
* ENGINE-10: exit code 3 when --report-pdf was asked for but not written; help defaults come from Settings.
* REPORT-3 (engine side): cross_section.after / metrics_after are refreshed after the stagger pass (after_stagger);
  2 stagger moves: difference to the final profile 0.0 cm2.
* testbench --profile quick --jobs trap,holistic: TRAP, JUMPS 'never raised', ORI-optimal (trap) and the trace
  checks pass now. Left: 'J = sum of terms' (AUDIT-3, audit tolerance) and FLOOR in holistic_tpu_shop: floor mode
  'always' still gets the scarcity allowance (DESIGN 3.3 ties it to sc only), the cross-section pass used it and a
  top part could sit 12.7 mm lower - needs an owner decision (allowance 0 with 'always'?).
