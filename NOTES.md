# packbox 3 — project notes

Notes for the owner: what the viewer leaves out because it costs too much, decisions packbox had to take where
the guides or the brief leave room, known limits, and open questions. The day-to-day details of each part of the
program are in `docs/notes_engine.md`, `docs/notes_ui.md`, `docs/notes_report.md` and `docs/notes_audit.md`; the
review of v3 with every finding and fix is `docs/REVIEW_v3.md`; the contract is `docs/DESIGN_v3.md`.

## Rendering cost (build view, part popup)

* **Cavities and fine edges** are drawn with depth shading (ambient occlusion, three.js GTAO, 16 samples) and
  crisp feature edges. The shading is computed once the camera has rested for 180 ms, not while it moves, and not
  in X-ray mode (key **A** switches it). Feature edges stay visible in X-ray.
* **Very large result files** (over 2.5 million triangles) are drawn flat-shaded without feature edges: creased
  normals and edge extraction cost too much there.
* **Issue colours during packing:** the build room shows the issue view only once the job is done. While parts
  move, the frames carry positions only; an issue map per frame would need a server round trip for every frame.
* **Issue maps of big jobs:** one mask per distinct orientation of a part (about 76 kB per 28 000-face variant,
  0.08 s to compute). A job with hundreds of differently spun copies sends a few MB on the first press of **I**.
* Lit surfaces make the issue colours look slightly lighter than the legend swatches; the legend labels and the
  hover list carry the meaning, never the colour alone.
* The PDF report draws its part views with its own small rasteriser (matplotlib only, offline): 3-4 s for the
  build views of an 11-part job; the cost grows with the triangle count.

## Decisions packbox took (change them if you disagree)

| topic | decision | where |
|---|---|---|
| Hierarchy | L0 hard constraints > L1 your part requirements (weight 3, any goal) > L2 HP guide > L3 shop handbook (wins only with "shop rules first") > L4 thermal / fused-area smoothness > L5 productivity, binding only when the volume is scarce | `packbox_rules.LEVELS`, RULES.md |
| Floor first | Applies by scarcity (`floor_mode auto`): a compact pre-pack measures how full the box is; few parts need not sit on the plate. `always` = floor first whatever the scarcity, with a final settle pass; `off` = never | DESIGN 3.3 |
| Cross-section pass | Its only goal is the fused-area jumps (SH limits 40 % per 1 mm, 50 % in Fast, 25 % per 5 mm); it may use extra height only while the volume is free | DESIGN 3.6 |
| Thin & long parts | HP56 p18 "vertical (sideways)" read as *on its side*: long axis horizontal along Y; a small strip stands on its edge, a big one lies flat (earlier versions stood them on end) | K2, O-LONG |
| Holes / threads critical | An L1 requirement: full weight 3 from 10° of tilt, so a critical bore stays vertical in every goal | U-HOLES |
| Dense part | At least half of the material lies inside walls thicker than `dense_wall` (default 10 mm; HP56 itself names 10, 15 and 15-20 mm in different places). The dense rules are about thermal mass, so a part with a few thick bosses but 4 mm walls elsewhere (the example job's lower leg) is not dense. The measured wall limit lands within ±0.5 mm of the setting | O-DENSE, UNDEFINED_TERMS |
| Gaps | Never below 3 mm (L0; the shop handbook warns that 2 mm fuses parts); TPU 6 mm; dense parts 10 mm | C-GAP, K13 |
| Build score J | One function judges every layout. The fused-area jumps term (weight 20) dominates most builds, because every part's start and end is a jump against empty powder. If the build height should count more, lower `OBJ_W["jumps"]` in `packbox_core.py`; the weights page follows automatically | DESIGN 3.4, `docs/rule_weights.html` |
| Shop handbook | Its struck-out TPU mixed-builds box (p6) is not used as a rule. The handbook is quoted only by section number | — |

## Local vs. global optimum

Packing is NP-hard, so no practical program can promise the global optimum. What packbox 3 does about it:

* **Search:** parallel tempering over the order of the copies, one orientation gene and one placement-policy gene
  per copy, and a strategy gene; replica exchange between chains; the best layouts are decoded again at full
  resolution with the exact gap check, then compacted (ruin & recreate) and smoothed by the cross-section pass.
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
  and the cross-section pass. The automatic budget is the greedy time, clipped to 20-180 s.
* The print-risk views of the PDF report show the orientation of a part's first copy.
* The testbench's standard profile takes about an hour on one worker, the full one longer: run them on demand,
  not on every change.

## Open questions

* **Weights:** the goal weights of every rule term (`TERM_WEIGHTS`) and of the build score (`OBJ_W`) are first
  calibrations against the test parts. Tell me where a real build comes out wrong and which rule should have won.
* **Oversize parts and scarcity:** a part that fits the box in no orientation makes the pre-pack report the build
  as scarce. The audit ignores such parts for its own check; the engine does not yet.
* **Conflicts K1-K30:** each has an HP and a shop resolution (RULES.md). Check the shop column against how your
  shop actually works; the "shop rules first" switch applies them.
