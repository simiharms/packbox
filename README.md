# knapsack 6.3 — HP MJF 5600 build packer with a rule book

*An internal tool for local use: the app runs on your own computer and listens on 127.0.0.1 only unless it is
started with `--host` (see [Start](#start)).*

*knapsack is the new name of packbox (same project; the GitHub repository is still `simiharms/packbox`, so a
`git clone` creates a folder named `packbox` - the instructions below call the folder `knapsack`).*

You drop STEP, STL or 3MF parts in, tell knapsack what each part needs, and press Execute. knapsack orients every
part by a rule book built from the official **HP Jet Fusion 5600 process recommendations** (HP56) and other HP and
HP-partner documents, packs the build with a global optimizer, shows where each part may print badly, and returns:

* a **packed assembly STEP**, a 3MF of the same layout and a GLB for the 3D view,
* a **PDF report** of the print with every part, the rule audit and an HP-based pre-print checklist,
* **part reports** for the shop floor: per part type where each copy is in the build unit, the settings used, the faces
  for special treatment judged per copy, the warnings, and a measurement sheet (also as CSV) to fill in after printing,
* a CSV / JSON report and process advice (print profile, cooling, density).

Three guarantees hold for every output, also for a layout you edited by hand:

* every part lies inside the box, within the wall, floor and ceiling clearances;
* **no two parts are closer than the required gap** (exact distance check; never below 3 mm);
* **every part can be taken out after unpacking**: a part that lies in the cavity of another one comes out along a
  straight path that keeps the gap (exact check; closed cavities and positions behind a lip or around a peg are
  never used).

The rules, their sources with page numbers, the hierarchy and the documented conflicts are in **[RULES.md](RULES.md)**
(generated from the code). The weight of every rule per goal is shown on
**[docs/rule_weights.html](docs/rule_weights.html)** (open it in a browser). Decisions knapsack took for you,
rendering costs and known limits: **[NOTES.md](NOTES.md)**. Learning data and learned weights:
**[LEARNING.md](LEARNING.md)**; the learning data platform for a data scientist and the collection server:
**[docs/LEARNING_DATA.md](docs/LEARNING_DATA.md)**.

## What is new in 6.3 (2026-12-07)

The version and its release date show in the app's title bar, at the start of the app's window and in every
report's footer; the report's Setup page names the release that packed the build (*Packed with*). A report written
before shows 6.2.


The owner's builds of 2026-12-07 (reports 15:44 and 16:46): "a good cross section isnt about lowest possible area
fused but most continuous z-diagram without much jumps"; extra height only where it buys that.

* **The placement looks at the fused area per layer, at any quality.** While placing each part, the packer weighs
  what each orientation and height does to the build's fused area per layer - but until now only for parts with a
  quality above 0: the owner's 150-part build at quality 0.00 had 30 clips start on one layer, three flat frames on
  the floor and a 73 % change within 1 mm. Now every part steers by it while the build height is not scarce (in a full
  box quality-0 parts stay dense), within its orientation lock - a flat part may stand up or tilt (the owner's "tilted
  by 25-35 degree ... within the bounds of the penalty of the part"), bottoms stagger - and a grouped family's level is
  judged with all the copies that will join it. It never lifts the build more than 10 mm above the compact height +
  allowance, nor a part HP wants low out of its band. On a stand-in of that build (150 copies of 12 shapes, its
  settings): the first layout's largest change within 1 mm 81 -> 32 %, over 5 mm 81 -> 57 %, start 4.0 -> 0.6x, peak
  4.0 -> 1.7x the reference, 15 mm lower, J 1108 -> 554, a little faster; the finished build (two runs) 1 mm 92 / 98
  -> 31 / 28 %, 5 mm 85 / 98 -> 52 / 33 %, height 309 / 237 -> 227 / 220 mm. Rule book K35.
* **Identical copies side by side, their starts staggered** (your question of 2026-12-07: "place identical parts
  next to each other ... with a little z axis discrepancy"; Run step *grouped copies: bottoms staggered up to*,
  default 10 mm; `--group-stagger`; 0 = one plane as before). A grouped family keeps one orientation (up to a turn
  about Z) and one neighbourhood; a level now holds every copy whose bottom lies up to the band above the level's
  lowest - at most the copy's own height, so no copy stacks on one of its own level. Each copy joins its level at the
  height in the band that smooths the fused area most, so 30 clips start over several mm instead of on one layer. The
  copy that opens a level opens it only where the family has room on that level (a split level costs a J1 unit; a
  stand-in split a 30-clip family 25 + 5 before). On the 150-part stand-in, the first layout alone (no optimizer, the
  same every run): largest change within 1 mm 32 -> 20 %, over 5 mm 57 -> 50 %, every family on its needed levels
  after the merge (J 554 -> 59, 15 mm lower). The finished build of two runs against the morning's version: J 1095 /
  1094 -> 70 / 546, height 309 / 237 -> 227 / 214 mm, density 3.9 / 5.1 -> 5.4 / 5.7 %; within 1 mm 92 / 98 -> 85 /
  16 %, over 5 mm 85 / 98 -> 85 / 33 %. The first run shows the trade the rule hierarchy makes: the optimizer kept a
  layout with every family on its needed levels (your grouping rule, L1) over one with a split family, and five
  families ended within 15 mm of each other - a peak the cross-section pass cannot move (it moves a family level only
  as a whole). Rule book K36.
* **The cross-section pass no longer spends height for little.** It may use the allowance over the compact height
  only - it added it on top of a layout an earlier stage had already raised (the stand-in: up to 325 mm, the build
  199 -> 309 mm) - and a move that makes the build taller must lower its jump cost by twice the share of height it
  adds (the owner's 150-part build grew 27 mm for three part tips of 5 cm²).
* **A sparse build stays compact** (report 15:44: 35 parts at 1.3 %). A build whose compact height already gives less
  than the density target's lower end counts its height as scarce; peaks, start and finish are judged against the
  target's middle per layer, so a sparse build is judged by its continuity instead of being pushed up. Stand-in: height
  151 -> 111 mm, density 1.6 -> 2.2 %, largest 1 mm change 63 -> 49 %. Rule book K34.
* **Run time: budgets set by hand show, compaction stops when it gains nothing, the optimizer's finish.** The 16:46
  run spent 380 s optimizing and 300 s compacting for nothing - hand-set times of 300 s each (the app keeps them; the
  automatic budgets of that job are about 60 s and 20 s). The report's Run time row now names budgets set by hand; the
  compaction stops when nothing really gained for a quarter of its budget (at least 30 s); the optimizer keeps twice
  the time for its final full-resolution decodes when they run side by side, shares the CPUs fairly while they do, and
  the report lists each decoded layout (coarse J -> J) and any the budget cut. The stand-in with the owner's 300 s /
  300 s: every final decode done, J 2060 -> 565, compaction stopped after 75 s, 425 s in all (the owner's run: 847 s).
* **Does the orientation relaxation help to compress?** Not on these builds: no copy loosened or relaxed in any run
  (the owner's report: "none needed"); the box had room, so the height came from the allowance and the families'
  levels. What helps the cross-section is the placement above and the staggered families.

## What was new in 6.2 (2026-12-03)

The owner's request of 2026-12-03: pack quickly when the box has room, work harder when many parts must fit, check
how bad a small change of orientation is, and loosen the rules where the whole build gains enough.

* **Shorter runs for small jobs in a roomy box.** The automatic budgets of the optimizer, the compaction and the
  cross-section pass scale with the number of copies (square root, 40 copies or more = the old budgets) and with how
  full the box is (a box with room: a quarter of them). A full box of many parts keeps the old budgets: a version that
  gave it up to 2.5x the time (and the optimizer more patience) made no better layouts on 70 and 150 parts - see
  NOTES, *What 6.2 changed*. About 10-15 s stay whatever the job (rating the orientations, the scarcity pre-pack, the
  first placement). Measured (Normal, 4 cores, seed 0, each pair back to back - this test machine's speed varied by
  up to a third between runs): 12 parts in the default box 42 -> 27 s, 19 parts 48 -> 37 s, the layouts about the
  same (J 16.0 -> 16.6 and 21.9 -> 21.5); 70 and 150 parts take about as long as before.
* **Loosened orientations for the build** (setting *Loosen orientations for the build*: when the build gains
  clearly / more freely / off; `--loosen`). After the searches a part the rule book orients may take one of its
  next-best orientations or a 2°, 5° or 10° tilt. The rule book rates each of them first - how bad the small change
  is: a tilt that rates within the lock is free (often the case for blocks, rods, tubes and brackets; a flat plate
  gets worse fast). Anything worse may be at most a band above the lock (0.15 + 0.25 x (1 - quality); twice that with
  *more freely*), and the build score charges it a steep price (25 x quality per unit of penalty; 10 with *more
  freely*): the compaction and the cross-section pass keep such a move only when the whole build gains more - in a
  full box, a quality-0.5 part 0.1 worse must make the build about 4-5 mm lower, or the fused area per layer much
  smoother. Your own requirements (fixed / upright orientation, face roles, load axis, critical holes, grouped and
  critical parts), relaxed copies and the gaps never loosen. The Result step, the audit and the PDF report name every
  loosened copy, what it bought and what it risks (stair-stepping, rough surfaces, holes out of round, ...; elephant
  skin and thermal bleed when the build ends up denser than HP's 8-12 %). Rule book 6.2, conflict K33. On a full box
  of 19 parts (220 x 180 x 220 mm) the layout with loosening came out a little better than without (J 63.0 vs 63.2,
  the same height), from free small tilts; one loosening move laid a tube down one step and lowered the build by
  12.7 mm at that point, but no copy above its lock stayed in the final layouts - the price is meant to be steep.
* **Leaving a part out is the last resort: make room.** A copy that fits nowhere in the finished layout takes the
  place of a placed part and up to four of its neighbours, which are put back around it (packed towards a corner of
  the floor, their locked orientations first); kept when every part has a place again. It gets its own time, past
  the run-time target. The 16-part example job, which left one copy out in every earlier version (its 16 parts are
  open shells whose boxes add up to 2.4x the usable box; no place in 2070 orientations of the finished layout), now
  places all 16 (3 tries, 5.6 s), the audit without a FAIL and the closest pair 5.9 mm apart.
* **Flat parts stand upright or tilt 30° / 60°, never a few degrees.** A small tilt of a flat face stair-steps, so
  flat parts get no 2-10° tilts; upright (on edge) and 30° / 60° are their loosened orientations, in a band 4x as
  wide, the tilts at twice the price - only for a drastic cross-section gain.
* **A big flat part no longer makes one huge layer: reshape.** The owner's run of 2026-12-03 (47 parts, floor mode
  *always*): a 188 x 182 mm base plate that the rule book rates best lying flat (its holes vertical) lay on the floor
  and made one layer of 238 cm² - 4.5x the reference - and the cross-section pass could not help: it moves one part
  into free space, and with the floor full a tilted plate fits only high up. Now a copy that alone makes a layer above
  the peak limit is put back in one of its loosened orientations (a flat part tilted 30° / 60° or upright; its own
  largest layer at most the limit or half of its own) as low as it goes, with the parts around and above it taken out
  first and put back around it, before the cross-section pass; the build score decides. On a job made like the owner's
  (a ribbed 188 x 182 x 7 mm plate with holes, a louver, phone shells, long strips, dense arms, 30 small bodies; floor
  *always*, Normal): the plate stands at 30° on the floor; largest jump of the fused area
  319 -> 67 cm², busiest layer 332 -> 89 cm², the cross-section pass's jump cost 8.3 -> 0.16; the build 30 mm taller
  (201 -> 231 mm), which the build score weighed against the smoother fade; the same run time (125 / 124 s). With floor
  mode *auto* likewise (324 -> 76 cm², 326 -> 86 cm², 198 -> 229 mm).
* **The cross-section pass's second tries run.** Its loosened second try (6.2) and its safe-spacing retry for spots
  that failed the exact gap check (6.0) never ran: the radius was overwritten before the check. Both run now.
* **Less rating before the packing begins.** The scarcity pre-pack packs with the job's own orientation ratings
  instead of rating every part again (200 s of the owner's 47-part log), and a part rated before with the same inputs -
  the same job run again in the app, the Parts step's preview and the packer - reads the stored rating (the log's 440 s
  of rating: once per app session and job). Copies at other places of a split assembly are each rated on their own:
  sharing one rating between them gave a copy penalties its own rule book does not give (the second review found it),
  so the cage still rates each of its bodies. On the stand-ins of that job: scarcity 5.8 -> 2.2 s.
* **Floor mode *always* says what it does.** It presses every part down at the end, also in a roomy box, and does
  not spread: the Build step's hint says so, and the advice names it when the build had room.
* **Fixes from an independent review of the 6.2 code** (four review lanes, every finding verified): make room keeps
  the turn records right (a copy in a loosened orientation is loosened, one in a relaxed orientation has the record
  of its locked search), takes no relaxed orientation with *relaxed orientation* off and gives up at once on a part
  too large for the box; the audit judges a loosened copy from the engine's lock (O-RAMP's K32 can widen it), finds
  the leftover copies by index and checks the spreading allowance with the engine's volume (a cage counts as packed);
  an oversize part no longer inflates the spreading height and the reference area; the layout editor recomputes the
  loosened copies of an edited layout; the learning records keep the loosening setting and a flat part's price
  factor; a template packed twice starts without stale loosened orientations; *spread density* '1 8' is 1-8 %;
  evaluation mode (reproducible) runs the full budgets.
  A second review of these changes found more, fixed as well: a loosened copy that reshape or make room takes out
  goes back loosened (two of the base plates side by side: the second stayed flat before), oversize parts really are
  out of the scarcity volume (the audit's JUMPS check would have failed on every job with one), the training box no
  longer stops on a logged flat part tilted for the build, and the cross-section pass forgets the loosening of moves
  it undid.
* **A roomy build spreads its parts over the height** (Build step *Spread a roomy build*, density target 5-8 %;
  `--spread-density 5 8`). With room in the box, the reference area of the fused area per layer becomes the area
  per layer at the target density, so layers crowded with parts count as peaks and the parts leave the floor; the
  build may grow up to the height of the target's lower end, weighed against the cross-section in the build score.
  A full box keeps the floor first. The advice names your target next to HP's 8-12 %. Measured on a 40-part job in
  the standard box (Quick, 60 evaluations, seed 0): without spreading height 189 mm, density 11.1 %, half the parts
  below 79 mm, busiest layer 230 cm²; with it 298 mm, 7.1 %, half the parts above 113 mm, busiest layer 106 cm² - in
  the same run time (67 / 68 s), the audit clean both times. A 12-part job already at 5.5 % is unchanged. Floor mode
  *always* keeps every part low: no spreading there.
* **An oversize part no longer makes the build "scarce"** (also in the 6.1 zip of 2026-12-02).
* **The learning model learns from every adjustment in the editors** (the owner's request of 2026-12-03: "learn from
  every adjustment made in the sand box"). Until now only *Save* taught anything. Now every check of the training
  box and of the Result step's *Edit layout* (for a run in the learning data) whose layout is valid and changed is
  recorded as a step of the session, saved or not. A move you keep teaches that the layout after it is better, a
  move you take back (undo, moving the part back, saving the packed layout again) teaches the opposite; a reset ends
  a segment, so the moves before it are not all counted as taken back (the editor counts its resets, so two undos
  are not mistaken for one), and a save from a later opening of the same run is not an earlier session's result. A
  part turned beyond a Z spin also teaches the orientation weights, rated like an orientation label. These lessons
  weigh half (kept) or a quarter (taken back) of a saved edit, which still counts in full; a session counts once
  towards the 8 needed for build weights. The editor says how many adjustments it recorded; the Learning view counts
  them with the other labels. They stay on this computer (never in a shared submission), at most 300 per session and
  10 000 in all. Kind `adjustment` in `labels.jsonl`, table `adjustments`
  ([docs/LEARNING_DATA.md](docs/LEARNING_DATA.md)).

## What is new in 6.1

Checked against HP's build-layout rules as RapidMade's MJF guide (chapter 5) restates them, and the owner's request
of 2026-12-02: more and better angles, and a smooth fused area per layer for the whole build.

* **Start small, end small (O-RAMP).** Every part is rated on how big its fused area is in its first and last 3 mm:
  an edge or a corner first and last scores well, a flat face badly. Parts that start and end small keep the
  build's area per layer smooth when they are stacked. Measured against 6.0 (seed 0, 60 evaluations, 6.0's floor
  and dense-gap values): the jumps of the build's fused area per 1 mm (RMS) fall by 85 % on the 16-part example job
  (one more part placed) and 26 % on the guide job, and stay level on 70 small parts and on 36 long parts; the
  largest jump falls by 92 %, 29 % and 49 % on the first three and rises by 22 % on the long parts (their first
  layer). The 70 small parts need 14 % more build height (their rods now lie at the bottom) and knapsack's own
  thermal score of them is worse (the same volume over a taller build has a higher peak); the others need the same
  height or less. Details: NOTES.md, *What 6.1 changed*. A token tilt of a flat face (inside its stair-stepping
  band) earns nothing; long parts
  earn it only by a roll about their own axis. Each part keeps both its best orientation with and without this
  rule, so the build's own score picks per copy: the tilt where it smooths the build, the low pose where it only
  adds height. New corner-down candidates for every part.
* **Dense parts not in arrays.** Copies of a dense part are no longer lined up in rows in the same pose (HP56 p15:
  at an angle, not along clear array patterns) - in the placement and in the build score, as the audit already
  checked.
* **Long thin parts low, on a staircase.** Rods and other thin & long parts lie within 15 mm of the floor clearance
  (HP: bottom of the bucket), each starting a few millimetres above the last, so their starts and ends do not pile
  up on one layer. Critical parts are pulled to the floor per 100 mm rather than per box height.
* **New defaults:** 10 mm to the floor (HP: 10-20 mm from the walls of the build volume) and 15 mm between dense
  parts (HP's figures). Both are settings in the Build step.
* **Learning page.** *Label orientations* goes round the parts instead of showing the same part again and again.
  *Print feedback* shows the printed build in 3D with the real parts (it showed their boxes): hover a part or a copy
  to find it, click a copy to jump to its row, colour by part or by feedback (not checked / OK / defects); a
  thumbnail per part.
* **An oversize part no longer makes the build "scarce".** A part too large for the box in every allowed
  orientation is still reported as not placed, but it no longer switches the rest of the job to floor-first mode.
* `test/test_guide.py` packs a job with every part type the guide names and measures the layout against these rules.

## What is new in 6.0

* **A better packing engine.** The same build spaces are searched faster (exact FFT free-space search, one kernel
  cache per process) and the parts sit closer: the voxel spacing is about the gap instead of 1.7-2.3 x the gap, every
  pose still confirmed by the exact distance check. New are a slide pass (each free part lowered and slid towards the
  walls), the finish of the optimizer's best 8 layouts at full resolution on the worker processes, and a cross-section
  pass that keeps a move only when the build score does not rise. On five benchmark jobs (300 evaluations, seeds
  0 / 1 / 2): 646 -> 680 of 816 copies placed, mean build height 295.8 -> 278.9 mm, density 9.74 -> 10.87 %; no
  testbench job places fewer copies. The gap, the box, the way out of every part and fitting first stay hard rules.
  Details and the one known regression (long thin rods side by side on the floor): [Performance](#performance).
* **Part reports for the shop floor.** *Part reports (PDF)* in the Result step's downloads, or `--report-parts` on the
  command line: one section per part type with where each copy is in the build unit (top and front view with the
  copies numbered, centre, X / Y / Z range, layers, which part axis lies along which build axis), the settings used,
  the faces for special treatment judged per copy in its own orientation, the warnings that concern the part, and a
  measurement sheet with the designed values (and their source: STEP B-rep or mesh) and empty boxes for the values
  measured after printing. The same sheet comes as a CSV for a spreadsheet (*Measurement sheet (CSV)*).
* **Turn a part to show a better orientation.** In the layout editor of the Result step, in the training box and in
  the Label tab of the Learning view a part turns ±90° about X, Y or Z (buttons; keys T, Y, R), freely with the rings
  of a rotate gizmo (G; snap 15°) or by laying a picked face on the plate (L), and back to its initial orientation. A
  translucent ghost keeps the initial pose in view. The part popup has the same controls: there Confirm keeps the
  orientation you turned the part to (the packer then places every copy that way).
* **The issue bar follows the part.** The bar of the rating's factors - largest first, initial against now, with the
  total and "better / worse by x" - updates while a ring is dragged (an estimate without the slow cross-section term)
  and exactly on release, when the faces take their issue colours. *Save: this orientation is better* stores the turn
  as an orientation label for learning; in the Result step a box under the buttons lets you leave out a part you
  turned only to make it fit.
* **One rating for every rotation (rule book 6.0).** The popup, the editor, the issue bars, the audit and the reports
  rate an orientation with the same function, with one angle tolerance at every limit, so they cannot disagree at a
  limit. A few orientations that sit exactly on a limit score differently from 5.0; learning records carry the rule
  book version and now keep the part's face roles (record schema 4).

## What was new in 5.0

knapsack 5 made the packer easier to read and to correct by hand, and let every run teach it - without losing any
tool of 4.0.

* **Dark navy theme.** The whole app - page, panels, dialogs, 3D viewer and charts - opens in a dark navy theme; the
  theme button next to the status chip switches to the light theme of 4.0 (remembered by the browser). The part,
  face-role and chart colours were checked again for the navy background (contrast, colour-vision tests); on navy the
  parts are shown in the darker steps of the same palette, the exported files keep the 4.0 colours.
* **Readable cross-section.** With the section on (S, the section bar, or the fused-area chart), every cut face is
  filled in a bright version of its part's colour with a thick outline, and the bodies below the cut are pale and
  see-through with their edges drawn - you see at once what is cut and what lies below. The section that follows the
  cursor over the fused-area chart, the pinned section and the slider work as before.
* **Parts inside cavities (P-NEST).** Smaller parts may now lie in the open cavities of larger ones (bowls, boxes,
  tubes, frames), only where each can be taken out of its host after unpacking along a straight path that keeps the
  part gap, and the whole layout must come apart part by part. It is a hard rule: checked while placing and again
  exactly at the final check; a cavity behind an opening narrower than 15 mm counts as closed. A copy that fits nowhere
  else, and every copy of a grouped family, also searches the cavities of the placed parts at a tighter spacing, and so
  does the level merge. The result panel, the layout editor and the PDF report list the nested parts with their host and
  the direction to take them out. Build step ▸ *Parts inside cavities* (on by default).
* **Edit layout.** After packing and before exporting, move parts by hand in the Result step: click a part, move it
  with the X / Y / Z arrow buttons or the keys, turn it 90° about Z, undo / redo, reset. Every move is checked on the
  server like the final check (box clearances, gaps, detangling - also of parts locked together as a set); a part
  that breaks one turns red, hatched, with the reason, and export waits until the layout is valid and saved. The
  figures of the result panel follow every move, the exports and the PDF report (with its audit) use the edited
  layout. Moves you have not saved are never dropped without a word, and closing the editor ends the export block of
  an unsaved draft.
* **Training box.** The same editor opens a logged build of the Learning view (Print feedback ▸ a build ▸ *Open as
  training box*): arrange it by hand, with the view tools of the result (views, Fit, X-ray, Section), and save it as
  a learning example (your layout counts as better than the packed one).
* **Rate / flag a run.** Next to *Edit layout*, rate the run 1-5, flag what is wrong (bad orientation, bad packing
  density, parts too close, thermal / fused-area problem, grouping wrong, run too slow, other) and comment. It is
  stored at once as learning data on your computer. After a saved layout edit the dialog says that you rate the
  packer's layout (your edit is its own learning example).
* **Share with the knapsack team (opt-in).** When the knapsack team has given you a collection server, the Rate /
  flag dialog offers to send the run. It says plainly what is sent (the part geometry, the job settings, the layout,
  your labels) and sends only when you tick the consent box, every time; a rating saved without the tick stays on
  your computer for good. Offline the run waits in an outbox and is retried. Off by default; nothing leaves your
  computer without that box.
* **Collection server and data platform.** `knapsack_collect.py` (standard library only) receives the submissions
  behind HTTPS (token, size and time limits, safe unpacking, schema and value-range checks, every orientation label
  checked against its job record, a random install id as the only provenance) and merges them into a central
  learning store; one hostile label cannot poison or wipe the central model. `knapsack_learn.py` is a data platform
  for a data scientist: dataset tables (pandas DataFrames when pandas is installed), CSV / JSONL / Parquet export,
  merging stores (with the server's checks), a model plugin interface (the Bradley-Terry model is the default),
  cross-validated evaluation and a model card per version ([docs/LEARNING_DATA.md](docs/LEARNING_DATA.md),
  [example notebook](docs/notebooks/learning_quickstart.ipynb)).

<details><summary>Earlier versions</summary>

**4.0**

* **HP sources only.** The rules come from HP56 and from HP / HP-partner documents (HP tips & tricks hosted by
  Cimquest, HP's design guide, SmartStream, Forward AM for TPU); the shop-handbook rules of v3 are gone. Numbers HP
  does not give (fused-area limits, floor and top clearance) are labelled knapsack defaults you can change.
* **Orientation as shown in Parts.** From quality 0.5 up every copy keeps the rule-book best orientation of the part
  popup; the packer only turns it about Z. If copies do not fit, a relaxed search runs; in it a copy takes a relaxed
  orientation only when it fits in none of the locked ones, so the copies that fit locked keep their orientation.
  The report lists the relaxed parts; the summary also counts the copies the locked search left over.
* **Thermal quality while placing.** The placement avoids peaks of the fused area, a heavy start and jumps between
  layers, measured against the job's reference area (part volume / compact height); the build score also wants a
  small finish (HP56 p6; HP tips & tricks, excerpt). On the example job the largest fused-area peak halves and the first
  layers carry a quarter of v3's area.
* **Grouping per part only.** Grouped copies lie side by side with their bottoms in one plane (HP56 p17); a further
  level only when the plane is full, with a similar number of copies per level; later passes move a level only as a
  whole. A copy that opens a level leaves room there for the next one, and a level merge after compaction joins two
  under-filled levels. Print-risk colours appear only in the Parts step.
* **The rule hierarchy in the build score.** J = J0 + J1 + Js: a part that does not fit (J0, 1000) outweighs your
  part requirements (J1, whole units of 200 or 500: an extra level of a grouped family, a copy outside the family's
  orientation, a relaxed orientation), and they outweigh every soft term together (Js, always below 150: height,
  orientation quality, thermal profile, centre, low, the rest of grouping). Every selection of a layout compares
  (copies not placed, J), so fitting every part comes first.
* **Run time** Normal (up to ~5 min) or Quick; a few parts in a roomy box get shorter budgets (6.2).
* **Learning** (menu ▸ Learning, apart from the packing flow): every job is logged as learning data; you can label
  orientations and record print results; a trained model adjusts the weights of the HP orientation rules and of five
  build-score terms (height, thermal profile, homogeneity, centre, low) within 0.5-2x, only when you activate it -
  never your part requirements or grouping. The Parts step shows the orientation the packer will lock.

**3.0** — rule book with hierarchy and conflicts, floor first only when the volume is scarce, global optimizer
(parallel tempering), part popup with face roles, print-risk colours, build room with live motion, PDF report,
rule audit and testbench.

**2.5** — holes in STL / 3MF parts detected; plates lie flat under Accuracy; faster placement (example job 390 →
301 s). **2.4** — floor first (builds 8-37 % lower), Monte Carlo orientation refinement and compaction, diagonal
finish, density label. **2.3** — grouped parts share one orientation, progress bar, fit report, small-parts cage,
on-demand STEP / 3MF / PNG, fixed 3MF writer, HP penalty explained.
</details>

---

## Start

You need Python 3.10–3.14. **Python 3.15 does not work yet:** the CAD kernel (`cadquery-ocp`) and the collision
library (`python-fcl`) have no builds for it. If you install Python now, take **3.14** from
[python.org](https://www.python.org/downloads/): python.org no longer has installers for 3.13 (it only gets security
fixes, as source code). 3.14 and 3.15 can be installed side by side; the launchers pick a version that works. On an
Intel Mac use 3.13 or older (`brew install python@3.13`): one package (`nlopt`) has no Intel build for 3.14 yet.

| system | how to start |
|---|---|
| **macOS** | Double-click `start_knapsack_app.command`. If macOS blocks it, right-click → Open → Open, or run it once in Terminal: `sh ~/Desktop/knapsack/start_knapsack_app.command` (adjust the path to where the folder is). |
| **Windows** | Double-click `start_knapsack_app.bat`. |
| **Linux** | `./start_knapsack_app.sh` |

What happens:

* **First start:** the launcher creates a private Python environment and installs everything into it. This takes a few minutes, downloads about 350 MB and needs about 2 GB of disk space.
  * macOS / Linux: `~/.knapsack/venv`
  * Windows: `%LOCALAPPDATA%\knapsack\venv`

  The environment is kept outside the knapsack folder, so it is not synced to iCloud or OneDrive.
* **Later starts:** a few seconds. The browser opens **http://127.0.0.1:8765**.
* **To stop knapsack:** close the terminal window or press Ctrl+C.

The installation never changes your system Python. To reset it, delete the `venv` folder named above; the next start
reinstalls.

**Manual install** (instead of the launchers):

```
python3 -m venv ~/.knapsack/venv
~/.knapsack/venv/bin/python -m pip install -r requirements.txt        (Windows: %LOCALAPPDATA%\knapsack\venv\Scripts\python ...)
~/.knapsack/venv/bin/python knapsack_app.py
```

The command-line tool runs on the same environment: `~/.knapsack/venv/bin/python knapsack.py ...`.

**If knapsack is already running** (an older Terminal window still open):

* An idle knapsack 2.1 or later hands its port over to the new start.
* An older version, a running job or another program keeps port 8765. The new start then uses the next free port
  (8766, …) and opens the browser there.
* To stop an old instance, close its Terminal window. You can also run this in Terminal:
  `lsof -ti tcp:8765 | xargs kill` (Windows: close the console window).

## 1. Browser interface (recommended)

```
python knapsack_app.py
```

Or use the launcher from the table above. This opens **http://127.0.0.1:8765** in your browser. Everything runs
locally on your PC, and the interface needs no internet access. The console prints the work folder that holds the
uploads and results.

The interface walks through six steps; the bar at the top shows where you are.

| step | what you do |
|---|---|
| **1 Parts** | Drag STEP / STL / 3MF files onto the window. A multi-solid STEP or a 3MF build is split into its parts. Each part gets a card with thumbnail, quantity, the classes knapsack recognised (plate, long & thin, dense, hollow, thin walls, ...) and a summary of its settings. |
| **2 Part popup** | Opens after every upload (one after the other for several files). The 3D view shows the part as imported and in the orientation the rule book chooses, with the penalty explained term by term and the **print-risk colours** (**I**). *Turn* turns the part in the rule-book view (±90° about X / Y / Z, keys T Y R, the rings of the rotate gizmo with G) to see how another orientation rates: the bars compare the rule book's orientation with yours, factor by factor, and the faces show their issues. **Confirm keeps your orientation:** the part's orientation mode becomes *Keep* and the packer places every copy exactly as you turned it (with *Upright only* chosen it may still turn it about Z); *↺ initial* before Confirm, or choosing *Auto* or *Free* later, lets the packer choose again. Set the goal mix, quality, gap, orientation mode, grouped / scattered, critical, holes critical, the load axis, and pick **face roles** on the part (cosmetic, datum / sealing, embossed or debossed text). The orientation shown
here is the one the packer uses. **Confirm** closes the popup; *Defaults for the other N* confirms this part and keeps the defaults for the rest. |
| **3 Build** | Box preset, material, print profile, distances, the build's goal mix, floor mode and quality, the small-parts cage and **parts inside cavities** (on by default, with the smallest opening a cavity needs). Grouping is set per part (popup). The **Rules** view shows the hierarchy, the weights per goal and the conflicts. |
| **4 Run** | The advanced settings in one block before execution: run time (Normal / Quick), relaxed orientation only when a part does not fit, the fused-area limits, orientation search, search mode, optimizer chains and time, compaction, cross-section pass and its extra height, workers, how meshes go into the STEP. The big **Execute** button is at the bottom right. |
| **5 Build room** | The parts glide to their places while the engine packs (*show part motion* switches it off), with the stage list and the remaining time. |
| **6 Result** | Build height, parts placed, density against the HP targets, the fused area per mm of height against the limits with peaks, start and finish (hover a point to see that section), grouped families with their levels, the **parts inside cavities** with their host and the direction to take them out, relaxed orientations, the conflicts that were applied, process advice, downloads (STEP, 3MF, GLB, PNG, **PDF report**, **part reports** and their **measurement sheet**) and a replay of the packing. The **Review this run** card under the figures holds **Edit layout** (move parts by hand before you export) and **Rate / flag this run** (below). |

Screenshots of 5.0 (navy, 1440 × 900): [Parts](docs/ui_v5_1_parts.png) ·
[part popup with a face role](docs/ui_v5_2_popup_face.png) · [Build](docs/ui_v5_3_build.png) ·
[Run](docs/ui_v5_4_run.png) · [Build room](docs/ui_v5_5_build_room.png) ·
[Result with the section](docs/ui_v5_6_result_section.png) · [parts inside cavities](docs/ui_v5_6b_result_nesting.png) ·
[layout editor, an invalid move](docs/ui_v5_7_editor_invalid.png) · [Rate / flag](docs/ui_v5_8_flag.png) ·
[rule book](docs/ui_v5_9_rules.png) · [Learning](docs/ui_v5_10_learning.png) ·
[training box](docs/ui_v5_11_training_box.png).

Viewer keys: **1-4** views, **O** orthographic, **F** fit, **S** section, **E** edges, **X** X-ray,
**B** outline, **A** depth shading, **I** print-risk colours (Parts step only); hover shows the part and its HP penalty, double-click
focuses a part. With the section on, every cut face is filled in a bright version of its part colour with a thick
outline, and the parts below the cut are pale and see-through with their edges. The app opens in a dark navy theme;
the toggle next to the status chip switches to the light theme (remembered by the browser).

**Print-risk colours.** Faces that cost penalty in the shown orientation, one colour per problem; a face with
several problems shows the most specific one. Click a legend entry to hide a problem, double-click to show only
that one. Hovering a face lists all its problems with what happens and how to fix it. Problems of the whole part
(warpage, long & thin, dense, cross-section jumps, height) have no face; they are listed next to the legend.

**Edit layout (Result step, the *Review this run* card).** After packing and before you export, *Edit layout* moves
parts by hand: click a part in the 3D view or in the list, then move it with the X / Y / Z −/+ buttons of the pad or
the keys (← → X, ↑ ↓ Y, PageUp / PageDown Z; step 1 / 5 / 10 mm or your own, Shift = 5x the step), turn it ±90°
about X, Y or Z (buttons; keys T, Y, R, Shift the other way), freely by dragging a ring of the rotate gizmo (G shows /
hides it; snap 15° on / off; one drag is one undo step), lay a picked face on the plate (L, then click the face) or
turn it back to its packed orientation (*initial*), undo / redo (Ctrl+Z, Ctrl+Shift+Z) or reset to the packed layout;
the small-parts cage moves as one part and only turns about Z (a turn that takes one of its contents out of that
part's orientation lock is marked and counts as a relaxed copy, as in the engine). While a part's orientation differs from the packed
one, a translucent ghost shows its packed pose, and the panel's issue bar lists the factors of its rating, largest
first, packed vs now, with the total and "better / worse by x": live while a ring is dragged (an estimate without the
slow cross-section term O-XSEC) and exact on release, when the part's faces take their issue colours (I) with the
legend. Every
move is checked on the server like the final check - the box clearances, the gap to every neighbour (exact mesh
distance) and the detangling check (P-NEST: every pair, and parts locked together as a set): a part that breaks one
turns red, hatched with light stripes, with the reason, and the downloads and *Save layout* wait until every part
passes. The list marks the parts that lie in another part's cavity ("in obox_1");
a selected part says where it lies and in which direction it comes out. The result panel (height, density, fused-area
chart, J and its tiers, grouped parts and their levels) follows every move. A turn that leaves a part's orientation
lock is allowed but marked (it counts as a relaxed copy in J). *Save layout* writes the 3D view and the CSV / JSON
reports at once (`manual_edits` lists the moves, the moved parts and the packed layout's figures); STEP, 3MF, the
preview and the PDF report (whose audit runs on the edited layout) are made from it when you download them; the
packer's own report stays as `<name>_packed_report.json`, and *Save* with no moves restores the packed layout. The
same editor opens a logged build of the Learning view as a **training box** (Learning ▸ Print feedback ▸ a build ▸
*Open as training box*): arrange it by hand - with the view tools of the result (views, Fit, X-ray to see a part
inside another, Section; keys 1-4, F, O, E, X, S) - and save it as a learning example (your layout counts as better
than the packed one; it stays on your computer). A saved edit of a logged run is stored as such an example too; a
part turned beyond a Z spin in it also becomes an orientation label ("this orientation prints better") - in the Result
step the box *store the turned part as an orientation label* under the buttons says so before you save (and whether
the rule book rates the turn worse); untick it when you turned a part only to make it fit. Saving again replaces the
run's labels, saving the packed layout again withdraws them.
Unsaved moves are never dropped without a word: *Close editor* waits for Save or Discard, *Execute* asks for them
first, the training box's close (or Esc) says how many moves are unsaved and closes on the second press, and the
browser asks before the page is left. Closing the editor (or leaving the page) drops an unsaved draft, so an invalid
draft no longer blocks the downloads of the saved layout.

**Rate / flag this run (Result step, the *Review this run* card).** A rating 1-5 (keys 1-5), what is wrong (bad
orientation, bad packing density, parts too close, thermal / fused-area problem, grouping wrong, run too slow, other)
and a comment. *Save* stores it at once as a label of the run in the learning folder on this computer
(`knapsack_learn.flag_run`); nothing goes over the network. The button then shows your rating; open it again to
change it. Flagged and rated runs are learning data like rated prints (LEARNING.md). After a saved layout edit the
dialog asks about the packer's layout: the rating is stored for the run as it was packed (your edit is its own
learning example).

**Sharing with the knapsack team (opt-in, off by default).** Only when a collection server is set up for your
installation - the environment variables `KNAPSACK_SHARE_URL` and `KNAPSACK_SHARE_TOKEN`, the app's `--share-url` /
`--share-token`, `python knapsack_learn.py share config --url https://... --token ...`, or a `knapsack_share.json`
that came with knapsack - the Rate / flag dialog shows what would be sent (the part geometry and names, the job's
name and settings, the layout with its figures, your labels of the run and a random id of this installation; never
a name, e-mail address, computer name or file path) and a consent box, unticked every time. Only a ticked box sends
(a rating saved without the tick stays on this computer);
offline the run waits in the outbox of the learning folder and is retried in the background.
`python knapsack_learn.py share status` lists what waits and what was sent; `share off` switches sharing off. The
server side, `knapsack_collect.py`, and how to run it behind HTTPS: [docs/LEARNING_DATA.md](docs/LEARNING_DATA.md).

## 2. Command line

```
python knapsack.py --box 380 284 380 --material PA12 --profile balanced --priority accuracy --quality 0.6 ^
                  bracket.step:4  cover.stl:2  plates.3mf  -o build_042  --report-pdf build_042.pdf
```

* Arguments take the form `file:qty`, with a default quantity of 1; a folder is expanded to all
  `.step/.stp/.stl/.3mf` files in it.
* A job file is the easier way for repeat jobs. Values given on the command line override the file:

```
python knapsack.py --job example_job.json -o out/build --report-pdf out/build.pdf
```

```json
{
  "box": [380, 284, 380], "gap": 5, "wall_xy": 10, "wall_z": 10, "wall_top": 10,
  "material": "PA12", "print_profile": "balanced", "floor_mode": "auto", "run_time": "normal",
  "quality": 0.6, "priority": "custom", "emphasis": {"look": 70, "accuracy": 30, "mechanical": 0},
  "items": [
    {"file": "parts/lower_leg.step", "qty": 4, "rules": {"grouping": "grouped"}},
    {"file": "parts/cover.stl", "qty": 2, "name": "cover_v3",
     "rules": {"critical": true, "faces": [{"role": "cosmetic", "point": [0, 0, 12], "normal": [0, 0, 1]}]}},
    {"file": "parts/insert.stl", "qty": 6, "rules": {"orientation": "upright", "holes_critical": true}}
  ]
}
```

**Windows drag & drop**: edit the settings at the top of `pack_dropped_files.bat` (the rule book's clearances 10 / 5 / 10 mm
by default), then drop files onto it; it uses the Python environment that `start_knapsack_app.bat` sets up, so start the
app once first.

`python knapsack.py --help` lists every option with its default. The most used:

| option | default | meaning |
|---|---|---|
| `--box X Y Z` | 380 284 380 | box size in mm; Z is the build height |
| `--gap` | 5 | minimum distance between parts, mm (at least 3; dense parts `--dense-gap` 15) |
| `--wall-xy` / `--wall-z` / `--wall-top` | 10 / 10 / 10 | distance to the side walls (HP56 p39) / floor (10-20 mm from the walls, HP 2019 guidance) / maximum height (knapsack default) |
| `--material` / `--profile` | PA12 / balanced | material and print profile: stair-stepping limits, capillarity, porosity and advice |
| `--run-time normal/quick` | normal | automatic time budgets: up to ~5 min (less for a small job in a roomy box), or v3's shorter ones |
| `--loosen auto/more/off` | auto | orientations loosened for the build where the whole build gains more than their price (6.2) |
| `--jump-limits 1MM 5MM PEAK` | 0.40 0.25 1.5 | fused-area limits (knapsack defaults; HP gives no number) |
| `--priority` / `--emphasis L A M` | balanced | goal preset or custom mix of look & feel, accuracy and mechanical (normalised to shares that add up to 100 %; each share is the factor of that goal's rule weights) |
| `--quality` | 0.5 | 0 = most parts per build … 1 = best orientation for every part |
| `--grouping scattered/grouped` | scattered | default for parts without their own grouping (set it per part in the job file or the app) |
| `--group-stagger MM` | 10 | the bottoms of a grouped family's level may differ by up to MM (at most the copy's own height): the copies' starts ramp instead of one step of the fused area (6.3, your decision of 2026-12-07); 0 = one plane |
| `--floor auto/always/off` | auto | floor first by scarcity / always / never |
| `--optimizer on/off`, `--optimizer-time`, `--optimizer-evals`, `--seed` | on, auto, 0, — | global optimizer; with `--optimizer-evals N` the same seed gives the same layout on any machine |
| `--attempts` | 4 | optimizer chains (with `--optimizer off`: part orders to try) |
| `--cross-section on/off`, `--cs-extra-height`, `--cs-time` | on, 0, auto | fused-area jump pass |
| `--compact on/off`, `--compact-time` | on, auto | compaction (ruin & recreate) |
| `--orient fast/normal/thorough` | normal | orientations tried per part |
| `--cage on/off` | on | small parts (< `--cage-volume` cm³) go into a printed cage |
| `--nest on/off`, `--nest-min-cavity MM` | on, 15 | smaller parts in the open cavities of larger ones, only where each can be taken out after unpacking (P-NEST); a cavity behind an opening narrower than MM counts as closed; off = nothing in another part's cavity or recess |
| `--report-pdf PATH` | — | write the PDF report |
| `--report-parts PATH` | — | write the part reports (one section per part type) and the measurement sheet `<stem>_measure.csv` next to them |
| `--formats` | step,3mf,png | files to write besides GLB / CSV / JSON |

Part rules in a job file (`items[].rules`): `orientation` (`auto`, `free`, `upright`, `fixed`), `grouping`
(`grouped`, `scattered`), `critical`, `holes_critical`, `priority` / `emphasis`, `quality`, `gap`, `load_axis`
(`[x, y, z]` in part coordinates) and `faces` (`[{"role", "point", "normal"}]`; roles `cosmetic`, `datum`,
`text_embossed`, `text_debossed`). Build keys of v5: `nest_cavities` (true / false, default true) and
`nest_min_cavity_mm` (default 15); of 6.3: `group_stagger` (mm, default 10; 0 = one plane).

Exit codes: `0` every part fits, `2` some parts did not fit (the console and the report list them), `3` a PDF
report (`--report-pdf`, `--report-parts`) was requested but could not be written (each requested report is still
tried; 3 wins over 2).

## Outputs

These are written with the prefix given by `-o`; the app has download buttons for them.

| file | content |
|---|---|
| `build.step` | packed assembly: one named, colour-coded instance per part copy, in box coordinates (0…X, 0…Y, 0…Z) |
| `build.3mf` | the same layout as meshes, ready for the print software. Each part is stored once, and every copy is a build item with its transform, so the file stays small. Written as zip64, so large builds work |
| `build_report.csv` / `.json` | per part: placed or not, rotation (xyz Euler, deg), translation, required gap, distance to the nearest part, gap margin, in the orientation lock or relaxed, HP penalty, part classes (the JSON rows also the world bounds `lo_mm` / `hi_mm` / `centre_mm` / `size_mm`, `layers` and the face-role result `face_roles` per copy). The JSON summary also has min gap, used height, fill ratio, mean HP penalty, goal mix, process advice, `cross_section` (the fused-area profile before and after the cross-section pass), `jumps`, `scarcity`, `objective` (J, its tiers J0 / J1 / Js, the terms as contributions to J and uncompressed), `optimizer`, `relaxed_search`, `merge` (level merge), `groups`, `nesting` (every copy that lies in a cavity or recess of a larger part: its host, the direction it comes out, the distance kept on the way), `nest_check` (the final detangling check: pairs tested, pairs that could not come apart, settings), `conflicts_applied` and `templates`; the CSV and JSON rows carry `nested_in`. A layout edited by hand adds `manual_edits` (the moves from the packed layout, the moved parts, the copies turned out of their orientation lock and the packed layout's J, tiers, height, density and smallest gap); the packer's own report is kept as `build_packed_report.json` |
| `build_preview.png` | isometric, top and front view, plus the fused-area chart |
| `build_view.glb` | the layout for the app's 3D viewer |
| `build.pdf` (`--report-pdf`, or the PDF button in the app) | the print report: cover with the key numbers, build views, fused area per mm of height against the limits, parts table, print-risk views per part type, rule audit, hierarchy and the conflicts applied, build score and optimizer convergence, scarcity, process advice and the HP-based pre-print checklist. Example: [docs/sample_report.pdf](docs/sample_report.pdf) |
| `build_parts.pdf` (`--report-parts`, or "Part reports (PDF)" in the app) | the part reports for the shop floor: a cover with the part types and the coordinate frame (the box frame of the STEP / 3MF: origin at the box corner, X width, Y depth, Z up; Y = 0 is the side knapsack's views call the front; the positions hold if the 3MF / STEP is placed unmoved in the print software), then one section per part type: the top and front view of the build with this part's copies numbered and the others grey, every copy's centre, X / Y / Z range and layers (0.08 mm), its rotation and which part axis lies along which build axis, nearest part and gap requirement, locked / relaxed / turned by hand (or the part's own orientation mode, e.g. "as imported"), nesting and cage; the settings used (the build's and the part's effective values); the faces for special treatment, pictured from above and from below (from opposite sides, turned towards the marked faces) and each copy judged in its own orientation (normal in the build, angle to up, PASS / WARN with the reason); the warnings that concern the part, per copy; and a measurement sheet (overall L / W / H along the build axis each lies on, every copy's X / Y / Z extents as placed, hole diameters (holes that go round; no fillets or slot ends), datum-face distances, each with the source of its designed value: the exact B-rep of a STEP, knapsack's tessellation of it (±0.05 mm), or the mesh of an STL / 3MF, where hole diameters are fitted and approximate; an empty box per copy, blank rows, inspector / date / tool / signature) |
| `build_measure.csv` (written with the part reports) | the measurement sheet as a table: job, part, copy (the 3MF / STEP name), feature, build axis, designed and tolerance (mm), empty measured and deviation columns, and a note that starts with the source of the designed value (`source: B-rep, exact`, `source: B-rep mesh ±0.05 mm`, `source: STL mesh fit, approx.`, ...). UTF-8 with a byte-order mark: Excel opens it by double-click with ° and ± intact |

**STEP inputs**

* They stay exact B-rep in the output STEP.
* Copies of the same part are stored once and placed as instances, so files stay small.

**STL/3MF inputs**

* By default they are written as **AP242 tessellated geometry**. This is compact (about the STL size) and opens in NX and other current CAD systems.
* `--mesh-in-step brep` writes faceted solids instead. These open everywhere, but the files get very large for detailed meshes.
* The 3MF always contains every part.

## How it works

1. **Analysis** (`knapsack_rules.analyze`). Size, volume, wall thickness, holes and pins (exact from STEP faces,
   from facet strips for meshes), thin walls, enclosed cavities, ribs, and the classes the rules need: plate, flat
   panel, long & thin, cylindrical, dense, hollow, ribbed, thin walls. Terms the guides do not define (dense, big,
   thin, flat panel, scarce …) are quantified in RULES.md.
2. **Orientation.** Every candidate orientation is scored by the rule book: each term costs 0 (ideal) to about 1 and
   is weighted by the part's goal mix, the material and the print profile (`docs/rule_weights.html`). Your explicit
   requirements (face roles, load axis, critical holes) weigh 3 whatever the goal. The quality slider keeps the
   orientations within a tolerance of the best one; the packer may use any of them.
3. **Scarcity.** A quick compact pre-pack measures how much of the usable height the parts need. It sets how much
   the floor rule and the build height count (L5 binds only when the box is full) and how much extra height the
   cross-section pass may use.
4. **Greedy placement.** Parts are placed one after the other at the best free position of a voxel search (FFT
   correlation), with the placement rules of each class: sensitive parts towards the centre, away from the border,
   warpage-prone and accurate parts low, grouped copies side by side on one level (a copy that opens a level leaves
   room there for the next one), and a thermal term against peaks, a heavy start and jumps of the fused area. The
   thermal term is capped (below 2.5 points), so it never outweighs the fixed step (9 points) a grouped copy pays
   for a position off a level that still has room. Every position is confirmed with an exact distance check (FCL).
   The voxel spacing between parts is about the gap (`packer_spacing`: ceil(gap / voxel - 0.5) voxels, 5-6 mm for a
   5 mm gap; v5 kept 1.7-2.3 x the gap); the exact check refuses the poses that come too close, and an orientation
   whose positions fail it twice also gets the positions at v5's spacing, where the voxels alone keep the gap.
5. **Global optimizer** (`knapsack_optimizer.py`). Parallel tempering: several chains change the order of the copies,
   their orientation genes, their placement-policy genes (centre pull, border band, corner anchor) and a strategy
   gene (floor weight, corner bias, thermal strength, room look-ahead), decode each candidate with the greedy
   placer on a coarse grid (2x the voxel, at v5's spacing: what the exact packer keeps in a full box), accept
   fitting first - never a move that leaves more copies out, always one that places more - and otherwise by the
   build score J at their temperature (set from the soft block of the greedy layout: even the hottest chain takes
   a move that costs a requirement unit with a probability below 1e-11), and exchange
   states between rounds. The room gene switches the look-ahead of grouped copies off for some decodes:
   where it costs a copy in a full box, a decode without it that fits every part wins. The best layouts are decoded
   again at full resolution with the exact check - the best 8, shared between the worker processes and the main
   process - and the one with the fewest copies left over, then the lowest J, then the first in the list wins (the
   same choice for any number of processes). About one move in eleven takes one of the three highest copies (or a
   left-over one) earlier in the order or into another orientation; in time mode the search stops when its best has
   not improved for 12 rounds and half of the rounds so far (evaluation mode never stops early).
   (The coarse decoder tries a copy's gene and the best few locked orientations; a full-resolution decode tries
   every locked one before it leaves the copy out.) If copies are left over, the relaxed steps (orientation
   tolerance 0.35, then 0.9) continue from the best solution: it is decoded again with the wider orientation lists,
   where only a copy that fits in no locked orientation at its turn takes a relaxed one, and the optimizer goes on
   from it with its own seed. With the automatic budgets the steps share the time the run-time target leaves after
   the later stages' budgets, so an over-full job runs close to the target.
6. **Compaction** (ruin & recreate, drop, shake, refill), judged by J; it never leaves a copy out that was placed.
   Then the **level merge**: a grouped family with more levels than it needs gets two of its levels re-placed
   together on one layer when there is room (a plate or long thin part no higher than the higher of the two levels
   unless it stays in the lowest quarter of the build). Its budget is half the packing time, 3-15 s (at least 10 s for a
   family of 3 or more copies).
7. **Slide** (every floor mode). Each free part (not grouped, not critical) is lowered as far as the exact gaps
   allow, or slid towards the nearer side walls and lowered from there; a move is kept only when J does not rise
   and the end pose passes the exact gap, box and way-out checks. Bottom parts first, up to three passes; time mode
   caps it at 10 % of the greedy run (2-10 s).
8. **Cross-section pass.** Moves parts (a grouped level only as a whole) to smooth the fused area per layer; it
   never accepts a move that raises the largest jump or peak, and stays within the current height plus the
   scarcity allowance. Each move is kept only when J does not rise as well (the pass's own cost has no height
   term), and a part whose best spots fail the exact gap check is searched again at v5's spacing. The pass runs
   twice from the same start, once with J judged per move and once judged along its whole path (back to the lowest
   J), and keeps the lower J; with an evaluation budget each run has a budget of its own, so the result does not
   depend on the machine's speed.
9. With floor mode *always* a final **settle** pass.
10. **Final check** of every distance and limit and the **detangling check** (P-NEST): every pair of parts whose
   bounding boxes overlap must come apart along a straight path that keeps the pair's gap (exact FCL sweep along the
   26 lattice directions and the parts' own axes), and the whole layout must come apart part by part, one straight
   move each (three parts can be locked together as a set although every pair of them comes apart); then the outputs
   and the advice.

**Cavity nesting (P-NEST, the owner's requirement 2026-10-19).** A smaller part may lie in the open cavity of a
larger one (a bowl, a box, a tube, a frame) only where it can be taken out after unpacking: a straight path along
which it leaves the host's bounding box without touching it, with the part gap as clearance. The voxel model keeps
open cavities free, fills closed voids and closes a cavity behind an opening narrower than `nest_min_cavity_mm`
(default 15 mm). Up to v5 the packer's voxel spacing was conservative (about 1.5-2 x the gap), which closed every
cavity with less room than that; so a copy that fits nowhere at the packer's spacing also searches the cavities of the
placed parts at a tight spacing (one voxel less than the packer's, `packer_spacing`), each position confirmed by the
exact gap check (two solid pins D16 in a tube D50 / 42: 13 mm around them, 10 mm needed - placed inside, where v4 left
the tube out; since v6 the packer's own spacing finds that room). A copy of a grouped family
always weighs those positions against its others, and the level merge tries them too (four grouped cups 46 mm wide fit
side by side in a box 120 mm wide, 6 mm apart: one level, where 5.0 made two). Every placement and move
tests the way out on the voxel grid (26 directions; with a margin of 4 voxels no further test, otherwise an exact FCL
sweep), so a part behind a lip or a ring around a peg is never placed; the final check repeats it exactly for every
pair and takes the whole layout apart part by part (parts locked together as a set are invalid as well). The report
lists the nested copies with the direction to take them out.
`knapsack_core.detangle_ok(inner_mesh, host_mesh, clearance, frames=None)` is the same exact test for two meshes in
world coordinates (a direction or None; pass the two placements' rotations `[R_host, R_inner]` as `frames` to try
exactly the directions of the final check, else the meshes' principal axes stand in for the part axes);
`knapsack_core.nesting_check(placed)` checks a whole layout (`ok`, the trapped pairs, the parts that cannot be taken
apart part by part, and the order in which they came out).

**The build score J** (lower is better; one function for every stage) is tiered by the rule hierarchy:
**J = J0 + J1 + Js**.

| tier | term | weight | measures |
|---|---|---|---|
| J0 (L0) | unplaced | 1000 per part | a part that did not fit |
| J1 (L1, your part requirements) | level | 500 per level | a base level of a grouped family beyond the levels its grid quota needs (copies side by side, best locked Z spin) |
| | orient | 200 per copy | a grouped copy outside the family's up axis |
| | relaxed | 200 + 10 × excess per copy | a copy in a relaxed orientation (outside the orientation lock), plus 10 per unit of HP penalty above the lock |
| Js (L2-L5, the soft block) | height | 100 × H / H_usable × (0.2 + 0.8 sc), more above the compact height + allowance | build height; cheap while the volume is free |
| | quality | Σ part quality × orientation penalty | the rule book per part |
| | jumps | 20 | fused-area jumps, peaks, start and finish against the reference area |
| | homog | 5 | uneven part volume over the floor (Y counts 1.5×) |
| | center / low / group | 2 each | centre pull, low parts, the rest of grouping (spread, uneven levels, copies above a level's grid quota, copies lined up or stacked) |

The soft terms add up to r, and **Js = 150 × r / (150 + r)**: always below 150, so no soft term (at any learned
weight) can pay for a J1 unit of 200 or 500, and no J1 unit for a part. Js rises with r, so the soft terms trade
among themselves exactly as in their plain sum. Every selection of a layout (the attempts, the optimizer's moves,
best solutions and finish, the relaxed steps, compaction) compares **(copies not placed, J)**, so fitting every
part comes first even where several J1 units add up to more than a part. In the summary, `objective.terms` are the
contributions to J (they add up to J: `unplaced` is J0, `quality` and `group` hold their J1 units, the soft terms
their share of Js), `objective.terms_raw` the same terms uncompressed and without learned multipliers, and
`objective.tiers` J0, J1, Js and r; the report and the app show the three tiers. The fused-area limits, the report's
thermal figures and the cross-section pass use the raw jump cost.

The exact formulas are in `knapsack_optimizer.OBJECTIVE_DOC`, shown on `docs/rule_weights.html`.

**Local vs. global optimum.** Packing is NP-hard: no practical program can promise the global optimum, and knapsack
does not claim to. What it does is search much wider than one greedy pass and keep the exact guarantees. The
testbench contains trap jobs built so that greedy placement fails: two critical blocks that only fit side by side
(greedy 1 of 2, knapsack: 2 of 2) and two flat plates that only fit stacked (greedy 9 of 12 parts, knapsack:
12 of 12). Time-budget runs end on the wall clock; `--optimizer-evals` makes a run reproducible.

### Performance

**v6 engine** (2026-11-22, shared 4-core machine). Five jobs in the 380 × 284 × 380 box - the example parts (16
copies; 40 with brackets and clamp rings) and the `test/rules` parts (70 small ones, 36 long ones, 110 for an
over-full box) - with 300 optimizer evaluations (reproducible), seeds 0 / 1 / 2, 2 workers, v5.0 -> v6: 646 -> 680 of
816 copies placed, mean build height 295.8 -> 278.9 mm, mean density 9.74 -> 10.87 % (16-part example job: 14.7 ->
15.0 placed, 360.8 -> 315.7 mm; 70 small parts: 265.0 -> 240.7 mm; the 40-part job: 31.3 -> 33.7 placed); nearest
gaps 5.1-5.9 mm for the 5 mm gap (v5.0: 5.7-9.5 mm); v6's speed-ups alone give v5.0's layouts with this budget. The
build score J (same scarcity context in both versions) is lower in 12 of the 15 runs and higher in 3: one copy fewer
(the example job, seed 2) and the 36 long parts at seeds 0 / 1 (21.9 / 21.8 -> 23.7 / 23.8 at a lower or equal height:
more rods side by side on the floor, the P-JUMPS peak and start limits broken - NOTES.md, Known limits). Memory: one
128 MB kernel-spectrum cache per process; the 16-part job with 4 worker processes peaks at about 4 GB of RAM for the
whole process tree (v5.0 about 1.7 GB: since v6 the workers decode the finish at full resolution too). Run
time Quick, seed 0, back to back against the speed-ups alone: example job 363.3 -> 335.6 mm and 70 small parts 260.9
-> 238.1 mm at the same copies placed, 3-12 % longer runs (the 40-part job stays at the 150 s target). Testbench
`--profile quick --random 4 --api`: 3579 checks, 0 FAIL, 0 ERROR; on its 25 single, holistic and trap jobs the mean
height 92.8 -> 91.6 mm, density 7.87 -> 8.02 %, no job places fewer copies. The merged 6.0 (engine, part reports,
learning controls, the final review's fixes; 2026-11-23): testbench 3687 checks, 0 FAIL, 0 ERROR (WARN 239, AMBIG 1)
in 328 s; unit tests 156 OK (the Parquet test skipped without pyarrow) in 385 s.

Measured for v5.0 (branch v5: the integrated packages with the fixes of the three reviews) on a shared 4-core
machine, 2026-10-19, one worker, so the times are upper bounds:

| job | result | time |
|---|---|---|
| `example_job.json` (16 parts, 380 × 380 × 284 mm), run time Normal, seed 0 | 15 / 16 placed (F_lower_leg_4 left out: the job is over-full), build height 275 mm, mean HP penalty 1.06, no copy relaxed; no part nested (the parts are too large for each other's cavities): 44 pairs of overlapping boxes checked for detangling, none trapped, the layout comes apart part by part (1.6 s) | 296 s |
| the same, run time Quick, seeds 0 / 1 / 2 | 15 / 16, 15 / 16 and 14 / 16 (F_lower_leg_4 left out; on seed 2 also F_lower_leg_3: the relaxed step's optimizer found a 15 / 16 layout on its coarse grid that the full-resolution decode did not keep), height 277 / 275 / 273 mm, mean HP penalty 1.07 / 1.06 / 1.04, no copy relaxed; 0 nested; 43 / 51 / 47 pairs checked, none trapped, none locked as a set; `docs/sample_report.pdf` (16 pages) is the seed-0 run | 148 / 149 / 155 s (+ ~55 s for STEP, 3MF and the PDF) |
| testbench `--profile quick --random 4 --no-files --box 300 220 220 --api` | 3630 checks, 0 FAIL, 0 ERROR (WARN 250, AMBIG 1), 52 of 52 rule ids judged (P-NEST new), the 6 cavity-nesting traps (NEST-GROUP: the grouped cups on one level in the box) and NEST-AUDIT (three frames locked together as a set FAIL), app API 17 of 17; within it the checks without packing (`--jobs parts,issue,region`): 74, all PASS | 437 s |
| unit tests `python -m unittest discover -s test -p "test_*.py"` (editor, nesting, learning, sharing, collection server, end to end) | 88 tests OK; the Parquet types test is skipped without pyarrow (it passes with pyarrow 26 / pandas 3.0.6) | 152 s |
| layout editor, a 20-part job (rings, stems, uppers, legs, a small-parts cage) | first check of the layout 0.39 s; a 10 mm move 74 ms median, 195 ms for 90 %, 698 ms at most (with the test of parts locked together as a set; 57 / 101 / 252 ms before it); a turn 51 ms, a repeated move 37 ms; in the browser 44-93 ms per check (integration) | - |

Before the review fixes (the integration, same machine): Normal 15 / 16 in 294 s; Quick 15 / 16 once and 14 / 16
twice in 143 / 156 / 158 s; testbench 3525 checks, 0 FAIL, 0 ERROR in 373 s; 65 unit tests.

**After the engine review (2026-10-19).** Quick placed 14 of 16 more often than v4 because the optimizer's coarse
decoder tested the way out of every part on its coarse grid and closed ways the exact test leaves open; it no longer
does (every layout it proposes is still decoded exactly). Example job, run time Quick, one worker, seeds 0 / 1 / 2,
this version and v4 back to back: 15 / 15 / 15 of 16 placed in 150 / 152 / 146 s, v4 15 / 15 / 14 in 152 / 143 /
152 s (STEP, 3MF and preview not written); every one of these layouts passes the final detangling check (v4's do not
always: its 15 / 16 with 24 evaluations on seed 0 keeps an F_upper that cannot be taken out of an F_lower_leg). With
24 evaluations (reproducible): 14 / 15 / 15, v5.0 14 / 14 / 14. The cavity search costs 0.6-1.5 s of such a run (a host
is probed with 256 voxels before it is correlated). The layout editor's check of three or more entangled parts (the
part-by-part test) on the 20-part job: a 10 mm move 66 ms median, 202 ms for 90 %, 576 ms at most.

Run time against v4 (the engine package, both versions back to back on the same loaded machine, one worker, seed 0):
Quick v4 166 / 203 s, v5 170 / 172 s; Normal v4 307 / 313 s, v5 312 / 315 s - cavity nesting costs a few seconds
inside the automatic budgets, which end on the clock. v4 measured on 2026-10-18: Quick 149 s (15 / 16, 276 mm); the
testbench run above took 265 s with 2760 checks (51 rule ids, API 11).

**v3 against v4** on three jobs, run time Normal, 4 workers, every build measured with the same code
(`area_ref` = the job's reference area, part volume over the compact height; "worse than best" = copies whose
orientation scores worse than the part's rule-book best; thermal cost = `jump_terms` of the fused-area profile):

| job | version | placed | height | stair-stepping (best possible) | copies worse than best | peak / ref | start / ref | thermal cost | grouped families: levels (needed) | run |
|---|---|---|---|---|---|---|---|---|---|---|
| `example_job.json`, 16 parts, scattered | v3 | 16 / 16 | 265 mm | 6.4 % (3.3) | 6 | 4.18 | 4.13 | 16.3 | - | 86 s |
| | v4 | 15 / 16 | 261 mm | 3.4 % (3.4) | 0 | 1.48 | 1.07 | 2.5 | - | 288 s |
| job3 (380 × 284 × 380 mm): 2 legs, 6 clamp rings, 3 lid stems grouped; 1 upper | v3 | 12 / 12 | 253 mm | 3.7 % (1.8) | 3 | 3.69 | 3.66 | 18.4 | not grouped by level | 55 s |
| | v4 | 12 / 12 | 276 mm | 1.9 % (1.8) | 0 | 3.70 | 3.62 | 25.2 | rings 3 (3), stems 2 (2), legs 2 (2) | 94 s |
| job2 (380 × 284 × 380 mm): 4 legs, 6 clamp rings grouped; 3 lid stems, 2 uppers | v3 | 14 / 15 | 317 mm | 4.3 % (2.3) | 5 | 2.74 | 1.70 | 11.7 | not grouped by level | 90 s |
| | v4 | 15 / 15 | 354 mm | 2.4 % (2.3) | 0 | 3.61 | 3.32 | 21.8 | rings 3 (3), legs 4 (4) | 109 s |

v4 keeps every copy in its rule-book best orientation (v3 turned 3-6 copies per job), so stair-stepping falls to the
best the parts allow. Without grouped parts the fused-area profile is far smoother (example: peak 4.2 → 1.5 x the
reference area, thermal cost 16.3 → 2.5). With grouped flat rings it is rougher than v3's: grouping is your part
requirement (L1) and ranks above the fused-area profile (L4), so the rings lie two per level side by side in one
plane (each ring carries 1.7-1.8 x the reference area, so a pair makes a peak), where v3 spread them over the
height. The example job is over-full; v3 placed the 16th part by turning copies out of their best orientation.

**The example job under the strict orientation lock.** From quality 0.5 every copy keeps its part's locked
orientation and takes a relaxed one only when it fits in no locked orientation at its turn. The example job is
over-full: with the default run time Normal (1 worker, seeds 0 / 1 / 2) it places 15 of 16 parts (F_lower_leg_4 left
out) in 298 / 294 / 293 s at a mean HP penalty of 1.06, no copy relaxed (Quick, seed 0: 15 / 16 in 145 s). The
16 / 16 that earlier v4 builds reported came from before the strict lock, when a relaxed search could turn copies
that also fitted locked.

With the default run time Normal the automatic budgets give the optimizer twice the greedy packing time, clipped
to 60-240 s, and the compaction half of it (20-90 s); Quick gives 1x (20-180 s, v3's budget) and 0.3x (10-60 s).
6.2 scales those bounds down by the job's effort: sqrt(copies / 40) (0.3-1) x (0.25 + 0.75 x scarcity); the
cross-section pass by the size factor alone.
Relaxed orientation searches run only while the job stays below ~300 s (Normal) or ~150 s (Quick); each gets at least
0.4x the optimizer budget, and with the automatic budgets (no `--optimizer-time`) together they use the time up to
that target less the later stages' budgets, so a job with copies left over takes about 5 minutes (2.5 in Quick).
A stage also stops at the end of its budget inside a full-resolution decode, where the time goes when many copies find
no place (each of them searches every orientation): the optimizer's finish (its first candidate gets the decode
reserve once more), a relaxed step's start and the refill of left-over copies; the best layout found so far is kept
(fitting first). With the automatic budgets the optimizer, compaction, leftover refill and cross-section pass of a big
job share what the run-time target leaves after the greedy run (each at least a quarter of its own budget). With an
evaluation budget (`--optimizer-evals`) none of these cuts applies, so the optimizer's result stays reproducible. For
crowded or awkward builds give the optimizer more time (`--optimizer-time 120`, or the Run step in the app). Analysis
takes 0.2-3 s per part type (a solid 60 mm block is the slowest case, because of the wall-thickness measurement).

## Testbench

`testbench.py` packs test jobs and checks every finished layout against every rule of the rule book, 1:1,
measured independently of the engine (gaps with FCL, orientations re-scored, fused area from the meshes):

```
python testbench.py --profile quick --random 4 --api        # ~7 min: parts, issue map, regions, single and mixed jobs, traps
                                                             #   (cavity nesting included), app
python testbench.py --profile standard --random 8           # ~1 h: every part class x goal x quality x material
python knapsack_testparts.py -o testparts_out                 # generate the parametric test parts and check the analysis
python -m unittest discover -s test -p "test_*.py"          # ~2.5 min: layout editor, nesting, learning data, sharing, collection server
```

It writes `report.html` (rule × status matrix with sources, issues by severity), `results.csv/json` and `jobs.csv`;
the exit code is 1 when anything FAILs. FAIL = a broken hard rule or a bug, WARN = a rule not met but allowed by
the settings, AMBIG = the guides do not decide (with the conflict id), INFO = a measurement. See **TESTBENCH.md**.

## Independent check
`python verify_step.py build.step 380 284 380 5` re-reads a packed STEP made of B-rep parts. It checks:

* the solid count
* validity
* box fit
* exact distances between neighbouring parts
