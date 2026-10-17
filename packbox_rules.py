"""
packbox_rules - the rule book of packbox 3: rule catalogue with sources, hierarchy and conflicts, part analysis,
orientation penalty, face regions (cosmetic / text / datum faces) and process advice.

Sources (page numbers are the printed page numbers of each document):
  HP56  HP Technical Newsletter "Process recommendations for part quality for HP 3D HR PA 12, PA12S, PA12 W, PA12 Glass
        Beads and HP 3D PA12 FR - HP Jet Fusion 5600 Series", Edition 3, August 2026.  The official guide.
  SH    "HP MJF 5600 - Slicing Handbook for Printing Operators" v3 (S. Harms).  The shop's own operating notes.
  HP17  HP "Multi Jet Fusion printing tips and tricks" (3D Customer Assurance, 2017).  Superseded for the 5600; used
        only where HP56 and SH are both silent.
  PB    packbox's own rules (not from a guide; marked as such everywhere).
  USER  decisions of the shop owner given to packbox directly (dated).

Hierarchy (what wins when two rules pull a part in different directions):
  L0  hard constraints: box, wall / floor / ceiling clearances, part-to-part gaps. Never traded.
  L1  explicit requirements set on a part: face roles, load axis, holes critical, critical part, orientation lock.
  L2  official HP guide (HP56), weighted by the part's goal mix (look & feel / accuracy / mechanical).
  L3  shop handbook (SH): applies where HP56 is silent; on the listed CONFLICTS it loses, unless the build setting
      rule_priority = "shop" (then L2 and L3 swap for exactly those conflicts).
  L4  build-level thermal homogeneity and fused-area smoothness (holistic, HP56 p5-6, SH 5.1.4 / 8.3).
  L5  productivity (build height, packing density): only binding when the build volume is scarce (USER 2026-10-17).
Within L2 / L3 the terms are weighted per goal (TERM_WEIGHTS); L1 terms carry a fixed weight of 3 whatever the goal.
"""
from __future__ import annotations

import math
import numpy as np
from scipy.ndimage import distance_transform_edt
from scipy.spatial import cKDTree
from scipy.spatial.transform import Rotation as Rot

from packbox_geom import surface_samples, voxelize_solid, area_profile

RULEBOOK_VERSION = "3.0"
SOURCES = {
    "HP56": "HP Jet Fusion 5600 Series - Process recommendations for part quality (Technical Newsletter, Ed. 3, Aug 2026)",
    "SH": "HP MJF 5600 Slicing Handbook for Printing Operators v3 (shop notes)",
    "HP17": "HP Multi Jet Fusion printing tips and tricks (2017) - superseded for the 5600",
    "PB": "packbox rule (no guide)",
    "USER": "shop owner's decision given to packbox",
}
LEVELS = {
    0: "Hard constraint (never traded)",
    1: "Explicit part requirement (weight 3, any goal)",
    2: "Official HP guide (HP56)",
    3: "Shop handbook (SH) - loses on conflicts unless 'shop rules first'",
    4: "Build-level thermal homogeneity / fused-area smoothness",
    5: "Productivity (height, density) - binding only when the volume is scarce",
}

BOX_PRESETS = {
    "HP Jet Fusion 5600 / 5620 (380 x 284 x 380)": (380.0, 284.0, 380.0),
    "HP Jet Fusion 4200 / 4210 / 5200 (380 x 284 x 380)": (380.0, 284.0, 380.0),
    "HP Jet Fusion 5420W (380 x 284 x 380)": (380.0, 284.0, 380.0),
    "HP Jet Fusion 540 / 580 (332 x 190 x 248)": (332.0, 190.0, 248.0),
}
MATERIALS = {
    "PA12": "HP 3D HR PA 12",
    "PA12S": "HP 3D HR PA 12 S",
    "PA12W": "HP 3D HR PA 12 W",
    "PA12GB": "HP 3D HR PA 12 Glass Beads",
    "PA12FR": "HP 3D PA 12 FR",
    "TPU": "TPU (not covered by HP56; SH 2.2)",
}
PRINT_PROFILES = {"balanced": "Balanced", "standard": "Standard", "fast": "Fast"}
ORIENT_RULES = {"auto": "Auto (rule book)", "free": "Free (best fit only)", "upright": "Upright only (spin about Z)",
                "fixed": "Keep as imported"}
FACE_ROLES = {
    "cosmetic": "Cosmetic / visible face - face down (HP56 p7, SH 5.2.1)",
    "datum": "Datum / sealing / mating face - face down (SH 5.2.1)",
    "text_embossed": "Raised (embossed) text - face down (HP56 p7 Fig 4; SH 5.4 says up, conflict K4)",
    "text_debossed": "Recessed (debossed) text - face up (HP56 p7 Fig 4, SH 5.4)",
    "groove": "Face-seal O-ring groove - groove in the XY plane, face up (SH 5.4; conflicts with sealing faces down, K22)",
}
GROUPING = {"build": "as build setting", "grouped": "Grouped together", "scattered": "Scattered (fill gaps)"}

# =========================================================================== rule catalogue
# id, level, scope, title, sources, rule (what the guide says), impl (what packbox does), terms (penalty terms that
# implement it), conflicts (ids of CONFLICTS). The audit (packbox_audit) checks every rule by its id.
RULES = [
    # ---- L0 hard constraints
    dict(id="C-BOX", level=0, scope="constraint", title="Inside the printable volume, away from walls, floor and ceiling",
         sources=["SH 6.2 p19", "HP56 p39 (avoid 10-15 mm edge: lava)", "HP56 p28 Fig 25"],
         rule="Parts >= 10 mm from the side walls, >= 5 mm above the floor and >= 10 mm below the maximum height.",
         impl="Hard limits wall_xy (default 10), wall_floor (5), wall_top (10); every placement is checked on the mesh.",
         terms=[], conflicts=[]),
    dict(id="C-GAP", level=0, scope="constraint", title="Part-to-part clearance",
         sources=["HP56 p5 (5 mm)", "SH 6.2 p19 (3 mm min, 5 mm for PA12, 6 mm TPU)", "SH 6.2 caution"],
         rule="Minimum 5 mm between parts (PA12); TPU at least 6 mm. A pair uses the larger of its two requirements.",
         impl="Exact mesh-to-mesh distance (FCL) for every pair >= max(gap_i, gap_j); TPU raises the build gap to 6 mm.",
         terms=[], conflicts=[]),
    dict(id="C-DENSEGAP", level=0, scope="constraint", title="Dense / big / sink-prone parts further apart",
         sources=["HP56 p5 (>10 mm)", "HP56 p7 (sinks, bubbles: >10 mm, esp. above)", "HP56 p16 (10-15 mm)",
                  "HP56 p27 (big parts >10 mm)", "SH 10.2 p28"],
         rule="Dense parts (walls thicker than ~10 mm) at least 10 mm from any neighbour.",
         impl="dense_gap (default 10 mm) for parts classed dense; the pair rule applies it to all their neighbours.",
         terms=[], conflicts=[]),
    dict(id="C-PARALLEL", level=0, scope="constraint", title="Many identical flat parts with parallel main faces = dense",
         sources=["HP56 p19"],
         rule="Many same-shape parts tightly packed with their main surfaces parallel: treat them as dense and increase "
              "the distance between them (mechanical properties).",
         impl="Flat & thin parts with qty >= 4 and a mechanical share >= 50 % get the dense gap.",
         terms=[], conflicts=[]),
    # ---- L1 explicit part requirements
    dict(id="U-FACE", level=1, scope="orientation", title="Face roles picked on the part",
         sources=["HP56 p7 (visible part upside down)", "HP56 p7-8 Fig 4 (embossed down, debossed up)",
                  "HP56 p10 look flowchart", "SH 5.2.1 p14", "SH 5.4 p17 (text)", "SH 12 step 5"],
         rule="Cosmetic, datum, sealing and mating faces face down (smoothest, Ra 8-14 um); debossed text faces up; "
              "embossed text faces down (HP56; SH says up - conflict K4). A down-facing face should be exactly "
              "horizontal or tilted more than 10 deg (15 deg in Balanced) to avoid stepping.",
         impl="Face regions grown from the picked point over smooth edges (sharp edges are boundaries). Penalty = area-"
              "weighted 'wrong-facing' share of the region + stepping band; weight 3, any goal.",
         terms=["faces"], conflicts=["K4", "K8"]),
    dict(id="U-HOLES", level=1, scope="orientation", title="Holes / threads critical",
         sources=["HP56 p11 Fig 7", "SH 5.2.4 tip", "SH 5.4 (threads, bores, gears vertical)"],
         rule="Precision bores, threads, gears: axis vertical (round in the XY plane).",
         impl="Per part 'holes / threads critical' adds an L1 term with weight 3 whatever the goal: the share of hole "
              "axes (all cylinder axes if no hole is found) tilted from Z, full from 10 deg on.", terms=["holes"], conflicts=[]),
    dict(id="U-LOAD", level=1, scope="orientation", title="Main load axis in the XY plane",
         sources=["SH 5.1.1 p11 (primary load axis rule)", "SH 2.2.1 (TPU flex direction in XY)", "SH 5.4 (snap fits)"],
         rule="The direction of highest service stress (or flex) lies in the XY plane; Z is 5-15 % weaker.",
         impl="Optional per part load axis (in part coordinates); penalty |load axis . z|, weight 3.",
         terms=["load"], conflicts=[]),
    dict(id="U-CRIT", level=1, scope="placement", title="Critical part: centre and low",
         sources=["HP56 p11", "HP56 p12 Fig 7"],
         rule="Parts with the highest dimensional requirements (especially in Z) as centred and as low as possible.",
         impl="Star = critical: strong XY centre pull and low placement; never moved by the optimizers.",
         terms=["center", "low"], conflicts=[]),
    dict(id="U-GROUP", level=1, scope="placement", title="Grouped or scattered, per part",
         sources=["USER 2026-10-17", "HP56 p17 (same level, shuffled XY)", "HP56 p11 (keep orientation constant)", "SH 5.5"],
         rule="Grouped: identical parts in one neighbourhood, on (nearly) the same level, same orientation, not aligned "
              "on the same XY lines, small Z-stagger between neighbours. Scattered: copies fill gaps anywhere.",
         impl="Per part setting grouping = build / grouped / scattered.", terms=["group", "stagger"], conflicts=["K6"]),
    # ---- L2 / L3 orientation
    dict(id="O-STAIR", level=2, scope="orientation", title="Stair-stepping on shallow surfaces",
         sources=["HP56 p7", "HP56 p24 (25 deg up / 15 deg down in Balanced / Standard profiles)", "SH 5.1.2 p11", "SH 5.2.4"],
         rule="Avoid up-facing surfaces below ~20 deg (25 deg in Balanced/Standard) and down-facing below ~10 deg "
              "(15 deg); down-facing surfaces are smoother. A part 'flat' but really tilted 0-1 deg shows clear lines.",
         impl="Area share of up-facing faces in (0, theta_up), down-facing x0.3 in (0, theta_down), faces tilted 0-1 deg x2.",
         terms=["stair"], conflicts=[]),
    dict(id="O-CAPIL", level=2, scope="orientation", title="Capillarity: small horizontal top areas",
         sources=["HP56 p28", "SH 5.2.2", "SH 10.4 p29"],
         rule="Large areas parallel to the XY plane facing up show capillarity: rotate the part.",
         impl="Near-horizontal up-facing area anywhere (weight fades from 2 deg to theta_up).", terms=["top"], conflicts=[]),
    dict(id="O-LAST", level=2, scope="orientation", title="Finish with a small area (abraded tops, sinks)",
         sources=["HP56 p7", "HP56 p10 look flowchart (rotate > 20 deg)", "HP56 p18 accuracy flowchart",
                  "HP56 p28 (abraded tops, 45 deg)", "HP56 p33 (sinks)", "SH 5.2.2", "SH 5.2.5", "SH 10.5"],
         rule="If the part finishes with a big area to fuse, rotate it > 20 deg (accuracy: only if the last-layer "
              "surface matters).",
         impl="Near-horizontal up-facing planar faces reaching into the top 3 mm of the part, whole face counted.",
         terms=["last"], conflicts=[]),
    dict(id="O-FIRST", level=2, scope="orientation", title="Start small",
         sources=["HP56 p28-29 Fig 27 (start and finish with small areas: capillarity)", "SH 5.2.5 p15", "HP17 flowchart"],
         rule="The first cross-section of a part should be small, like the last one.",
         impl="Near-horizontal down-facing planar faces reaching into the bottom 3 mm of the part.",
         terms=["first"], conflicts=["K3"]),
    dict(id="O-XSEC", level=3, scope="orientation", title="The part's own cross-section changes gradually",
         sources=["SH 5.1.4 p12-13 (<= 25 % per 5 mm; > 50 % loss in 1-2 mm; A_thin/A_thick < 0.5)", "SH 8.3.3 (re-orient the "
                  "responsible part; < 30 % of the previous area: 20-35 % lower strength)", "HP56 p13 (abrupt cross-section "
                  "changes are warpage-prone)", "SH 8.3.4 (jagged profile: try a 90 deg rotation)"],
         rule="Orient each part so its own fused area per height changes gradually: no thin/thick ratio below 0.5 between "
              "neighbouring layers, at most 25 % per 5 mm; otherwise re-orient (or redesign / split).",
         impl="Profile of the part per 1-2 mm in the candidate orientation (interior only; start and end are O-FIRST / "
              "O-LAST). Computed for the short list of best candidates (it is the slowest term).",
         terms=["xsec"], conflicts=["K24"]),
    dict(id="O-BLEED", level=2, scope="orientation", title="No big mass above a narrow base (thermal bleed)",
         sources=["HP56 p26 Fig 23"],
         rule="A large section printed above a narrow base bleeds onto its underside: put the bulk at the bottom.",
         impl="Near-horizontal down-facing area that starts above the bottom 3 mm of the part (an overhang over powder).",
         terms=["bleed"], conflicts=["K3"]),
    dict(id="O-HEIGHT", level=2, scope="orientation", title="Minimise the part's Z dimension",
         sources=["HP56 p18 accuracy flowchart (start: minimize Z dimension)", "HP56 p19-20 (short jobs)", "SH 5.3 step 5"],
         rule="Accuracy and mechanical parts: minimise the height of the part.",
         impl="Part height / its own longest dimension (spin about Z never changes it).", terms=["height"], conflicts=[]),
    dict(id="O-WARP", level=2, scope="orientation", title="Flat & thin parts (warpage)",
         sources=["HP56 p11 (aspect > 10:1)", "HP56 p14 (big thin parts flat)", "HP56 p15 / p17 (small thin: sideways)",
                  "HP56 p16-17 honeycomb", "SH 2.1.1", "SH 5.1.3 (5 deg tilt rule)", "SH 5.4", "SH 11"],
         rule="HP56: big thin parts flat (parallel to XY) where warpage is the concern; small thin parts may stand "
              "sideways along Y. SH: thin flat panels (> 100 mm span or > 80 cm2 flat face) tilted 3-5 deg, never flat.",
         impl="Distance of the orientation from the rule's target(s): flat or sideways (HP first) / 3-5 deg tilt for "
              "flat panels (shop first).", terms=["warp"], conflicts=["K1"]),
    dict(id="O-LONG", level=2, scope="orientation", title="Thin & long parts",
         sources=["HP56 p13 (aspect > 10:1)", "HP56 p18 accuracy flowchart (minimize Z; big: horizontal, small: vertical "
                  "(sideways))", "HP56 p14 (along Y)", "HP56 p15 / p17 (small thin parts on their side)",
                  "SH 5.4 (rods horizontal)", "HP17 (200 mm)"],
         rule="HP56: minimize Z, long parts along Y; big -> horizontal (flat), small -> 'vertical (sideways)', i.e. on "
              "its side; natural cooling +50 %, bottom of the bucket. SH: always horizontal (vertical rods whip above "
              "10:1).",
         impl="Long axis horizontal in both modes. HP first: a strip (mid >= 1.5 x thin dimension) stands on its edge "
              "when small and lies flat when big. 'Big' = longest dimension > big_part_mm (default 200 mm, from HP17; "
              "HP56 does not define it).",
         terms=["long"], conflicts=["K2"]),
    dict(id="O-LONGY", level=2, scope="orientation", title="Long parts along Y",
         sources=["HP56 p14"],
         rule="Place long parts preferably along the Y axis (X is the carriage direction).",
         impl="For horizontal thin & long and big flat parts: share of the long axis along X.", terms=["longy"], conflicts=[]),
    dict(id="O-HOLES", level=2, scope="orientation", title="Holes, pins and cylinders vertical",
         sources=["HP56 p11 Fig 7", "HP56 p16 (holes in the XY plane)", "SH 5.2.4", "SH 5.4"],
         rule="Pins and holes with critical diameters: axis vertical, diameter in the XY plane.",
         impl="Cylinder and hole axes from STEP faces or mesh facet strips.", terms=["cyl"], conflicts=[]),
    dict(id="O-SMALL", level=2, scope="orientation", title="Small features upside down",
         sources=["HP56 p7", "HP56 p10 look flowchart", "HP56 p11", "HP56 p33 (bubbles: up-facing features <= 2 mm)"],
         rule="Pins, thin walls and other small features (~2 mm or less) placed upside down (pointing down).",
         impl="Thin regions (opposite faces <= thin_wall_mm, default 2 mm): penalty when they sit above the part centre.",
         terms=["smallup"], conflicts=[]),
    dict(id="O-THINWALL", level=2, scope="orientation", title="Thin walls not vertical",
         sources=["HP56 p32 (PA12W: >15 deg from vertical)", "HP56 p34 (porosity)", "SH 3.3 / 10.6 (face-down, not inclined)"],
         rule="Avoid printing thin walls vertical; HP: inclining > 15 deg helps; SH: rather face-down than inclined.",
         impl="Thin-wall area within 15 deg of vertical (HP first) / 1-|nz| (shop first).", terms=["thinwall"], conflicts=["K9"]),
    dict(id="O-RIBS", level=2, scope="orientation", title="Ribs on large flat areas face down",
         sources=["HP56 p14 Fig 11"],
         rule="Ribs on large flat areas: place them upside down so they start cooling before the thick plane.",
         impl="Ribbed flat parts: the big flat face should face up.", terms=["ribs"], conflicts=[]),
    dict(id="O-HOLLOW", level=2, scope="orientation", title="Hollow enclosed parts not flat (hot spots)",
         sources=["HP56 p35-36"],
         rule="Hollow enclosed parts: avoid flat surfaces parallel to the XY plane.",
         impl="Parts with an enclosed cavity: horizontal area share (up and down).", terms=["hollow"], conflicts=[]),
    dict(id="O-DENSE", level=2, scope="orientation", title="Dense parts at an angle",
         sources=["HP56 p15", "SH 10.3 (tilt 20-45 deg against sinks)"],
         rule="Dense parts are printed at an angle, not along clear array patterns.",
         impl="Dense parts: penalty when one of their box axes is vertical.", terms=["dense"], conflicts=[]),
    dict(id="O-DIAG", level=3, scope="orientation", title="Diagonal finish 20-45 deg (shop rule)",
         sources=["SH 5.2.5 (20-45 deg)", "SH 5.4 (flat cosmetic panel 20-30 deg)", "SH 10.4", "HP56 p8 (boat > 20 deg)", "PB"],
         rule="Big flat faces tilted 20-45 deg taper start and end of the part (look & feel).",
         impl="Big planar faces (>= 3 % of the surface): deviation from the band diag_min..diag_max.", terms=["diag"], conflicts=[]),
    dict(id="O-TIGER", level=2, scope="orientation", title="PA12S / PA12W: few planes facing front or rear",
         sources=["HP56 p31"], rule="Tiger stripes: minimise planes facing front or rear (normals along Y).",
         impl="PA12S / PA12W only: share of the surface with normals along +-Y.", terms=["tiger"], conflicts=[]),
    dict(id="O-MATSURF", level=2, scope="orientation", title="Material-specific horizontal faces",
         sources=["HP56 p30"],
         rule="PA12W: avoid down-facing surfaces parallel to the bed. PA12FR: avoid horizontal top surfaces.",
         impl="PA12W: horizontal down-facing area; PA12FR: capillarity term x1.4.", terms=["matsurf", "top"], conflicts=[]),
    # ---- placement / holistic
    dict(id="P-CENTER", level=2, scope="placement", title="Centre of the platform for sensitive parts",
         sources=["HP56 p7", "HP56 p9", "HP56 p11", "HP56 p14", "HP56 p17", "HP56 p19", "HP56 p28", "HP56 p34", "SH 3.3", "SH 10.2"],
         rule="Critical, warpage-prone and dense parts and small features as centred as possible; dense parts away from "
              "walls and corners; with the 5600 Balanced profile parts that are tall in Z centred (HP56 p14-15). "
              "(PA12FR: no massive parts in the centre, HP56 p31.)",
         impl="Centre pull for critical / warpage-prone / dense / thin-walled parts and, in Balanced, parts taller than "
              "100 mm in Z (not dense ones in PA12FR); homogeneity keeps them from piling up (K16).",
         terms=["center"], conflicts=["K11", "K16"]),
    dict(id="P-EDGE", level=2, scope="placement", title="Avoid the borders of the bed",
         sources=["HP56 p12 Fig 7", "HP56 p28 Fig 25", "HP56 p39 (10-15 mm, lava)", "HP56 p18 flowchart start"],
         rule="Avoid the borders of the print bed, at least 10-15 mm from the edge.",
         impl="Soft cost in the outer border band of the floor for every part.", terms=["center"], conflicts=[]),
    dict(id="P-LOW", level=2, scope="placement", title="Warpage-prone and accurate parts low",
         sources=["HP56 p11", "HP56 p14", "HP56 p17 (lowest quarter)", "HP56 p18 flowchart (thin & long: bottom of the bucket)"],
         rule="Warpage-prone and Z-critical parts as low as possible (flat plates in the lowest quarter).",
         impl="Gravity term per part class, independent of the floor-first rule; flat & thin parts aim for the lowest "
              "quarter of the build.", terms=["low"], conflicts=["K10"]),
    dict(id="P-HOMOG", level=4, scope="build", title="Homogeneous distribution in X, Y and Z",
         sources=["HP56 p5 (more noticeable in Y)", "HP56 p6 Fig 2", "HP56 p9", "SH 10.1 p27"],
         rule="Distribute the parts homogeneously; no dense concentration of large parts in one zone; large "
              "cross-sections not adjacent at the same height.",
         impl="Holistic cost: variance of the fused area over an XY grid (Y weighted 1.5x).", terms=["homog"], conflicts=[]),
    dict(id="P-JUMPS", level=4, scope="build", title="No large jumps of the fused area per layer",
         sources=["HP56 p6 Fig 2", "SH 5.1.4 (25 % per 5 mm; > 50 % drop in 1-2 mm; A_thin/A_thick < 0.5)",
                  "SH 8.3.2-8.3.4 (> 40 % per layer unacceptable; near-zero gaps; taper at both ends)"],
         rule="The fused area changes gradually: <= 25 % per 5 mm, never > 40 % within 1 mm (50 % in Fast mode).",
         impl="Cross-section optimizer: its only objective is these jump limits (no peak term); height only as a limit.",
         terms=["jumps"], conflicts=[]),
    dict(id="P-ZSTAGGER", level=3, scope="build", title="Z-stagger identical parts",
         sources=["SH 5.5 p17-18", "SH 6.3 step 7", "SH 11 (systematic defect)", "HP56 p17 (similar number of parts per level)"],
         rule="Identical instances offset in Z by 5-10 mm so a single-layer artefact does not hit them all at the same "
              "feature height.", impl="Grouped families: neighbours staggered by zstagger_mm (default 5 mm).",
         terms=["stagger"], conflicts=["K6"]),
    dict(id="P-NOARRAY", level=2, scope="build", title="Dense parts not in clear array patterns; shuffle XY",
         sources=["HP56 p15 Fig 12", "HP56 p17 (shuffle, printhead load)", "HP56 p9 (rotation about Z)"],
         rule="Do not line identical parts up on the same XY coordinates; dense parts not in arrays.",
         impl="Grouped copies get jittered XY positions and may rotate about Z.", terms=["group"], conflicts=[]),
    dict(id="P-FLOOR", level=5, scope="build", title="Floor first only when the volume is scarce",
         sources=["USER 2026-10-17", "SH 6.3 best practice (Z compression)", "HP56 p15 / p19 (short buckets)"],
         rule="Minimise the build height when the build volume is scarce; with free volume, part quality may use a "
              "bit more height.", impl="Scarcity from a quick compact pre-pack scales the floor weight and the "
              "cross-section optimizer's height allowance.", terms=["floor"], conflicts=["K7"]),
    # ---- build / process advice
    dict(id="B-DENSITY", level=5, scope="process", title="Packing density",
         sources=["HP56 p5 (8-12 %)", "HP56 p16 (dense: 8-10 %, > 20 % strongly discouraged)", "HP56 p19 (mechanical 8-10 %)",
                  "SH 6.1 (12 % min, 15-22 % optimal, > 30 % risk)"],
         rule="Target density depends on the source (conflict K5).", impl="Report and advice.", terms=[], conflicts=["K5"]),
    dict(id="B-COOLING", level=2, scope="process", title="Cooling profile",
         sources=["HP56 p9", "HP56 p15 (no fast cooling for warpage-prone; slow +50 %)", "HP56 p17", "HP56 p19-20", "HP56 p43"],
         rule="Natural cooling for look & accuracy; +50 % for warpage-prone parts; fast cooling only for mechanical "
              "parts that are not warpage-prone; Extract profile when the job goes to the natural cooling unit.",
         impl="Advice; CONFLICT when mechanical parts share a job with warpage-prone ones.", terms=[], conflicts=[]),
    dict(id="B-PROFILE", level=2, scope="process", title="Print profile",
         sources=["HP56 p14-15 (Balanced vs Standard for tall parts)", "HP56 p16 (Fast for dense PA12)",
                  "HP56 p33-34 (porosity / bubbles)", "SH 7"],
         rule="Profile per job; Fast helps dense parts and sinks, Standard reduces PA12 porosity, Balanced tall parts centred.",
         impl="Advice.", terms=[], conflicts=[]),
    dict(id="B-CAGE", level=2, scope="process", title="Small fragile parts in a protection cage",
         sources=["HP56 p37", "PB (volume threshold)"],
         rule="Parts or areas thinner than 3 mm are fragile; enclose small parts in a protection grid (cage).",
         impl="Parts below cage_volume are packed into a printed cage.", terms=[], conflicts=[]),
    dict(id="B-ENV", level=2, scope="process", title="Environment and powder", sources=["HP56 p4", "HP56 p33-35", "SH 3"],
         rule="20-30 deg C (24-26 optimal, SH), 50-70 % RH for PA12; powder quality; fresh ratio 30 % against porosity.",
         impl="Checklist in the report.", terms=[], conflicts=[]),
]
RULE_BY_ID = {r["id"]: r for r in RULES}

# =========================================================================== conflicts and their resolution
CONFLICTS = [
    # resolution: what packbox does with rule_priority "hp" (default) and "shop". "USER" = the owner's decision.
    dict(id="K1", title="Large thin flat panels: flat or tilted 3-5 deg",
         hp="HP56 p14: big thin parts flat where warpage is the main concern; p18 flowchart: big thin part horizontal; "
            "p24: a real tilt of 0-1 deg gives clear lines.",
         shop="SH 2.1.1 / 5.1.3 / 5.4 / 11: thin flat panels (> 100 mm span, < 3 mm, or a flat face > 80 cm2) tilted "
              "3-5 deg, 'do not lay flat'.",
         resolution={"hp": "Accuracy / warpage: flat. Look & feel: >= 20-25 deg (stepping, capillarity).",
                     "shop": "Flat panels tilted 3-5 deg for accuracy; look & feel still >= 20-25 deg."}),
    dict(id="K2", title="Thin & long parts: on the side or flat",
         hp="HP56 p18 flowchart: minimize Z; big part horizontal, small part 'vertical (sideways)' - on its side, as "
            "p15 / p17 explain for small thin parts; p14: along Y.",
         shop="SH 5.4: long thin rods / bars horizontal, vertical rods whip above 10:1.",
         resolution={"hp": "Long axis horizontal along Y; a small strip stands on its edge, a big one (> big_part_mm) "
                           "lies flat. (Earlier packbox versions stood small parts on end - a misreading.)",
                     "shop": "Long axis horizontal along Y; strips as the other rules decide."}),
    dict(id="K3", title="Start small vs. bulk at the bottom",
         hp="HP56 p28-29 Fig 27: start and finish with small areas (capillarity); p26 Fig 23: a big section above a "
            "narrow base causes thermal bleed - bulk at the bottom. HP56 holds both.",
         shop="SH 5.2.5: start small and finish small; SH 5.1.4: no mushrooming (wide over narrow).",
         resolution={"hp": "Both terms on (first area and overhang); the goal weights decide for mushroom shapes.",
                     "shop": "Same."}),
    dict(id="K4", title="Raised (embossed) text: face down or up",
         hp="HP56 p7-8 Fig 4: embossed text face down, debossed face up. HP56 p11 says the opposite for embossed text "
            "(probably a typo; p7 and Fig 4 agree with each other).",
         shop="SH 5.4: engraved face upward for raised and recessed text; SH 5.2.6: vertical walls for lettering.",
         resolution={"hp": "Embossed text faces down (p7, Fig 4).", "shop": "Embossed text faces up."}),
    dict(id="K5", title="Packing density target",
         hp="HP56 p5: 8-12 %; dense and mechanical jobs 8-10 %; > 20 % strongly discouraged.",
         shop="SH 6.1: 12 % minimum, 15-22 % optimal, > 30 % risky.",
         resolution={"hp": "Advice against 8-12 % (dense / mechanical 8-10 %).", "shop": "Advice against 15-22 %."}),
    dict(id="K6", title="Identical parts: same level or Z-staggered",
         hp="HP56 p17: a similar number of parts at each level, shuffled in XY; Fig 13: plates side by side at one Z.",
         shop="SH 5.5: never the same Z range; offset instances 5-10 mm (its own 'good' figure still overlaps).",
         resolution={"hp": "USER 2026-10-17: grouped parts stay in one neighbourhood on nearly the same level with a "
                           "zstagger_mm offset between XY neighbours (a partial overlap is accepted).",
                     "shop": "Same (the owner's decision covers both)."}),
    dict(id="K7", title="Build height first or part quality first",
         hp="HP56 p15 / p19: short buckets for dense, warpage-prone and mechanical jobs; p18: minimise Z dimension.",
         shop="SH 6.3: minimising the total build height always takes priority.",
         resolution={"hp": "USER 2026-10-17: the floor rule and build height count only when the volume is scarce; "
                           "with free volume the optimizers may use a bit more height for quality.",
                     "shop": "Same."}),
    dict(id="K8", title="Cosmetic faces: face down or steep",
         hp="HP56 p7: visible part upside down; down-facing faces are smooth when tilted > 10 deg (15 deg) or flat.",
         shop="SH 5.2.1 / 12: face down (agrees); SH 5.1.2: cosmetic and mating surfaces > 45 deg from horizontal; SH "
              "5.3 step 5: 'primary cosmetic face is top-facing' (contradicts SH 5.2.1 and its irradiance table).",
         resolution={"hp": "Face down.", "shop": "Face down (SH 5.3 step 5 treated as an error in the handbook)."}),
    dict(id="K9", title="Thin walls: inclined or face-down",
         hp="HP56 p32: inclining more than 15 deg from vertical helps (PA12W); p34: avoid vertical thin walls.",
         shop="SH 3.3 / 10.6: thin walls face-down rather than at an angle (but SH 5.4 tilts thin panels 3-5 deg).",
         resolution={"hp": "Only near-vertical thin walls cost.", "shop": "Thin walls should lie horizontal."}),
    dict(id="K10", title="Dense, sink-prone parts: low or top quarter",
         hp="HP56 p33: top quarter of the bucket may reduce sinks; p11 / p14: accurate and warpage-prone parts low; "
            "p14: warpage overflow at the top over the core with extra white layers; p38: PA12S lava at the top.",
         shop="-",
         resolution={"hp": "No height preference for dense parts unless they are warpage-prone or critical.",
                     "shop": "Same."}),
    dict(id="K11", title="Massive parts in the centre",
         hp="HP56 p7 / p19 / p28: dense parts centred, away from walls; p31 (PA12FR): avoid massive parts in the centre.",
         shop="SH 10.2: elephant-skin parts centred.",
         resolution={"hp": "PA12FR: no centre pull for dense parts; other materials: centre.", "shop": "Same."}),
    dict(id="K12", title="3-5 deg tilt vs. the stair-stepping band",
         hp="HP56 p7 / p24 / p28: up-facing big flat areas below 20-25 deg and down-facing below 10-15 deg step.",
         shop="SH 5.1.3 / 10.4: 3-5 deg tilt (5 deg 'as a minimum' against capillarity).",
         resolution={"hp": "Tilts below the stair limits only where the warpage rule (accuracy) outweighs stepping.",
                     "shop": "3-5 deg allowed for flat panels; other faces keep the stair limits."}),
    dict(id="K13", title="Minimum part-to-part gap 5 or 3 mm",
         hp="HP56 p5: 5 mm minimum.", shop="SH 6.2: 3 mm minimum, 5 mm recommended for PA12, 6 mm TPU.",
         resolution={"hp": "Default 5 mm; the app never goes below 3 mm.", "shop": "Default 5 mm, 3 mm allowed."}),
    dict(id="K14", title="Vertical gap between stacked parts",
         hp="HP56 p5: 5 mm in every direction; p7 / p33: > 10 mm around sink / bubble-prone parts, especially above.",
         shop="SH 6.2: 3 mm between the top of the lower and the bottom of the upper part.",
         resolution={"hp": "The gap is the same in every direction (>= gap); dense parts 10 mm.", "shop": "Same."}),
    dict(id="K15", title="Margin to the walls",
         hp="HP56 p39: avoid the 10-15 mm edge (PA12S lava); p5 / p7 / p28: empty margin for big and dense parts.",
         shop="SH 6.2: >= 10 mm from the side walls for every part.",
         resolution={"hp": "10 mm hard limit for all parts; a soft border band to ~15 mm.", "shop": "Same."}),
    dict(id="K16", title="Many parts want the centre",
         hp="HP56 p7 / p11 / p14 / p28 / p34: critical, warpage-prone, dense and small-feature parts centred; p5: "
            "distribute homogeneously, big parts must not heat small neighbours.",
         shop="SH 10.1: spread large parts across X, Y and Z; SH 3.3 / 10.2: small features and dense parts centred.",
         resolution={"hp": "Centre pull by class (critical x3) plus a homogeneity cost: the centre is shared, not packed.",
                     "shop": "Same."}),
    dict(id="K17", title="Small thin parts: sideways or not vertical",
         hp="HP56 p15 / p17 / p18: a small thin part may stand sideways along Y (warpage); p30-34: avoid vertical thin "
            "walls (porosity, bubbles; PA12W colour).",
         shop="SH 10.6: thin walls face-down.",
         resolution={"hp": "Accuracy weights favour flat or sideways; look & feel and PA12W push away from vertical.",
                     "shop": "Thin walls lie flat."}),
    dict(id="K18", title="Holes / features in XY vs. tilting",
         hp="HP56 p11: critical features in XY, pins and holes vertical; p8 / p15 / p28: tilt > 20 deg for look, dense "
            "parts and abraded tops; p9: an explicit trade-off; p40: rotation about Z keeps XY accuracy.",
         shop="SH 5.4: bores, threads, gears vertical; SH 5.2.5: tilt 20-45 deg.",
         resolution={"hp": "The goal mix decides (accuracy: holes vertical; look: tilt); 'holes critical' x3.",
                     "shop": "Same."}),
    dict(id="K19", title="Grouped copies: one orientation or varied Z rotation",
         hp="HP56 p11: keep orientation constant (repeatability); p9: vary rotations about Z for the printheads; p14: "
            "long parts along Y.",
         shop="-",
         resolution={"hp": "Grouped copies share the orientation up to a rotation about Z; long warpage-prone parts keep "
                           "Y.", "shop": "Same."}),
    dict(id="K20", title="Shafts vertical vs. long rods horizontal",
         hp="HP56 p11: pins and holes vertical; p18: big thin & long parts horizontal.",
         shop="SH 5.1.1: shaft torque axis vertical; SH 5.4: long rods horizontal above 10:1.",
         resolution={"hp": "Thin & long (>= 10:1): the long rule decides; a load axis or 'holes critical' set on the "
                           "part overrides.", "shop": "Same."}),
    dict(id="K21", title="Flowcharts taken literally skip rules",
         hp="HP56 Fig 6 / Fig 15: some branches skip the small-feature and dense checks.", shop="-",
         resolution={"hp": "Rules are additive: every rule applies to every part, weighted by its goal.", "shop": "Same."}),
    dict(id="K22", title="O-ring groove up vs. sealing faces down",
         hp="-", shop="SH 5.4: O-ring groove face up; SH 5.2.1: sealing faces face down.",
         resolution={"hp": "Separate face roles: 'groove' faces up, 'datum' (sealing) faces down.", "shop": "Same."}),
    dict(id="K23", title="PA12W: cosmetic face down but no faces parallel to the bed",
         hp="HP56 p7: visible faces down; p29-30 (PA12W): avoid down-facing faces parallel to the bed.", shop="-",
         resolution={"hp": "PA12W: cosmetic faces down and tilted >= 10-15 deg.", "shop": "Same."}),
    dict(id="K24", title="Fused-area thresholds",
         hp="HP56 p6: avoid drastic changes (no number).",
         shop="SH 5.1.4: 25 % per 5 mm, > 50 % loss in 1-2 mm, A_thin/A_thick < 0.5, TPU 40 % per 5 mm (called "
              "'stricter' but looser); SH 8.3: > 40 % in one layer / < 1 mm (50 % in Fast mode), ~25 % per layer.",
         resolution={"hp": "Build: > 40 % within 1 mm (50 % Fast) and > 25 % per 5 mm are violations. Part: thin/thick "
                           "< 0.5 per layer and > 25 % per 5 mm (TPU too: the stricter value).", "shop": "Same."}),
    dict(id="K25", title="Per-layer density band vs. tapering ends",
         hp="HP56 Fig 2d: a flat plateau.", shop="SH 8.3.2: 15-22 % on every layer, but tapering at both ends.",
         resolution={"hp": "The band is reported for the middle 60 % of the build height only.", "shop": "Same."}),
    dict(id="K26", title="Thin cosmetic panel: 3-5 deg or 20-30 deg",
         hp="HP56 p8: cosmetic parts > 20 deg.", shop="SH 5.4: thin panel 3-5 deg; flat cosmetic panel 20-30 deg.",
         resolution={"hp": "The goal mix decides (look: >= 20 deg).", "shop": "Look: 20-30 deg; accuracy: 3-5 deg."}),
    dict(id="K27", title="One print mode / cooling / energy per job",
         hp="HP56 p9 / p15 / p19-20: natural cooling, +50 % for warpage-prone, fast cooling for mechanical; p16 Fast "
            "for dense PA12; p33 Standard for sinks; energy up for elephant skin, down for bleed / sinks / hot spots.",
         shop="SH 7 / 10.3: Fast for dense parts, Standard or Quality (not Fast) for thin walls.",
         resolution={"hp": "CONFLICT advice when the parts of one job need opposite settings; split the job.",
                     "shop": "Same."}),
    dict(id="K28", title="Assembly clearance 0.7 or 0.5 mm",
         hp="HP56 p26 / p45: 0.7 mm.", shop="SH 6.2: 0.5 mm (TPU > 0.8 mm).",
         resolution={"hp": "Design advice only (packbox does not change part geometry).", "shop": "Same."}),
    dict(id="K29", title="TPU and PA12 in one build",
         hp="-", shop="SH 2.2.1: avoid mixing; the mixed-build box on SH p6 is struck out ('not how we operate'); SH "
                      "6.2 table still lists a 10 mm buffer.",
         resolution={"hp": "One material per job.", "shop": "Same."}),
    dict(id="K30", title="Dense gap 10 or 15 mm",
         hp="HP56 p5 / p27 / flowcharts: > 10 mm; p16: > 10-15 mm; Fig 1 drawn at 15 mm.", shop="SH 10.2: >= 10 mm.",
         resolution={"hp": "Default 10 mm (setting dense_gap); advice suggests more for many massive parts.",
                     "shop": "Same."}),
]
CONFLICT_BY_ID = {c["id"]: c for c in CONFLICTS}

UNDEFINED_TERMS = {
    "dense part": "HP56 says walls > 10 mm (flowcharts), > 15 mm (p5), 15-20 mm (p15). packbox: at least half of the "
                  "material lies inside walls thicker than dense_wall (default 10 mm): the part of the solid that balls "
                  "of that diameter fill (voxel distance transform, near-limit voxels by their distance to the "
                  "surface). Half, because the dense rules are about thermal mass: a part with a few thick bosses but "
                  "4 mm walls elsewhere is not dense.",
    "big part": "HP56 p18 does not define it. packbox: longest dimension > big_part_mm (default 200 mm, HP17's threshold).",
    "thin & long": "Longest / middle dimension >= 10 (HP56 p13).",
    "flat & thin": "Middle / smallest dimension >= 10 (HP56 p11).",
    "flat panel": "Flat & thin with span >= 100 mm or a planar face >= 80 cm2 (SH 5.1.3).",
    "small feature / thin wall": "Opposite faces closer than thin_wall_mm (default 2 mm, HP56 p33).",
    "last / first area": "Near-horizontal planar faces reaching into the top / bottom 3 mm of the part.",
    "scarce volume": "Height needed by a compact pre-pack / usable box height (>= 0.8 scarce, <= 0.4 relaxed).",
    "tall in Z (Balanced)": "Height in the chosen orientation > 100 mm and larger than its XY size.",
    "level (similar number of parts per level)": "Bands of the height of the family's parts.",
    "neighbour (Z-stagger)": "Copies of one family whose XY footprints are closer than their own size.",
    "not detectable": "Gears, O-ring grooves, snap fits, threads without cylinders, cups and text are not recognised "
                      "automatically: mark them with face roles, a load axis or 'holes critical'.",
}

# =========================================================================== goal weights
# Orientation and placement terms, weight per goal (look & feel, accuracy, mechanical). A part's weights are the
# share-weighted mix of the three columns. L1 terms (faces, load) and the hole multiplier are outside this table.
GOALS = ("look", "accuracy", "mechanical")
GOAL_LABELS = {"look": "Look & feel", "accuracy": "Dimensional accuracy", "mechanical": "Mechanical properties"}
TERM_WEIGHTS = {
    #  term        look  acc  mech   rule
    "stair":     (2.0, 0.3, 0.2),   # O-STAIR    HP56 p7, p24
    "top":       (1.2, 0.3, 0.2),   # O-CAPIL    HP56 p28 (accuracy: honeycomb may be angled slightly, p17)
    "last":      (1.5, 0.3, 0.4),   # O-LAST     HP56 p10 look flowchart; p18 accuracy flowchart (optional branch)
    "first":     (0.8, 0.2, 0.3),   # O-FIRST    HP56 p28-29 Fig 27 (capillarity: a look & feel artefact), SH 5.2.5
    "xsec":      (0.3, 0.8, 1.0),   # O-XSEC     SH 5.1.4 / 8.3.3 (strength at transitions), HP56 p13
    "bleed":     (0.5, 0.6, 0.3),   # O-BLEED    HP56 p26
    "height":    (0.1, 0.6, 0.6),   # O-HEIGHT   HP56 p18 flowchart start, p19
    "warp":      (0.4, 3.0, 0.5),   # O-WARP     HP56 p14 (accuracy chapter)
    "long":      (1.5, 2.0, 1.5),   # O-LONG     HP56 p18 flowchart (all goals: warpage)
    "longy":     (0.2, 0.5, 0.2),   # O-LONGY    HP56 p14
    "cyl":       (0.4, 2.0, 0.6),   # O-HOLES    HP56 p11
    "smallup":   (1.0, 1.0, 0.5),   # O-SMALL    HP56 p7 (look), p11 (accuracy, strength)
    "thinwall":  (0.8, 0.5, 0.8),   # O-THINWALL HP56 p32-34 (porosity also weakens)
    "ribs":      (0.3, 1.5, 0.5),   # O-RIBS     HP56 p14 (warpage)
    "hollow":    (1.0, 0.6, 0.6),   # O-HOLLOW   HP56 p35-36
    "dense":     (0.6, 0.6, 0.6),   # O-DENSE    HP56 p15 (thermal, all goals)
    "diag":      (1.0, 0.0, 0.0),   # O-DIAG     shop rule, look only
    "tiger":     (1.0, 0.2, 0.0),   # O-TIGER    HP56 p31 (PA12S / PA12W only)
    "matsurf":   (1.0, 0.2, 0.0),   # O-MATSURF  HP56 p30 (PA12W / PA12FR only)
    # placement / holistic (used by the packing engine and the optimizers)
    "center":    (0.3, 1.0, 0.3),   # P-CENTER / P-EDGE
    "low":       (0.2, 1.0, 0.3),   # P-LOW
    "layer":     (0.5, 1.0, 0.5),   # P-JUMPS while packing
    "homog":     (0.5, 0.5, 0.5),   # P-HOMOG
    "jobh":      (0.0, 0.3, 1.0),   # short build (HP56 p19); scaled by scarcity in the engine
}
TERM_RULE = {"xsec": "O-XSEC", "stair": "O-STAIR", "top": "O-CAPIL", "last": "O-LAST", "first": "O-FIRST", "bleed": "O-BLEED",
             "height": "O-HEIGHT", "warp": "O-WARP", "long": "O-LONG", "longy": "O-LONGY", "cyl": "O-HOLES",
             "smallup": "O-SMALL", "thinwall": "O-THINWALL", "ribs": "O-RIBS", "hollow": "O-HOLLOW", "dense": "O-DENSE",
             "diag": "O-DIAG", "tiger": "O-TIGER", "matsurf": "O-MATSURF", "faces": "U-FACE", "load": "U-LOAD", "holes": "U-HOLES",
             "center": "P-CENTER", "low": "P-LOW", "layer": "P-JUMPS", "homog": "P-HOMOG", "jobh": "P-FLOOR"}
ORIENT_TERMS = ("stair", "top", "last", "first", "xsec", "bleed", "height", "warp", "long", "longy", "cyl", "smallup",
                "thinwall", "ribs", "hollow", "dense", "diag", "tiger", "matsurf")
L1_WEIGHT = 3.0               # faces, load axis: explicit requirements, any goal
L1_TERMS = ("faces", "load", "holes")   # explicit part requirements: face roles, load axis, holes / threads critical
HOLES_CRITICAL_X = L1_WEIGHT  # v2 name: "holes / threads critical" now adds the hole tilt as an L1 term (weight 3)
COSMETIC_W = L1_WEIGHT        # name kept for v2 callers
PRIORITIES = {g: {k: w[i] for k, w in TERM_WEIGHTS.items()} for i, g in enumerate(GOALS)}
EMPHASIS_PRESETS = {
    "balanced":   dict(look=50, accuracy=50, mechanical=50),
    "look":       dict(look=100, accuracy=0, mechanical=0),
    "accuracy":   dict(look=0, accuracy=100, mechanical=0),
    "mechanical": dict(look=0, accuracy=0, mechanical=100),
}
PRIORITY_LABELS = {"balanced": "Balanced", "look": "Look & feel", "accuracy": "Dimensional accuracy",
                   "mechanical": "Mechanical properties", "custom": "Custom mix"}


def goal_shares(priority="balanced", emphasis=None):
    """normalised share of each goal (sums to 1)"""
    e = EMPHASIS_PRESETS.get(priority) if priority != "custom" else None
    e = e or emphasis or EMPHASIS_PRESETS["balanced"]
    v = {g: max(0.0, float(e.get(g, 0) or 0)) for g in GOALS}
    tot = sum(v.values())
    if tot <= 0:
        v, tot = dict(EMPHASIS_PRESETS["balanced"]), 150.0
    return {g: v[g] / tot for g in GOALS}


def mix_weights(shares):
    return {k: sum(shares[g] * w[i] for i, g in enumerate(GOALS)) for k, w in TERM_WEIGHTS.items()}


PRIORITIES["balanced"] = mix_weights(goal_shares("balanced"))


def _sget(settings, key, default):
    v = getattr(settings, key, None) if settings is not None else None
    return default if v is None else v


def stair_limits(material="PA12", profile="balanced"):
    """(up, down) angle limits of stair-stepping, HP56 p24: 25 / 15 deg for PA12 Balanced and Standard, PA12GB,
    PA12FR and PA12S Balanced; otherwise about 20 / 10 deg"""
    profile, material = str(profile).lower(), str(material).upper()
    if (material == "PA12" and profile in ("balanced", "standard")) or \
            (material in ("PA12GB", "PA12FR", "PA12S") and profile == "balanced"):
        return 25.0, 15.0
    return 20.0, 10.0


def part_shares(t, settings):
    """goal shares of one part: its own preset / custom mix, else the build's"""
    r = t.rules if t is not None else {}
    pr = r.get("priority")
    if pr in EMPHASIS_PRESETS or (pr == "custom" and r.get("emphasis")):
        return goal_shares(pr, r.get("emphasis"))
    return goal_shares(_sget(settings, "priority", "balanced"), _sget(settings, "emphasis", None))


def part_weights(t, settings):
    """weights of every term for this part (its goal mix), plus the rule context under '_' keys"""
    w = mix_weights(part_shares(t, settings))
    mode = str(_sget(settings, "rule_priority", "hp")).lower()
    mode = "shop" if mode == "shop" else "hp"
    material = str(_sget(settings, "material", "PA12")).upper()
    if not _sget(settings, "diag_finish", True):
        w["diag"] = 0.0
    if material not in ("PA12S", "PA12W"):
        w["tiger"] = 0.0                                         # HP56 p31: tiger stripes only PA12S / PA12W
    if material not in ("PA12W", "PA12FR"):
        w["matsurf"] = 0.0
    if material == "PA12S":
        w["top"] *= 0.7                                          # HP56 p28: PA12S less prone to capillarity
    if material == "PA12FR":
        w["top"] *= 1.4                                          # HP56 p28 (less capillarity) x p30 (no horizontal tops)
    profile = str(_sget(settings, "print_profile", "balanced")).lower()
    if profile == "standard":
        w["smallup"] *= 1.5                                      # HP56 p33: bubbles more likely in Standard mode
    elif profile == "balanced":
        w["thinwall"] *= 1.5                                     # HP56 p33: porosity more likely in Balanced mode
    w["_diag"] = (float(_sget(settings, "diag_min", 20.0)), float(_sget(settings, "diag_max", 45.0)))
    w["_stair"] = stair_limits(material, _sget(settings, "print_profile", "balanced"))
    w["_mode"] = mode
    w["_material"] = material
    w["_big_mm"] = float(_sget(settings, "big_part_mm", 200.0))
    w["_drop1"] = 0.5 if profile == "fast" else 0.4                # SH 8.3.3: 40 % per layer (50 % Fast)
    return w


def part_quality(t, settings):
    q = t.rules.get("quality") if t is not None else None
    return float(np.clip(float(q), 0, 1)) if q is not None and q != "" else float(_sget(settings, "quality", 0.5))


def part_grouping(t, settings):
    """grouped / scattered for this part (its own setting, else the build's)"""
    g = (t.rules or {}).get("grouping") if t is not None else None
    if g in ("grouped", "scattered"):
        return g
    b = str(_sget(settings, "grouping", "scattered"))
    return "grouped" if b == "grouped" else "scattered"


# =========================================================================== part analysis
def _brep_cylinder_axes(shape):
    """area-weighted axis directions of cylindrical faces (holes weighted x1.5) - exact for STEP input."""
    try:
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        from OCP.GeomAbs import GeomAbs_Cylinder
        from OCP.GProp import GProp_GProps
        from OCP.BRepGProp import BRepGProp
        from OCP.TopAbs import TopAbs_REVERSED
    except Exception:
        return []
    votes = []
    for f in shape.Faces():
        ad = BRepAdaptor_Surface(f.wrapped)
        if ad.GetType() != GeomAbs_Cylinder:
            continue
        cyl = ad.Cylinder()
        d = cyl.Axis().Direction(); ax = np.array([d.X(), d.Y(), d.Z()])
        p = GProp_GProps(); BRepGProp.SurfaceProperties_s(f.wrapped, p); a = p.Mass()
        # concave (hole): the face normal points towards the axis. The natural normal of a direct cylindrical
        # surface points outwards, so a hole is a REVERSED face on a direct cylinder (or forward on an indirect one)
        try:
            reversed_ = f.wrapped.Orientation() == TopAbs_REVERSED
            hole = reversed_ == bool(cyl.Direct())
        except Exception:
            hole = False
        votes.append((ax, a * (1.5 if hole else 1.0), bool(hole), cyl.Radius()))
    clusters = []
    for ax, w, hole, r in votes:
        for c in clusters:
            if abs(c["ax"] @ ax) > 0.985:
                c["w"] += w; c["holes"] += int(hole); break
        else:
            clusters.append(dict(ax=ax, w=w, holes=int(hole)))
    return clusters


def _mesh_cylinder_axes(mesh, max_step=50.0, min_cover=150.0, patches=None):
    """Cylindrical patches of a tessellated mesh (holes and bosses), clustered by axis like _brep_cylinder_axes.
    Adjacent facets of a tessellated cylinder meet at a small angle along edges parallel to its axis, so the
    adjacency edges are grouped by direction and each connected face patch is tested: normals perpendicular to the
    axis and spread around it (>= min_cover deg, so fillets do not count). A circle fit through the facet centres
    along their normals tells a hole (normals point to the axis) from a boss. Holes weigh x1.5 as for STEP input.
    patches: optional list that receives (axis, face ids, hole) of every accepted patch (issue map)."""
    try:
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components
        ang = np.degrees(mesh.face_adjacency_angles)
        sel = (ang > 0.02) & (ang <= max_step)          # fine tessellations step < 0.5 deg; planes are ~0
    except Exception:
        return _mesh_cylinder_body(mesh)
    if sel.sum() < 4:
        return _mesh_cylinder_body(mesh)
    fa = mesh.face_adjacency[sel]
    ev = mesh.vertices[mesh.face_adjacency_edges[sel]]
    d = ev[:, 1] - ev[:, 0]
    d /= np.linalg.norm(d, axis=1, keepdims=True) + 1e-12
    d *= np.where(d[np.arange(len(d)), np.argmax(np.abs(d), 1)] < 0, -1.0, 1.0)[:, None]   # sign-normalised
    n, a, C = mesh.face_normals, mesh.area_faces, mesh.triangles_center
    adj = mesh.face_adjacency
    flat_all = adj[ang <= 0.02]
    votes, free = [], np.ones(len(d), bool)
    for _ in range(12):                                   # axis directions, most frequent first
        if free.sum() < 4:
            break
        q = np.round(d[free] * 20).astype(int)
        _, inv, cnt = np.unique(q, axis=0, return_inverse=True, return_counts=True)
        inv = inv.ravel()
        seed = d[free][np.argmax(inv == np.argmax(cnt))]
        mem = free & (np.abs(d @ seed) > 0.985)
        if mem.sum() < 4:
            free[np.flatnonzero(free)[inv == np.argmax(cnt)]] = False
            continue
        free &= ~mem
        ax = d[mem].mean(0); ax /= np.linalg.norm(ax)
        inset = np.zeros(len(n), bool); inset[fa[mem].ravel()] = True
        flat = flat_all[inset[flat_all[:, 0]] & inset[flat_all[:, 1]]]     # coplanar halves of one facet strip
        e = np.vstack([fa[mem], flat])
        _, lab = connected_components(coo_matrix((np.ones(len(e)), (e[:, 0], e[:, 1])), shape=(len(n), len(n))), directed=False)
        faces = np.flatnonzero(inset)
        u1 = np.cross(ax, [1.0, 0, 0] if abs(ax[0]) < 0.9 else [0, 1.0, 0]); u1 /= np.linalg.norm(u1)
        u2 = np.cross(ax, u1)
        for c in np.unique(lab[faces]):
            f = faces[lab[faces] == c]
            if len(f) < 4 or np.median(np.abs(n[f] @ ax)) > 0.12:
                continue
            m = np.stack([n[f] @ u1, n[f] @ u2], 1)
            m /= np.linalg.norm(m, axis=1, keepdims=True) + 1e-12
            th = np.sort(np.degrees(np.arctan2(m[:, 1], m[:, 0])))
            if 360.0 - np.max(np.diff(np.r_[th, th[0] + 360.0])) < min_cover:
                continue
            A = np.zeros((2 * len(f), 3)); A[0::2, 0] = 1; A[1::2, 1] = 1; A[0::2, 2] = m[:, 0]; A[1::2, 2] = m[:, 1]
            s_r = np.linalg.lstsq(A, np.stack([C[f] @ u1, C[f] @ u2], 1).ravel(), rcond=None)[0][2]
            hole = bool(s_r < 0)                          # centre = point - |r| * normal: normals point to the axis
            # a strip of a sphere / torus is locally a cylinder too, but short and its surface continues smoothly
            # past both ends; a real cylinder ends at sharp edges or is at least half a radius long
            inp = np.zeros(len(n), bool); inp[f] = True
            bnd = inp[adj[:, 0]] != inp[adj[:, 1]]
            smooth = float((ang[bnd] < 20.0).mean()) if bnd.any() else 1.0
            length = float(np.ptp(mesh.vertices[mesh.faces[f]].reshape(-1, 3) @ ax))
            if smooth > 0.5 and length < 0.5 * abs(s_r):
                continue
            votes.append((ax, float(a[f].sum()) * (1.5 if hole else 1.0), hole))
            if patches is not None:
                patches.append((ax, f, hole))
    if not votes:
        return _mesh_cylinder_body(mesh)
    clusters = []
    for ax, w, hole in votes:
        for c in clusters:
            if abs(c["ax"] @ ax) > 0.985:
                c["w"] += w; c["holes"] += int(hole); break
        else:
            clusters.append(dict(ax=ax, w=w, holes=int(hole)))
    return clusters


def _mesh_cylinder_body(mesh):
    """fallback for coarse meshes: cylinder-like if face normals are (almost) all perpendicular to one axis and
    spread around it."""
    n, a = mesh.face_normals, mesh.area_faces
    C = (n * a[:, None]).T @ n / a.sum()
    w, v = np.linalg.eigh(C)                      # ascending
    axis = v[:, 0]
    lat = np.abs(n @ axis) < 0.26
    lateral = a[lat].sum() / a.sum()
    if not (w[0] < 0.2 and w[1] / max(w[2], 1e-9) > 0.55 and lateral > 0.55):
        return []
    # a square bar has the same normal covariance as a cylinder: require lateral normals all around the axis
    # (>= 12 of 36 ten-degree directions carry area, no gap above 50 deg)
    u1 = np.cross(axis, [1.0, 0, 0] if abs(axis[0]) < 0.9 else [0, 1.0, 0]); u1 /= np.linalg.norm(u1)
    u2 = np.cross(axis, u1)
    th = np.degrees(np.arctan2(n[lat] @ u2, n[lat] @ u1)) % 360.0
    hist = np.bincount((th // 10).astype(int) % 36, a[lat], minlength=36)
    used = np.flatnonzero(hist > 0.005 * a[lat].sum())
    if len(used) < 12 or np.max(np.diff(np.r_[used, used[0] + 36])) * 10 > 50:
        return []
    return [dict(ax=axis, w=lateral * a.sum(), holes=0)]


DENSE_SHARE = 0.5   # dense = at least this share of the material inside walls thicker than dense_wall


def _thickness(mesh, dense_wall):
    """(share of the material inside walls thicker than dense_wall, largest wall thickness mm) from a voxel distance
    transform. Open meshes cannot be filled: (0, 0)."""
    try:
        ext = np.asarray(mesh.extents, float)
        p = float(np.clip(ext.max() / 160.0, 0.35, dense_wall / 8.0))
        p = max(p, float(np.prod(ext + p) / 6e6) ** (1.0 / 3.0))     # at most ~6 M voxels
        S, o = voxelize_solid(mesh, p, cavities=True)
        if S.sum() < 8:
            return 0.0, 0.0
        D = distance_transform_edt(np.pad(S, 1))[1:-1, 1:-1, 1:-1]
        depth = np.maximum(D - 0.5, 0.0) * p                    # distance of each voxel centre to the surface
        # material inside walls thicker than dense_wall = the part of the solid covered by balls of that diameter
        # (morphological opening): centres deeper than r, grown back by r. The voxel depth is off by up to one pitch
        # at a wall, so voxels near the limit are decided by their distance to the surface samples themselves.
        r = dense_wall / 2.0
        core = S & (depth > r + 1.25 * p)
        band = np.argwhere(S & (np.abs(depth - r) <= 1.25 * p))
        if len(band):
            # the distance error of a sample spacing h is ~h^2 / (4 d): a spacing of one voxel is plenty
            h = max(p, math.sqrt(float(mesh.area) / 200_000.0))
            pts, _ = surface_samples(np.asarray(mesh.vertices, float), np.asarray(mesh.faces), h)
            d, _ = cKDTree(pts).query(o + (band + 0.5) * p, distance_upper_bound=r + 2.0 * p, workers=-1)
            ok = band[d + 0.25 * p >= r]                            # + p/4: a centre is at most p/2 off the mid-plane
            core[tuple(ok.T)] = True
        tmax = float(2.0 * depth[S].max() + p)
        if not core.any():
            return 0.0, tmax
        thick = S & (distance_transform_edt(~core) * p <= r + 0.5 * p)
        return float(thick.sum() / S.sum()), tmax
    except Exception:
        return 0.0, 0.0


def thin_faces(mesh, thin_mm=2.0, max_samples=120_000):
    """bool per face: the face belongs to a wall whose opposite face is closer than thin_mm (pins, thin walls)"""
    nf = len(mesh.faces)
    try:
        h = max(0.4 * thin_mm, math.sqrt(float(mesh.area) / max_samples))
        pts, fid = surface_samples(np.asarray(mesh.vertices, float), np.asarray(mesh.faces), h)
        q = np.round(pts / (0.5 * h)).astype(np.int64)                 # one sample per half-spacing cell
        q -= q.min(0)
        key = (q[:, 0] * (q[:, 1].max() + 1) + q[:, 1]) * (q[:, 2].max() + 1) + q[:, 2]
        _, keep, inv = np.unique(key, return_index=True, return_inverse=True)
        fid_all, inv = fid, inv.ravel()                                  # every face keeps its samples for the share
        pts, fid = pts[keep], fid[keep]
        nrm = mesh.face_normals[fid]
        # the opposite wall of a thin wall lies inside a small ball just behind the sample: search only there
        rad = 0.55 * thin_mm + 0.5 * h
        tree = cKDTree(pts)
        ts = np.zeros(len(pts), bool)
        for c0 in range(0, len(pts), 30_000):                          # chunks keep the pair lists small
            sl = slice(c0, c0 + 30_000)
            M = cKDTree(pts[sl] - nrm[sl] * (0.5 * thin_mm)).sparse_distance_matrix(tree, rad, output_type="coo_matrix")
            i, j = M.row + c0, M.col
            d = pts[j] - pts[i]
            ni = nrm[i]
            along = (d * ni).sum(1)                          # < 0: j lies behind i, inside the material
            hit = (i != j) & ((nrm[j] * ni).sum(1) < -0.5) & (along < -0.05 * thin_mm) & (along > -thin_mm * 1.05)
            ts[i[hit]] = True
        # share over all samples: a sliver triangle whose samples were merged into a neighbour's cell takes that
        # cell's result instead of counting as 0
        share = np.bincount(fid_all, ts[inv].astype(float), minlength=nf) / np.maximum(np.bincount(fid_all, minlength=nf), 1)
        return share >= 0.5
    except Exception:
        return np.zeros(nf, bool)


def _enclosed_cavities(mesh):
    """number of closed inner shells (cavities): split bodies with negative signed volume"""
    try:
        bodies = mesh.split(only_watertight=False)
    except Exception:
        return 0
    if len(bodies) < 2:
        return 0
    n = 0
    for b in bodies:
        try:
            if b.is_watertight and float(b.volume) < -1e-6:
                n += 1
        except Exception:
            pass
    return n


def _ribbed(mesh, dims):
    """flat part with ribs on one side: (True, normal of the big flat face) - HP56 p14 Fig 11"""
    try:
        fa, fn = np.asarray(mesh.facets_area, float), np.asarray(mesh.facets_normal, float)
    except Exception:
        return False, None
    if len(fa) == 0 or dims[2] / max(dims[1], 1e-6) > 0.25:
        return False, None
    k = int(np.argmax(fa)); A0, n0 = float(fa[k]), fn[k]
    if A0 < 0.15 * float(mesh.area):
        return False, None
    opp = fa[fn @ n0 < -0.95]
    lat = float(mesh.area_faces[np.abs(mesh.face_normals @ n0) < 0.2].sum())
    ribbed = (opp.max() if len(opp) else 0.0) < 0.6 * A0 and lat > 0.3 * A0
    return bool(ribbed), (n0.tolist() if ribbed else None)


def analyze(t, settings=None):
    """measure a part and classify it for the rule book. Writes t.info and returns it."""
    m = t.mesh
    dense_wall = float(_sget(settings, "dense_wall", 10.0))
    thin_mm = float(_sget(settings, "thin_wall_mm", 2.0))
    big_mm = float(_sget(settings, "big_part_mm", 200.0))
    obb = m.bounding_box_oriented
    ext = np.array(obb.primitive.extents)
    order = np.argsort(ext)[::-1]
    a, b, c = ext[order]
    axes = np.array(obb.primitive.transform)[:3, :3]      # columns = box axes
    long_axis, mid_axis, thin_axis = axes[:, order[0]], axes[:, order[1]], axes[:, order[2]]
    area = float(m.area)
    vol = None
    if t.shape is not None:
        try:
            vol = abs(float(t.shape.Volume()))
        except Exception:
            vol = None
    if vol is None and m.is_watertight:
        vol = abs(float(m.volume))
    t_eff = 2 * vol / area if vol and area > 0 else None          # ~ wall thickness for thin-walled parts
    long_thin = a / max(b, 1e-6) >= 10.0                          # HP56 p13
    plate = (not long_thin) and b / max(c, 1e-6) >= 10.0          # HP56 p11 flat & thin
    try:
        fa = np.asarray(m.facets_area, float); fn = np.asarray(m.facets_normal, float)
    except Exception:
        fa, fn = np.zeros(0), np.zeros((0, 3))
    big_face = float(fa.max()) if len(fa) else 0.0
    flat_panel = plate and (a >= 100.0 or big_face >= 8000.0)     # SH 2.1.1 / 5.1.3: span (longest) > 100 mm
    core, tmax = _thickness(m, dense_wall)
    dense = core >= DENSE_SHARE
    cyl = _brep_cylinder_axes(t.shape) if t.shape is not None else _mesh_cylinder_axes(m)
    tot = sum(x["w"] for x in cyl) or 1.0
    cyl_frac = sum(x["w"] for x in cyl) / (area * 1.5) if cyl else 0.0
    tf = thin_faces(m, thin_mm)
    thin_share = float(m.area_faces[tf].sum() / area) if area > 0 else 0.0
    cav = _enclosed_cavities(m)
    ribbed, rib_up = _ribbed(m, (a, b, c))
    planes = []
    for k in np.argsort(-fa)[:12]:
        if fa[k] >= 0.03 * area:
            planes.append(dict(n=fn[k].tolist(), w=float(fa[k] / area)))
    t.info = dict(
        dims=[round(float(x), 1) for x in sorted(ext, reverse=True)], length=float(a),
        volume_cm3=round(vol / 1000, 2) if vol else None, area_cm2=round(area / 100, 1),
        wall_mm=round(t_eff, 1) if t_eff else None, thick_max_mm=round(tmax, 1), core_share=round(core, 3),
        triangles=int(len(m.faces)), brep=t.shape is not None, watertight=bool(m.is_watertight),
        long_thin=bool(long_thin), plate=bool(plate), flat_panel=bool(flat_panel), big=bool(a > big_mm),
        dense=bool(dense), cylindrical=bool(cyl and cyl_frac > 0.25), holes=int(sum(x.get("holes", 0) for x in cyl)),
        hollow=bool(cav > 0), cavities=int(cav), ribbed=bool(ribbed), thin_share=round(thin_share, 3),
        warp_prone=bool(long_thin or plate),
        _long_axis=long_axis.tolist(), _mid_axis=mid_axis.tolist(), _thin_axis=thin_axis.tolist(),
        _obb_axes=axes.T.tolist(),
        _cyl=[dict(ax=x["ax"].tolist(), w=float(x["w"] / tot), holes=int(x.get("holes", 0))) for x in cyl],
        _cyl_frac=float(min(cyl_frac, 1.0)), _planes=planes, _thin_faces=np.flatnonzero(tf).astype(np.int32),
        _rib_up=rib_up, _dense_wall=dense_wall, _thin_mm=thin_mm,
    )
    t.info["classes"] = classes_of(t.info)
    t.planar_groups = None
    return t.info


def classes_of(info):
    out = [k for k in ("long_thin", "plate", "flat_panel", "cylindrical", "dense", "hollow", "ribbed") if info.get(k)]
    if info.get("thin_share", 0) >= 0.05:
        out.append("thin_walls")
    return out


def reclassify(t, settings):
    """apply a job's thresholds (dense_wall, thin_wall_mm, big_part_mm) - re-analyses only when they changed"""
    dw = float(_sget(settings, "dense_wall", 10.0)); tm = float(_sget(settings, "thin_wall_mm", 2.0))
    if not t.info or t.info.get("_dense_wall") != dw or t.info.get("_thin_mm") != tm:
        analyze(t, settings)
    t.info["big"] = bool(t.info["length"] > float(_sget(settings, "big_part_mm", 200.0)))
    t.info["classes"] = classes_of(t.info)
    return t.info


# =========================================================================== face regions (picked faces)
def segment_region(mesh, seed_face, crease_deg=25.0, drift_deg=70.0):
    """faces of the smooth surface around seed_face: grown over edges whose dihedral angle is below crease_deg
    (sharp edges are boundaries) and limited to faces within drift_deg of the seed normal, so a part that is smooth
    all over is not taken as one face."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    nf = len(mesh.faces)
    seed_face = int(np.clip(seed_face, 0, nf - 1))
    n = mesh.face_normals
    ok = n @ n[seed_face] >= math.cos(math.radians(drift_deg))
    adj = mesh.face_adjacency
    ang = np.degrees(mesh.face_adjacency_angles)
    e = adj[(ang <= crease_deg) & ok[adj[:, 0]] & ok[adj[:, 1]]]
    if len(e) == 0:
        return np.array([seed_face])
    _, lab = connected_components(coo_matrix((np.ones(len(e)), (e[:, 0], e[:, 1])), shape=(nf, nf)), directed=False)
    return np.flatnonzero(lab == lab[seed_face])


def seed_face(mesh, point, normal=None):
    """triangle nearest to a picked point (in part coordinates), preferring faces that face the same way"""
    C = mesh.triangles_center
    d = np.linalg.norm(C - np.asarray(point, float), axis=1)
    if normal is not None:
        nn = np.asarray(normal, float); nn = nn / (np.linalg.norm(nn) + 1e-12)
        d = d + 50.0 * (mesh.face_normals @ nn < 0.3)
    return int(np.argmin(d))


def region_info(mesh, faces):
    a = mesh.area_faces[faces]
    nrm = (mesh.face_normals[faces] * a[:, None]).sum(0)
    nl = float(np.linalg.norm(nrm))
    return dict(faces=len(faces), area_mm2=round(float(a.sum()), 1),
                normal=(nrm / nl).round(4).tolist() if nl > 1e-9 else [0.0, 0.0, 1.0],
                planar=bool(nl / max(a.sum(), 1e-9) > 0.995))


def face_role_regions(t):
    """[(role, face index array)] of the part's face roles (cached per rules content). Back-compatible with the v2
    'cosmetic' list of normals (planar faces with that normal)."""
    roles = list((t.rules or {}).get("faces") or [])
    legacy = (t.rules or {}).get("cosmetic") or []
    key = repr((roles, legacy, len(t.mesh.faces)))
    cache = getattr(t, "_role_cache", None)
    if cache is not None and cache[0] == key:
        return cache[1]
    out = []
    m = t.mesh
    for r in roles:
        role = r.get("role", "cosmetic")
        if role not in FACE_ROLES:
            continue
        if r.get("face_ids"):
            f = np.asarray(r["face_ids"], int)
            f = f[(f >= 0) & (f < len(m.faces))]
        else:
            sf = seed_face(m, r.get("point", [0, 0, 0]), r.get("normal"))
            f = segment_region(m, sf, float(r.get("crease_deg", 25.0)), float(r.get("drift_deg", 70.0)))
        if len(f):
            out.append((role, f))
    for nvec in legacy:
        nn = np.asarray(nvec, float); nn = nn / (np.linalg.norm(nn) + 1e-12)
        f = np.flatnonzero(m.face_normals @ nn > 0.985)
        if len(f):
            out.append(("cosmetic", f))
    t._role_cache = (key, out)
    return out


# =========================================================================== issue map (coloured part view)
# Face-level printing problems of a part in a given orientation, one colour each (UI part view, build view, report).
# Same thresholds as hp_penalty, so a coloured face is a face that costs penalty. List order = colour slot of the
# categorical palette (light, dark); the first three slots stay apart for colour-blind viewers on any pair, so the
# problems that touch most often (stairs, flat tops, flat overhangs) take them. Problems of the whole part (warpage,
# long & thin, dense, cross-section jumps, height) have no face and are listed by explain_terms.
ISSUES = [
    dict(key="stair", label="Stair-stepping", rule="O-STAIR", color="#2a78d6", dark="#3987e5",
         what="shallow slope: visible layer steps (worst at 0-1 deg)", fix="tilt it above the stair limit or make it exactly flat"),
    dict(key="capil", label="Flat top / first layer", rule="O-CAPIL", color="#eb6834", dark="#d95926",
         what="horizontal top (capillarity, sinks) or flat bottom in the first 3 mm (start with a small area)",
         fix="angle the face or start / finish with a small area"),
    dict(key="bleed", label="Flat overhang", rule="O-BLEED", color="#1baf7a", dark="#199e70",
         what="down-facing flat area above the part's base: thermal bleed, rough", fix="turn the bulk to the bottom or tilt the overhang"),
    dict(key="thinwall", label="Thin vertical wall", rule="O-THINWALL", color="#eda100", dark="#c98500",
         what="wall under the thin-wall limit standing within 15 deg of vertical: porosity (HP first)",
         fix="tilt the wall more than 15 deg"),
    dict(key="smallup", label="Fine feature facing up", rule="O-SMALL", color="#e87ba4", dark="#d55181",
         what="thin detail facing up: bubbles, sinks, abrasion", fix="turn the detail face down"),
    dict(key="hole", label="Hole / pin not vertical", rule="O-HOLES", color="#008300", dark="#008300",
         what="cylinder axis more than 15 deg from Z: oval holes, faceted pins", fix="stand the axis upright"),
    dict(key="face", label="Required face wrong way", rule="U-FACE", color="#6250d6", dark="#9085e9",
         what="a face role picked on the part points the wrong way or lies in the stair band", fix="re-orient or change the face role"),
    dict(key="tiger", label="Tiger stripes", rule="O-TIGER", color="#e34948", dark="#e66767",
         what="PA12S / PA12W: plane facing the front or rear (Y)", fix="turn the plane away from Y"),
]
ISSUE_BIT = {d["key"]: i for i, d in enumerate(ISSUES)}
ISSUE_PRECEDENCE = ("face", "hole", "thinwall", "smallup", "bleed", "capil", "stair", "tiger")   # colour of a face with several


def cylinder_patches(t):
    """[(axis, face ids, hole)] of the cylindrical patches of the part's mesh (cached on the template)"""
    c = getattr(t, "_cyl_patches", None)
    if c is None or c[0] != len(t.mesh.faces):
        lst = []
        try:
            _mesh_cylinder_axes(t.mesh, patches=lst)
        except Exception:
            lst = []
        t._cyl_patches = c = (len(t.mesh.faces), lst)
    return c[1]


def issue_map(t, R=None, settings=None, prio=None):
    """face-level printing problems of part t in orientation R (default: as imported). Returns dict(mask = uint16 per
    face, bit i = ISSUES[i]; issues = ISSUES rows with the problem's area share and face count; precedence)."""
    m = t.mesh
    R = np.eye(3) if R is None else np.asarray(R, float)
    if not getattr(t, "info", None):
        analyze(t, settings)
    info = t.info
    prio = prio or part_weights(t, settings)
    a = m.area_faces
    A = float(a.sum()) or 1.0
    n = m.face_normals
    nz = n @ R[2]
    ang = np.degrees(np.arccos(np.clip(np.abs(nz), 0, 1)))
    up, down = nz > 1e-9, nz < -1e-9
    th_up, th_dn = prio.get("_stair", (25.0, 15.0))
    z = m.vertices @ R[2]
    zf = z[m.faces]
    zmin, zmax = float(z.min()), float(z.max())
    band = min(3.0, 0.25 * max(zmax - zmin, 1e-9))
    tilted, flat = ang >= 0.05, ang < 2.0
    sin15 = math.sin(math.radians(15.0))
    hit = {}
    hit["stair"] = tilted & ((up & (ang < th_up)) | (down & (ang < th_dn)))
    # the first / overhang split by planar face, as hp_penalty does: a ~1 deg tilt must not split a flat bottom
    order, starts, grp = _planar_groups(t)
    gmin = np.minimum.reduceat(zf.min(1)[order], starts)[grp]
    hit["capil"] = (up & flat) | (down & flat & (gmin <= zmin + band))
    hit["bleed"] = down & flat & (gmin > zmin + band)
    thin = np.zeros(len(a), bool)
    tf = info.get("_thin_faces")
    if tf is not None and len(tf):
        thin[np.asarray(tf, int)] = True
    if info.get("plate"):                                    # a plate's own big faces are not fine features
        thin &= np.abs(n @ np.asarray(info["_thin_axis"], float)) < 0.9
    shop = prio.get("_mode", "hp") == "shop"
    hit["thinwall"] = thin & ((np.abs(nz) < math.cos(math.radians(15.0))) if shop else (np.abs(nz) < sin15))
    zc = m.triangles_center @ R[2]
    hit["smallup"] = thin & (nz > sin15) & (zc > float((zc * a).sum() / A))   # high and facing up, as in hp_penalty
    hole = np.zeros(len(a), bool)
    for ax, f, concave in cylinder_patches(t):
        if info.get("long_thin") and not concave:             # thin & long: O-LONG decides the body's axis
            continue
        if _tilt_from((R @ np.asarray(ax, float))[2]) > 15.0:
            hole[f] = True
    hit["hole"] = hole
    face = np.zeros(len(a), bool)
    mode = "shop" if shop else "hp"
    for role, f in face_role_regions(t):
        want_up = role in ("text_debossed", "groove") or (role == "text_embossed" and mode == "shop")
        nzf, angf = nz[f], ang[f]
        if want_up:
            bad = (nzf < -sin15) | ((nzf > 0) & (angf >= 0.05) & (angf < th_up))
        else:
            bad = (nzf > sin15) | ((nzf < 0) & (angf >= 0.05) & (angf < th_dn))
        face[f[bad]] = True
    hit["face"] = face
    tiger = np.zeros(len(a), bool)
    if prio.get("_material", "PA12") in ("PA12S", "PA12W"):
        tiger = (np.abs(n @ R[1]) > 0.9) & (ang > 60.0)
    hit["tiger"] = tiger
    mask = np.zeros(len(a), np.uint16)
    rows = []
    for i, d in enumerate(ISSUES):
        h = hit[d["key"]]
        mask |= (h.astype(np.uint16) << np.uint16(i))
        row = dict(d, share=round(float(a[h].sum() / A), 4), faces=int(h.sum()))
        if shop and d["key"] == "thinwall":
            row.update(what="thin wall not lying flat (shop rule: face-down rather than inclined)", fix="lay the wall flat")
        rows.append(row)
    return dict(mask=mask, issues=rows, precedence=list(ISSUE_PRECEDENCE))


def issue_colors(mask, theme="light", base=(0.80, 0.80, 0.78), hidden=()):
    """RGB (0-1) per face from an issue mask: the colour of the first problem in ISSUE_PRECEDENCE that is not hidden,
    else the neutral base colour"""
    rgb = np.tile(np.asarray(base, float), (len(mask), 1))
    done = np.zeros(len(mask), bool)
    for key in ISSUE_PRECEDENCE:
        if key in hidden:
            continue
        d = ISSUES[ISSUE_BIT[key]]
        h = d["dark" if theme == "dark" else "color"].lstrip("#")
        sel = ~done & ((mask >> np.uint16(ISSUE_BIT[key])) & 1).astype(bool)
        rgb[sel] = [int(h[k:k + 2], 16) / 255.0 for k in (0, 2, 4)]
        done |= sel
    return rgb


# =========================================================================== orientations
def dst_axis_name(d):
    i = int(np.argmax(np.abs(d)))
    return "xyz"[i] if np.abs(d).max() > 0.99 else "z"


def _align(src, dst):
    src = np.asarray(src, float); dst = np.asarray(dst, float)
    src = src / (np.linalg.norm(src) + 1e-12); dst = dst / (np.linalg.norm(dst) + 1e-12)
    return Rot.align_vectors([dst], [src])[0]


def candidate_orientations(t, level: str) -> list[np.ndarray]:
    """orientation candidates: cube group, principal axes, flat faces down, tilts, and one family per rule target
    (long axis horizontal along Y / vertical, plates flat / sideways / 3-5 deg, holes vertical, face roles, ribs
    down, load axis horizontal, small features down, dense parts diagonal)"""
    mesh = t.mesh
    info = t.info or {}
    cube = list(Rot.create_group("O"))
    rs = list(cube)
    zspin = lambda base, n, step: [Rot.from_euler("z", step * k, degrees=True) * base for k in range(n)]
    if level in ("normal", "thorough"):
        rs += [Rot.from_euler("z", 45, degrees=True) * g for g in cube]
        try:
            _, vecs = np.linalg.eigh(mesh.moment_inertia)
            Rp = vecs.T.copy()
            if np.linalg.det(Rp) < 0:
                Rp[2] *= -1
            rs += [g * Rot.from_matrix(Rp) for g in cube]
        except Exception:
            pass
        try:
            facets = sorted(zip(mesh.facets_area, mesh.facets_normal), key=lambda x: -x[0])[:3]
            for _, nrm in facets:
                for s in (-1, 1):                          # big face down and up
                    base = _align(s * np.asarray(nrm), [0, 0, -1])
                    rs += zspin(base, 8, 45)
                    for tilt in (20, 25, 30, 45, 60):      # HP56 > 20 deg (25 deg in Balanced), SH 20-45, diag band
                        for k in range(4):
                            rs.append(Rot.from_euler("z", 90 * k, degrees=True) * Rot.from_euler("x", tilt, degrees=True) * base)
        except Exception:
            pass
        for ax in ([1, 1, 1], [1, 1, -1], [1, -1, 1], [-1, 1, 1]):
            a = np.array(ax, float) / math.sqrt(3)
            for sgn in (1, -1):
                base = _align(a, [0, 0, sgn])
                rs += zspin(base, 12 if level == "thorough" else 4, 30)
    targets = []
    if info.get("_long_axis") is not None:
        la = np.array(info["_long_axis"])
        targets += [(la, [0, 0, 1]), (la, [0, 1, 0]), (la, [1, 0, 0]), (la, [1, 1, 0])]
    if info.get("_thin_axis") is not None:
        ta = np.array(info["_thin_axis"])
        targets += [(ta, [0, 0, 1]), (ta, [1, 0, 0])]         # flat; sideways with the long side along Y
    for c in info.get("_cyl", [])[:3]:
        targets.append((np.array(c["ax"]), [0, 0, 1]))
    if info.get("_rib_up") is not None:
        targets.append((np.array(info["_rib_up"]), [0, 0, 1]))
    lax = (t.rules or {}).get("load_axis")
    if lax:
        targets += [(np.array(lax, float), [1, 0, 0]), (np.array(lax, float), [0, 1, 0])]
    for src, dst in targets:
        dst = np.array(dst, float) / np.linalg.norm(dst)
        for s in (1, -1):
            base = _align(s * src, dst)
            rs += [Rot.from_euler(dst_axis_name(dst), 45 * k, degrees=True) * base for k in range(8)]
    # long parts horizontal along Y, rolled about Y (HP56 p14)
    if info.get("long_thin") or info.get("plate"):
        la = np.array(info["_long_axis"])
        for s in (1, -1):
            base = _align(s * la, [0, 1, 0])
            rs += [Rot.from_euler("y", 45 * k, degrees=True) * base for k in range(8)]
    # tilts about the part's long axis keep the Z height low and spread the area over many layers (HP56 p8, Fig 5)
    if info.get("_long_axis") is not None and info.get("_thin_axis") is not None:
        la, ta = np.array(info["_long_axis"]), np.array(info["_thin_axis"])
        for s in (1, -1):
            b0 = _align(s * ta, [0, 0, 1])                       # flat ...
            lv = b0.apply(la); spin = math.degrees(math.atan2(lv[0], lv[1]))
            b1 = Rot.from_euler("z", spin, degrees=True) * b0    # ... with the long axis along Y
            for tilt in (20, 25, 30, 45):
                for sg in (1, -1):
                    rs.append(Rot.from_euler("y", sg * tilt, degrees=True) * b1)
    # flat panels: 3-5 deg tilts about X and Y (SH 5.1.3); also small tilts are needed to show the trade-off
    if info.get("plate"):
        ta = np.array(info["_thin_axis"])
        for s in (1, -1):
            base = _align(s * ta, [0, 0, 1])
            for spin in (0, 90):
                b2 = Rot.from_euler("z", spin, degrees=True) * base
                for tilt in (3, 4, 5, 20, 25, 30):
                    for axn in ("x", "y"):
                        rs.append(Rot.from_euler(axn, tilt, degrees=True) * b2)
    # face roles: region normal down (or up), plus tilts of 15 / 20 deg (down-facing smoothness, HP56 p24)
    for role, f in face_role_regions(t):
        nrm = region_info(mesh, f)["normal"]
        want = [0, 0, 1] if role in ("text_debossed", "groove") else [0, 0, -1]
        for w in (want, [0, 0, -want[2]]):
            base = _align(nrm, w)
            rs += zspin(base, 8, 45)
            for tilt in (15, 20, 30):
                for k in range(4):
                    rs.append(Rot.from_euler("z", 90 * k, degrees=True) * Rot.from_euler("x", tilt, degrees=True) * base)
    # small features down: the direction from the part centre to its thin regions points down
    tfi = info.get("_thin_faces")
    if tfi is not None and len(tfi):
        C = mesh.triangles_center
        a = mesh.area_faces
        v = (C[tfi] * a[tfi, None]).sum(0) / a[tfi].sum() - (C * a[:, None]).sum(0) / a.sum()
        if np.linalg.norm(v) > 1e-6:
            rs += zspin(_align(v, [0, 0, -1]), 8, 45)
    # dense parts at an angle (HP56 p15): box diagonal vertical
    if info.get("dense") and info.get("_obb_axes"):
        A3 = np.array(info["_obb_axes"])
        for sx in (1, -1):
            for sy in (1, -1):
                rs += zspin(_align(A3[0] + sx * A3[1] + sy * A3[2], [0, 0, 1]), 6, 60)
    if level == "thorough":
        rs += list(Rot.random(48, random_state=1))
    mats = []                                    # drop duplicates (first one kept), one array compare per candidate
    keep = np.zeros((len(rs), 3, 3))
    for r in rs:
        M = r.as_matrix()
        if not mats or not (np.abs(keep[:len(mats)] - M).max(axis=(1, 2)) < 1e-3).any():
            keep[len(mats)] = M; mats.append(M)
    return mats


def allowed_orientation(R: np.ndarray, rules: dict) -> bool:
    mode = rules.get("orientation", rules.get("orientations", "auto"))
    if mode == "fixed":
        return np.allclose(R, np.eye(3), atol=1e-6)
    if mode in ("upright", "z-spin"):
        return abs(R[2, 2] - 1.0) < 1e-6
    return True


# =========================================================================== orientation penalty
def _planar_groups(t):
    """faces grouped by planar facet (single faces are their own group), sorted for np.*.reduceat"""
    if getattr(t, "planar_groups", None) is None:
        nf = len(t.mesh.faces)
        grp = np.arange(nf)
        try:
            for k, f in enumerate(t.mesh.facets):
                grp[f] = nf + k
        except Exception:
            pass
        _, grp = np.unique(grp, return_inverse=True)
        grp = grp.ravel()
        order = np.argsort(grp, kind="stable")
        starts = np.flatnonzero(np.r_[True, np.diff(grp[order]) != 0])
        t.planar_groups = (order, starts, grp)
    return t.planar_groups


def _tilt_from(axis_z):
    """angle (deg) between a unit vector's direction and the vertical"""
    return math.degrees(math.acos(min(1.0, abs(float(axis_z)))))


def xsec_term(t, R, prio=None):
    """O-XSEC: how abruptly the part's own fused area changes over its height (0 = gradual, 1 = severe). Interior of
    the part only (its start and end belong to O-FIRST / O-LAST). SH 5.1.4: thin/thick < 0.5 between layers,
    > 25 % per 5 mm."""
    m = t.mesh
    if not m.is_watertight:                       # slices of an open mesh do not close: the profile is meaningless
        return 0.0
    z = m.vertices @ R[2]
    H = float(z.max() - z.min())
    step = max(1.0, H / 100.0)
    try:
        A = area_profile(m, R, step)
    except Exception:
        return 0.0
    edge = max(1, int(round(2.0 / step)))
    Ai = A[edge:len(A) - edge]
    if len(Ai) < 3 or A.mean() <= 0:
        return 0.0
    floor = 0.25 * float(A.mean())
    a0, a1 = Ai[:-1], Ai[1:]
    big = np.maximum(a0, a1)
    sel = big >= floor
    v1 = 0.0
    if sel.any():
        ratio = np.minimum(a0, a1)[sel] / big[sel]
        v1 = float(np.clip((0.5 - ratio) / 0.5, 0, 1).max())
    k = max(1, int(round(5.0 / step)))
    v5 = 0.0
    if len(Ai) > k:
        b0, b1 = Ai[:-k], Ai[k:]
        rel = np.abs(b1 - b0) / np.maximum(np.maximum(b0, b1), floor)
        v = np.sort(np.clip((rel - 0.25) / 0.75, 0, 1))[::-1]
        v5 = float(v[:3].mean())
    return 0.6 * v1 + 0.4 * v5


def orientation_penalties(t, Rs, prio, k_xsec=24):
    """penalties of many candidate orientations: every term for all, plus the (slow) cross-section term O-XSEC for
    the k_xsec best ones; the others get a pessimistic estimate (75th percentile of the computed values), so they
    can never jump ahead because their xsec was not computed. Returns (totals, terms list)."""
    res = [hp_penalty(t, R, prio) for R in Rs]
    tot = np.array([r[0] for r in res], float)
    terms = [r[1] for r in res]
    w = float(prio.get("xsec", 0.0))
    if w <= 0 or not len(Rs):
        return tot, terms
    best = np.argsort(tot)[:k_xsec]
    xs = {}
    for i in best:
        xs[int(i)] = xsec_term(t, Rs[i], prio)
    est = float(np.percentile(list(xs.values()), 75)) if xs else 0.0
    for i in range(len(Rs)):
        v = xs.get(i, est)
        terms[i]["xsec"] = round(v, 3)
        tot[i] += w * v
    return tot, terms


def hp_penalty(t, R: np.ndarray, prio: dict, with_xsec=False) -> tuple[float, dict]:
    """orientation penalty of the rule book (0 = ideal) and its terms. prio = part_weights(t, settings).
    The cross-section term (O-XSEC) is slow and only added with with_xsec=True (or via orientation_penalties)."""
    m = t.mesh
    info = t.info
    a = m.area_faces
    A = float(a.sum())
    nz = m.face_normals @ R[2]                                       # only heights matter: the z row of R
    ang = np.degrees(np.arccos(np.clip(np.abs(nz), 0, 1)))           # surface angle to the XY plane
    up, down = nz > 1e-9, nz < -1e-9
    th_up, th_dn = prio.get("_stair", (25.0, 15.0))
    mode = prio.get("_mode", "hp")
    # O-STAIR: shallow up-facing x1, shallow down-facing x0.3, any face tilted 0-1 deg x2 (HP56 p24)
    tilted = ang >= 0.05
    near0 = tilted & (ang < 1.0)
    stair = (a[up & tilted & (ang < th_up)].sum() + 0.3 * a[down & tilted & (ang < th_dn)].sum() + 2.0 * a[near0].sum()) / A
    # near-horizontal faces count as "flat" with a weight that fades out between 2 deg and the stair limit
    wflat = np.clip((th_up - ang) / max(th_up - 2.0, 1e-6), 0.0, 1.0)
    top = float((a * wflat)[up].sum() / A)                            # O-CAPIL
    z = m.vertices @ R[2]
    zmin, zmax = float(z.min()), float(z.max())
    H = max(zmax - zmin, 1e-9)
    band = min(3.0, 0.25 * H)                                         # "the last / first area": top / bottom 3 mm
    # O-LAST / O-FIRST / O-BLEED: a planar face counts completely once any point of it is in the band (a tilt of
    # ~1 deg must not push half of a flat top out of the band)
    order, starts, grp = _planar_groups(t)
    o = order[wflat[order] > 0]                   # faces of one planar group share their normal: all or none
    last = first = bleed = 0.0
    if len(o):
        g = grp[o]
        st = np.flatnonzero(np.r_[True, g[1:] != g[:-1]])
        rep = np.diff(np.r_[st, len(o)])
        zf = z[m.faces[o]]
        gmax = np.repeat(np.maximum.reduceat(zf.max(1), st), rep)
        gmin = np.repeat(np.minimum.reduceat(zf.min(1), st), rep)
        aw = a[o] * wflat[o]
        last = float(aw[up[o] & (gmax >= zmax - band)].sum() / A)
        first = float(aw[down[o] & (gmin <= zmin + band)].sum() / A)
        bleed = float(aw[down[o] & (gmin > zmin + band)].sum() / A)   # down-facing overhang above the base (HP56 p26)
    length = max(float(info.get("length") or np.ptp(m.vertices, axis=0).max()), 1e-9)
    height = H / length                                                # own longest dimension: spin-invariant
    terms = dict(stair=stair, top=top, last=last, first=first, xsec=0.0, bleed=bleed, height=height, warp=0.0, long=0.0,
                 longy=0.0, cyl=0.0, smallup=0.0, thinwall=0.0, ribs=0.0, hollow=0.0, dense=0.0, diag=0.0, tiger=0.0,
                 matsurf=0.0, faces=0.0, load=0.0, holes=0.0)
    # O-DIAG: big planar faces between diag_min and diag_max
    pl = info.get("_planes") or []
    if pl:
        lo_, hi_ = prio.get("_diag", (20.0, 45.0))
        Pn = np.array([q["n"] for q in pl]) @ R[2]
        pw = np.array([q["w"] for q in pl])
        pa = np.degrees(np.arccos(np.clip(np.abs(Pn), 0, 1)))
        dev = np.clip(np.maximum(lo_ - pa, pa - hi_) / 30.0, 0.0, 1.0)
        terms["diag"] = float((pw * dev).sum() / pw.sum())
    # O-WARP: flat & thin parts
    if info.get("plate"):
        phi = _tilt_from((R @ np.array(info["_thin_axis"]))[2])      # 0 = flat, 90 = standing
        if mode == "shop" and info.get("flat_panel"):
            dev = 0.0 if 3.0 <= phi <= 5.0 else min(abs(phi - 3.0), abs(phi - 5.0))
            terms["warp"] = min(1.0, dev / 10.0)                          # SH 5.1.3: 3-5 deg
        else:
            flat_pen = math.sin(math.radians(phi))                       # HP56 p14: flat
            if info.get("length", 0) > prio.get("_big_mm", 200.0):       # big: flat
                terms["warp"] = flat_pen
            else:                                                        # HP56 p15/p17: small: flat or sideways along Y
                lz = abs((R @ np.array(info["_long_axis"]))[2])
                ly = abs((R @ np.array(info["_long_axis"]))[1])
                side_pen = math.cos(math.radians(phi)) + (1.0 - ly) * 0.5 + lz * 0.5
                terms["warp"] = min(flat_pen, side_pen)
    # O-LONG / O-LONGY: thin & long parts
    if info.get("long_thin"):
        # long axis horizontal (HP56 p14 along Y, p18 starts with 'minimize Z'; 'vertical (sideways)' for small parts
        # means on its side, p15 / p17); a strip stands on its edge when small (p15 / p17), lies flat when big (p14).
        # SH 5.4: always horizontal.
        terms["long"] = abs((R @ np.array(info["_long_axis"]))[2])
        d = info.get("dims") or [1.0, 1.0, 1.0]
        if mode != "shop" and d[1] >= 1.5 * d[2]:
            ax = "_thin_axis" if info.get("length", 0) > prio.get("_big_mm", 200.0) else "_mid_axis"
            terms["long"] = min(1.0, terms["long"] + 0.5 * (1.0 - abs((R @ np.array(info[ax]))[2])))
    if info.get("long_thin") or (info.get("plate") and info.get("big")):
        lv = R @ np.array(info["_long_axis"])
        hxy = math.hypot(lv[0], lv[1])
        if hxy > 1e-6:
            terms["longy"] = float(abs(lv[0]))                        # share along X (0 when vertical)
    # O-HOLES
    if info.get("_cyl"):
        body = 0.0 if info.get("long_thin") else 1.0             # thin & long: O-LONG decides the axis (specific rule)
        terms["cyl"] = body * info["_cyl_frac"] * sum(c["w"] * (1 - abs((R @ np.array(c["ax"]))[2])) for c in info["_cyl"])
        nh = sum(c["holes"] for c in info["_cyl"])
        tilt = lambda c: np.degrees(np.arccos(min(1.0, abs((R @ np.array(c["ax"]))[2])))) / 90.0
        if nh:
            terms["cyl"] += sum(c["holes"] / nh * tilt(c) for c in info["_cyl"])
        if (t.rules or {}).get("holes_critical"):                 # U-HOLES is L1: weight 3 whatever the goal
            ws = [c["holes"] for c in info["_cyl"]] if nh else [c["w"] for c in info["_cyl"]]
            # full L1 cost from 10 deg of tilt on: a critical bore is vertical, not 'rather vertical'
            terms["holes"] = float(sum(w * min(1.0, 9.0 * tilt(c)) for w, c in zip(ws, info["_cyl"])) / max(sum(ws), 1e-12))
    # O-SMALL / O-THINWALL: thin regions
    tfi = info.get("_thin_faces")
    if tfi is not None and len(tfi):
        at = a[tfi]
        zc = (m.triangles_center[tfi] @ R[2])
        zcom = float((m.triangles_center @ R[2] * a).sum() / A)
        s = float((at * np.clip((zc - zcom) / (H / 2.0), -1, 1)).sum() / at.sum())
        terms["smallup"] = (s + 1.0) / 2.0 * min(1.0, 5.0 * info.get("thin_share", 0.0))
        nzt = np.abs(nz[tfi])
        if mode == "shop":
            terms["thinwall"] = float((at * (1.0 - nzt)).sum() / at.sum())
        else:
            terms["thinwall"] = float(at[nzt < math.sin(math.radians(15.0))].sum() / at.sum())
        terms["thinwall"] *= min(1.0, 5.0 * info.get("thin_share", 0.0))
    # O-RIBS
    if info.get("_rib_up") is not None:
        terms["ribs"] = (1.0 - float((R @ np.array(info["_rib_up"]))[2])) / 2.0
    # O-HOLLOW: hot spots on horizontal faces of hollow enclosed parts
    if info.get("hollow"):
        terms["hollow"] = float(a[ang < 5.0].sum() / A)
    # O-DENSE: not with a box axis vertical
    if info.get("dense") and info.get("_obb_axes"):
        cz = np.abs(np.array(info["_obb_axes"]) @ R[2])
        terms["dense"] = float(cz.max() ** 6)
    # material surfaces (HP56 p30-31)
    mat = prio.get("_material", "PA12")
    if mat in ("PA12S", "PA12W"):
        ny = np.abs(m.face_normals @ R[1])
        terms["tiger"] = float(a[(ny > 0.9) & (ang > 60)].sum() / A)
    if mat == "PA12W":
        terms["matsurf"] = float(a[down & (ang < 5.0)].sum() / A)
    # L1: face roles and load axis
    regs = face_role_regions(t)
    if regs:
        pens = []
        for role, f in regs:
            af = a[f]; nzf = nz[f]; angf = ang[f]
            want_up = role in ("text_debossed", "groove") or (role == "text_embossed" and mode == "shop")
            if want_up:
                wrong = (1.0 - nzf) / 2.0
                band_ = (nzf > 0) & (angf >= 0.05) & (angf < th_up)
            else:
                wrong = (1.0 + nzf) / 2.0
                band_ = (nzf < 0) & (angf >= 0.05) & (angf < th_dn)
            pens.append(float((af * wrong).sum() / af.sum() + 0.5 * af[band_].sum() / af.sum()))
        terms["faces"] = float(np.mean(pens))
    lax = (t.rules or {}).get("load_axis")
    if lax:
        v = np.asarray(lax, float)
        terms["load"] = abs(float((R @ (v / (np.linalg.norm(v) + 1e-12)))[2]))
    if with_xsec and prio.get("xsec", 0.0) > 0:
        terms["xsec"] = xsec_term(t, R, prio)
    total = sum(prio.get(k, 0.0) * terms[k] for k in ORIENT_TERMS) + L1_WEIGHT * (terms["faces"] + terms["load"] + terms["holes"])
    return float(total), {k: round(float(v), 3) for k, v in terms.items()}


def best_orientation(t, settings):
    prio = part_weights(t, settings)
    Rs = [R for R in candidate_orientations(t, _sget(settings, "orient_level", "normal")) if allowed_orientation(R, t.rules)] or [np.eye(3)]
    tot, terms = orientation_penalties(t, Rs, prio)
    i = int(np.argmin(tot))
    return Rs[i], (float(tot[i]), terms[i])


def explain_terms(terms, prio):
    """[(term, rule id, value, weight, contribution)] sorted by contribution - for the UI and the report"""
    out = []
    for k, v in terms.items():
        w = L1_WEIGHT if k in L1_TERMS else float(prio.get(k, 0.0))
        out.append((k, TERM_RULE.get(k, ""), float(v), w, float(v) * w))
    return sorted(out, key=lambda x: -x[4])


# =========================================================================== process advice
def process_advice(templates, placed, settings, density=None):
    """build-level advice (print profile, cooling, density, environment). Print mode and cooling are ONE setting per
    job, so the goals of all parts interact here."""
    adv = []
    used = list({id(p.template): p.template for p in placed}.values())
    if not used:
        return adv
    mode = str(_sget(settings, "rule_priority", "hp"))
    material = str(_sget(settings, "material", "PA12")).upper()
    sh = {t.name: part_shares(t, settings) for t in used}
    acc = [t.name for t in used if sh[t.name]["accuracy"] >= 0.5 or t.rules.get("critical") or t.rules.get("holes_critical")]
    mech = [t.name for t in used if sh[t.name]["mechanical"] >= 0.5]
    look = [t.name for t in used if sh[t.name]["look"] >= 0.5 or t.rules.get("faces") or t.rules.get("cosmetic")]
    warp = [t.name for t in used if t.info.get("warp_prone") or t.info.get("long_thin") or t.info.get("plate")]
    dense = [t.name for t in used if t.info.get("dense")]
    hollow = [t.name for t in used if t.info.get("hollow")]
    thin = [t.name for t in used if t.info.get("thin_share", 0) >= 0.05]
    short = lambda L: ", ".join(L[:4]) + (f" (+{len(L) - 4})" if len(L) > 4 else "")
    # cooling (HP56 p9, p15, p17, p19-20)
    if mech and warp:
        adv.append(f"CONFLICT cooling: fast cooling raises elongation of {short(mech)} but must not be used for "
                   f"warpage-prone parts ({short(warp)}). Use natural cooling +50 % or split the job. [HP56 p15, p19]")
    elif warp:
        adv.append(f"Cooling: natural cooling +50 % extra time for warpage-prone parts ({short(warp)}); no fast cooling. [HP56 p15, p17, p18]")
    elif mech:
        adv.append("Cooling: fast cooling for elongation and impact resistance (no warpage-prone parts in this job). [HP56 p19-20]")
    else:
        adv.append("Cooling: natural cooling (recommended for all materials for look & feel). [HP56 p9]")
    adv.append("Cooling profile 'Extract' if the job is cooled in the natural cooling unit. [HP56 p43]")
    # print profile (HP56 p14-16, p33-34; SH 7)
    fast = bool(dense and material == "PA12" and not acc)
    if fast and thin:
        adv.append(f"CONFLICT print profile: Fast helps dense parts ({short(dense)}), but thin walls ({short(thin)}) need "
                   f"Standard / not Fast against porosity. Choose by the more critical parts or split the job. "
                   f"[HP56 p16, p33-34; SH 10.6]")
    elif fast:
        adv.append(f"Print profile: Fast helps dense parts ({short(dense)}) against sinks and heat; short bucket. [HP56 p16, SH 10.3]")
    tall = sorted({p.template.name for p in placed if p.R is not None
                   and float(np.ptp(p.template.mesh.vertices @ np.asarray(p.R)[2])) > 100.0})
    if tall and str(_sget(settings, "print_profile", "balanced")) == "balanced":
        adv.append(f"Balanced profile: parts taller than 100 mm in Z ({short(tall)}) belong in the centre; Standard "
                   f"reduces lateral warpage. [HP56 p14-15]")
    if thin and material in ("PA12", "PA12W") and not fast:
        adv.append(f"Porosity on thin walls ({short(thin)}): keep RH well above 50 %, small features in the centre, "
                   f"Standard profile for PA12, recoater delay in Balanced. [HP56 p33-34, SH 3.3]")
    # density (K5)
    if density is not None:
        lo, hi = (0.08, 0.12) if mode != "shop" else (0.15, 0.22)
        if dense or mech:
            lo, hi = (0.08, 0.10) if mode != "shop" else (0.12, 0.22)
        d = float(density)
        src = "HP56 p5, p15, p19" if mode != "shop" else "SH 6.1"
        if d > 0.20 and dense:
            adv.append(f"Packing density {100 * d:.1f} % - above 20 % is strongly discouraged for dense parts. [HP56 p16]")
        elif d < lo:
            adv.append(f"Packing density {100 * d:.1f} % is below the target {100 * lo:.0f}-{100 * hi:.0f} %: add parts or use a shorter bucket. [{src}]")
        elif d > hi:
            adv.append(f"Packing density {100 * d:.1f} % is above the target {100 * lo:.0f}-{100 * hi:.0f} %. [{src}]")
        else:
            adv.append(f"Packing density {100 * d:.1f} % is within the target {100 * lo:.0f}-{100 * hi:.0f} %. [{src}]")
    if dense:
        adv.append(f"Dense parts ({short(dense)}): >= {_sget(settings, 'dense_gap', 10.0):g} mm apart, centred, consider hollowing "
                   f"(2 mm walls, two 5 mm drain holes) or lattices. [HP56 p5, p15, p21]")
    if hollow:
        adv.append(f"Hollow enclosed parts ({short(hollow)}): perforate them (escape holes) against hot spots. [HP56 p35-36]")
    if look:
        adv.append(f"Look & feel ({short(look)}): visible faces down, no up-facing areas below 20-25 deg, small last area. [HP56 p7, p24]")
    if mech and acc:
        adv.append(f"Mechanical ({short(mech)}) and accurate parts ({short(acc)}) share one profile and cooling: check the trade-off or split. [HP56 p6]")
    if material == "TPU":
        adv.append("TPU: TPU material profile, >= 6 mm between parts, do not mix with PA12 in one build. [SH 2.2.1]")
    if material == "PA12FR":
        adv.append("PA12FR: avoid massive parts in the centre (yellowish hue). [HP56 p31]")
    if material == "TPU":
        adv.append("Environment: keep the room and powder conditions of the TPU material profile. [SH 2.2]")
    else:
        adv.append(f"Environment: 20-30 deg C (optimal 24-26 deg C), 50-70 % RH for {MATERIALS.get(material, material)}; "
                   f"fresh powder ratio as specified. [HP56 p4, SH 3.1]")
    adv.append("Repeat jobs: keep the orientation and print configuration constant for repeatability. [HP56 p11]")
    if mode == "shop":
        ks = [c["id"] for c in CONFLICTS if c["resolution"]["hp"] != c["resolution"]["shop"]]
        adv.append(f"Rule priority: shop handbook first on the conflicts where it differs ({', '.join(ks)}).")
    return adv


def rulebook_json(settings=None):
    """everything the UI, the report and the visualisation need about the rules (JSON-safe)"""
    return dict(version=RULEBOOK_VERSION, sources=SOURCES, levels=LEVELS, rules=RULES, conflicts=CONFLICTS,
                undefined=UNDEFINED_TERMS, goals=GOAL_LABELS,
                weights={k: dict(zip(GOALS, w)) for k, w in TERM_WEIGHTS.items()}, term_rule=TERM_RULE,
                l1_weight=L1_WEIGHT, holes_critical_x=HOLES_CRITICAL_X, face_roles=FACE_ROLES, grouping=GROUPING,
                materials=MATERIALS, profiles=PRINT_PROFILES, issues=ISSUES, issue_precedence=list(ISSUE_PRECEDENCE))
