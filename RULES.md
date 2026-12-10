# Rule book of knapsack 6.3

This file is generated from `knapsack_rules.py` by `docs/gen_rules_md.py`; edit the code, not this file.

## Sources

| key | document |
|---|---|
| HP56 | HP Jet Fusion 5600 Series - Process recommendations for part quality (Technical Newsletter, Ed. 3, Aug 2026) |
| HP17 | HP Multi Jet Fusion printing tips and tricks (2017), hosted by Cimquest / Endeavor 3D (excerpts) |
| HPDG | HP design guide 'Design for MJF parts' (2018), hosted by Ajatec (excerpts) |
| HPSS | HP SmartStream 3D Build Manager user guide (excerpts) |
| HP1200 | HP Jet Fusion 1200 product page / FAQ (excerpts) |
| FAM-TPU | Forward AM - Business and Technology Overview of Ultrasint TPU01 (2023, excerpts) |
| PB | knapsack default (HP gives no number; adjustable) |
| USER | shop owner's decision given to knapsack |
| RM | RapidMade, MJF Ultimate Guide ch. 4-5 (HP certified Multi Jet Fusion provider; restates HP's 2019 build guidance; rapidmade.com, Nov 2026) |

HP56 page numbers are the PDF pages of the HP document; HP56 is quoted from the document itself. The other HP and HP-partner documents could only be read as search excerpts so far: the table above calls them excerpts, every statement taken from them is marked 'excerpt' (rule sources, conflicts, definitions), and their wording and page are to be checked. PB marks knapsack defaults for numbers HP does not give - they are settings.

## Hierarchy: which rule wins

When two rules pull a part in different directions, the higher level wins. Inside levels 2 and 3 the rules are weighed against each other with the part's goal mix (look & feel / accuracy / mechanical), see the weight table.

| level | meaning |
|---|---|
| L0 | Hard constraint (never traded): box, clearances, gaps, nested parts can be taken out |
| L1 | Explicit part requirement (weight 3, any goal) |
| L2 | Official HP guide for the 5600 (HP56) |
| L3 | Other HP / HP-partner documents - only where HP56 is silent |
| L4 | Build-level thermal homogeneity / fused-area smoothness |
| L5 | Productivity (height, density) - binding only when the volume is scarce |

HP56 (the guide for the 5600) wins over the other HP and partner documents; they only fill in where HP56 is silent. Decisions of the owner (USER) are explicit requirements.

## Rules

### Hard constraints

**C-BOX — Inside the printable volume, away from walls, floor and ceiling** (L0)  
*Sources:* HP56 p39 (avoid the 10-15 mm edge: lava); HP56 p28 Fig 25; HP17 (avoid the borders; excerpt); RM ch. 5 (10-20 mm between parts and the walls of the build volume); USER 2026-12-02 (floor 10 mm); PB (ceiling 10 mm: HP gives no number)  
*Rule:* Avoid the borders of the build unit: parts at least 10 mm (up to 15 mm) from the side walls. HP56 gives no number for the floor and the top; HP's 2019 guidance (RM ch. 5) says 10-20 mm from the walls of the build volume.  
*knapsack:* Hard limits wall_xy (default 10 mm, HP56 p39), wall_z (10 mm, RM ch. 5 / USER) and wall_top (10 mm, a knapsack default); every placement is checked on the mesh.  
*Conflicts:* K15

**C-GAP — Part-to-part clearance** (L0)  
*Sources:* HP56 p5 (5 mm); HPDG (3 mm; 2 mm for parts of about 1 cm3; excerpt); HP1200 (about 3 mm; excerpt)  
*Rule:* Minimum 5 mm between parts. HP's design guide allows 3 mm (2 mm for tiny parts; excerpt). A pair uses the larger of its two requirements.  
*knapsack:* Exact mesh-to-mesh distance (FCL) for every pair >= max(gap_i, gap_j); default 5 mm, never below 3 mm.  
*Conflicts:* K13, K14

**C-DENSEGAP — Dense / big / sink-prone parts further apart** (L0)  
*Sources:* HP56 p5 (>10 mm); HP56 p7 (sinks, bubbles: >10 mm, esp. above); HP56 p16 (10-15 mm); HP56 p27 (big parts >10 mm); HP17 (>= 10 mm for dense parts and elephant skin; excerpt)  
*Rule:* Dense parts (walls thicker than ~10 mm) at least 10 mm from any neighbour.  
*knapsack:* dense_gap (default 15 mm: HP56 p16 10-15 mm, Fig 1 drawn at 15 mm; RM ch. 5) for parts classed dense; the pair rule applies it to all their neighbours.  
*Conflicts:* K30

**C-PARALLEL — Many identical flat parts with parallel main faces = dense** (L0)  
*Sources:* HP56 p19  
*Rule:* Many same-shape parts tightly packed with their main surfaces parallel: treat them as dense and increase the distance between them (mechanical properties).  
*knapsack:* Flat & thin parts with qty >= 4 and a mechanical share >= 50 % get the dense gap.

**P-NEST — Nested parts can be taken out after unpacking (detangling)** (L0)  
*Sources:* USER 2026-10-19 (smaller parts in the large cavities of other parts, provided they can be detangled after unpacking); HP56 p11 (unfused powder accumulates in small cavities and has to be removed by bead-blasting: why a cavity behind a narrow opening counts as closed; HP gives no rule for parts inside other parts); PB (straight extraction along the 26 lattice directions or the parts' own axes, the part gap as clearance; cavities behind openings below 15 mm closed: knapsack defaults)  
*Rule:* Smaller parts may lie in the open cavities of larger parts (bowls, boxes, tubes, frames) when, and only when, each of them can be taken out of its host after unpacking: a straight path along which it leaves the host's bounding box without touching the host, keeping the part gap. Closed cavities and interlocking positions (behind a lip, a ring around a peg) are never used. A layout with a part that cannot be taken out is invalid.  
*knapsack:* Every pair of parts whose bounding boxes overlap must come apart along one straight path that keeps the pair's gap (the relation is symmetric: the inner part leaving the host is the host leaving it). Voxel model: closed voids are solid, a cavity behind an opening narrower than nest_min_cavity_mm (default 15 mm) is closed, the other open cavities stay free (nest_cavities on, the default; off: everything a part encloses along a straight line is closed). Precise cavities: a copy that fits nowhere at the packer's voxel spacing (v6: about the gap, `packer_spacing`; v5: about 1.5-2 x the gap) searches the cavities of the placed parts (its voxel box inside a part's box) at a tight spacing (the voxel dilation one voxel smaller), every position confirmed by the exact gap check; a copy of a grouped family always weighs those positions against its others, and the level merge tries them too. Every placement and every move (greedy, the optimizer's exact decodes, compaction, level merge, slide, cross-section pass, settle; the coarse decoder's estimates are not tested - every layout it proposes is decoded exactly): one of the 26 lattice directions along which the copy, moved voxel by voxel, never meets the neighbour dilated by the gap - with a 4-voxel margin no further test, else an exact FCL sweep; when every lattice direction is blocked, the axes of the two parts (a turned host) are swept. Final check: every such pair is swept with FCL (every sample at least the gap + 0.1 mm, steps short enough that the path in between keeps the gap), and the whole layout must come apart part by part: the parts taken out one after the other, each with one straight move that keeps the gap to every part still there whose box overlaps its own (a set locked together, like three rings of which no two are linked, is invalid too; such a part is left out as a last resort, the layout editor marks the set invalid); summary 'nesting' lists every copy with at least half of its surface in the convex hull of a larger part, with its host and the direction it comes out. Nesting only adds room: it changes no orientation, grouping or term of J.

### Orientation (per part)

**U-FACE — Face roles picked on the part** (L1)  
*Sources:* HP56 p7 (visible part upside down); HP56 p7-8 Fig 4 (embossed down, debossed up); HP56 p10 look flowchart; HP56 p24 (down-facing surfaces are smoother)  
*Rule:* Cosmetic, datum and sealing faces face down (the smoothest side); debossed text faces up; embossed text faces down. A down-facing face should be exactly horizontal or tilted more than 10 deg (15 deg in Balanced) to avoid stepping.  
*knapsack:* Face regions grown from the picked point over smooth edges (clear edges are boundaries). Penalty = area-weighted 'wrong-facing' share of the region + stepping band; weight 3, any goal.  
*Terms:* faces  
*Conflicts:* K4, K8, K23

**U-HOLES — Holes / threads critical** (L1)  
*Sources:* HP56 p11 Fig 7; HP56 p16 (holes in the XY plane); HP17 (cylinders vertical; excerpt)  
*Rule:* Precision bores, threads, gears: axis vertical (round in the XY plane).  
*knapsack:* Per part 'holes / threads critical' adds an L1 term with weight 3 whatever the goal: the share of hole axes (all cylinder axes if no hole is found) tilted from Z, full from 10 deg on.  
*Terms:* holes  
*Conflicts:* K18

**U-LOAD — Main load axis in the XY plane** (L1)  
*Sources:* USER (set on the part)  
*Rule:* The direction of highest service stress set on the part lies in the XY plane (the owner's requirement; HP56 states no build-direction dependence of the mechanical properties).  
*knapsack:* Optional per part load axis (in part coordinates); penalty |load axis . z|, weight 3.  
*Terms:* load  
*Conflicts:* K20

**O-STAIR — Stair-stepping on shallow surfaces** (L2)  
*Sources:* HP56 p7; HP56 p24 (25 deg up / 15 deg down in Balanced / Standard profiles); HP17 (> 20 deg; excerpt)  
*Rule:* Avoid up-facing surfaces below ~20 deg (25 deg in Balanced/Standard) and down-facing below ~10 deg (15 deg); down-facing surfaces are smoother. A part 'flat' but really tilted 0-1 deg shows clear lines.  
*knapsack:* Area share of up-facing faces in (0, theta_up) x1 and of down-facing faces in (0, theta_down) x0.3, plus x2 for any face tilted 0-1 deg (such a face counts x3 facing up, x2.3 facing down).  
*Terms:* stair  
*Conflicts:* K1

**O-CAPIL — Capillarity: small horizontal top areas** (L2)  
*Sources:* HP56 p28; HP17 (tilt against capillarity on top faces; excerpt)  
*Rule:* Large areas parallel to the XY plane facing up show capillarity: rotate the part.  
*knapsack:* Near-horizontal up-facing area anywhere (weight fades from 2 deg to theta_up).  
*Terms:* top  
*Conflicts:* K1

**O-LAST — Finish with a small area (abraded tops, sinks)** (L2)  
*Sources:* HP56 p7; HP56 p10 look flowchart (rotate > 20 deg); HP56 p18 accuracy flowchart; HP56 p28 (abraded tops, 45 deg); HP56 p33 (sinks); HP17 (finish with a small area to fuse; excerpt)  
*Rule:* If the part finishes with a big area to fuse, rotate it > 20 deg (accuracy: only if the last-layer surface matters).  
*knapsack:* Near-horizontal up-facing planar faces reaching into the top band of the part (3 mm; a quarter of its height for a part lower than 12 mm), whole face counted.  
*Terms:* last

**O-FIRST — Start small** (L2)  
*Sources:* HP56 p28-29 Fig 27 (start and finish with small areas: capillarity); HP17 (start with a small area to fuse; excerpt)  
*Rule:* The first cross-section of a part should be small, like the last one.  
*knapsack:* Near-horizontal down-facing planar faces reaching into the bottom band of the part (3 mm; a quarter of its height for a part lower than 12 mm).  
*Terms:* first  
*Conflicts:* K3

**O-XSEC — The part's own cross-section changes gradually** (L2)  
*Sources:* HP56 p6 Fig 2 (avoid drastic changes of the printed area per layer); HP56 p13 (abrupt cross-section changes are warpage-prone); PB (thresholds)  
*Rule:* Orient each part so its own fused area per height changes gradually. HP gives no number; knapsack uses a thin/thick ratio of 0.5 between neighbouring layers and 25 % per 5 mm (adjustable defaults).  
*knapsack:* Profile of the part per 1-2 mm in the candidate orientation (interior only; start and end are O-FIRST / O-LAST). Computed for the short list of best candidates (it is the slowest term).  
*Terms:* xsec  
*Conflicts:* K24

**O-BLEED — No big mass above a narrow base (thermal bleed)** (L2)  
*Sources:* HP56 p26 Fig 23  
*Rule:* A large section printed above a narrow base bleeds onto its underside: put the bulk at the bottom.  
*knapsack:* Near-horizontal down-facing area that starts above the bottom band of the part (O-FIRST's band: an overhang over powder).  
*Terms:* bleed  
*Conflicts:* K3

**O-HEIGHT — Minimise the part's Z dimension** (L2)  
*Sources:* HP56 p18 accuracy flowchart (start: minimize Z dimension); HP56 p19-20 (short jobs)  
*Rule:* Accuracy and mechanical parts: minimise the height of the part.  
*knapsack:* Part height / its own longest dimension (spin about Z never changes it).  
*Terms:* height

**O-WARP — Flat & thin parts (warpage)** (L2)  
*Sources:* HP56 p11 (aspect > 10:1); HP56 p14 (big thin parts flat); HP56 p15 / p17 (small thin: sideways); HP56 p16-17 honeycomb (angle slightly against capillarity); HP17 (aspect > 10:1: low, centred; excerpt)  
*Rule:* Big thin parts flat (parallel to XY) where warpage is the concern; small thin parts may stand sideways along Y. Angle slightly against capillarity only if that matters more than accuracy.  
*knapsack:* Distance of the orientation from the rule's targets (flat or sideways).  
*Terms:* warp  
*Conflicts:* K1, K17

**O-LONG — Thin & long parts** (L2)  
*Sources:* HP56 p13 (aspect > 10:1); HP56 p18 accuracy flowchart (minimize Z; big: horizontal, small: vertical (sideways)); HP56 p14 (along Y); HP56 p15 / p17 (small thin parts on their side); HP17 (200 mm; excerpt)  
*Rule:* Minimize Z, long parts along Y; big -> horizontal (flat), small -> 'vertical (sideways)', i.e. on its side; natural cooling +50 %, bottom of the bucket.  
*knapsack:* Long axis horizontal. A strip (mid >= 1.5 x thin dimension) stands on its edge when small and lies flat when big. 'Big' = longest dimension > big_part_mm (default 200 mm, from HP17 - excerpt; HP56 does not define it).  
*Terms:* long  
*Conflicts:* K2, K20

**O-LONGY — Long parts along Y** (L2)  
*Sources:* HP56 p14  
*Rule:* Place long parts preferably along the Y axis (X is the carriage direction).  
*knapsack:* For horizontal thin & long and big flat parts: share of the long axis along X.  
*Terms:* longy

**O-HOLES — Holes, pins and cylinders vertical** (L2)  
*Sources:* HP56 p11 Fig 7; HP56 p16 (holes in the XY plane); HP17 (cylinders vertical; excerpt)  
*Rule:* Pins and holes with critical diameters: axis vertical, diameter in the XY plane.  
*knapsack:* Cylinder and hole axes from STEP faces or mesh facet strips.  
*Terms:* cyl  
*Conflicts:* K18, K20

**O-SMALL — Small features upside down** (L2)  
*Sources:* HP56 p7; HP56 p10 look flowchart; HP56 p11; HP56 p33 (bubbles: up-facing features <= 2 mm)  
*Rule:* Pins, thin walls and other small features (~2 mm or less) placed upside down (pointing down).  
*knapsack:* Thin regions (opposite faces <= thin_wall_mm, default 2 mm): penalty when they sit above the part centre.  
*Terms:* smallup

**O-THINWALL — Thin walls not vertical** (L2)  
*Sources:* HP56 p32 (PA12W: >15 deg from vertical); HP56 p34 (porosity)  
*Rule:* Avoid printing thin walls vertical; inclining them more than 15 deg helps.  
*knapsack:* Thin-wall area within 15 deg of vertical.  
*Terms:* thinwall  
*Conflicts:* K17

**O-RIBS — Ribs on large flat areas face down** (L2)  
*Sources:* HP56 p14 Fig 11  
*Rule:* Ribs on large flat areas: place them upside down so they start cooling before the thick plane.  
*knapsack:* Ribbed flat parts: the big flat face should face up.  
*Terms:* ribs

**O-HOLLOW — Hollow enclosed parts not flat (hot spots)** (L2)  
*Sources:* HP56 p35-36  
*Rule:* Hollow enclosed parts: avoid flat surfaces parallel to the XY plane.  
*knapsack:* Parts with an enclosed cavity: horizontal area share (up and down).  
*Terms:* hollow

**O-DENSE — Dense parts at an angle** (L2)  
*Sources:* HP56 p15  
*Rule:* Dense parts are printed at an angle, not along clear array patterns.  
*knapsack:* Dense parts: penalty when one of their box axes is vertical.  
*Terms:* dense

**O-RAMP — Start and end with a small fused area** (L2)  
*Sources:* HP56 p6 (avoid drastic changes of the printed area per layer); HP56 p28-29 Fig 27 (start and finish with small areas); RM ch. 5 (dense parts at an angle); USER 2026-12-02 (start and end every part with a small cross-section, so a stack of parts keeps the build's area per layer smooth)  
*Rule:* Orient a part so that its fused area per layer starts small and ends small - an edge or a corner first and last rather than a flat face: the build's area per layer then ramps up and down at every part instead of jumping, also where parts are stacked.  
*knapsack:* The fused area in the part's first and last 3 mm (a quarter of a part lower than 12 mm; three slices each) against the larger of its mean cross-section and the face of a cube of its volume: 0 = a point or an edge, 1 = a full face; mean of both ends. Closed meshes only. No credit for a token tilt: a main flat face tilted only within its stair-stepping band is measured levelled, and a thin & long part with its long axis horizontal (it earns the ramp by a roll about that axis). The quality filter keeps the best orientations with and without this term (K32), so the build's objective chooses per copy.  
*Terms:* ramp  
*Conflicts:* K3, K32

**O-TIGER — PA12S / PA12W: few planes facing front or rear** (L2)  
*Sources:* HP56 p31  
*Rule:* Tiger stripes: minimise planes facing front or rear (normals along Y).  
*knapsack:* PA12S / PA12W only: share of the surface with normals along +-Y.  
*Terms:* tiger

**O-MATSURF — Material-specific horizontal faces** (L2)  
*Sources:* HP56 p30; FAM-TPU (TPU: avoid large horizontal cross-sections; excerpt)  
*Rule:* PA12W: avoid down-facing surfaces parallel to the bed. PA12FR: avoid horizontal top surfaces. TPU (not covered by HP56; Forward AM, excerpt): avoid large horizontal cross-sections.  
*knapsack:* PA12W: horizontal down-facing area; PA12FR: capillarity term x1.4; TPU: horizontal area (up and down).  
*Terms:* matsurf, top  
*Conflicts:* K23, K31

### Placement (per part)

**U-CRIT — Critical part: centre and low** (L1)  
*Sources:* HP56 p11; HP56 p12 Fig 7  
*Rule:* Parts with the highest dimensional requirements (especially in Z) as centred and as low as possible.  
*knapsack:* Star = critical: strong XY centre pull and low placement - its bottom above the floor clearance costs per 100 mm in the placement and in J, not per box height; never moved by the optimizers.  
*Terms:* center, low

**U-GROUP — Grouped or scattered, per part** (L1)  
*Sources:* USER 2026-10-17; USER 2026-12-07 (the bottoms of a level staggered a few mm); HP56 p17 (a similar number of parts at each level; shuffle so they do not line up along the same XY coordinates); HP56 p11 (keep the orientation constant); HP56 p9 (rotation about Z)  
*Rule:* Grouped: identical parts side by side in one neighbourhood, with their bottoms in one plane - or staggered within a band of a few mm (setting, default 10 mm), so their start is a ramp, not one step of the fused area - in the same orientation up to a rotation about Z, shuffled so they do not line up along the same XY coordinates. If one level is full, the next level holds a similar number. Scattered: copies fill gaps anywhere.  
*knapsack:* Per part setting grouped / scattered. Grouped copies: neighbourhood pull; while placing, a position off a level that still has room costs a fixed step, and a room look-ahead keeps a copy from taking the space the next copy of its level needs; a level holds a grid of copies side by side (best locked Z spin). In J each base level beyond the needed ones costs 500 and each copy outside the family's up axis 200 (J1: above every soft term); spread and balance are soft terms. After compaction a level merge re-places two under-filled levels together on one layer (a plate or long thin part no higher than the higher of the two, unless it stays in the lowest quarter); later passes move a family only as a whole. A level is a plane (bottoms within 1 mm) or, with the stagger band, every bottom up to the band above the level's lowest; while placing a copy may join a level anywhere in its band and the fused-area term picks the height.  
*Terms:* group  
*Conflicts:* K6, K19, K36

**P-CENTER — Centre of the platform for sensitive parts** (L2)  
*Sources:* HP56 p7; HP56 p9; HP56 p11; HP56 p14; HP56 p17; HP56 p19; HP56 p28; HP56 p34; HP17 (aspect > 10:1: centred; excerpt)  
*Rule:* Critical, warpage-prone and dense parts and small features as centred as possible; dense parts away from walls and corners; with the 5600 Balanced profile parts that are tall in Z centred (HP56 p14-15). (PA12FR: no massive parts in the centre, HP56 p31.)  
*knapsack:* Centre pull for critical / warpage-prone / dense / thin-walled parts and, in Balanced, parts taller than 100 mm in Z (not dense ones in PA12FR); homogeneity keeps them from piling up (K16).  
*Terms:* center  
*Conflicts:* K11, K16

**P-EDGE — Avoid the borders of the bed** (L2)  
*Sources:* HP56 p12 Fig 7; HP56 p28 Fig 25; HP56 p39 (10-15 mm, lava); HP56 p18 flowchart start; HP17 (avoid the borders; excerpt)  
*Rule:* Avoid the borders of the print bed, at least 10-15 mm from the edge.  
*knapsack:* Soft cost in the outer border band of the floor for every part.  
*Terms:* center  
*Conflicts:* K15

**P-LOW — Warpage-prone and accurate parts low** (L2)  
*Sources:* HP56 p11; HP56 p14; HP56 p17 (lowest quarter); HP56 p18 flowchart (thin & long: bottom of the bucket); HP17 (aspect > 10:1: low; excerpt); USER 2026-12-02 (thin & long parts low, but on a staircase: not all starting on one layer)  
*Rule:* Warpage-prone and Z-critical parts as low as possible (flat plates in the lowest quarter).  
*knapsack:* Gravity term per part class, independent of the floor-first rule; flat & thin parts aim for the lowest quarter of the build; thin & long parts for a band of LONG_BAND (15 mm) above the floor clearance - free inside it, steep above it (per 100 mm, in the placement and in J) - where they start on a staircase: two of them whose bottoms are closer than 2.5 mm cost, so their starts and ends do not add up on one layer of the build.  
*Terms:* low  
*Conflicts:* K10, K32

### Build level (holistic)

**P-HOMOG — Homogeneous distribution in X, Y and Z** (L4)  
*Sources:* HP56 p5 (more noticeable in Y); HP56 p6 Fig 2; HP56 p9  
*Rule:* Distribute the parts homogeneously; no dense concentration of large parts in one zone; large cross-sections not adjacent at the same height.  
*knapsack:* Holistic cost: variance of the fused area over an XY grid (Y weighted 1.5x). In Z (knapsack 6.2, SPREAD): a roomy build spreads its parts over the height towards the packing density target (spread_density, default 5-8 %): the reference area of the fused area per layer becomes that density's, so crowded layers count as peaks (P-JUMPS) and the parts leave the floor, up to the height of the target's lower end.  
*Terms:* homog  
*Conflicts:* K34

**P-JUMPS — Smooth fused area per layer; start and finish small** (L4)  
*Sources:* HP56 p6 Fig 2 (avoid drastic changes of the printed area per layer; rotate parts so the last layers are small); HP17 (start with a small area to fuse and finish with a small area; excerpt); PB (thresholds: HP gives no number)  
*Rule:* The fused area per layer changes gradually, has no peaks, and the build starts and ends with small areas. HP gives no numbers; knapsack defaults (adjustable): <= 40 % change within 1 mm (50 % in Fast), <= 25 % within 5 mm, no layer above 1.5x the reference area, first and last 3 mm below 1x.  
*knapsack:* Thermal term while placing (peaks, start, interior jumps) for every part whatever its quality (K35), the build score J and the cross-section optimizer; the reference area is the parts' volume over the compact build height. Bounded by the hierarchy: while placing the thermal term saturates below 2.5 points, under a grouped copy's level step; in J it is a soft term (Js, all soft terms below 150), so it never outweighs fitting a part or a requirement unit (L1). The limits, the report and the cross-section pass use the raw jump cost.  
*Terms:* jumps  
*Conflicts:* K24, K25, K33, K35

**P-NOARRAY — Not in clear array patterns; shuffle XY** (L2)  
*Sources:* HP56 p15 Fig 12; HP56 p17 (shuffle, printhead load); HP56 p9 (rotation about Z); RM ch. 5 (dense parts: at an angle, not in obvious array patterns)  
*Rule:* Do not line identical parts up on the same XY coordinates; dense parts not in arrays.  
*knapsack:* Grouped copies: cost for common x / y lines and for copies stacked without XY offset; Z spins allowed. Dense parts (every copy, grouped or not): two copies that are neighbours, overlap in Z and have their centres on one X or Y line cost one unit in the placement and in J (half when the two are turned differently), so their copies are staggered or turned instead of lined up in rows.  
*Terms:* group  
*Conflicts:* K6

**P-FLOOR — Floor first only when the volume is scarce** (L5)  
*Sources:* USER 2026-10-17; HP56 p15 / p19 (short buckets)  
*Rule:* Minimise the build height when the build volume is scarce; with free volume, part quality may use a bit more height.  
*knapsack:* Scarcity from a quick compact pre-pack scales the floor weight and the cross-section optimizer's height allowance.  
*Terms:* floor  
*Conflicts:* K7, K33

### Process advice

**B-DENSITY — Packing density** (L5)  
*Sources:* HP56 p5 (8-12 %); HP56 p16 (dense: 8-10 %, > 20 % strongly discouraged); HP56 p19 (mechanical 8-10 %); HPSS (definition: occupied share of the build volume up to the highest part; excerpt)  
*Rule:* 8-12 % of the build volume up to the highest part; 8-10 % for dense and mechanical jobs; above 20 % strongly discouraged.  
*knapsack:* Report and advice.  
*Conflicts:* K5

**B-COOLING — Cooling profile** (L2)  
*Sources:* HP56 p9; HP56 p15 (no fast cooling for warpage-prone; slow +50 %); HP56 p17; HP56 p19-20; HP56 p43; HP17 (aspect > 10:1: no fast cooling, up to +50 %; excerpt)  
*Rule:* Natural cooling for look & accuracy; +50 % for warpage-prone parts; fast cooling only for mechanical parts that are not warpage-prone; Extract profile when the job goes to the natural cooling unit.  
*knapsack:* Advice; CONFLICT when mechanical parts share a job with warpage-prone ones.  
*Conflicts:* K27

**B-PROFILE — Print profile** (L2)  
*Sources:* HP56 p14-15 (Balanced vs Standard for tall parts); HP56 p16 (Fast for dense PA12: less time at high temperature); HP56 p33 (sinks: Balanced is more prone; Inner Lid depletion, Standard or PA12S); HP56 p33-34 (porosity / bubbles)  
*Rule:* Profile per job; Fast shortens the time dense PA12 parts spend at high temperature, Balanced is more prone to sinks (Inner Lid depletion, or Standard / PA12S), Standard reduces PA12 porosity, Balanced tall parts centred.  
*knapsack:* Advice.  
*Conflicts:* K27

**B-CAGE — Small fragile parts in a protection cage** (L2)  
*Sources:* HP56 p37; PB (volume threshold)  
*Rule:* Parts or areas thinner than 3 mm are fragile; enclose small parts in a protection grid (cage).  
*knapsack:* Parts below cage_volume are packed into a printed cage.

**B-ENV — Environment and powder** (L2)  
*Sources:* HP56 p4; HP56 p33-35  
*Rule:* 20-30 deg C, 50-70 % RH for PA12; powder quality; fresh ratio as specified (porosity).  
*knapsack:* Checklist in the report.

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
| ramp | O-RAMP | 0.6 | 0.7 | 0.7 |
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
| face | Required face wrong way | U-FACE | `#6250d6` / `#9085e9` | a face role picked on the part stands 60 deg or more from the way it should face, or lies in the stair band | re-orient or change the face role |
| tiger | Tiger stripes | O-TIGER | `#e34948` / `#e66767` | PA12S / PA12W: plane facing the front or rear (Y) | turn the plane away from Y |

## Rule panel limits

The part dialog of knapsack 7 shows every orientation rule of a part live while the operator sets its tilt with the rings (`knapsack_rulepanel.panel`, `GET /api/part/<uid>/rulebook`). A rule is **green** when its value meets the audit's PASS limit (the numbers of `knapsack_audit`, so the panel and the audit never disagree on green; the one exception is O-HEIGHT, see its row), **red** when the value is beyond its red limit and the rule weighs at least 0.5 for the part (the audit's weight gate; the weights are the goal mix of the weight table, pinned to Balanced in knapsack 7), and **yellow** otherwise. The red limits are knapsack defaults (PB), not HP numbers. Rules marked *turn* change with a turn about Z, which the packer chooses: the panel judges them at the packer's first turn (the first pose of `v7_order` that fits the box) and the reports show the final one. While the rings are dragged, O-XSEC and, on meshes above 50,000 faces, O-RAMP wait for the release (shown as …). U-FACE, U-HOLES and U-LOAD are not shown: knapsack 7 has no per-part face roles, critical holes or load axis.

| rule | title | applies when | measure | green (= audit PASS) | red (PB) | turn about Z | highlight |
|---|---|---|---|---|---|---|---|
| O-STAIR | Stair-stepping on shallow surfaces | always | stair term: area share of shallow faces (up below the stair limit x1, down x0.3, 0-1° x2) | ≤ 5 % | > 15 % | invariant | mask stair |
| O-CAPIL | Capillarity: small horizontal top areas | always | top term: near-horizontal up-facing area share | ≤ 10 % | > 25 % | invariant | faces the term counts: facing up, flatter than the stair limit |
| O-FIRST | Start small | always | first term: flat down-facing area in the part's first band | ≤ 8 % | > 20 % | invariant | faces the term counts: facing down, flatter than the stair limit, in the first band |
| O-LAST | Finish with a small area (abraded tops, sinks) | always | last term: flat up-facing area in the part's last band | ≤ 8 % | > 20 % | invariant | faces the term counts: facing up, flatter than the stair limit, in the last band |
| O-BLEED | No big mass above a narrow base (thermal bleed) | always | bleed term: flat down-facing area above the part's first band | ≤ 5 % | > 15 % | invariant | faces the term counts: facing down, flatter than the stair limit, above the first band |
| O-XSEC | The part's own cross-section changes gradually | always | xsec term (full=1 only) | ≤ 0.05 | > 0.15 | invariant | faces crossing the 2 mm slab of the largest fused area, plus the part outline |
| O-HEIGHT | Minimise the part's Z dimension | always | part height in Z / length against the lowest over candidate_orientations(t, 'fast') | ≤ lowest + 0.05. Not the audit's PASS in knapsack 7: the audit compares a copy with the part's own turns about Z, which all have one height, so it passes every tilt | never (productivity, L5) | invariant | faces lying within 1 mm of the lowest and the highest point (an end on an edge or a corner: the faces reaching into that 1 mm), plus a dimension line |
| O-RAMP | Start and end with a small fused area | watertight and a weight > 0 | ramp term (full=1 only above 50000 faces) | ≤ 0.50 | never (soft rule, audit INFO) | invariant | faces lying within the first and the last band (an end on an edge or a corner: the faces reaching into its band) |
| O-WARP | Flat & thin parts (warpage) | info.plate | thin-axis angle φ from vertical; long axis at the packer's first turn | φ ≤ 3°; a small plate also φ ≥ 85° with the long axis within 15° of Y | 10° < φ < 80° | turn for a small plate (on its side along Y), else invariant | axis _thin_axis and the two big plate faces |
| O-LONG | Thin & long parts | info.long_thin | long axis from vertical a (+ strip edge e) | a ≥ 80° (and e ≤ 10°) | a < 60° | invariant | axis _long_axis and the long sides |
| O-LONGY | Long parts along Y | long_thin, or plate & big | X share of the horizontal long axis at the first turn | ≤ 0.26 | > 0.71 (more than 45° off Y) | turn | axis _long_axis and the long sides |
| O-HOLES | Holes, pins and cylinders vertical | info._cyl and not long_thin | worst hole / cylinder axis from vertical | ≤ 10° | > 15° | invariant | faces of the holes and cylinders (cylinder_patches), at any tilt |
| O-SMALL | Small features upside down | _thin_faces non-empty | thin-region height score s | ≤ 0 | > 0.30 | invariant | faces of the thin regions (_thin_faces), at any tilt |
| O-THINWALL | Thin walls not vertical | thin_share ≥ 5 % | share of thin walls within 15° of vertical | ≤ 25 % | > 50 % | invariant | faces the measure counts: thin regions within 15° of vertical |
| O-RIBS | Ribs on large flat areas face down | _rib_up | z of the big flat face normal | ≥ 0.87 | < 0.50 | invariant | axis _rib_up and the big flat face |
| O-HOLLOW | Hollow enclosed parts not flat (hot spots) | info.hollow | hollow term: horizontal area share | ≤ 5 % | > 15 % | invariant | faces of the inner shells (xray: true, the client draws them through the X-ray mode) |
| O-DENSE | Dense parts at an angle | dense and _obb_axes | closest box axis from vertical | ≥ 20° | < 10° | invariant | axis (closest box axis) and the two face sets normal to it |
| O-TIGER | PA12S / PA12W: few planes facing front or rear | material PA12S / PA12W | share facing ±Y at the first turn | ≤ 5 % | > 15 % | turn | faces facing ±Y at the packer's first turn |
| O-MATSURF | Material-specific horizontal faces | material PA12W / PA12FR / TPU | PA12W matsurf; PA12FR top; TPU matsurf | ≤ 2 % / 10 % / 10 % | > 6 % / 25 % / 25 % | invariant | faces the measure counts: PA12W down, within 5° of horizontal; PA12FR up, flatter than the stair limit; TPU up and down, within 5° of horizontal |

Clicking a rule highlights the faces it concerns, also for a rule judged on an axis or an outline (the faces that define the axis are painted and the arrow drawn on top). A highlight `mask` names a problem of the issue map; every highlight of a full answer also carries the faces as bits (`knapsack_rulepanel.rule_faces`). A rule about a condition (stair band, flat faces, thin vertical walls, tiger stripes, material surface) shows the faces its measure counts, so nothing only when the measure is 0. A rule about a feature (plate faces, long sides, holes and cylinders, thin regions, rib face, inner shells, box-axis faces, the part's two ends, the slab of the largest fused area) shows the feature at any tilt, whatever its status. The inner shells of O-HOLLOW lie inside the part: their highlight says `xray: true`, for the view to draw them through its X-ray mode.

### Expected surface quality per side (reports)

`knapsack_rulepanel.surface_sides` grades every face of a part in its pose; the first grade of this list that applies is the face's grade. Faces belong to the CAD side (+-X, +-Y, +-Z of the part's own frame) of the largest component of their normal; a side's headline is its first grade covering 10 % of it. The material grade uses the faces of the panel's O-MATSURF highlight, so both always agree.

| grade | condition | words | source |
|---|---|---|---|
| ✕ rough | issue map bit bleed | rough: flat overhang (thermal bleed) | O-BLEED · HP56 p26 |
| ✕ porosity | issue map bit thinwall | thin vertical wall: porosity risk | O-THINWALL · HP56 p32 |
| ▲ steps | issue map bit stair | visible layer steps | O-STAIR · HP56 p7 |
| ▲ material | the build's material only (the O-MATSURF faces): TPU within 5° of horizontal, up and down; PA12W within 5° of horizontal, facing down; PA12FR facing up, flatter than the stair limit (in practice its exactly flat tops: a tilted one is graded steps first) | down-facing flat area: rougher, darker (PA12W) / flat top: capillarity marks (PA12FR) / large horizontal area: porous, weaker surface (TPU) | O-MATSURF · HP56 p30 (PA12W) / O-MATSURF · FAM-TPU (TPU) |
| ▲ flat_top | issue map bit capil, facing up | possible sinks / marks on the flat top | O-CAPIL · HP56 p28 |
| ▲ flat_start | issue map bit capil, facing down | flat first layers: may warp slightly | O-FIRST · HP56 p28-29 |
| ▲ tiger | issue map bit tiger | possible tiger stripes | O-TIGER · HP56 p31 |
| ▲ fine_up | issue map bit smallup | fine detail facing up: may be less crisp | O-SMALL · HP56 p7 |
| ✓ smooth | facing down more than 15° (nz < -sin 15°), none of the above | smooth (down-facing) | HP56 p24 |
| ✓ good | every other face | good | - |

## Conflicts and how they are resolved

**K1 — Big thin flat parts: flat, or tilted against capillarity and stepping**  
*HP56:* HP56 p14: big thin parts flat where warpage is the main concern; p17: angle a flat part slightly against capillarity if that matters more than its accuracy; p24: a real tilt of 0-1 deg gives clear lines.  
*Other HP / partner documents:* HP17: lay parts flat to limit warpage, tilt them against capillarity on top faces (excerpt).  
*knapsack:* The goal mix decides: accuracy / warpage keeps them flat, look & feel tilts them beyond the stair-stepping limits (>= 20-25 deg).

**K2 — Thin & long parts: on the side or flat**  
*HP56:* HP56 p18 flowchart: minimize Z; big part horizontal, small part 'vertical (sideways)' - on its side, as p15 / p17 explain for small thin parts; p14: along Y.  
*Other HP / partner documents:* HP17: 200 mm as the size threshold (excerpt).  
*knapsack:* Long axis horizontal along Y; a small strip stands on its edge, a big one (> big_part_mm) lies flat.

**K3 — Start small vs. bulk at the bottom**  
*HP56:* HP56 p28-29 Fig 27: start and finish with small areas (capillarity); p26 Fig 23: a big section above a narrow base causes thermal bleed - bulk at the bottom. HP56 holds both.  
*Other HP / partner documents:* HP17: start with a small area to fuse and also finish with a small area (excerpt).  
*knapsack:* Both terms on (first area and overhang); the goal weights decide for mushroom shapes.

**K4 — Raised (embossed) text: face down or up**  
*HP56:* HP56 p7-8 Fig 4: embossed text face down, debossed face up. HP56 p11 says the opposite for embossed text (probably a typo; p7 and Fig 4 agree with each other).  
*knapsack:* Embossed text faces down (p7, Fig 4).

**K5 — Packing density target and how to measure it**  
*HP56:* HP56 p5: 8-12 %; p16 / p19: dense and mechanical jobs 8-10 %; p16: > 20 % strongly discouraged. No definition of the volume.  
*Other HP / partner documents:* HPSS: density = occupied share of the build volume up to the highest part. HP1200: 'up to 20 % volumetric' is a material supply figure, not a quality target (excerpts).  
*knapsack:* Advice against 8-12 % (dense / mechanical 8-10 %), measured up to the highest part.

**K6 — Identical parts: one level, shuffled**  
*HP56:* HP56 p17: a similar number of parts at each level; shuffle them so they do not line up along the same XY coordinates; Fig 13: plates side by side. p15: dense parts not in clear array patterns.  
*knapsack:* USER 2026-10-17: grouped copies lie side by side in one neighbourhood with their bottoms in one plane; a further level only when one is full, with a similar number of copies; no common x / y lines, no copy straight above another. USER 2026-12-07: the bottoms of a level may be staggered a few mm (K36).

**K7 — Build height first or part quality first**  
*HP56:* HP56 p15 / p19: short buckets for dense, warpage-prone and mechanical jobs; p18: minimise Z dimension.  
*knapsack:* USER 2026-10-17: the floor rule and build height count only when the volume is scarce; with free volume the optimizers may use a bit more height for quality.

**K8 — Cosmetic faces: face down, flat or steep**  
*HP56:* HP56 p7: visible part upside down; p24: down-facing faces are smooth when tilted > 10 deg (15 deg) or exactly flat.  
*knapsack:* Face down, flat or beyond the down-facing stepping limit.

**K10 — Dense, sink-prone parts: low or top quarter**  
*HP56:* HP56 p33: top quarter of the bucket may reduce sinks; p11 / p14: accurate and warpage-prone parts low; p14: warpage overflow at the top over the core with extra white layers; p38: PA12S lava at the top.  
*knapsack:* No height preference for dense parts unless they are warpage-prone or critical.

**K11 — Massive parts in the centre**  
*HP56:* HP56 p7 / p19 / p28: dense parts centred, away from walls; p31 (PA12FR): avoid massive parts in the centre.  
*knapsack:* PA12FR: no centre pull for dense parts; other materials: centre.

**K13 — Minimum part-to-part gap 5 or 3 mm**  
*HP56:* HP56 p5: 5 mm minimum.  
*Other HP / partner documents:* HPDG: 3 mm, 2 mm for parts of about 1 cm3; HP1200: about 3 mm (excerpts).  
*knapsack:* Default 5 mm; knapsack never goes below 3 mm (L0).

**K14 — Vertical gap between stacked parts**  
*HP56:* HP56 p5: 5 mm in every direction; p7 / p33: > 10 mm around sink / bubble-prone parts, especially above.  
*knapsack:* The gap is the same in every direction (>= gap); dense parts 10 mm.

**K15 — Margin to the walls, floor and top**  
*HP56:* HP56 p39: avoid the 10-15 mm edge (PA12S lava); p5 / p7 / p28: empty margin for big and dense parts. No number for the floor and the top.  
*Other HP / partner documents:* HP17: avoid the borders (excerpt).  
*knapsack:* 10 mm hard limit to the side walls, a soft border band to ~15 mm; floor 5 mm and top 10 mm are knapsack defaults (adjustable).

**K16 — Many parts want the centre**  
*HP56:* HP56 p7 / p11 / p14 / p28 / p34: critical, warpage-prone, dense and small-feature parts centred; p5: distribute homogeneously, big parts must not heat small neighbours.  
*knapsack:* Centre pull by class (critical x3) plus a homogeneity cost: the centre is shared, not packed.

**K17 — Small thin parts: sideways or not vertical**  
*HP56:* HP56 p15 / p17 / p18: a small thin part may stand sideways along Y (warpage); p30-34: avoid vertical thin walls (porosity, bubbles; PA12W colour).  
*knapsack:* Accuracy weights favour flat or sideways; look & feel and PA12W push away from vertical.

**K18 — Holes / features in XY vs. tilting**  
*HP56:* HP56 p11: critical features in XY, pins and holes vertical; p8 / p28: tilt > 20 deg for look and abraded tops; p15: dense parts at an angle; p9: an explicit trade-off; p40: rotation about Z keeps XY accuracy.  
*Other HP / partner documents:* HP17: cylinders vertical; rotate > 20 deg against stair-stepping (excerpts).  
*knapsack:* The goal mix decides (accuracy: holes vertical; look: tilt); 'holes critical' x3.

**K19 — Grouped copies: one orientation or varied Z rotation**  
*HP56:* HP56 p11: keep orientation constant (repeatability); p9: vary rotations about Z for the printheads; p14: long parts along Y.  
*knapsack:* Grouped copies share the orientation up to a rotation about Z; long warpage-prone parts keep Y.

**K20 — Pins vertical vs. long parts horizontal**  
*HP56:* HP56 p11: pins and holes vertical; p18: big thin & long parts horizontal.  
*knapsack:* Thin & long (>= 10:1): the long rule decides; a load axis or 'holes critical' set on the part overrides.

**K21 — Flowcharts taken literally skip rules**  
*HP56:* HP56 Fig 6 / Fig 15: some branches skip the small-feature and dense checks.  
*knapsack:* Rules are additive: every rule applies to every part, weighted by its goal.

**K23 — PA12W: cosmetic face down but no faces parallel to the bed**  
*HP56:* HP56 p7: visible faces down; p29-30 (PA12W): avoid down-facing faces parallel to the bed.  
*knapsack:* PA12W: cosmetic faces down and tilted >= 10-15 deg.

**K24 — Fused-area thresholds**  
*HP56:* HP56 p6: avoid drastic changes of the printed area per layer (no number).  
*Other HP / partner documents:* HP17: start and finish with a small area to fuse (no number; excerpt). No HP or partner document gives a limit per layer.  
*knapsack:* knapsack defaults, adjustable: > 40 % within 1 mm (50 % Fast) and > 25 % within 5 mm are jumps; layers above 1.5x the reference area are peaks; the first and last 3 mm should stay below the reference area.

**K25 — Even layers vs. tapering ends**  
*HP56:* HP56 Fig 2d: a flat plateau.  
*Other HP / partner documents:* HP17: start and finish small (excerpt).  
*knapsack:* Interior: as even as possible; the first and last layers small. The per-layer band is reported for the middle 60 % of the build height only.

**K27 — One print mode / cooling / energy per job**  
*HP56:* HP56 p9 / p15 / p19-20: natural cooling, +50 % for warpage-prone, fast cooling for mechanical; p16 Fast for dense PA12; p33 Standard for sinks; energy up for elephant skin, down for bleed / sinks / hot spots.  
*Other HP / partner documents:* HP17: no fast cooling for parts above 10:1 (excerpt).  
*knapsack:* CONFLICT advice when the parts of one job need opposite settings; split the job.

**K30 — Dense gap 10 or 15 mm**  
*HP56:* HP56 p5 / p27 / flowcharts: > 10 mm; p16: > 10-15 mm; Fig 1 drawn at 15 mm.  
*Other HP / partner documents:* HP17: >= 10 mm for dense parts and elephant skin (excerpt).  
*knapsack:* Default 15 mm (setting dense_gap; USER 2026-12-02, HP56 Fig 1, RM ch. 5), never below 10 mm by default; the setting may lower it to HP's 10 mm.

**K32 — Small start and end vs. a low part**  
*HP56:* HP56 p6: avoid drastic changes of the printed area per layer; p28-29 Fig 27: start and finish with small areas; p18 flowchart / p19: minimize Z, short jobs. An edge or a corner first makes a part taller.  
*Other HP / partner documents:* RM ch. 5: dense parts at an angle; minimize Z for accuracy. USER 2026-12-02: start and end every part small, so stacked parts keep the build's area per layer smooth.  
*knapsack:* Both terms count (O-RAMP for every goal, O-HEIGHT mainly for accuracy and strength). The quality filter keeps the best orientations with and without O-RAMP: the build's objective J (height, fused area per layer) chooses per copy - a small start and end where it smooths the build, a low part where the tilt only adds height. Thin & long parts stay low on a staircase of bottoms (P-LOW).

**K31 — TPU: large horizontal cross-sections**  
*HP56:* HP56 covers PA12 materials only; for them big thin parts lie flat (p14).  
*Other HP / partner documents:* FAM-TPU (Forward AM, TPU01): large horizontal cross-sections should always be avoided - porous and weak (excerpt).  
*knapsack:* TPU: the horizontal-area term (O-MATSURF) counts; no TPU-specific gap or density.

**K33 — Orientation lock vs. the whole build**  
*HP56:* HP56 p11-18: the orientation rules of each part; p6 / p10: an even fused area per layer; p15 / p19: short buckets (minimise Z) when the volume is scarce. HP17: dense packing and elephant skin.  
*Other HP / partner documents:* USER 2026-12-02: check how bad a small change in orientation is; loosen the rules where the whole build gains enough - a lower build, a much smoother cross-section - accepting risks such as elephant skin.  
*knapsack:* LOOSEN (setting loosen, default auto): after the searches a part the rule book orients may leave its lock by a band (0.15 + 0.25 x (1 - quality); 'more': twice that) for one of its next-best orientations or a 2-10 deg tilt, each rated by the rule book (a tilt within the lock is free). J charges the excess at a price (25 x quality; 'more': 10): the compaction and the cross-section pass keep such a move only when the build gains more. Your requirements (orientation fixed / upright, face roles, load axis, critical holes, grouping, critical parts), relaxed copies and the gaps never loosen; the report names each loosened copy's print risks, and elephant skin / thermal bleed when the build ends up denser than HP's 8-12 %. Flat parts (USER 2026-12-03) never take a small tilt (stair-stepping): upright, or 30 / 60 deg in a band 4x as wide, the tilts at twice the price - only for a drastic cross-section gain. Reshape (USER 2026-12-03, a 188 x 182 mm plate flat on the floor made a 238 cm2 layer): a copy that alone makes a layer above the peak limit takes another up direction of its own lock (free; a low quality setting makes the lock wide) or one of its loosened orientations, as low as it goes, the parts around and above it put back around it; J decides. The cross-section pass searches the lock's other up directions too (USER 2026-12-07: a flat frame at quality 0.15 stayed flat on the floor).

**K34 — Parts low and the build short vs. spread over the height**  
*HP56:* HP56 p5 / p16 / p19: packing density 8-12 % (dense and mechanical jobs 8-10 %); p15 / p19: short buckets when the volume is scarce; p5 / p6 / p9: parts distributed homogeneously, no layers crowded with large cross-sections.  
*Other HP / partner documents:* USER 2026-12-03: most parts were pressed to the floor while the global optimisation should spread them out - weighing the cross-section improvement against a density target of 5-8 %. USER 2026-12-07: a build at 1.3 % 'used extra z axis space for not much benefit but huge damage'; 'a good cross section isn't about lowest possible area fused but most continuous z-diagram without much jumps'.  
*knapsack:* SPREAD (setting spread_density, default 5-8 %): in a scarce volume the floor comes first (P-FLOOR, unchanged). With room (scarcity sc < 1) the reference area of the fused area per layer moves, by 1 - sc, to the area of the target's middle density, and the cross-section allowance reaches the height of its lower end: J and the cross-section pass weigh a smoother, less crowded profile against the (relaxed) height cost. The advice names HP's target and the owner's. Below the target: a build whose compact height already gives less than the target's lower end counts its height as scarce (fully at half of it): floor weight, J's height term and the room allowance as in a full box. Peaks, start and finish are judged against the larger of the reference area and the target's middle per layer: a sparse build is judged by its continuity (the jumps), not pushed up to make small layers smaller.

**K35 — The fused area while placing vs. the quality setting, families on one level and the height**  
*HP56:* HP56 p6 Fig 2: avoid drastic changes of the printed area per layer; HP17: start and finish with a small area (excerpt); HP56 p17: identical parts side by side, a similar number per level.  
*Other HP / partner documents:* USER 2026-12-07 (build at quality 0.00, 150 parts: 30 clips starting on one layer, three flat frames on the floor, a 73 % change within 1 mm): 'a good cross section isnt about lowest possible area fused but most continuous z-diagram without much jumps'; 'if the largest change is 52 % then the algorithm shall be smart enough to see that the respective [part] shall be tilted by 25-35 degree if possible ... within the bounds of the penalty of the part'; 'it used extra z axis space for not much benefit'.  
*knapsack:* The placement weighs each candidate orientation and height by what it does to the build's fused area per layer for every part, a quality-0 part too while the volume is not scarce (quality sets the orientation lock and its price, not whether the build's profile counts; a scarce build keeps quality-0 parts dense). Within the lock a part may turn - a flat part stand up or tilt - and the parts' bottoms stagger. A grouped family's level (U-GROUP, L1: its copies' bottoms in one plane or the stagger band, K36) is chosen with all its copies: the copy that opens a level is judged by the copies that will join it, so 30 clips do not start on the layer where one clip looked harmless. The term lifts the build at most about 10 mm above the compact height + allowance, and no P-LOW / U-CRIT part out of its band. The cross-section pass may use the allowance over the compact height only (not again over a layout an earlier stage raised; your own extra height for the pass counts over the top as set), and a move that raises the build top must lower its cost by twice the share of height it adds.

**K36 — Identical copies on one plane vs. a smooth start of the fused area**  
*HP56:* HP56 p17: identical parts at each level, a similar number; p11: keep the orientation constant (repeatable parts); p6 Fig 2: avoid drastic changes of the printed area per layer.  
*Other HP / partner documents:* USER 2026-10-17: grouped copies side by side, their bottoms in one plane. USER 2026-12-07: 'wouldnt it help much more to place identical parts (duplicates) next to each other because they fit together most of the time with a little z axis discrepancy to minimize errors across all duplicates and to optimize z cross section' - 30 clips starting on one layer made a 73 % jump.  
*knapsack:* Setting group_stagger (default 10 mm; 0 = one plane as before): a grouped family keeps one orientation (up to a rotation about Z) and one neighbourhood, and a level holds every copy whose bottom lies up to the band (at most the copy's own height, so no copy stacks on one of its own level) above the level's lowest. The copy that opens a level judges it with the copies that will join it on its own layer and opens it only where the family has room on that level (a split level is an L1 unit); the copies that join pick their heights in the band - the one that smooths the fused area most. J counts levels by the band; the audit checks it; a level merge staggers the merged copies in the band again where J gains.

## Terms the guides do not define, and how knapsack quantifies them

| term | knapsack |
|---|---|
| nested part | Not defined by HP. knapsack (P-NEST): a copy with at least half of its surface (triangle areas) inside the convex hull of a larger part (by hull volume) lies in a cavity or recess of that part, its host (the smallest such part). |
| can be taken out (detangled) | Not defined by HP. knapsack (P-NEST, USER 2026-10-19): a straight path along one of the 26 lattice directions or an axis of either part, along which the copy leaves the other part's bounding box without coming closer to it than the pair's gap (exact FCL sweep); asked of every pair of parts whose bounding boxes overlap, and of the whole layout taken apart part by part (one straight move each, keeping the gap to the parts still there). |
| closed cavity | HP56 p11 asks to bead-blast the powder out of small cavities but gives no size. knapsack: an enclosed void, or a cavity behind an opening narrower than nest_min_cavity_mm (default 15 mm: the cavity that walls thickened by half of it enclose), is closed for other parts. |
| dense part | HP56 says walls > 10 mm (flowcharts), > 15 mm (p5), 15-20 mm (p15). knapsack: at least half of the material lies inside walls thicker than dense_wall (default 10 mm): the part of the solid that balls of that diameter fill (voxel distance transform, near-limit voxels by their distance to the surface). Half, because the dense rules are about thermal mass: a part with a few thick bosses but 4 mm walls elsewhere is not dense. |
| big part | HP56 p18 does not define it. knapsack: longest dimension > big_part_mm (default 200 mm, HP17's threshold - excerpt). |
| thin & long | Longest / middle dimension >= 10 (HP56 p13). |
| flat & thin | Middle / smallest dimension >= 10 (HP56 p11). |
| flat panel | Flat & thin with span >= 100 mm or a planar face >= 80 cm2 (knapsack class, no rule of its own). |
| small feature / thin wall | Opposite faces closer than thin_wall_mm (default 2 mm, HP56 p33). |
| last / first area | Near-horizontal planar faces reaching into the top / bottom 3 mm of the part (a quarter of its height for a part lower than 12 mm). |
| scarce volume | Height needed by a compact pre-pack / usable box height (>= 0.8 scarce, <= 0.4 relaxed). |
| tall in Z (Balanced) | Height in the chosen orientation > 100 mm (knapsack default, PB: HP56 p14-15 gives no number) and larger than its XY size. |
| level (similar number of parts per level) | Copies of one family whose bottoms lie within 1 mm (one plane) - or, with the stagger band (setting group_stagger, default 10 mm, USER 2026-12-07), up to the band above the level's lowest bottom. |
| neighbour | Copies of one family whose XY footprints are closer than their own size. |
| not detectable | Gears, O-ring grooves, snap fits, threads without cylinders, cups and text are not recognised automatically: mark them with face roles, a load axis or 'holes critical'. |

