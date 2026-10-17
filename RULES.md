# Rule book of packbox 3.0

This file is generated from `packbox_rules.py` by `docs/gen_rules_md.py`; edit the code, not this file.

## Sources

| key | document |
|---|---|
| HP56 | HP Jet Fusion 5600 Series - Process recommendations for part quality (Technical Newsletter, Ed. 3, Aug 2026) |
| SH | HP MJF 5600 Slicing Handbook for Printing Operators v3 (shop notes) |
| HP17 | HP Multi Jet Fusion printing tips and tricks (2017) - superseded for the 5600 |
| PB | packbox rule (no guide) |
| USER | shop owner's decision given to packbox |

Page numbers are the printed page numbers of each document.

## Hierarchy: which rule wins

When two rules pull a part in different directions, the higher level wins. Inside levels 2 and 3 the rules are weighed against each other with the part's goal mix (look & feel / accuracy / mechanical), see the weight table.

| level | meaning |
|---|---|
| L0 | Hard constraint (never traded) |
| L1 | Explicit part requirement (weight 3, any goal) |
| L2 | Official HP guide (HP56) |
| L3 | Shop handbook (SH) - loses on conflicts unless 'shop rules first' |
| L4 | Build-level thermal homogeneity / fused-area smoothness |
| L5 | Productivity (height, density) - binding only when the volume is scarce |

The build setting **rule priority** decides the listed conflicts: `hp` (default) follows the official HP guide, `shop` follows the Slicing Handbook. Decisions of the owner (USER) override both.

## Rules

### Hard constraints

**C-BOX — Inside the printable volume, away from walls, floor and ceiling** (L0)  
*Sources:* SH 6.2 p19; HP56 p39 (avoid 10-15 mm edge: lava); HP56 p28 Fig 25  
*Rule:* Parts >= 10 mm from the side walls, >= 5 mm above the floor and >= 10 mm below the maximum height.  
*packbox:* Hard limits wall_xy (default 10), wall_floor (5), wall_top (10); every placement is checked on the mesh.

**C-GAP — Part-to-part clearance** (L0)  
*Sources:* HP56 p5 (5 mm); SH 6.2 p19 (3 mm min, 5 mm for PA12, 6 mm TPU); SH 6.2 caution  
*Rule:* Minimum 5 mm between parts (PA12); TPU at least 6 mm. A pair uses the larger of its two requirements.  
*packbox:* Exact mesh-to-mesh distance (FCL) for every pair >= max(gap_i, gap_j); TPU raises the build gap to 6 mm.

**C-DENSEGAP — Dense / big / sink-prone parts further apart** (L0)  
*Sources:* HP56 p5 (>10 mm); HP56 p7 (sinks, bubbles: >10 mm, esp. above); HP56 p16 (10-15 mm); HP56 p27 (big parts >10 mm); SH 10.2 p28  
*Rule:* Dense parts (walls thicker than ~10 mm) at least 10 mm from any neighbour.  
*packbox:* dense_gap (default 10 mm) for parts classed dense; the pair rule applies it to all their neighbours.

**C-PARALLEL — Many identical flat parts with parallel main faces = dense** (L0)  
*Sources:* HP56 p19  
*Rule:* Many same-shape parts tightly packed with their main surfaces parallel: treat them as dense and increase the distance between them (mechanical properties).  
*packbox:* Flat & thin parts with qty >= 4 and a mechanical share >= 50 % get the dense gap.

### Orientation (per part)

**U-FACE — Face roles picked on the part** (L1)  
*Sources:* HP56 p7 (visible part upside down); HP56 p7-8 Fig 4 (embossed down, debossed up); HP56 p10 look flowchart; SH 5.2.1 p14; SH 5.4 p17 (text); SH 12 step 5  
*Rule:* Cosmetic, datum, sealing and mating faces face down (smoothest, Ra 8-14 um); debossed text faces up; embossed text faces down (HP56; SH says up - conflict K4). A down-facing face should be exactly horizontal or tilted more than 10 deg (15 deg in Balanced) to avoid stepping.  
*packbox:* Face regions grown from the picked point over smooth edges (sharp edges are boundaries). Penalty = area-weighted 'wrong-facing' share of the region + stepping band; weight 3, any goal.  
*Terms:* faces  
*Conflicts:* K4, K8

**U-HOLES — Holes / threads critical** (L1)  
*Sources:* HP56 p11 Fig 7; SH 5.2.4 tip; SH 5.4 (threads, bores, gears vertical)  
*Rule:* Precision bores, threads, gears: axis vertical (round in the XY plane).  
*packbox:* Per part 'holes / threads critical' adds an L1 term with weight 3 whatever the goal: the share of hole axes (all cylinder axes if no hole is found) tilted from Z, full from 10 deg on.  
*Terms:* holes

**U-LOAD — Main load axis in the XY plane** (L1)  
*Sources:* SH 5.1.1 p11 (primary load axis rule); SH 2.2.1 (TPU flex direction in XY); SH 5.4 (snap fits)  
*Rule:* The direction of highest service stress (or flex) lies in the XY plane; Z is 5-15 % weaker.  
*packbox:* Optional per part load axis (in part coordinates); penalty |load axis . z|, weight 3.  
*Terms:* load

**O-STAIR — Stair-stepping on shallow surfaces** (L2)  
*Sources:* HP56 p7; HP56 p24 (25 deg up / 15 deg down in Balanced / Standard profiles); SH 5.1.2 p11; SH 5.2.4  
*Rule:* Avoid up-facing surfaces below ~20 deg (25 deg in Balanced/Standard) and down-facing below ~10 deg (15 deg); down-facing surfaces are smoother. A part 'flat' but really tilted 0-1 deg shows clear lines.  
*packbox:* Area share of up-facing faces in (0, theta_up), down-facing x0.3 in (0, theta_down), faces tilted 0-1 deg x2.  
*Terms:* stair

**O-CAPIL — Capillarity: small horizontal top areas** (L2)  
*Sources:* HP56 p28; SH 5.2.2; SH 10.4 p29  
*Rule:* Large areas parallel to the XY plane facing up show capillarity: rotate the part.  
*packbox:* Near-horizontal up-facing area anywhere (weight fades from 2 deg to theta_up).  
*Terms:* top

**O-LAST — Finish with a small area (abraded tops, sinks)** (L2)  
*Sources:* HP56 p7; HP56 p10 look flowchart (rotate > 20 deg); HP56 p18 accuracy flowchart; HP56 p28 (abraded tops, 45 deg); HP56 p33 (sinks); SH 5.2.2; SH 5.2.5; SH 10.5  
*Rule:* If the part finishes with a big area to fuse, rotate it > 20 deg (accuracy: only if the last-layer surface matters).  
*packbox:* Near-horizontal up-facing planar faces reaching into the top 3 mm of the part, whole face counted.  
*Terms:* last

**O-FIRST — Start small** (L2)  
*Sources:* HP56 p28-29 Fig 27 (start and finish with small areas: capillarity); SH 5.2.5 p15; HP17 flowchart  
*Rule:* The first cross-section of a part should be small, like the last one.  
*packbox:* Near-horizontal down-facing planar faces reaching into the bottom 3 mm of the part.  
*Terms:* first  
*Conflicts:* K3

**O-XSEC — The part's own cross-section changes gradually** (L3)  
*Sources:* SH 5.1.4 p12-13 (<= 25 % per 5 mm; > 50 % loss in 1-2 mm; A_thin/A_thick < 0.5); SH 8.3.3 (re-orient the responsible part; < 30 % of the previous area: 20-35 % lower strength); HP56 p13 (abrupt cross-section changes are warpage-prone); SH 8.3.4 (jagged profile: try a 90 deg rotation)  
*Rule:* Orient each part so its own fused area per height changes gradually: no thin/thick ratio below 0.5 between neighbouring layers, at most 25 % per 5 mm; otherwise re-orient (or redesign / split).  
*packbox:* Profile of the part per 1-2 mm in the candidate orientation (interior only; start and end are O-FIRST / O-LAST). Computed for the short list of best candidates (it is the slowest term).  
*Terms:* xsec  
*Conflicts:* K24

**O-BLEED — No big mass above a narrow base (thermal bleed)** (L2)  
*Sources:* HP56 p26 Fig 23  
*Rule:* A large section printed above a narrow base bleeds onto its underside: put the bulk at the bottom.  
*packbox:* Near-horizontal down-facing area that starts above the bottom 3 mm of the part (an overhang over powder).  
*Terms:* bleed  
*Conflicts:* K3

**O-HEIGHT — Minimise the part's Z dimension** (L2)  
*Sources:* HP56 p18 accuracy flowchart (start: minimize Z dimension); HP56 p19-20 (short jobs); SH 5.3 step 5  
*Rule:* Accuracy and mechanical parts: minimise the height of the part.  
*packbox:* Part height / its own longest dimension (spin about Z never changes it).  
*Terms:* height

**O-WARP — Flat & thin parts (warpage)** (L2)  
*Sources:* HP56 p11 (aspect > 10:1); HP56 p14 (big thin parts flat); HP56 p15 / p17 (small thin: sideways); HP56 p16-17 honeycomb; SH 2.1.1; SH 5.1.3 (5 deg tilt rule); SH 5.4; SH 11  
*Rule:* HP56: big thin parts flat (parallel to XY) where warpage is the concern; small thin parts may stand sideways along Y. SH: thin flat panels (> 100 mm span or > 80 cm2 flat face) tilted 3-5 deg, never flat.  
*packbox:* Distance of the orientation from the rule's target(s): flat or sideways (HP first) / 3-5 deg tilt for flat panels (shop first).  
*Terms:* warp  
*Conflicts:* K1

**O-LONG — Thin & long parts** (L2)  
*Sources:* HP56 p13 (aspect > 10:1); HP56 p18 accuracy flowchart (minimize Z; big: horizontal, small: vertical (sideways)); HP56 p14 (along Y); HP56 p15 / p17 (small thin parts on their side); SH 5.4 (rods horizontal); HP17 (200 mm)  
*Rule:* HP56: minimize Z, long parts along Y; big -> horizontal (flat), small -> 'vertical (sideways)', i.e. on its side; natural cooling +50 %, bottom of the bucket. SH: always horizontal (vertical rods whip above 10:1).  
*packbox:* Long axis horizontal in both modes. HP first: a strip (mid >= 1.5 x thin dimension) stands on its edge when small and lies flat when big. 'Big' = longest dimension > big_part_mm (default 200 mm, from HP17; HP56 does not define it).  
*Terms:* long  
*Conflicts:* K2

**O-LONGY — Long parts along Y** (L2)  
*Sources:* HP56 p14  
*Rule:* Place long parts preferably along the Y axis (X is the carriage direction).  
*packbox:* For horizontal thin & long and big flat parts: share of the long axis along X.  
*Terms:* longy

**O-HOLES — Holes, pins and cylinders vertical** (L2)  
*Sources:* HP56 p11 Fig 7; HP56 p16 (holes in the XY plane); SH 5.2.4; SH 5.4  
*Rule:* Pins and holes with critical diameters: axis vertical, diameter in the XY plane.  
*packbox:* Cylinder and hole axes from STEP faces or mesh facet strips.  
*Terms:* cyl

**O-SMALL — Small features upside down** (L2)  
*Sources:* HP56 p7; HP56 p10 look flowchart; HP56 p11; HP56 p33 (bubbles: up-facing features <= 2 mm)  
*Rule:* Pins, thin walls and other small features (~2 mm or less) placed upside down (pointing down).  
*packbox:* Thin regions (opposite faces <= thin_wall_mm, default 2 mm): penalty when they sit above the part centre.  
*Terms:* smallup

**O-THINWALL — Thin walls not vertical** (L2)  
*Sources:* HP56 p32 (PA12W: >15 deg from vertical); HP56 p34 (porosity); SH 3.3 / 10.6 (face-down, not inclined)  
*Rule:* Avoid printing thin walls vertical; HP: inclining > 15 deg helps; SH: rather face-down than inclined.  
*packbox:* Thin-wall area within 15 deg of vertical (HP first) / 1-|nz| (shop first).  
*Terms:* thinwall  
*Conflicts:* K9

**O-RIBS — Ribs on large flat areas face down** (L2)  
*Sources:* HP56 p14 Fig 11  
*Rule:* Ribs on large flat areas: place them upside down so they start cooling before the thick plane.  
*packbox:* Ribbed flat parts: the big flat face should face up.  
*Terms:* ribs

**O-HOLLOW — Hollow enclosed parts not flat (hot spots)** (L2)  
*Sources:* HP56 p35-36  
*Rule:* Hollow enclosed parts: avoid flat surfaces parallel to the XY plane.  
*packbox:* Parts with an enclosed cavity: horizontal area share (up and down).  
*Terms:* hollow

**O-DENSE — Dense parts at an angle** (L2)  
*Sources:* HP56 p15; SH 10.3 (tilt 20-45 deg against sinks)  
*Rule:* Dense parts are printed at an angle, not along clear array patterns.  
*packbox:* Dense parts: penalty when one of their box axes is vertical.  
*Terms:* dense

**O-DIAG — Diagonal finish 20-45 deg (shop rule)** (L3)  
*Sources:* SH 5.2.5 (20-45 deg); SH 5.4 (flat cosmetic panel 20-30 deg); SH 10.4; HP56 p8 (boat > 20 deg); PB  
*Rule:* Big flat faces tilted 20-45 deg taper start and end of the part (look & feel).  
*packbox:* Big planar faces (>= 3 % of the surface): deviation from the band diag_min..diag_max.  
*Terms:* diag

**O-TIGER — PA12S / PA12W: few planes facing front or rear** (L2)  
*Sources:* HP56 p31  
*Rule:* Tiger stripes: minimise planes facing front or rear (normals along Y).  
*packbox:* PA12S / PA12W only: share of the surface with normals along +-Y.  
*Terms:* tiger

**O-MATSURF — Material-specific horizontal faces** (L2)  
*Sources:* HP56 p30  
*Rule:* PA12W: avoid down-facing surfaces parallel to the bed. PA12FR: avoid horizontal top surfaces.  
*packbox:* PA12W: horizontal down-facing area; PA12FR: capillarity term x1.4.  
*Terms:* matsurf, top

### Placement (per part)

**U-CRIT — Critical part: centre and low** (L1)  
*Sources:* HP56 p11; HP56 p12 Fig 7  
*Rule:* Parts with the highest dimensional requirements (especially in Z) as centred and as low as possible.  
*packbox:* Star = critical: strong XY centre pull and low placement; never moved by the optimizers.  
*Terms:* center, low

**U-GROUP — Grouped or scattered, per part** (L1)  
*Sources:* USER 2026-10-17; HP56 p17 (same level, shuffled XY); HP56 p11 (keep orientation constant); SH 5.5  
*Rule:* Grouped: identical parts in one neighbourhood, on (nearly) the same level, same orientation, not aligned on the same XY lines, small Z-stagger between neighbours. Scattered: copies fill gaps anywhere.  
*packbox:* Per part setting grouping = build / grouped / scattered.  
*Terms:* group, stagger  
*Conflicts:* K6

**P-CENTER — Centre of the platform for sensitive parts** (L2)  
*Sources:* HP56 p7; HP56 p9; HP56 p11; HP56 p14; HP56 p17; HP56 p19; HP56 p28; HP56 p34; SH 3.3; SH 10.2  
*Rule:* Critical, warpage-prone and dense parts and small features as centred as possible; dense parts away from walls and corners; with the 5600 Balanced profile parts that are tall in Z centred (HP56 p14-15). (PA12FR: no massive parts in the centre, HP56 p31.)  
*packbox:* Centre pull for critical / warpage-prone / dense / thin-walled parts and, in Balanced, parts taller than 100 mm in Z (not dense ones in PA12FR); homogeneity keeps them from piling up (K16).  
*Terms:* center  
*Conflicts:* K11, K16

**P-EDGE — Avoid the borders of the bed** (L2)  
*Sources:* HP56 p12 Fig 7; HP56 p28 Fig 25; HP56 p39 (10-15 mm, lava); HP56 p18 flowchart start  
*Rule:* Avoid the borders of the print bed, at least 10-15 mm from the edge.  
*packbox:* Soft cost in the outer border band of the floor for every part.  
*Terms:* center

**P-LOW — Warpage-prone and accurate parts low** (L2)  
*Sources:* HP56 p11; HP56 p14; HP56 p17 (lowest quarter); HP56 p18 flowchart (thin & long: bottom of the bucket)  
*Rule:* Warpage-prone and Z-critical parts as low as possible (flat plates in the lowest quarter).  
*packbox:* Gravity term per part class, independent of the floor-first rule; flat & thin parts aim for the lowest quarter of the build.  
*Terms:* low  
*Conflicts:* K10

### Build level (holistic)

**P-HOMOG — Homogeneous distribution in X, Y and Z** (L4)  
*Sources:* HP56 p5 (more noticeable in Y); HP56 p6 Fig 2; HP56 p9; SH 10.1 p27  
*Rule:* Distribute the parts homogeneously; no dense concentration of large parts in one zone; large cross-sections not adjacent at the same height.  
*packbox:* Holistic cost: variance of the fused area over an XY grid (Y weighted 1.5x).  
*Terms:* homog

**P-JUMPS — No large jumps of the fused area per layer** (L4)  
*Sources:* HP56 p6 Fig 2; SH 5.1.4 (25 % per 5 mm; > 50 % drop in 1-2 mm; A_thin/A_thick < 0.5); SH 8.3.2-8.3.4 (> 40 % per layer unacceptable; near-zero gaps; taper at both ends)  
*Rule:* The fused area changes gradually: <= 25 % per 5 mm, never > 40 % within 1 mm (50 % in Fast mode).  
*packbox:* Cross-section optimizer: its only objective is these jump limits (no peak term); height only as a limit.  
*Terms:* jumps

**P-ZSTAGGER — Z-stagger identical parts** (L3)  
*Sources:* SH 5.5 p17-18; SH 6.3 step 7; SH 11 (systematic defect); HP56 p17 (similar number of parts per level)  
*Rule:* Identical instances offset in Z by 5-10 mm so a single-layer artefact does not hit them all at the same feature height.  
*packbox:* Grouped families: neighbours staggered by zstagger_mm (default 5 mm).  
*Terms:* stagger  
*Conflicts:* K6

**P-NOARRAY — Dense parts not in clear array patterns; shuffle XY** (L2)  
*Sources:* HP56 p15 Fig 12; HP56 p17 (shuffle, printhead load); HP56 p9 (rotation about Z)  
*Rule:* Do not line identical parts up on the same XY coordinates; dense parts not in arrays.  
*packbox:* Grouped copies get jittered XY positions and may rotate about Z.  
*Terms:* group

**P-FLOOR — Floor first only when the volume is scarce** (L5)  
*Sources:* USER 2026-10-17; SH 6.3 best practice (Z compression); HP56 p15 / p19 (short buckets)  
*Rule:* Minimise the build height when the build volume is scarce; with free volume, part quality may use a bit more height.  
*packbox:* Scarcity from a quick compact pre-pack scales the floor weight and the cross-section optimizer's height allowance.  
*Terms:* floor  
*Conflicts:* K7

### Process advice

**B-DENSITY — Packing density** (L5)  
*Sources:* HP56 p5 (8-12 %); HP56 p16 (dense: 8-10 %, > 20 % strongly discouraged); HP56 p19 (mechanical 8-10 %); SH 6.1 (12 % min, 15-22 % optimal, > 30 % risk)  
*Rule:* Target density depends on the source (conflict K5).  
*packbox:* Report and advice.  
*Conflicts:* K5

**B-COOLING — Cooling profile** (L2)  
*Sources:* HP56 p9; HP56 p15 (no fast cooling for warpage-prone; slow +50 %); HP56 p17; HP56 p19-20; HP56 p43  
*Rule:* Natural cooling for look & accuracy; +50 % for warpage-prone parts; fast cooling only for mechanical parts that are not warpage-prone; Extract profile when the job goes to the natural cooling unit.  
*packbox:* Advice; CONFLICT when mechanical parts share a job with warpage-prone ones.

**B-PROFILE — Print profile** (L2)  
*Sources:* HP56 p14-15 (Balanced vs Standard for tall parts); HP56 p16 (Fast for dense PA12); HP56 p33-34 (porosity / bubbles); SH 7  
*Rule:* Profile per job; Fast helps dense parts and sinks, Standard reduces PA12 porosity, Balanced tall parts centred.  
*packbox:* Advice.

**B-CAGE — Small fragile parts in a protection cage** (L2)  
*Sources:* HP56 p37; PB (volume threshold)  
*Rule:* Parts or areas thinner than 3 mm are fragile; enclose small parts in a protection grid (cage).  
*packbox:* Parts below cage_volume are packed into a printed cage.

**B-ENV — Environment and powder** (L2)  
*Sources:* HP56 p4; HP56 p33-35; SH 3  
*Rule:* 20-30 deg C (24-26 optimal, SH), 50-70 % RH for PA12; powder quality; fresh ratio 30 % against porosity.  
*packbox:* Checklist in the report.

## Weights per goal

Each orientation and placement term costs 0 (ideal) to about 1. A part's weight for a term is the share-weighted mix of the three goal columns (Balanced = 1/3 each). Explicit part requirements (face roles, load axis, holes / threads critical) weigh 3 whatever the goal; a critical hole costs the full weight from 10 deg of tilt on.

| term | rule | look & feel | accuracy | mechanical |
|---|---|---|---|---|
| stair | O-STAIR | 2 | 0.3 | 0.2 |
| top | O-CAPIL | 1.2 | 0.3 | 0.2 |
| last | O-LAST | 1.5 | 0.3 | 0.4 |
| first | O-FIRST | 0.8 | 0.2 | 0.3 |
| xsec | O-XSEC | 0.3 | 0.8 | 1 |
| bleed | O-BLEED | 0.5 | 0.6 | 0.3 |
| height | O-HEIGHT | 0.1 | 0.6 | 0.6 |
| warp | O-WARP | 0.4 | 3 | 0.5 |
| long | O-LONG | 1.5 | 2 | 1.5 |
| longy | O-LONGY | 0.2 | 0.5 | 0.2 |
| cyl | O-HOLES | 0.4 | 2 | 0.6 |
| smallup | O-SMALL | 1 | 1 | 0.5 |
| thinwall | O-THINWALL | 0.8 | 0.5 | 0.8 |
| ribs | O-RIBS | 0.3 | 1.5 | 0.5 |
| hollow | O-HOLLOW | 1 | 0.6 | 0.6 |
| dense | O-DENSE | 0.6 | 0.6 | 0.6 |
| diag | O-DIAG | 1 | 0 | 0 |
| tiger | O-TIGER | 1 | 0.2 | 0 |
| matsurf | O-MATSURF | 1 | 0.2 | 0 |
| center | P-CENTER | 0.3 | 1 | 0.3 |
| low | P-LOW | 0.2 | 1 | 0.3 |
| layer | P-JUMPS | 0.5 | 1 | 0.5 |
| homog | P-HOMOG | 0.5 | 0.5 | 0.5 |
| jobh | P-FLOOR | 0 | 0.3 | 1 |

Material and print-profile factors: PA12S capillarity x0.7, PA12FR capillarity x1.4 (HP56 p28, p30); Standard profile: small features up x1.5 (bubbles), Balanced: vertical thin walls x1.5 (porosity) (HP56 p33). Tiger stripes only for PA12S / PA12W; PA12W bottom faces and PA12FR tops only for those materials. Stair-stepping limits: PA12 balanced: 25/15 deg, PA12 fast: 20/10 deg, PA12W balanced: 20/10 deg (up/down, HP56 p24).

## Printing problems shown in colour

`issue_map(part, R)` marks every face that costs penalty in orientation R, with the thresholds of the terms above. The app and the report colour these faces, one colour per problem; a face with several problems shows the first in this order: face, hole, thinwall, smallup, bleed, capil, stair, tiger. Problems of the whole part (warpage, long & thin, dense, cross-section jumps, height) have no face and are listed per part.

| key | problem | rule | colour light / dark | what | fix |
|---|---|---|---|---|---|
| stair | Stair-stepping | O-STAIR | `#2a78d6` / `#3987e5` | shallow slope: visible layer steps (worst at 0-1 deg) | tilt it above the stair limit or make it exactly flat |
| capil | Flat top / first layer | O-CAPIL | `#eb6834` / `#d95926` | horizontal top (capillarity, sinks) or flat bottom in the first 3 mm (start with a small area) | angle the face or start / finish with a small area |
| bleed | Flat overhang | O-BLEED | `#1baf7a` / `#199e70` | down-facing flat area above the part's base: thermal bleed, rough | turn the bulk to the bottom or tilt the overhang |
| thinwall | Thin vertical wall | O-THINWALL | `#eda100` / `#c98500` | wall under the thin-wall limit standing within 15 deg of vertical: porosity (HP first) | tilt the wall more than 15 deg |
| smallup | Fine feature facing up | O-SMALL | `#e87ba4` / `#d55181` | thin detail facing up: bubbles, sinks, abrasion | turn the detail face down |
| hole | Hole / pin not vertical | O-HOLES | `#008300` / `#008300` | cylinder axis more than 15 deg from Z: oval holes, faceted pins | stand the axis upright |
| face | Required face wrong way | U-FACE | `#6250d6` / `#9085e9` | a face role picked on the part points the wrong way or lies in the stair band | re-orient or change the face role |
| tiger | Tiger stripes | O-TIGER | `#e34948` / `#e66767` | PA12S / PA12W: plane facing the front or rear (Y) | turn the plane away from Y |

## Conflicts and how they are resolved

**K1 — Large thin flat panels: flat or tilted 3-5 deg**  
*HP:* HP56 p14: big thin parts flat where warpage is the main concern; p18 flowchart: big thin part horizontal; p24: a real tilt of 0-1 deg gives clear lines.  
*Shop:* SH 2.1.1 / 5.1.3 / 5.4 / 11: thin flat panels (> 100 mm span, < 3 mm, or a flat face > 80 cm2) tilted 3-5 deg, 'do not lay flat'.  
*HP first:* Accuracy / warpage: flat. Look & feel: >= 20-25 deg (stepping, capillarity).  
*Shop first:* Flat panels tilted 3-5 deg for accuracy; look & feel still >= 20-25 deg.

**K2 — Thin & long parts: on the side or flat**  
*HP:* HP56 p18 flowchart: minimize Z; big part horizontal, small part 'vertical (sideways)' - on its side, as p15 / p17 explain for small thin parts; p14: along Y.  
*Shop:* SH 5.4: long thin rods / bars horizontal, vertical rods whip above 10:1.  
*HP first:* Long axis horizontal along Y; a small strip stands on its edge, a big one (> big_part_mm) lies flat. (Earlier packbox versions stood small parts on end - a misreading.)  
*Shop first:* Long axis horizontal along Y; strips as the other rules decide.

**K3 — Start small vs. bulk at the bottom**  
*HP:* HP56 p28-29 Fig 27: start and finish with small areas (capillarity); p26 Fig 23: a big section above a narrow base causes thermal bleed - bulk at the bottom. HP56 holds both.  
*Shop:* SH 5.2.5: start small and finish small; SH 5.1.4: no mushrooming (wide over narrow).  
*HP first:* Both terms on (first area and overhang); the goal weights decide for mushroom shapes.  
*Shop first:* Same.

**K4 — Raised (embossed) text: face down or up**  
*HP:* HP56 p7-8 Fig 4: embossed text face down, debossed face up. HP56 p11 says the opposite for embossed text (probably a typo; p7 and Fig 4 agree with each other).  
*Shop:* SH 5.4: engraved face upward for raised and recessed text; SH 5.2.6: vertical walls for lettering.  
*HP first:* Embossed text faces down (p7, Fig 4).  
*Shop first:* Embossed text faces up.

**K5 — Packing density target**  
*HP:* HP56 p5: 8-12 %; dense and mechanical jobs 8-10 %; > 20 % strongly discouraged.  
*Shop:* SH 6.1: 12 % minimum, 15-22 % optimal, > 30 % risky.  
*HP first:* Advice against 8-12 % (dense / mechanical 8-10 %).  
*Shop first:* Advice against 15-22 %.

**K6 — Identical parts: same level or Z-staggered**  
*HP:* HP56 p17: a similar number of parts at each level, shuffled in XY; Fig 13: plates side by side at one Z.  
*Shop:* SH 5.5: never the same Z range; offset instances 5-10 mm (its own 'good' figure still overlaps).  
*HP first:* USER 2026-10-17: grouped parts stay in one neighbourhood on nearly the same level with a zstagger_mm offset between XY neighbours (a partial overlap is accepted).  
*Shop first:* Same (the owner's decision covers both).

**K7 — Build height first or part quality first**  
*HP:* HP56 p15 / p19: short buckets for dense, warpage-prone and mechanical jobs; p18: minimise Z dimension.  
*Shop:* SH 6.3: minimising the total build height always takes priority.  
*HP first:* USER 2026-10-17: the floor rule and build height count only when the volume is scarce; with free volume the optimizers may use a bit more height for quality.  
*Shop first:* Same.

**K8 — Cosmetic faces: face down or steep**  
*HP:* HP56 p7: visible part upside down; down-facing faces are smooth when tilted > 10 deg (15 deg) or flat.  
*Shop:* SH 5.2.1 / 12: face down (agrees); SH 5.1.2: cosmetic and mating surfaces > 45 deg from horizontal; SH 5.3 step 5: 'primary cosmetic face is top-facing' (contradicts SH 5.2.1 and its irradiance table).  
*HP first:* Face down.  
*Shop first:* Face down (SH 5.3 step 5 treated as an error in the handbook).

**K9 — Thin walls: inclined or face-down**  
*HP:* HP56 p32: inclining more than 15 deg from vertical helps (PA12W); p34: avoid vertical thin walls.  
*Shop:* SH 3.3 / 10.6: thin walls face-down rather than at an angle (but SH 5.4 tilts thin panels 3-5 deg).  
*HP first:* Only near-vertical thin walls cost.  
*Shop first:* Thin walls should lie horizontal.

**K10 — Dense, sink-prone parts: low or top quarter**  
*HP:* HP56 p33: top quarter of the bucket may reduce sinks; p11 / p14: accurate and warpage-prone parts low; p14: warpage overflow at the top over the core with extra white layers; p38: PA12S lava at the top.  
*Shop:* -  
*HP first:* No height preference for dense parts unless they are warpage-prone or critical.  
*Shop first:* Same.

**K11 — Massive parts in the centre**  
*HP:* HP56 p7 / p19 / p28: dense parts centred, away from walls; p31 (PA12FR): avoid massive parts in the centre.  
*Shop:* SH 10.2: elephant-skin parts centred.  
*HP first:* PA12FR: no centre pull for dense parts; other materials: centre.  
*Shop first:* Same.

**K12 — 3-5 deg tilt vs. the stair-stepping band**  
*HP:* HP56 p7 / p24 / p28: up-facing big flat areas below 20-25 deg and down-facing below 10-15 deg step.  
*Shop:* SH 5.1.3 / 10.4: 3-5 deg tilt (5 deg 'as a minimum' against capillarity).  
*HP first:* Tilts below the stair limits only where the warpage rule (accuracy) outweighs stepping.  
*Shop first:* 3-5 deg allowed for flat panels; other faces keep the stair limits.

**K13 — Minimum part-to-part gap 5 or 3 mm**  
*HP:* HP56 p5: 5 mm minimum.  
*Shop:* SH 6.2: 3 mm minimum, 5 mm recommended for PA12, 6 mm TPU.  
*HP first:* Default 5 mm; the app never goes below 3 mm.  
*Shop first:* Default 5 mm, 3 mm allowed.

**K14 — Vertical gap between stacked parts**  
*HP:* HP56 p5: 5 mm in every direction; p7 / p33: > 10 mm around sink / bubble-prone parts, especially above.  
*Shop:* SH 6.2: 3 mm between the top of the lower and the bottom of the upper part.  
*HP first:* The gap is the same in every direction (>= gap); dense parts 10 mm.  
*Shop first:* Same.

**K15 — Margin to the walls**  
*HP:* HP56 p39: avoid the 10-15 mm edge (PA12S lava); p5 / p7 / p28: empty margin for big and dense parts.  
*Shop:* SH 6.2: >= 10 mm from the side walls for every part.  
*HP first:* 10 mm hard limit for all parts; a soft border band to ~15 mm.  
*Shop first:* Same.

**K16 — Many parts want the centre**  
*HP:* HP56 p7 / p11 / p14 / p28 / p34: critical, warpage-prone, dense and small-feature parts centred; p5: distribute homogeneously, big parts must not heat small neighbours.  
*Shop:* SH 10.1: spread large parts across X, Y and Z; SH 3.3 / 10.2: small features and dense parts centred.  
*HP first:* Centre pull by class (critical x3) plus a homogeneity cost: the centre is shared, not packed.  
*Shop first:* Same.

**K17 — Small thin parts: sideways or not vertical**  
*HP:* HP56 p15 / p17 / p18: a small thin part may stand sideways along Y (warpage); p30-34: avoid vertical thin walls (porosity, bubbles; PA12W colour).  
*Shop:* SH 10.6: thin walls face-down.  
*HP first:* Accuracy weights favour flat or sideways; look & feel and PA12W push away from vertical.  
*Shop first:* Thin walls lie flat.

**K18 — Holes / features in XY vs. tilting**  
*HP:* HP56 p11: critical features in XY, pins and holes vertical; p8 / p15 / p28: tilt > 20 deg for look, dense parts and abraded tops; p9: an explicit trade-off; p40: rotation about Z keeps XY accuracy.  
*Shop:* SH 5.4: bores, threads, gears vertical; SH 5.2.5: tilt 20-45 deg.  
*HP first:* The goal mix decides (accuracy: holes vertical; look: tilt); 'holes critical' x3.  
*Shop first:* Same.

**K19 — Grouped copies: one orientation or varied Z rotation**  
*HP:* HP56 p11: keep orientation constant (repeatability); p9: vary rotations about Z for the printheads; p14: long parts along Y.  
*Shop:* -  
*HP first:* Grouped copies share the orientation up to a rotation about Z; long warpage-prone parts keep Y.  
*Shop first:* Same.

**K20 — Shafts vertical vs. long rods horizontal**  
*HP:* HP56 p11: pins and holes vertical; p18: big thin & long parts horizontal.  
*Shop:* SH 5.1.1: shaft torque axis vertical; SH 5.4: long rods horizontal above 10:1.  
*HP first:* Thin & long (>= 10:1): the long rule decides; a load axis or 'holes critical' set on the part overrides.  
*Shop first:* Same.

**K21 — Flowcharts taken literally skip rules**  
*HP:* HP56 Fig 6 / Fig 15: some branches skip the small-feature and dense checks.  
*Shop:* -  
*HP first:* Rules are additive: every rule applies to every part, weighted by its goal.  
*Shop first:* Same.

**K22 — O-ring groove up vs. sealing faces down**  
*HP:* -  
*Shop:* SH 5.4: O-ring groove face up; SH 5.2.1: sealing faces face down.  
*HP first:* Separate face roles: 'groove' faces up, 'datum' (sealing) faces down.  
*Shop first:* Same.

**K23 — PA12W: cosmetic face down but no faces parallel to the bed**  
*HP:* HP56 p7: visible faces down; p29-30 (PA12W): avoid down-facing faces parallel to the bed.  
*Shop:* -  
*HP first:* PA12W: cosmetic faces down and tilted >= 10-15 deg.  
*Shop first:* Same.

**K24 — Fused-area thresholds**  
*HP:* HP56 p6: avoid drastic changes (no number).  
*Shop:* SH 5.1.4: 25 % per 5 mm, > 50 % loss in 1-2 mm, A_thin/A_thick < 0.5, TPU 40 % per 5 mm (called 'stricter' but looser); SH 8.3: > 40 % in one layer / < 1 mm (50 % in Fast mode), ~25 % per layer.  
*HP first:* Build: > 40 % within 1 mm (50 % Fast) and > 25 % per 5 mm are violations. Part: thin/thick < 0.5 per layer and > 25 % per 5 mm (TPU too: the stricter value).  
*Shop first:* Same.

**K25 — Per-layer density band vs. tapering ends**  
*HP:* HP56 Fig 2d: a flat plateau.  
*Shop:* SH 8.3.2: 15-22 % on every layer, but tapering at both ends.  
*HP first:* The band is reported for the middle 60 % of the build height only.  
*Shop first:* Same.

**K26 — Thin cosmetic panel: 3-5 deg or 20-30 deg**  
*HP:* HP56 p8: cosmetic parts > 20 deg.  
*Shop:* SH 5.4: thin panel 3-5 deg; flat cosmetic panel 20-30 deg.  
*HP first:* The goal mix decides (look: >= 20 deg).  
*Shop first:* Look: 20-30 deg; accuracy: 3-5 deg.

**K27 — One print mode / cooling / energy per job**  
*HP:* HP56 p9 / p15 / p19-20: natural cooling, +50 % for warpage-prone, fast cooling for mechanical; p16 Fast for dense PA12; p33 Standard for sinks; energy up for elephant skin, down for bleed / sinks / hot spots.  
*Shop:* SH 7 / 10.3: Fast for dense parts, Standard or Quality (not Fast) for thin walls.  
*HP first:* CONFLICT advice when the parts of one job need opposite settings; split the job.  
*Shop first:* Same.

**K28 — Assembly clearance 0.7 or 0.5 mm**  
*HP:* HP56 p26 / p45: 0.7 mm.  
*Shop:* SH 6.2: 0.5 mm (TPU > 0.8 mm).  
*HP first:* Design advice only (packbox does not change part geometry).  
*Shop first:* Same.

**K29 — TPU and PA12 in one build**  
*HP:* -  
*Shop:* SH 2.2.1: avoid mixing; the mixed-build box on SH p6 is struck out ('not how we operate'); SH 6.2 table still lists a 10 mm buffer.  
*HP first:* One material per job.  
*Shop first:* Same.

**K30 — Dense gap 10 or 15 mm**  
*HP:* HP56 p5 / p27 / flowcharts: > 10 mm; p16: > 10-15 mm; Fig 1 drawn at 15 mm.  
*Shop:* SH 10.2: >= 10 mm.  
*HP first:* Default 10 mm (setting dense_gap); advice suggests more for many massive parts.  
*Shop first:* Same.

## Terms the guides do not define, and how packbox quantifies them

| term | packbox |
|---|---|
| dense part | HP56 says walls > 10 mm (flowcharts), > 15 mm (p5), 15-20 mm (p15). packbox: at least half of the material lies inside walls thicker than dense_wall (default 10 mm): the part of the solid that balls of that diameter fill (voxel distance transform, near-limit voxels by their distance to the surface). Half, because the dense rules are about thermal mass: a part with a few thick bosses but 4 mm walls elsewhere is not dense. |
| big part | HP56 p18 does not define it. packbox: longest dimension > big_part_mm (default 200 mm, HP17's threshold). |
| thin & long | Longest / middle dimension >= 10 (HP56 p13). |
| flat & thin | Middle / smallest dimension >= 10 (HP56 p11). |
| flat panel | Flat & thin with span >= 100 mm or a planar face >= 80 cm2 (SH 5.1.3). |
| small feature / thin wall | Opposite faces closer than thin_wall_mm (default 2 mm, HP56 p33). |
| last / first area | Near-horizontal planar faces reaching into the top / bottom 3 mm of the part. |
| scarce volume | Height needed by a compact pre-pack / usable box height (>= 0.8 scarce, <= 0.4 relaxed). |
| tall in Z (Balanced) | Height in the chosen orientation > 100 mm and larger than its XY size. |
| level (similar number of parts per level) | Bands of the height of the family's parts. |
| neighbour (Z-stagger) | Copies of one family whose XY footprints are closer than their own size. |
| not detectable | Gears, O-ring grooves, snap fits, threads without cylinders, cups and text are not recognised automatically: mark them with face roles, a load axis or 'holes critical'. |

