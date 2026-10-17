# ENGINE workstream notes (packbox_core.py, packbox_optimizer.py, packbox.py)

## Progress log
* done (run 1, untested WIP): 3.1 settings, 3.2 grouping terms + stagger pass + `groups`, 3.3 scarcity pre-pack,
  3.4 objective J, 3.5 optimizer (parallel tempering, coarse decoder, prefix cache, best-K, full re-decode),
  3.6 cross-section objective = jump cost, 3.7 placement terms, 3.8 frames, 3.10 OBJECTIVE_DOC.
* done (run 2): 3.9 CLI flags incl. `--report-pdf` (lazy import of packbox_report; a missing module prints a message).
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
Jobs in the scratchpad (`dbg/*.json`), run through `packbox_core.pack` with frames on; "slack" = smallest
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
* (d) 6 grouped bracket_holes + 3 tubes: same orientation (Z spins 0 / 180), min neighbour dz 5.0 mm >= zstagger
  5 mm, 0 stagger violations, 0 aligned centres, J 150.2 -> 99.2.

## Notes for the integrator
* The jumps term dominates J on most builds (job_rules: 471 of 579; example_job: 114 of 227): every part bottom
  and top is a 1 mm and five 5 mm violations (rel = 1 against an empty layer), so a flat plate costs ~6 x 20 = 120.
  That follows the DESIGN 3.4 formula and weight 20. It also makes the optimizer trade height for a smoother
  profile in relaxed builds (trap job in a 150 mm box: J 244 -> 142 but 57 -> 89 mm). If the owner wants the height to
  weigh more, lower `OBJ_W["jumps"]` (packbox_core) - OBJECTIVE_DOC follows automatically.
* Deviation from the 3.4 formula: the height term has a second part above H_cap (see progress log). DESIGN 3.3 says
  the allowance is used by the objective but 3.4 does not say how; this is my reading.
* The exact packer keeps ~8-10 mm between parts for a 5 mm gap (dilation ceil((gap + 0.75 pitch) / pitch) voxels,
  v2 behaviour; the nearest distances in the logs are 8-10 mm). A smaller radius with the FCL check as the guarantee
  would pack denser but needs more verifications per part - not changed (risk), worth a separate test.
* Compaction overshoots its budget by up to ~40 % (one ruin & recreate move re-places several parts at full
  resolution; job_rules: 10 s budget, 12-14 s).
* The optimizer's round time is ~0.3-0.5 s per decode per process (2x pitch, forced orientations, 1-4 FFT pairs per
  copy); short budgets (30 s) give only 3-5 rounds on example_job, so most of its gain there comes from compaction
  and the cross-section stage. The auto budget is clip(greedy time, 20, 180) s.
