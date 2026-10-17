# REPORT workstream notes (packbox_report.py)

## Progress log
* done: write_report_pdf with cover, build views (numpy z-buffer rasteriser), fused-area profile, parts, groups,
  rule audit, hierarchy / conflicts, optimizer / scarcity, advice + SH 8.1 checklist (run 1, WIP commits).
* done: continuation run merged v3 (issue_map / ISSUES); a real pack of test/job_rules.json renders without errors.
* done: print-risk areas (issue_map colours, views from above / below, legend with share + fix, part-level terms);
  layout fixes (violations list fits the page, compact cross-section table, short sections flow onto the previous
  page, never onto the cover); synthetic (every DESIGN 3 key + audit rows), empty, unplaced-only, summary-only and
  malformed-summary jobs render without a failed section.
* integrator (final): docs/sample_report.pdf (+ docs/report_page1-16.png, 80 dpi) replaced by the report of the integrated
  v3 engine: example_job.json with default settings (16 / 16 placed, 16 pages).
* done (earlier sample): docs/sample_report.pdf (+ docs/report_page1-9.png, 80 dpi) from a real short pack of test/job_rules.json
  (cosmetic face set on the ring, as picked in the part popup).
* next (integrator): wire `--report-pdf` (ENGINE) and `POST /api/job/<id>/export/pdf` (UI) to write_report_pdf.
* review fixes (v3-fix-audit_report): fused-area tiles, markers and checklist item 18 come from the interior windows
  of the profile the chart shows; the engine's onset / end windows (kind 'taper', or older engines' windows touching
  the first / last fused slice) are listed as the SH 8.3.2 taper and never count; without a profile the engine's
  `*_interior` fields are used (REPORT-1). Min gap tile and checklist item 6 judge each placement's nearest distance
  against its own requirement (cage contents: the cage gap, shown apart); Setup shows the effective TPU gap (REPORT-2).

## Interface
`write_report_pdf(summary, placed, unplaced, templates, settings, path, audit=None, title=None) -> str` (the path).
* `placed` / `unplaced` / `templates` may be empty or None (summary-only report: e.g. a job restored from disk);
  `unplaced` takes `[(Template, copy)]` or names; `settings` a Settings, a dict or None (then `summary["settings"]`).
* `audit`: rows of `packbox_audit.audit`; when None the report calls `packbox_audit.audit(...)` if importable and
  says so on the page otherwise. Its run time is the audit's (INV-gap exact checks) - pass the rows if the caller
  already has them.
* After a call, `write_report_pdf.last_info = {pages, seconds, views_seconds, part_views_seconds}`.
* Summary keys read, all optional (a missing or malformed key gives "-" or a note): `name, placed, requested,
  unplaced, used_height_mm, density.used, min_gap_mm, runtime_s, timing, settings, per_part, advice,
  cross_section{before, after, dz_mm, metrics_before, metrics_after, moves, enabled}, compaction, cage,
  templates[{key, name, color}], colors, objective{J, terms}, optimizer{method, chains, evaluations, runtime_s,
  J_greedy, J_final, trace}, scarcity{s, sc, mode, H_min_mm, H_usable_mm, floor_weight, allowance_mm},
  jumps{limit_1mm, limit_5mm, max_rel_1mm, max_rel_5mm, violations, ok}, groups[...], conflicts_applied[...]`.
  Without `jumps` / `groups` / `conflicts_applied` the report measures them itself (and says "measured by the report").
* A section that fails anyway is replaced by a short ERROR note on its page (logged with the traceback); the rest of
  the report is still written.

## Measured (4 shared cores, 2026-10-17)
| job | pages | time |
|---|---|---|
| test/job_rules.json, 11 parts, real short pack (docs/sample_report.pdf) | 9 | 6-8 s (build views 3-4 s, part views 0.3 s) |
| same + every DESIGN 3 key synthetic + 42 audit rows | 11 | 7.4 s |
| unplaced-only (box 60 mm, 11 parts) | 6 | 1.9 s |
| empty job / all arguments None / summary only | 5 | 0.9-1.1 s |
The build views dominate; their cost grows with the triangle count of the placed parts (rasterised in chunks of
250 k triangles). Part views have a 25 s budget, the O-XSEC term of the parts table 8 s (copies over budget get a
"*" and the note "without O-XSEC").

## Print-risk areas (owner's request 2026-10-17)
* One block per placed part type with problems: views from above and from below (bottom faces carry most problems)
  in the orientation of the first copy, faces coloured by `packbox_rules.issue_map` + `issue_colors` (light theme
  colours of ISSUES, neutral grey elsewhere), legend of the problems present (area share, rule id, `fix`), and the
  part-level terms (`explain_terms` via the parts table terms, terms without faces with a weighted contribution
  >= 0.1). Parts without problems are named in one line. Four parts per page.
* When the copies of a part use different Z directions (scattered parts) the header says so; only the first copy's
  orientation is drawn. Unplaced parts get no view (they have no build orientation).

## Open points / deferred
* The sample report comes from the current v2.5 engine: objective, optimizer, scarcity, engine jumps / groups /
  conflicts_applied are not in its summary yet, so those parts of the sample show "not reported" (the synthetic test
  covers them; see the scratch scripts described below).
* The rule audit page shows "not run" until packbox_audit.py (AUDIT workstream) is merged.
* Fonts: the first installed of Inter / Segoe UI / Roboto / Helvetica / Arial / Liberation Sans / DejaVu Sans,
  embedded as TrueType (Type 3 for .otf). Offline, matplotlib only.
* Tests used (not shipped): a real short pack of test/job_rules.json (attempts 1, workers 1, orient fast, compaction
  and cross-section 4 s) -> report -> pdftoppm PNGs, checked page by page; the same pack with every DESIGN 3 key
  filled synthetically, PA12W / Fast / shop priority, a cosmetic face pointing up (purple "required face wrong way")
  and 42 audit rows; empty job; all-None arguments; unplaced-only; summary-only; two malformed summaries (wrong types
  in every v3 key) with and without real placements: no section failed.
