# Orientation and placement rules (HP MJF guide) — v2.5

Source: *HP Multi Jet Fusion printing tips and tricks* (3D Customer Assurance, August 2017, 21 pages).
Page numbers below refer to that PDF. Every rule has an ID; the testbench (`testbench.py`, TESTBENCH.md) checks
each ID 1:1 on finished jobs.

## 1. Rules, their implementation and their goal

The flowchart on p5 is "general best practice" for **every** goal. That is why every goal table keeps a base
weight on the flowchart rules. The goal chapters (p6–13) then add emphasis.

| ID | Guide statement | Pages | Goal(s) | What packbox does |
|---|---|---|---|---|
| R01 | Avoid the borders of the print bed (flowchart start); place critical parts in the centre | 5, 10, 12, 20 | all, accuracy++ | Side-wall slider; with quality > 0 a soft cost in the outer border band (v2.4; before: a pull to the exact centre for every part, which split the floor into slivers); ★ critical parts are pulled to the centre (×3) |
| R02 | Stair-stepping on surfaces 0–20° to horizontal; upside-down surfaces are smoother | 6, 8, 15, 21 | look | `stair` term: area at 2–20° (up-facing ×1, down-facing ×0.3) |
| R03 | Visible / cosmetic surfaces upside down | 6, 14 | per part | Pick the face(s) in the preview. The `cosmetic` term (weight 3, independent of the goal) wants them facing down |
| R04 | Last area to be fused big? Rotate > 20° — unless that moves XY features **and** the last-layer surface does not matter (flowchart) | 5, 6, 19 | all (flowchart), look++ | `last` term: near-horizontal up-facing area reaching into the top 3 mm (a planar face counts whole, v2.5), fading out at 20°. It competes with the hole term R09 exactly as the flowchart branches |
| R05 | Capillarity: minimise the top surface (diagonal placement) | 12, 15, 18 | look | `top` term: near-horizontal up-facing area anywhere |
| R06 | Very dense parts: start and finish small; hollow; ≥ 10 mm apart (elephant skin) | 5, 6, 7, 18, 20 | all (flowchart) | Dense = mean wall 2V/A ≥ 8 mm (setting; the guide gives no number). `first` term for dense parts. Gap raised to the dense value whenever the switch is on |
| R07 | Thin & long (≥ 10:1): slow cooling, bottom of the bucket, vertical if ≤ 200 mm, horizontal if longer | 5, 11 | all (flowchart) | `long` term by the 200 mm rule. Placed first in quality mode (low in the bucket). Slow-cooling advice |
| R08 | Warpage: place horizontally, as low as possible; plates / honeycombs at minimum height, centred, +50 % cooling | 12, 16 | accuracy | `height` + `plate` terms; gravity; cooling advice |
| R09 | Small features / holes on the XY plane; cylindrical bodies vertical | 5, 13 | all (flowchart), accuracy++ | Cylinder and hole axes from STEP faces, or from the cylindrical facet strips of meshes (v2.5). Per part, **holes / threads critical** triples the hole term |
| R10 | No fused-area discontinuities (staircase) | 10 | accuracy | Cross-section optimizer (switch) plus a layer-balance term while packing |
| R11 | Mechanical: fast cooling, low packing density, short build | 9, 17 | mechanical | `jobh` (stronger gravity → short build); advice |
| R12 | Print mode / cooling are one setting per job | 3, 4, 9, 11 | build | Advice checks the goals of **all** parts; CONFLICT messages |

### Goal weight tables (the rule → goal matrix)

| term | Look & feel | Accuracy | Mechanical | source |
|---|---|---|---|---|
| stair | **2.0** | 0.3 | 0.3 | R02 |
| top | **1.2** | 0.3 | 0.2 | R05 |
| last | **1.5** | 0.6 | 0.6 | R04 (flowchart base 0.6) |
| first (dense only) | **1.0** | 0.6 | 0.6 | R06 |
| height | 0.1 | **0.6** | 0.5 | R08 / short builds |
| plate | 0.4 | **3.0** | 0.5 | R08 |
| long | 1.5 | **2.0** | 1.5 | R07 (flowchart) |
| cyl / holes | 0.4 | **2.0** | 0.6 | R09 |
| center | 0.3 | **1.0** | 0.3 | R01 |
| layer | 0.3 | **1.0** | 0.3 | R10 |
| jobh (placement) | 0 | 0 | **1.0** | R11 |

A build or a part uses the share-weighted blend of the three columns. **Balanced** = ⅓ each.
Cosmetic faces (R03) weigh 3 whatever the goal, because they are an explicit customer requirement.

## 2. Dependencies between look & feel, accuracy and mechanical properties

The three goals are **not independent axes**. The guide couples them in four ways.

1. **The same rule serves several goals.**
   * Centring (R01) helps accuracy (p10) and prevents elephant skin, a look defect (p20).
   * Hollowing helps look, accuracy and cost (p7, p11).
   * Low placement (R08) is a warpage rule, i.e. accuracy.
   * The flowchart rules (R04, R06, R07, R09) apply to every goal.
2. **Orientation conflicts inside one part:**
   * *Look vs accuracy:* rotating > 20° against a big last area or capillarity (R04/R05) moves holes and small features out of the XY plane (R09). It also contradicts "place horizontally against warpage" (R08). The guide decides this explicitly in three places:
     * the flowchart: rotate only if the XY features are unaffected, *or* if the last-layer surface matters;
     * the sailboat example: "a trade-off that we must accept" for look & feel;
     * p12: "if you want to prevent capillarity you should place the part diagonally".
   * *packbox:* the `last` / `top` terms (look) compete with `cyl` / `plate` (accuracy), weighted by the goal shares. Mixing the tables reproduces the flowchart. A bracket with holes stays flat under Balanced and Accuracy, and tilts under Look & feel.
3. **Build-level exclusivity.** Print mode and cooling are one setting per job:
   * *Mechanical print mode* gives the best elongation but runs a higher build temperature, so it is "not recommended for parts that need to be very accurate" (p4).
   * *Fast cooling* (mechanical, p9) increases warpage of thin & long and flat parts. Those need *slow* cooling, +50 % (p11, p16).
   * *Fast print mode* prevents sinks on dense parts (look, p7) but reduces elongation (mechanical, p4).
   * *packbox:* the advice evaluates the goals of every part in the job. It prints **CONFLICT** lines with the options: Balanced mode, slow cooling, or split the job.
4. **Mechanical has no orientation rule in the guide.** p9 is purely build-level: cooling, packing density, height. The v2.1 mechanical table, with its high part-height and plate weights, was not backed by the guide. In v2.2 the mechanical column is the flowchart base plus a short-build term, and mechanical emphasis mainly drives the process advice.

**Consequence for part-specific settings:** parts with different goals can share a job as far as orientation and
placement go, because those are per part. Print mode and cooling cannot be shared. The report says when the job's
parts need conflicting process settings.

## 3. Audit of v2.1 against the guide (re-read for v2.2)

| Guide statement | v2.1 code | Verdict | v2.2 |
|---|---|---|---|
| Last / first area to be fused small (flowchart, p6, p19) | Only "all flat up-facing area" | **incomplete**: that is capillarity, a different defect | New `last` and `first` terms (top / bottom 3 mm). `top` stays for capillarity |
| Flat threshold at 2° | Faces at 2.1° counted as "not flat" | **loophole**: a 2.1° tilt removed the top cost but is fully stair-stepped | Flat weight fades from 2° to 20° |
| Dense parts ≥ 10 mm (p7, p20) | Only when quality ≥ 25 % | **wrong coupling**: not in the guide | Applied whenever the switch is on |
| "Very dense": no number in the guide | Fixed at 8 mm | ambiguity | Setting `dense_wall` (default 8 mm) |
| Visible surface face down (p6, p14) | Not implemented | **missing** | Per-part cosmetic faces (R03) |
| Mechanical orientation | Own weight table | **not in the guide** | Flowchart base + short build; advice |
| Process advice per job | Per build goal only | **incomplete** | Conflicts across all parts' goals (R12) |
| Thin & long, 200 mm, bottom of the bucket | Correct | ok | — |
| Holes in XY, cylinders vertical | Correct | ok | Per-part "holes / threads critical" |
| Stair-stepping 0–20°, down-facing smoother | Correct | ok | — |
| Fused-area discontinuities, centring | Correct | ok | — |

Also found by the testbench / profiling:

* Two input files with the same base name crashed the STEP export (duplicate assembly name). Names are now made unique.
* FFTs ran single-threaded (`scipy.fft.set_workers` was called without `with`). They now use all cores.
* v2.4: the `height` term (R08) divided the part height by the largest side of its bounding box in the build. A spin
  about Z widens that box (a cube turned 45° scored 0.71 instead of 1.0), so diagonal XY placement lowered the
  penalty: a loophole. It now divides by the part's own longest dimension. The testbench checks this as INV-spin.

### v2.5 review (code against this table)

| Finding | Effect | v2.5 |
|---|---|---|
| R09 for meshes: `_mesh_cylinder_axes` only recognised a part that is one cylinder as a whole, and never counted holes | Every STL / 3MF part had **0 holes**: the hole term (accuracy weight 2.0) did nothing for mesh input. The same bracket had 2 holes as STEP and 0 as STL, and was wrongly classed "cylindrical" | Holes and bosses are found in the tessellation: adjacent facets of a cylinder meet along edges parallel to its axis; each patch is tested (normals around the axis, ≥ 150° covered, a circle fit decides hole or boss). Holes on the test parts, STEP / STL: bracket 2 / 2, tube 1 / 1, clamp ring 7 / 7, F_upper 10 / 10, F_lid_stem 21 / 21, F_lower_leg 13 / 12. Spheres and cones give no false cylinders |
| R04 / R08: the `last` / `first` area counted triangle centres in the top / bottom 3 mm | A tilt of about 1° (no stair-stepping cost below 2°) pushed half of a flat top out of the band. Under Accuracy, quality 1, the 150 × 100 × 3 plate stood 1° tilted (6.5 mm high) instead of flat, against R08 | A planar face counts whole once any point of it is in the band; its weight only fades with the real angle (2–20°). The plate now lies flat under Accuracy and tilts 30° under Balanced / Look & feel (flowchart) |
| Final gap check | Pairs further apart than 25 mm (bounding box) were reported by their box distance. With a gap setting above 25 mm the report could show a false violation | The exact check covers the largest required gap + 5 mm |

## 4. Known ambiguities (the testbench reports them as AMBIG)

* **Plain plates under Balanced or Mechanical.**
  * Flowchart: a big last area and no XY features → rotate > 20°.
  * Accuracy chapter (p12, p16): horizontal, minimum height.
  * packbox: tilted under Balanced / Mechanical, flat under Accuracy.
  * *What to do:* use the per-part goal "Accuracy" for plates that must not warp.
* **"Very dense"** has no number in the guide (default: 8 mm mean wall).
* **"Aspect ratio 10:1"** doesn't say against which dimension. packbox uses longest / middle dimension, so a 300 × 30 × 3 strip counts as thin & long; a 200 × 25 × 2 strip counts as a plate, not as long.
* **"Distance between parts of at least 10 mm"** (p7) vs "massive parts farther apart" (p20). packbox applies 10 mm between a dense part and *any* neighbour, which is conservative.
* **Holes in meshes (STL / 3MF)** are found from the tessellation (cylindrical facet strips). Very coarse polygonal holes (facet steps above 50°, e.g. hexagons), thread flanks and holes with a fillet on both ends in thin walls may be missed. STEP is exact.

## 5. How the sliders act

```
score = gravity · (1 + q · jobh)       (low, towards a corner; the corner part weakens as quality rises)
      + q_part · HP penalty of the orientation
      + q · border band (★ critical parts: centre pull ×3)
      + floor_weight · max(0, part top − current build top) / box height     (floor first, v2.4)
      + q · layer balance
      + grouping attraction (if "Grouped together")
```

**Quantity ⟷ Quality (q).** Orientations further than 3·(1−q)² + 0.08 penalty units from the HP optimum are
dropped. Each part can have its own quality.

**Fallback.** If the HP-best orientation does not fit the box, the best one that fits is used and logged.

**Gaps.** For a pair with different gaps, the larger value applies.

**Per-part settings** (⚙ in the parts list; `rules` in a job file):

| setting | effect |
|---|---|
| goal | as build, a preset, or a custom mix (own weight table) |
| quality | own orientation tolerance |
| gap | own minimum distance |
| holes / threads critical | hole term ×3 |
| cosmetic faces | R03 |
| ★ critical | R01 |
| orientation mode | Auto, Free, Upright only, Keep as imported |

## 6. Cross-section optimizer (R10)

**Profile.** The exact fused area per 1 mm of height (mesh slicing every 0.25 mm; holes subtract).

**Score.** Largest jump + 0.5 · √Σ(jumps²) + 0.5 · peak, in units of the mean fused area.

**Moves.** Vertical shifts, and relocations into equally good orientations. Grouped and ★ critical parts only get
vertical shifts.

**A move is kept only if:**

* the largest jump and the peak do not get worse;
* the exact gap check passes;
* the build stays within the height limit.

**Limit.** A single flat part adds its full area in one layer. Only tilting it changes that, and the optimizer
never changes an orientation for this.

## 7. packbox rules beyond the guide (v2.3 / v2.4)

These are packbox rules, not HP rules. The testbench checks them as invariants, not as R-IDs.

| rule | behaviour |
|---|---|
| **Grouped = same orientation** | With "Grouped together", the first placed copy fixes the orientation of its group. Every further copy tries that orientation first. Another orientation is used only if that one does not fit any more, and the log says so. |
| **Small parts cage** | Parts below `cage_volume` (default 1 cm³) are packed into a generated grid cage:<br>• gap `cage_gap` inside;<br>• orientation by their own HP rules;<br>• the cage is placed upright and counts as one part in the build;<br>• openings = clamp(2nd-smallest dimension of the smallest part / 1.5, 1.5 mm, 6 mm);<br>• bars `cage_bar`.<br>The guide has no rule for this. It is a depowdering aid against lost parts. The cage itself has no HP rules (it is not checked as R01–R12); the parts inside are. |
| **R13 Diagonal finish** (v2.4, shop rule) | Big planar faces (facets ≥ 3 % of the surface) should sit `diag_min`–`diag_max` (default 30–60°) to the base plate. The `diag` term is the area-weighted deviation from the band (0 inside, 1 at 30° outside), weight 1.5 in Look & feel and 0 in the other goals (Balanced ⅓ · 1.5 = 0.5). It extends HP p12 ("place the part diagonally" against capillarity). The guide does **not** say vertical faces are bad; this is a finishing preference. Costs build height: tilted plates and boxy parts are taller and wider. Testbench ID R13-diag. |
| **Floor first** (v2.4) | Placement score + `floor_weight` (6) × max(0, part top − current build top) / box height. Inside the current height only gravity, HP penalty, centre pull and layer balance decide. Growing the build costs 7× as much as lifting a part inside it. This replaces 2.3's behaviour, where the centre pull and the layer-balance term could stack parts in the middle of an empty floor (Accuracy, quality 0.8: 246 → 155 mm on a test job). Order of decisions: orientation (HP + quality tolerance) → floor → height. Testbench ID FLOOR. |
| **Monte Carlo orientation refinement** (v2.4) | Around the 4 best candidates: 24 (normal) / 48 (thorough) random rotations with a shrinking step (20° → 3°); a better one is added as a candidate. Deterministic per part name. |
| **Monte Carlo compaction** (v2.4) | After packing: ruin & recreate (top part + 1–4 neighbours out, back in random order, floor first), drop, shake towards a random corner, refill of unplaced parts. Objective: 1000 · unplaced + build height + 0.35 · volume-weighted mean part height. Every move passes the exact gap check. Grouped orientation, ★ critical and "warpage-prone parts never up" are kept. |
| **Plates first** (v2.4) | Plates join thin & long parts at the start of the order in quality mode, so they sit low (HP p12, p16: warpage). |
| **Fit report** | Parts that do not fit are reported per part (requested / placed); the build shows what fitted. |

## 8. What is *not* modelled

* **Design changes** (hollowing, lattices, ramps between thicknesses, ribs on flats; p7, p11, p12) appear only as advice.
* **Machine settings** (print mode, cooling, lamp tuning, cleaning, calibration; p2–4) appear only as advice.
* **Site conditions** (temperature, humidity, power; p2) are not modelled.
