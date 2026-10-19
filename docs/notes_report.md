# REPORT workstream notes (knapsack_report.py)

## Progress log
* v5.0 final (branch v5, the review fixes merged, 2026-10-19): docs/sample_report.pdf and docs/report_page1-16.png made
  again with the same command (`--run-time quick --seed 0 --workers 1`, then `pdftoppm -r 80 -png`): 15 / 16 placed
  (F_lower_leg_4 left out: the job is over-full), height 277.2 mm, 147.5 s, mean HP penalty 1.07, no copy relaxed,
  16 pages. The audit's P-NEST row now also takes the whole layout apart part by part (a set of parts locked together
  is a FAIL; "every pair comes apart keeping its gap, the layout part by part"); the example job has no nested parts,
  so still no "Nested parts" page.
* v5.0 integration (2026-10-19): docs/sample_report.pdf and docs/report_page1-16.png made again with knapsack 5.0
  (the footer and the PDF metadata say "knapsack 5.0 · rule book 5.0"):
  `python knapsack.py --job example_job.json --run-time quick --seed 0 --workers 1 -o OUT/sample_report
  --report-pdf OUT/sample_report.pdf`, then `pdftoppm -r 80 -png`: 14 / 16 placed (F_upper_3, F_upper_4 left out:
  Quick in time mode, see NOTES), height 278.4 mm, 155.9 s, 16 pages. The example job has no nested parts, so this
  report has no "Nested parts" page; it appears when summary `nesting` lists a copy (P-NEST: the copy, its host, the
  direction to take it out, the distance kept on the way; e.g. the NEST-TUBE trap or an open box with cups). A layout
  edited by hand says so on the cover, and its fused-area charts label the curves "packed" and "edited".
* v4f-docs (2026-10-18), the tiered objective of the engine (J = J0 + J1 + Js, knapsack_core.objective):
  * holistic layout: four tiles (J, J0 fit, J1 your requirements, Js soft block with r and the cap), the hierarchy in
    one paragraph (units and caps read from knapsack_core when importable), the J1 items of the layout (families
    with more levels than needed from `groups[].levels_needed`, copies outside the family's up axis, relaxed copies),
    then the soft terms as bars: each one's contribution to J (`terms` less the J1 units, they add up to Js) with
    its raw value in r (`terms_raw`). A summary without `tiers` (an engine before the tiered J) keeps the old bars
    of `terms`, labelled as terms that add up to J. The section starts on a new page unless 150 mm are left, so the
    tiles, the text and the bars stay together
  * stages: J after each stage (`objective.stages`), the relaxed search per step (tolerance, start 'previous best' /
    'greedy', copies left over before / after, kept) and the copies the locked search left over, the level merge
    (`merge`: merges, copies re-placed, joint placements tried; or "no grouped family had more levels than it needs")
  * cover: the J tile's subline gives J0 / J1 / Js; the "Relaxed orientation" row and the parts page say when the
    relaxed search ran but no copy fitted in a relaxed orientation (instead of "none needed"); the relaxed note says
    a relaxed copy costs a requirement unit (J1)
  * malformed `terms` (not a dict) and `levels_mm` (not a list) no longer fail the holistic and families sections
* v4 (v4-audit, 2026-10-17), rule book 4.0 - HP documents and HP partners only:
  * the pre-slice checklist is built on the HP guide: 18 items with their source (HP56 pages, HPSS, HPDG, FAM-TPU, or
    PB where knapsack checks something HP does not state); items the rule audit judges take its worst status
    (orientation lock, grouping, centre / low); the earlier checklist and every shop-handbook reference are
    gone from the report
  * fused area: the limits are knapsack defaults (HP gives no number, K24) read from the engine's `jumps` or the
    settings (jump_1mm, +0.10 Fast; jump_5mm; peak_x); six tiles (change in 1 mm / over 5 mm, peak layer, start,
    finish - both first / last 3 mm against 1x the reference area -, near-zero gaps); the chart shows the reference
    area, the peak limit and the start / finish bands; violations of kind peak / start / finish listed with their
    ratio. The check itself is `knapsack_audit.profile_jumps` (the rule book's definition with
    `knapsack_core.REL_FLOOR`), so report and audit agree; without it the engine's figures are shown
  * families table: base levels, copies per level, aligned pairs (no Z-stagger); grouped families PASS on one plane
    without aligned copies; relaxed parts marked
  * relaxed orientations: cover ("Relaxed orientation" row), parts table (block header) and a note under it on the
    orientation lock
  * conflicts with the v4 schema (one resolution per conflict, the engine's text when it reports one; K31 for TPU;
    the retired ids are gone); hierarchy: HP56 first, L2 highlighted; no rule-priority text anywhere
  * density measured as SmartStream does (up to the highest part), HP56 bands only; one gap for every material
  * holistic layout: the relaxed search and the settle pass in the intro, reference area in the scarcity block
  * docs/sample_report.pdf (+ docs/report_page1-N.png, 80 dpi) from a Quick pack of example_job.json (see below):
    `python knapsack.py --job example_job.json --run-time quick --seed 0 -o OUT/sample_report
    --report-pdf OUT/sample_report.pdf`, then
    `pdftoppm -r 80 -png OUT/sample_report.pdf` (one docs/report_pageN.png per page)
* v3 runs: write_report_pdf with cover, build views (numpy z-buffer rasteriser), fused-area profile, parts, groups,
  print-risk areas (issue_map colours), rule audit, hierarchy / conflicts, optimizer / scarcity, advice and checklist;
  synthetic, empty, unplaced-only, summary-only and malformed-summary jobs render without a failed section.

## Interface
`write_report_pdf(summary, placed, unplaced, templates, settings, path, audit=None, title=None) -> str` (the path).
* `placed` / `unplaced` / `templates` may be empty or None (summary-only report: e.g. a job restored from disk);
  `unplaced` takes `[(Template, copy)]` or names; `settings` a Settings, a dict or None (then `summary["settings"]`).
* `audit`: rows of `knapsack_audit.audit`; when None the report calls `knapsack_audit.audit(...)` if importable and
  says so on the page otherwise. The checklist uses the same rows.
* After a call, `write_report_pdf.last_info = {pages, seconds, views_seconds, part_views_seconds}`.
* Summary keys read, all optional (a missing or malformed key gives "-" or a note): `name, placed, requested,
  unplaced, used_height_mm, density.used, min_gap_mm, closest_pair, envelope_mm, runtime_s, timing, settings
  (incl. jump_1mm, jump_5mm, peak_x, relax_orientation, run_time), per_part, advice, cross_section{before, after,
  dz_mm, metrics_before, metrics_after, moves, enabled, reverted}, compaction, cage, templates[{key, name, color}],
  colors, objective{J, terms, terms_raw, tiers{J0, J1, Js, r, soft_cap, slope, J1_terms{quality, group}}, stages},
  optimizer{method, chains, evaluations, runtime_s, J_greedy, J_final, trace,
  trace_coarse}, scarcity{s, sc, mode, H_min_mm, H_usable_mm, floor_weight, allowance_mm, area_ref_cm2},
  jumps{limit_1mm, limit_5mm, limit_peak, area_ref_cm2, max_rel_*, peak_max, onset_max, finish_max, violations,
  ok}, groups[{template, grouping, members, orientation_same, base_mm, levels_mm, per_level, aligned,
  levels_needed}], relaxed_orientation[...], relaxed_search{locked_unplaced, steps[{delta, start, unplaced_before,
  unplaced_after, kept}]}, merge{families, moves, merges, tried, runtime_s}, conflicts_applied[{id, resolution,
  parts}]`. Without `jumps` / `groups` /
  `conflicts_applied` the report measures them itself (and says so).
* A section that fails anyway is replaced by a short ERROR note on its page (logged with the traceback); the rest of
  the report is still written.

## Measured (4 shared cores, 2026-10-17, v4 engine 7d2a8e3; the sample report again on 2026-10-18)
| job | pages | time |
|---|---|---|
| example_job.json, 16 parts, Quick, v5.0 final (docs/sample_report.pdf; automatic budgets, 1 worker, seed 0: 15 / 16 placed, height 277 mm; 2026-10-19) | 16 | 148 s run, ~55 s more for STEP, 3MF and the report |
| the same at the v5.0 integration (before the review fixes: 14 / 16 placed, height 278 mm) | 16 | 156 s run, ~35 s more for STEP, 3MF and the report |
| example_job.json, 16 parts, Quick, v4 (automatic budgets, 4 workers, seed 0; strict orientation lock: 15 / 16 placed, height 276 mm; 2026-10-18) | 16 | 149 s run, report included |
| the same short pack at 7d2a8e3 (before the strict lock: 16 / 16 after the relaxed search, height 278 mm) | 16 | report ~8 s of a 150 s run |
| 6 grouped plates, 2 brackets, debossed relief, cone in 300 x 220 x 220 | 14 | 6.7 s (build views 2.1 s) |
| summary only (the same job as JSON) | 8 | 1.7 s |
| empty job | 5 | 0.8 s |
| two malformed summaries (wrong types in every v4 key) | 5-6 | 1-1.6 s, no failed section |

## Print-risk areas (owner's request 2026-10-17)
* One block per placed part type with problems: views from above and from below in the orientation of the first copy,
  faces coloured by `knapsack_rules.issue_map` + `issue_colors`, legend of the problems present (area share, rule id,
  `fix`), and the part-level terms (weighted contribution >= 0.1). Parts without problems are named in one line.
* When the copies of a part use different Z directions (scattered parts) the header says so; only the first copy's
  orientation is drawn. Unplaced parts get no view.

## Open points
* Fonts: the first installed of Inter / Segoe UI / Roboto / Helvetica / Arial / Liberation Sans / DejaVu Sans,
  embedded as TrueType (Type 3 for .otf). Offline, matplotlib only.
* The relative jump measure follows `knapsack_core.REL_FLOOR` (1.0 since v4; 0.25 at 7d2a8e3).
* Tests used (not shipped): the short packs above -> report -> pdftoppm PNGs, checked page by page; summary-only,
  empty and malformed summaries.
