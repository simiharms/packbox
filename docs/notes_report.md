# REPORT workstream notes (packbox_report.py)

## Progress log
* done: write_report_pdf with cover, build views (numpy z-buffer rasteriser), fused-area profile, parts, groups,
  rule audit, hierarchy / conflicts, optimizer / scarcity, advice + SH 8.1 checklist (run 1, WIP commits).
* done: continuation run merged v3 (issue_map / ISSUES); a real pack of test/job_rules.json renders 10 pages without
  errors (~10 s, 7 s of it the build views).
* done: print-risk areas (issue_map colours, views from above / below, legend with share + fix, part-level terms);
  layout fixes (violations list fits the page, compact cross-section table, short sections flow onto the previous
  page, never onto the cover); synthetic (every DESIGN 3 key + audit rows), empty, unplaced-only and summary-only
  jobs render without errors.
* next: sample_report.pdf + report_page*.png, final review of all pages, notes for the integrator.
