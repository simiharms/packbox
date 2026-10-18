# knapsack 4 — project notes

Notes for the owner: what the viewer leaves out because it costs too much, decisions knapsack had to take where
the guides or the brief leave room, known limits, and open questions. The day-to-day details of each part of the
program are in `docs/notes_ui.md`, `docs/notes_report.md` and `docs/notes_audit.md`. v3 history, kept for reference
and partly outdated: `docs/notes_engine.md`, the review of v3 with every finding and fix `docs/REVIEW_v3.md` and
the v3 contract `docs/DESIGN_v3.md` (their shop-handbook references are removed; v4 changes: the section "What v4
changed" below).

## What v4 changed

* **Sources:** the shop-handbook rules of v3 are gone. The rules come from HP56 (the 5600 guide, quoted from the PDF)
  and from HP / HP-partner documents (HP tips & tricks 2017 hosted by Cimquest, HP's design guide, SmartStream,
  Forward AM for TPU). Those partner documents could not be opened from here, only search excerpts: RULES.md, the app's rule
  table and the report mark them "excerpt" - please check their wording before you rely on them. Where HP gives no number (fused-area
  limits, floor and top clearance) knapsack uses a labelled default that you can change.
* **Orientation:** from quality 0.5 up every copy keeps the rule-book best orientation that the Parts step shows
  (only rotations about Z vary). Only if copies do not fit, a second search relaxes the orientation of those parts
  (then of all parts). In it a copy takes a relaxed orientation only as a fallback, when it fits in none of the
  locked orientations (with their Z spins) anywhere, and the optimizer's orientation genes choose among the locked
  ones only - so the copies that fit locked keep their orientation. The summary keys `relaxed_orientation` and
  `relaxed_search` (the copies the locked search left over per part) record it; the report lists the relaxed parts.
* **Thermal quality:** the placement itself now avoids peaks, a heavy start and interior jumps of the fused area,
  measured against the job's reference area (part volume / compact height); the build score also wants a small
  finish (HP56 p6; HP17, excerpt). The thermal strength is a search gene, so fitting every part still comes first.
* **Grouping:** per part only. Grouped copies lie side by side with their bottoms in one plane (HP56 p17); a second
  level only when the first is full, with a similar number of copies; later passes move a family only as a whole.
  v3's Z-stagger is gone.
* **Run time:** preset Normal (about twice v3's search, up to ~5 min) or Quick (v3's budgets).

## Rendering cost (build view, part popup)

* **Cavities and fine edges** are drawn with depth shading (ambient occlusion, three.js GTAO, 16 samples) and
  crisp feature edges. The shading is computed once the camera has rested for 180 ms, not while it moves, and not
  in X-ray mode (key **A** switches it). Feature edges stay visible in X-ray.
* **Very large result files** (over 2.5 million triangles) are drawn flat-shaded without feature edges: creased
  normals and edge extraction cost too much there.
* **Issue colours:** only in the Parts step (upload popup and part cards). The build room and the result show
  the layout without them; the PDF report keeps its print-risk section.
* **Issue maps of big jobs:** one mask per distinct orientation of a part (about 76 kB per 28 000-face variant,
  0.08 s to compute). A job with hundreds of differently spun copies sends a few MB on the first press of **I**.
* Lit surfaces make the issue colours look slightly lighter than the legend swatches; the legend labels and the
  hover list carry the meaning, never the colour alone.
* The PDF report draws its part views with its own small rasteriser (matplotlib only, offline): 3-4 s for the
  build views of an 11-part job; the cost grows with the triangle count.

## Decisions knapsack took (change them if you disagree)

| topic | decision | where |
|---|---|---|
| Hierarchy | L0 hard constraints > L1 your part requirements (weight 3, any goal) > L2 HP56 > L3 other HP / partner documents (only where HP56 is silent) > L4 thermal / fused-area smoothness > L5 productivity, binding only when the volume is scarce | `knapsack_rules.LEVELS`, RULES.md |
| Orientation lock | quality >= 0.5: the best orientation and its near-ties (0.05) only; below 0.5 the tolerance grows to 1.55 at quality 0. Relaxed searches: 0.35, then 0.9, for copies that fit in no locked orientation; each continues from the best solution so far | `orient_delta`, `RELAX_STEPS` |
| Floor first | Applies by scarcity (`floor_mode auto`): a compact pre-pack measures how full the box is; few parts need not sit on the plate. `always` = floor first whatever the scarcity, with a final settle pass; `off` = never | DESIGN 3.3 |
| Fused-area limits | HP56 p6 asks to avoid drastic changes but gives no number; knapsack defaults: 40 % within 1 mm (50 % Fast), 25 % within 5 mm, peaks above 1.5x the reference area, first / last 3 mm below 1x. Settings `jump_1mm`, `jump_5mm`, `peak_x` | P-JUMPS, K24 |
| Cross-section pass | Its only goal is the thermal profile; it may use extra height only while the volume is free; grouped families move as a whole | DESIGN 3.6 |
| Thin & long parts | HP56 p18 "vertical (sideways)" read as *on its side*: long axis horizontal along Y; a small strip stands on its edge, a big one lies flat | K2, O-LONG |
| Holes / threads critical | An L1 requirement: full weight 3 from 10° of tilt, so a critical bore stays vertical in every goal | U-HOLES |
| Dense part | At least half of the material lies inside walls thicker than `dense_wall` (default 10 mm; HP56 itself names 10, 15 and 15-20 mm in different places) | O-DENSE, UNDEFINED_TERMS |
| Gaps | Default 5 mm (HP56 p5), never below 3 mm (L0; HP's design guide allows 3 mm - excerpt); dense parts 10 mm; no TPU special case (HP gives none) | C-GAP, K13 |
| Wall clearances | Side walls 10 mm (HP56 p39: avoid the 10-15 mm edge); floor 5 mm and top 10 mm are knapsack defaults | C-BOX, K15 |
| Build score J | One function judges every layout. Fitting every part (1000 each) comes first; then height (scaled by scarcity), orientation quality, the thermal profile (20), homogeneity, centre, low, grouping | DESIGN 3.4, `docs/rule_weights.html` |

## Local vs. global optimum

Packing is NP-hard, so no practical program can promise the global optimum. What knapsack 3 does about it:

* **Search:** parallel tempering over the order of the copies, one orientation gene and one placement-policy gene
  per copy, and a strategy gene (floor weight, corner bias, thermal strength, room look-ahead of grouped copies);
  replica exchange between chains; the best layouts are decoded again at full resolution with the exact gap check,
  then compacted (ruin & recreate), split grouped levels merged, and smoothed by the cross-section pass.
* **Evidence** (testbench trap jobs, built so that greedy placement fails): two critical 60 x 60 x 30 mm blocks in a
  narrow box — greedy 1 of 2 placed, v3 2 of 2 (J 1205 -> 195); two 150 x 100 x 3 mm plates and ten brackets in a
  low box — greedy 9 of 12, v3 12 of 12 with the plates stacked (J 3250 -> 261).
* **Reproducibility:** with a time budget the search ends on the wall clock; `--optimizer-evals N` (job key
  `optimizer_evals`) stops after N evaluations, and the same seed then gives the same layout on any machine.

## Known limits

* The exact packer keeps about 8-10 mm between parts for a 5 mm gap (conservative voxel dilation, as in v2). A
  tighter dilation with the exact check as the guarantee would pack denser; not changed, because it needs more
  exact checks per part.
* Compaction can overrun its time budget by up to ~40 % (one ruin & recreate move re-places several parts).
* Short optimizer budgets (30 s) give only a few rounds on big jobs; most of the gain then comes from compaction
  and the cross-section pass. The automatic optimizer budget is twice the greedy time, clipped to 60-240 s (run time
  Normal), or the greedy time clipped to 20-180 s (Quick); see README, Performance.
* The print-risk views of the PDF report show the orientation of a part's first copy.
* The testbench's standard profile takes about an hour on one worker, the full one longer: run them on demand,
  not on every change.

## Open questions

* **Weights:** the goal weights of every rule term (`TERM_WEIGHTS`) and of the build score (`OBJ_W`) are first
  calibrations against the test parts. Tell me where a real build comes out wrong and which rule should have won.
* **Oversize parts and scarcity:** a part that fits the box in no orientation makes the pre-pack report the build
  as scarce. The audit ignores such parts for its own check; the engine does not yet.
* **Partner documents:** the HP17 / HPDG / HPSS / Forward AM statements are search excerpts. If you can upload
  those PDFs, knapsack can quote them by page like HP56.
* **Over-full jobs:** when even the compact pre-pack leaves parts out (the example job), the relaxed searches
  continue from the best layout found so far (no new greedy run) and still may not fit everything; knapsack then
  reports the copies that did not fit.
