# ENGINE workstream notes (packbox_core.py, packbox_optimizer.py, packbox.py)

## Progress log
* done (run 1, untested WIP): 3.1 settings, 3.2 grouping terms + stagger pass + `groups`, 3.3 scarcity pre-pack,
  3.4 objective J, 3.5 optimizer (parallel tempering, coarse decoder, prefix cache, best-K, full re-decode),
  3.6 cross-section objective = jump cost, 3.7 placement terms, 3.8 frames, 3.10 OBJECTIVE_DOC.
* done (run 2): 3.9 CLI flags incl. `--report-pdf` (lazy import of packbox_report).
* done (run 2): smoke test of the WIP code - job_rules.json runs end to end (11/11, gaps exact, J 1612 -> 579, 62 s).
* done (run 2): decoder grids (optimizer chains, scarcity pre-pack) use expected instead of conservative gaps
  (`Packer.approx`): with 2 extra coarse voxels between parts the decoder could not fit example_job (coarse J 2268 =
  2 unplaced vs. 16/16 at full resolution), so the optimizer never beat greedy on scarce jobs.
* in progress (run 2): self-tests (a)-(e).

## Notes for the integrator
* The jumps term dominates J on most builds (job_rules: 471 of 579; example_job: 110 of 221): every part bottom
  and top is a 1 mm and five 5 mm violations (rel = 1 against an empty layer), so a flat plate costs ~6 x 20 = 120.
  That follows the DESIGN 3.4 formula and weight 20; if the owner wants the height to weigh more, lower
  `OBJ_W["jumps"]` (packbox_core) - OBJECTIVE_DOC follows automatically.
