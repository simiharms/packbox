# ENGINE workstream notes (packbox_core.py, packbox_optimizer.py, packbox.py)

## Progress log
* done (run 1, untested WIP): 3.1 settings, 3.2 grouping terms + stagger pass + `groups`, 3.3 scarcity pre-pack,
  3.4 objective J, 3.5 optimizer (parallel tempering, coarse decoder, prefix cache, best-K, full re-decode),
  3.6 cross-section objective = jump cost, 3.7 placement terms, 3.8 frames, 3.10 OBJECTIVE_DOC.
* done (run 2): 3.9 CLI flags incl. `--report-pdf` (lazy import of packbox_report).
* in progress (run 2): smoke tests of the WIP code, self-tests (a)-(e).
* next: notes for the integrator below.

## Notes for the integrator
