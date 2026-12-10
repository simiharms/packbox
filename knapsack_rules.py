"""
knapsack_rules - the rule book of knapsack 6: rule catalogue with sources, hierarchy and conflicts, part analysis,
orientation penalty, face regions (cosmetic / text / datum faces) and process advice.

Sources (HP and HP-partner documents only; HP56 page numbers are the PDF pages of the local file):
  HP56  HP Technical Newsletter "Process recommendations for part quality for HP 3D HR PA 12, PA12S, PA12 W, PA12 Glass
        Beads and HP 3D PA12 FR - HP Jet Fusion 5600 Series", Edition 3, August 2026.  The official guide; verified.
  HP17  HP "Multi Jet Fusion printing tips and tricks" (3200/4200, 2017), hosted by HP partners Cimquest and Endeavor
        3D.  Applies where HP56 is silent.
  HPDG  HP design guide "Design for MJF parts" (2018), hosted by HP reseller Ajatec.
  HPSS  HP SmartStream 3D Build Manager user guide (definition of the packing density).
  HP1200 HP Jet Fusion 1200 product page / FAQ (another printer; part spacing only).
  FAM-TPU Forward AM "Business and Technology Overview of Ultrasint TPU01" (2023) - TPU is not covered by HP56.
  PB    knapsack defaults where HP gives no number (adjustable; marked as such everywhere).
  USER  decisions of the shop owner given to knapsack directly (dated).
  The HP17 / HPDG / HPSS / HP1200 / FAM-TPU statements were taken from search excerpts (the documents could not be
  opened here): wording and page are to be checked before relying on them; knapsack cites them as "(excerpt)".

Hierarchy (what wins when two rules pull a part in different directions):
  L0  hard constraints: box, wall / floor / ceiling clearances, part-to-part gaps, nested parts that can be taken
      out after unpacking (P-NEST). Never traded.
  L1  explicit requirements set on a part: face roles, load axis, holes critical, critical part, grouping.
  L2  official HP guide for the 5600 (HP56), weighted by the part's goal mix (look & feel / accuracy / mechanical).
  L3  other HP and HP-partner documents (HP17, HPDG, FAM-TPU): only where HP56 is silent; HP56 wins on conflicts.
  L4  build-level thermal homogeneity: smooth fused area per layer, start and finish small (HP56 p5-6, HP17).
  L5  productivity (build height, packing density): only binding when the build volume is scarce (USER 2026-10-17).
Within L2 / L3 the terms are weighted per goal (TERM_WEIGHTS); L1 terms carry a fixed weight of 3 whatever the goal.
"""
from __future__ import annotations

import math
import numpy as np
from scipy.ndimage import distance_transform_edt
from scipy.spatial import cKDTree
from scipy.spatial.transform import Rotation as Rot

from knapsack_geom import surface_samples, voxelize_solid, area_profile, areas_at as area_profile_at

RULEBOOK_VERSION = "6.3"         # 6.3: K35 profile-aware placement at any quality, K36 grouped copies staggered
#                                  within a band (USER 2026-12-07); 6.2: K33 orientations loosened for the build (LOOSEN,
#                                  a price in J)
#                                  6.1: O-RAMP (a small fused area first and last), dense parts not in arrays
#                                  (P-ARRAY); 6.0: one angle tolerance (ANGLE_EPS) for every limit and O-XSEC off the round
#                                  heights (XSEC_OFFSET) - the same orientation scores slightly apart from 5.0; learning
#                                  records and models keep the version that scored them
SOURCES = {
    "HP56": "HP Jet Fusion 5600 Series - Process recommendations for part quality (Technical Newsletter, Ed. 3, Aug 2026)",
    "HP17": "HP Multi Jet Fusion printing tips and tricks (2017), hosted by Cimquest / Endeavor 3D (excerpts)",
    "HPDG": "HP design guide 'Design for MJF parts' (2018), hosted by Ajatec (excerpts)",
    "HPSS": "HP SmartStream 3D Build Manager user guide (excerpts)",
    "HP1200": "HP Jet Fusion 1200 product page / FAQ (excerpts)",
    "FAM-TPU": "Forward AM - Business and Technology Overview of Ultrasint TPU01 (2023, excerpts)",
    "PB": "knapsack default (HP gives no number; adjustable)",
    "USER": "shop owner's decision given to knapsack",
    "RM": "RapidMade, MJF Ultimate Guide ch. 4-5 (HP certified Multi Jet Fusion provider; restates HP's 2019 build "
          "guidance; rapidmade.com, Nov 2026)",
}
LEVELS = {
    0: "Hard constraint (never traded): box, clearances, gaps, nested parts can be taken out",
    1: "Explicit part requirement (weight 3, any goal)",
    2: "Official HP guide for the 5600 (HP56)",
    3: "Other HP / HP-partner documents - only where HP56 is silent",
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
    "TPU": "TPU (not covered by HP56; Forward AM TPU01)",
}
PRINT_PROFILES = {"balanced": "Balanced", "standard": "Standard", "fast": "Fast"}
ORIENT_RULES = {"auto": "Auto (rule book)", "free": "Free (best fit only)", "upright": "Upright only (spin about Z)",
                "fixed": "Keep (as imported, or as you turned it in the part popup)"}
FACE_ROLES = {
    "cosmetic": "Cosmetic / visible face - face down (HP56 p7)",
    "datum": "Datum / sealing / mating face - face down, the smoothest side (HP56 p24)",
    "text_embossed": "Raised (embossed) text - face down (HP56 p7 Fig 4; p11 says up, conflict K4)",
    "text_debossed": "Recessed (debossed) text - face up (HP56 p7 Fig 4)",
}
# one colour and one short label per face role for the app, the browser and both reports: a categorical set validated
# (dataviz) on the light (#f7f7f7) and dark (#161616) viewer, always shown with its label
FACE_ROLE_COLORS = {"cosmetic": "#d55181", "datum": "#008300", "text_embossed": "#c98500", "text_debossed": "#3987e5"}
FACE_ROLE_LABELS = {"cosmetic": "Cosmetic face (down)", "datum": "Datum / sealing face (down)",
                    "text_embossed": "Embossed text (down)", "text_debossed": "Debossed text (up)"}
GROUPING = {"grouped": "Grouped (side by side, one level)", "scattered": "Scattered (fill gaps)"}

# =========================================================================== rule catalogue
# id, level, scope, title, sources, rule (what the guide says), impl (what knapsack does), terms (penalty terms that
# implement it), conflicts (ids of CONFLICTS). The audit (knapsack_audit) checks every rule by its id.
RULES = [
    # ---- L0 hard constraints
    dict(id="C-BOX", level=0, scope="constraint", title="Inside the printable volume, away from walls, floor and ceiling",
         sources=["HP56 p39 (avoid the 10-15 mm edge: lava)", "HP56 p28 Fig 25", "HP17 (avoid the borders)",
                  "RM ch. 5 (10-20 mm between parts and the walls of the build volume)",
                  "USER 2026-12-02 (floor 10 mm)", "PB (ceiling 10 mm: HP gives no number)"],
         rule="Avoid the borders of the build unit: parts at least 10 mm (up to 15 mm) from the side walls. HP56 gives "
              "no number for the floor and the top; HP's 2019 guidance (RM ch. 5) says 10-20 mm from the walls of "
              "the build volume.",
         impl="Hard limits wall_xy (default 10 mm, HP56 p39), wall_z (10 mm, RM ch. 5 / USER) and wall_top (10 mm, a "
              "knapsack default); every placement is checked on the mesh.",
         terms=[], conflicts=["K15"]),
    dict(id="C-GAP", level=0, scope="constraint", title="Part-to-part clearance",
         sources=["HP56 p5 (5 mm)", "HPDG (3 mm; 2 mm for parts of about 1 cm3)", "HP1200 (about 3 mm)"],
         rule="Minimum 5 mm between parts. HP's design guide allows 3 mm (2 mm for tiny parts; excerpt). A pair uses the larger "
              "of its two requirements.",
         impl="Exact mesh-to-mesh distance (FCL) for every pair >= max(gap_i, gap_j); default 5 mm, never below 3 mm.",
         terms=[], conflicts=["K13", "K14"]),
    dict(id="C-DENSEGAP", level=0, scope="constraint", title="Dense / big / sink-prone parts further apart",
         sources=["HP56 p5 (>10 mm)", "HP56 p7 (sinks, bubbles: >10 mm, esp. above)", "HP56 p16 (10-15 mm)",
                  "HP56 p27 (big parts >10 mm)", "HP17 (>= 10 mm for dense parts and elephant skin)"],
         rule="Dense parts (walls thicker than ~10 mm) at least 10 mm from any neighbour.",
         impl="dense_gap (default 15 mm: HP56 p16 10-15 mm, Fig 1 drawn at 15 mm; RM ch. 5) for parts classed dense; the pair rule applies it to all their neighbours.",
         terms=[], conflicts=["K30"]),
    dict(id="C-PARALLEL", level=0, scope="constraint", title="Many identical flat parts with parallel main faces = dense",
         sources=["HP56 p19"],
         rule="Many same-shape parts tightly packed with their main surfaces parallel: treat them as dense and increase "
              "the distance between them (mechanical properties).",
         impl="Flat & thin parts with qty >= 4 and a mechanical share >= 50 % get the dense gap.",
         terms=[], conflicts=[]),
    dict(id="P-NEST", level=0, scope="constraint", title="Nested parts can be taken out after unpacking (detangling)",
         sources=["USER 2026-10-19 (smaller parts in the large cavities of other parts, provided they can be detangled "
                  "after unpacking)",
                  "HP56 p11 (unfused powder accumulates in small cavities and has to be removed by bead-blasting: why a "
                  "cavity behind a narrow opening counts as closed; HP gives no rule for parts inside other parts)",
                  "PB (straight extraction along the 26 lattice directions or the parts' own axes, the part gap as "
                  "clearance; cavities behind openings below 15 mm closed: knapsack defaults)"],
         rule="Smaller parts may lie in the open cavities of larger parts (bowls, boxes, tubes, frames) when, and only "
              "when, each of them can be taken out of its host after unpacking: a straight path along which it leaves "
              "the host's bounding box without touching the host, keeping the part gap. Closed cavities and "
              "interlocking positions (behind a lip, a ring around a peg) are never used. A layout with a part that "
              "cannot be taken out is invalid.",
         impl="Every pair of parts whose bounding boxes overlap must come apart along one straight path that keeps "
              "the pair's gap (the relation is symmetric: the inner part leaving the host is the host leaving it). "
              "Voxel model: closed voids are solid, a cavity behind an opening narrower than nest_min_cavity_mm "
              "(default 15 mm) is closed, the other open cavities stay free (nest_cavities on, the default; off: "
              "everything a part encloses along a straight line is closed). Precise cavities: a copy that fits nowhere "
              "at the packer's voxel spacing (v6: about the gap, `packer_spacing`; v5: about 1.5-2 x the gap) searches "
              "the cavities of the placed parts (its voxel box inside a part's box) at a tight spacing (the voxel "
              "dilation one voxel smaller), every position "
              "confirmed by the exact gap check; a copy of a grouped family always weighs those positions against its "
              "others, and the level merge tries them too. Every placement and every move (greedy, the optimizer's "
              "exact decodes, compaction, level merge, slide, cross-section pass, settle; the coarse decoder's estimates are "
              "not tested - every layout it proposes is decoded exactly): one of the 26 lattice "
              "directions along which the copy, moved voxel by voxel, never meets the neighbour dilated by the gap - "
              "with a 4-voxel margin no further test, else an exact FCL sweep; when every lattice direction is "
              "blocked, the axes of the two parts (a turned host) are swept. Final check: every such pair is swept "
              "with FCL (every sample at least the gap + 0.1 mm, steps short enough that the path in between keeps "
              "the gap), and the whole layout must come apart part by part: the parts taken out one after the other, "
              "each with one straight move that keeps the gap to every part still there whose box overlaps its own "
              "(a set locked together, like three rings of which no two are linked, is invalid too; such a part is "
              "left out as a last resort, the layout editor marks the set invalid); summary 'nesting' lists every "
              "copy with at least half of its surface in the convex hull of a "
              "larger part, with its host and the direction it comes out. Nesting only adds room: it changes no "
              "orientation, grouping or term of J.",
         terms=[], conflicts=[]),
    # ---- L1 explicit part requirements
    dict(id="U-FACE", level=1, scope="orientation", title="Face roles picked on the part",
         sources=["HP56 p7 (visible part upside down)", "HP56 p7-8 Fig 4 (embossed down, debossed up)",
                  "HP56 p10 look flowchart", "HP56 p24 (down-facing surfaces are smoother)"],
         rule="Cosmetic, datum and sealing faces face down (the smoothest side); debossed text faces up; embossed text "
              "faces down. A down-facing face should be exactly horizontal or tilted more than 10 deg (15 deg in "
              "Balanced) to avoid stepping.",
         impl="Face regions grown from the picked point over smooth edges (clear edges are boundaries). Penalty = area-"
              "weighted 'wrong-facing' share of the region + stepping band; weight 3, any goal.",
         terms=["faces"], conflicts=["K4", "K8", "K23"]),
    dict(id="U-HOLES", level=1, scope="orientation", title="Holes / threads critical",
         sources=["HP56 p11 Fig 7", "HP56 p16 (holes in the XY plane)", "HP17 (cylinders vertical)"],
         rule="Precision bores, threads, gears: axis vertical (round in the XY plane).",
         impl="Per part 'holes / threads critical' adds an L1 term with weight 3 whatever the goal: the share of hole "
              "axes (all cylinder axes if no hole is found) tilted from Z, full from 10 deg on.", terms=["holes"],
         conflicts=["K18"]),
    dict(id="U-LOAD", level=1, scope="orientation", title="Main load axis in the XY plane",
         sources=["USER (set on the part)"],
         rule="The direction of highest service stress set on the part lies in the XY plane (the owner's requirement; "
              "HP56 states no build-direction dependence of the mechanical properties).",
         impl="Optional per part load axis (in part coordinates); penalty |load axis . z|, weight 3.",
         terms=["load"], conflicts=["K20"]),
    dict(id="U-CRIT", level=1, scope="placement", title="Critical part: centre and low",
         sources=["HP56 p11", "HP56 p12 Fig 7"],
         rule="Parts with the highest dimensional requirements (especially in Z) as centred and as low as possible.",
         impl="Star = critical: strong XY centre pull and low placement - its bottom above the floor clearance costs "
              "per 100 mm in the placement and in J, not per box height; never moved by the optimizers.",
         terms=["center", "low"], conflicts=[]),
    dict(id="U-GROUP", level=1, scope="placement", title="Grouped or scattered, per part",
         sources=["USER 2026-10-17", "USER 2026-12-07 (the bottoms of a level staggered a few mm)", "HP56 p17 (a similar number of parts at each level; shuffle so they do not line up "
                  "along the same XY coordinates)", "HP56 p11 (keep the orientation constant)", "HP56 p9 (rotation "
                  "about Z)"],
         rule="Grouped: identical parts side by side in one neighbourhood, with their bottoms in one plane - or "
              "staggered within a band of a few mm (setting, default 10 mm), so their start is a ramp, not one step of "
              "the fused area - in the same orientation up to a rotation about Z, shuffled so they do not line up along "
              "the same XY coordinates. If one level is full, the next level holds a similar number. Scattered: copies "
              "fill gaps anywhere.",
         impl="Per part setting grouped / scattered. Grouped copies: neighbourhood pull; while placing, a position off a "
              "level that still has room costs a fixed step, and a room look-ahead keeps a copy from taking the space the "
              "next copy of its level needs; a level holds a grid of copies side by side (best locked Z spin). In J each "
              "base level beyond the needed ones costs 500 and each copy outside the family's up axis 200 (J1: above "
              "every soft term); spread and balance are soft terms. After compaction a level merge re-places two "
              "under-filled levels together on one layer (a plate or long thin part no higher than the higher of the two, "
              "unless it stays in the lowest quarter); later passes move a family only as a whole. A level is a plane "
              "(bottoms within 1 mm) or, with the stagger band, every bottom up to the band above the level's lowest; "
              "while placing a copy may join a level anywhere in its band and the fused-area term picks the height.",
         terms=["group"], conflicts=["K6", "K19", "K36"]),
    # ---- L2 / L3 orientation
    dict(id="O-STAIR", level=2, scope="orientation", title="Stair-stepping on shallow surfaces",
         sources=["HP56 p7", "HP56 p24 (25 deg up / 15 deg down in Balanced / Standard profiles)", "HP17 (> 20 deg)"],
         rule="Avoid up-facing surfaces below ~20 deg (25 deg in Balanced/Standard) and down-facing below ~10 deg "
              "(15 deg); down-facing surfaces are smoother. A part 'flat' but really tilted 0-1 deg shows clear lines.",
         impl="Area share of up-facing faces in (0, theta_up) x1 and of down-facing faces in (0, theta_down) x0.3, plus "
              "x2 for any face tilted 0-1 deg (such a face counts x3 facing up, x2.3 facing down).",
         terms=["stair"], conflicts=["K1"]),
    dict(id="O-CAPIL", level=2, scope="orientation", title="Capillarity: small horizontal top areas",
         sources=["HP56 p28", "HP17 (tilt against capillarity on top faces)"],
         rule="Large areas parallel to the XY plane facing up show capillarity: rotate the part.",
         impl="Near-horizontal up-facing area anywhere (weight fades from 2 deg to theta_up).", terms=["top"], conflicts=["K1"]),
    dict(id="O-LAST", level=2, scope="orientation", title="Finish with a small area (abraded tops, sinks)",
         sources=["HP56 p7", "HP56 p10 look flowchart (rotate > 20 deg)", "HP56 p18 accuracy flowchart",
                  "HP56 p28 (abraded tops, 45 deg)", "HP56 p33 (sinks)", "HP17 (finish with a small area to fuse)"],
         rule="If the part finishes with a big area to fuse, rotate it > 20 deg (accuracy: only if the last-layer "
              "surface matters).",
         impl="Near-horizontal up-facing planar faces reaching into the top band of the part (3 mm; a quarter of its height for a part lower than 12 mm), whole face "
              "counted.",
         terms=["last"], conflicts=[]),
    dict(id="O-FIRST", level=2, scope="orientation", title="Start small",
         sources=["HP56 p28-29 Fig 27 (start and finish with small areas: capillarity)", "HP17 (start with a small area "
                  "to fuse)"],
         rule="The first cross-section of a part should be small, like the last one.",
         impl="Near-horizontal down-facing planar faces reaching into the bottom band of the part (3 mm; a quarter of its height for a part lower than 12 mm).",
         terms=["first"], conflicts=["K3"]),
    dict(id="O-XSEC", level=2, scope="orientation", title="The part's own cross-section changes gradually",
         sources=["HP56 p6 Fig 2 (avoid drastic changes of the printed area per layer)", "HP56 p13 (abrupt cross-section "
                  "changes are warpage-prone)", "PB (thresholds)"],
         rule="Orient each part so its own fused area per height changes gradually. HP gives no number; knapsack uses a "
              "thin/thick ratio of 0.5 between neighbouring layers and 25 % per 5 mm (adjustable defaults).",
         impl="Profile of the part per 1-2 mm in the candidate orientation (interior only; start and end are O-FIRST / "
              "O-LAST). Computed for the short list of best candidates (it is the slowest term).",
         terms=["xsec"], conflicts=["K24"]),
    dict(id="O-BLEED", level=2, scope="orientation", title="No big mass above a narrow base (thermal bleed)",
         sources=["HP56 p26 Fig 23"],
         rule="A large section printed above a narrow base bleeds onto its underside: put the bulk at the bottom.",
         impl="Near-horizontal down-facing area that starts above the bottom band of the part (O-FIRST's band: an overhang "
              "over powder).",
         terms=["bleed"], conflicts=["K3"]),
    dict(id="O-HEIGHT", level=2, scope="orientation", title="Minimise the part's Z dimension",
         sources=["HP56 p18 accuracy flowchart (start: minimize Z dimension)", "HP56 p19-20 (short jobs)"],
         rule="Accuracy and mechanical parts: minimise the height of the part.",
         impl="Part height / its own longest dimension (spin about Z never changes it).", terms=["height"], conflicts=[]),
    dict(id="O-WARP", level=2, scope="orientation", title="Flat & thin parts (warpage)",
         sources=["HP56 p11 (aspect > 10:1)", "HP56 p14 (big thin parts flat)", "HP56 p15 / p17 (small thin: sideways)",
                  "HP56 p16-17 honeycomb (angle slightly against capillarity)", "HP17 (aspect > 10:1: low, centred)"],
         rule="Big thin parts flat (parallel to XY) where warpage is the concern; small thin parts may stand sideways "
              "along Y. Angle slightly against capillarity only if that matters more than accuracy.",
         impl="Distance of the orientation from the rule's targets (flat or sideways).", terms=["warp"], conflicts=["K1", "K17"]),
    dict(id="O-LONG", level=2, scope="orientation", title="Thin & long parts",
         sources=["HP56 p13 (aspect > 10:1)", "HP56 p18 accuracy flowchart (minimize Z; big: horizontal, small: vertical "
                  "(sideways))", "HP56 p14 (along Y)", "HP56 p15 / p17 (small thin parts on their side)",
                  "HP17 (200 mm)"],
         rule="Minimize Z, long parts along Y; big -> horizontal (flat), small -> 'vertical (sideways)', i.e. on its "
              "side; natural cooling +50 %, bottom of the bucket.",
         impl="Long axis horizontal. A strip (mid >= 1.5 x thin dimension) stands on its edge when small and lies flat "
              "when big. 'Big' = longest dimension > big_part_mm (default 200 mm, from HP17 - excerpt; HP56 does not define it).",
         terms=["long"], conflicts=["K2", "K20"]),
    dict(id="O-LONGY", level=2, scope="orientation", title="Long parts along Y",
         sources=["HP56 p14"],
         rule="Place long parts preferably along the Y axis (X is the carriage direction).",
         impl="For horizontal thin & long and big flat parts: share of the long axis along X.", terms=["longy"], conflicts=[]),
    dict(id="O-HOLES", level=2, scope="orientation", title="Holes, pins and cylinders vertical",
         sources=["HP56 p11 Fig 7", "HP56 p16 (holes in the XY plane)", "HP17 (cylinders vertical)"],
         rule="Pins and holes with critical diameters: axis vertical, diameter in the XY plane.",
         impl="Cylinder and hole axes from STEP faces or mesh facet strips.", terms=["cyl"], conflicts=["K18", "K20"]),
    dict(id="O-SMALL", level=2, scope="orientation", title="Small features upside down",
         sources=["HP56 p7", "HP56 p10 look flowchart", "HP56 p11", "HP56 p33 (bubbles: up-facing features <= 2 mm)"],
         rule="Pins, thin walls and other small features (~2 mm or less) placed upside down (pointing down).",
         impl="Thin regions (opposite faces <= thin_wall_mm, default 2 mm): penalty when they sit above the part centre.",
         terms=["smallup"], conflicts=[]),
    dict(id="O-THINWALL", level=2, scope="orientation", title="Thin walls not vertical",
         sources=["HP56 p32 (PA12W: >15 deg from vertical)", "HP56 p34 (porosity)"],
         rule="Avoid printing thin walls vertical; inclining them more than 15 deg helps.",
         impl="Thin-wall area within 15 deg of vertical.", terms=["thinwall"], conflicts=["K17"]),
    dict(id="O-RIBS", level=2, scope="orientation", title="Ribs on large flat areas face down",
         sources=["HP56 p14 Fig 11"],
         rule="Ribs on large flat areas: place them upside down so they start cooling before the thick plane.",
         impl="Ribbed flat parts: the big flat face should face up.", terms=["ribs"], conflicts=[]),
    dict(id="O-HOLLOW", level=2, scope="orientation", title="Hollow enclosed parts not flat (hot spots)",
         sources=["HP56 p35-36"],
         rule="Hollow enclosed parts: avoid flat surfaces parallel to the XY plane.",
         impl="Parts with an enclosed cavity: horizontal area share (up and down).", terms=["hollow"], conflicts=[]),
    dict(id="O-DENSE", level=2, scope="orientation", title="Dense parts at an angle",
         sources=["HP56 p15"],
         rule="Dense parts are printed at an angle, not along clear array patterns.",
         impl="Dense parts: penalty when one of their box axes is vertical.", terms=["dense"], conflicts=[]),
    dict(id="O-RAMP", level=2, scope="orientation", title="Start and end with a small fused area",
         sources=["HP56 p6 (avoid drastic changes of the printed area per layer)",
                  "HP56 p28-29 Fig 27 (start and finish with small areas)", "RM ch. 5 (dense parts at an angle)",
                  "USER 2026-12-02 (start and end every part with a small cross-section, so a stack of parts keeps "
                  "the build's area per layer smooth)"],
         rule="Orient a part so that its fused area per layer starts small and ends small - an edge or a corner "
              "first and last rather than a flat face: the build's area per layer then ramps up and down at every "
              "part instead of jumping, also where parts are stacked.",
         impl="The fused area in the part's first and last 3 mm (a quarter of a part lower than 12 mm; three slices "
              "each) against the larger of its mean cross-section and the face of a cube of its volume: 0 = a point "
              "or an edge, 1 = a full face; mean of both ends. Closed meshes only. No credit for a token tilt: a main "
              "flat face tilted only within its stair-stepping band is measured levelled, and a thin & long part "
              "with its long axis horizontal (it earns the ramp by a roll about that axis). The quality filter keeps "
              "the best orientations with and without this term (K32), so the build's objective chooses per copy.",
         terms=["ramp"], conflicts=["K3", "K32"]),
    dict(id="O-TIGER", level=2, scope="orientation", title="PA12S / PA12W: few planes facing front or rear",
         sources=["HP56 p31"], rule="Tiger stripes: minimise planes facing front or rear (normals along Y).",
         impl="PA12S / PA12W only: share of the surface with normals along +-Y.", terms=["tiger"], conflicts=[]),
    dict(id="O-MATSURF", level=2, scope="orientation", title="Material-specific horizontal faces",
         sources=["HP56 p30", "FAM-TPU (TPU: avoid large horizontal cross-sections)"],
         rule="PA12W: avoid down-facing surfaces parallel to the bed. PA12FR: avoid horizontal top surfaces. TPU "
              "(not covered by HP56; Forward AM, excerpt): avoid large horizontal cross-sections.",
         impl="PA12W: horizontal down-facing area; PA12FR: capillarity term x1.4; TPU: horizontal area (up and down).",
         terms=["matsurf", "top"], conflicts=["K23", "K31"]),
    # ---- placement / holistic
    dict(id="P-CENTER", level=2, scope="placement", title="Centre of the platform for sensitive parts",
         sources=["HP56 p7", "HP56 p9", "HP56 p11", "HP56 p14", "HP56 p17", "HP56 p19", "HP56 p28", "HP56 p34",
                  "HP17 (aspect > 10:1: centred)"],
         rule="Critical, warpage-prone and dense parts and small features as centred as possible; dense parts away from "
              "walls and corners; with the 5600 Balanced profile parts that are tall in Z centred (HP56 p14-15). "
              "(PA12FR: no massive parts in the centre, HP56 p31.)",
         impl="Centre pull for critical / warpage-prone / dense / thin-walled parts and, in Balanced, parts taller than "
              "100 mm in Z (not dense ones in PA12FR); homogeneity keeps them from piling up (K16).",
         terms=["center"], conflicts=["K11", "K16"]),
    dict(id="P-EDGE", level=2, scope="placement", title="Avoid the borders of the bed",
         sources=["HP56 p12 Fig 7", "HP56 p28 Fig 25", "HP56 p39 (10-15 mm, lava)", "HP56 p18 flowchart start",
                  "HP17 (avoid the borders)"],
         rule="Avoid the borders of the print bed, at least 10-15 mm from the edge.",
         impl="Soft cost in the outer border band of the floor for every part.", terms=["center"], conflicts=["K15"]),
    dict(id="P-LOW", level=2, scope="placement", title="Warpage-prone and accurate parts low",
         sources=["HP56 p11", "HP56 p14", "HP56 p17 (lowest quarter)", "HP56 p18 flowchart (thin & long: bottom of the "
                  "bucket)", "HP17 (aspect > 10:1: low)", "USER 2026-12-02 (thin & long parts low, but on a staircase: "
                  "not all starting on one layer)"],
         rule="Warpage-prone and Z-critical parts as low as possible (flat plates in the lowest quarter).",
         impl="Gravity term per part class, independent of the floor-first rule; flat & thin parts aim for the lowest "
              "quarter of the build; thin & long parts for a band of LONG_BAND (15 mm) above the floor clearance - "
              "free inside it, steep above it (per 100 mm, in the placement and in J) - where they start on a "
              "staircase: two of them whose bottoms are closer than 2.5 mm cost, so their starts and ends do not "
              "add up on one layer of the build.", terms=["low"], conflicts=["K10", "K32"]),
    dict(id="P-HOMOG", level=4, scope="build", title="Homogeneous distribution in X, Y and Z",
         sources=["HP56 p5 (more noticeable in Y)", "HP56 p6 Fig 2", "HP56 p9"],
         rule="Distribute the parts homogeneously; no dense concentration of large parts in one zone; large "
              "cross-sections not adjacent at the same height.",
         impl="Holistic cost: variance of the fused area over an XY grid (Y weighted 1.5x). In Z (knapsack 6.2, SPREAD): "
              "a roomy build spreads its parts over the height towards the packing density target (spread_density, "
              "default 5-8 %): the reference area of the fused area per layer becomes that density's, so crowded "
              "layers count as peaks (P-JUMPS) and the parts leave the floor, up to the height of the target's lower "
              "end.", terms=["homog"], conflicts=["K34"]),
    dict(id="P-JUMPS", level=4, scope="build", title="Smooth fused area per layer; start and finish small",
         sources=["HP56 p6 Fig 2 (avoid drastic changes of the printed area per layer; rotate parts so the last layers "
                  "are small)", "HP17 (start with a small area to fuse and finish with a small area)",
                  "PB (thresholds: HP gives no number)"],
         rule="The fused area per layer changes gradually, has no peaks, and the build starts and ends with small "
              "areas. HP gives no numbers; knapsack defaults (adjustable): <= 40 % change within 1 mm (50 % in Fast), "
              "<= 25 % within 5 mm, no layer above 1.5x the reference area, first and last 3 mm below 1x.",
         impl="Thermal term while placing (peaks, start, interior jumps) for every part whatever its quality (K35), "
              "the build score J and the cross-section optimizer; the reference area is the parts' volume over the "
              "compact build height. Bounded by the hierarchy: while placing the thermal term saturates below 2.5 "
              "points, under a grouped copy's level step; in J it is a soft term (Js, all soft terms below 150), so it "
              "never outweighs fitting a part or a requirement unit (L1). The limits, the report and the cross-section "
              "pass use the raw jump cost.",
         terms=["jumps"], conflicts=["K24", "K25", "K33", "K35"]),
    dict(id="P-NOARRAY", level=2, scope="build", title="Not in clear array patterns; shuffle XY",
         sources=["HP56 p15 Fig 12", "HP56 p17 (shuffle, printhead load)", "HP56 p9 (rotation about Z)",
                  "RM ch. 5 (dense parts: at an angle, not in obvious array patterns)"],
         rule="Do not line identical parts up on the same XY coordinates; dense parts not in arrays.",
         impl="Grouped copies: cost for common x / y lines and for copies stacked without XY offset; Z spins allowed. "
              "Dense parts (every copy, grouped or not): two copies that are neighbours, overlap in Z and have their "
              "centres on one X or Y line cost one unit in the placement and in J (half when the two are turned "
              "differently), so their copies are staggered or turned instead of lined up in rows.",
         terms=["group"], conflicts=["K6"]),
    dict(id="P-FLOOR", level=5, scope="build", title="Floor first only when the volume is scarce",
         sources=["USER 2026-10-17", "HP56 p15 / p19 (short buckets)"],
         rule="Minimise the build height when the build volume is scarce; with free volume, part quality may use a "
              "bit more height.", impl="Scarcity from a quick compact pre-pack scales the floor weight and the "
              "cross-section optimizer's height allowance.", terms=["floor"], conflicts=["K7", "K33"]),
    # ---- build / process advice
    dict(id="B-DENSITY", level=5, scope="process", title="Packing density",
         sources=["HP56 p5 (8-12 %)", "HP56 p16 (dense: 8-10 %, > 20 % strongly discouraged)", "HP56 p19 (mechanical "
                  "8-10 %)", "HPSS (definition: occupied share of the build volume up to the highest part)"],
         rule="8-12 % of the build volume up to the highest part; 8-10 % for dense and mechanical jobs; above 20 % "
              "strongly discouraged.", impl="Report and advice.", terms=[], conflicts=["K5"]),
    dict(id="B-COOLING", level=2, scope="process", title="Cooling profile",
         sources=["HP56 p9", "HP56 p15 (no fast cooling for warpage-prone; slow +50 %)", "HP56 p17", "HP56 p19-20",
                  "HP56 p43", "HP17 (aspect > 10:1: no fast cooling, up to +50 %)"],
         rule="Natural cooling for look & accuracy; +50 % for warpage-prone parts; fast cooling only for mechanical "
              "parts that are not warpage-prone; Extract profile when the job goes to the natural cooling unit.",
         impl="Advice; CONFLICT when mechanical parts share a job with warpage-prone ones.", terms=[], conflicts=["K27"]),
    dict(id="B-PROFILE", level=2, scope="process", title="Print profile",
         sources=["HP56 p14-15 (Balanced vs Standard for tall parts)", "HP56 p16 (Fast for dense PA12: less time at high "
                  "temperature)", "HP56 p33 (sinks: Balanced is more prone; Inner Lid depletion, Standard or PA12S)",
                  "HP56 p33-34 (porosity / bubbles)"],
         rule="Profile per job; Fast shortens the time dense PA12 parts spend at high temperature, Balanced is more prone "
              "to sinks (Inner Lid depletion, or Standard / PA12S), Standard reduces PA12 porosity, Balanced tall parts "
              "centred.",
         impl="Advice.", terms=[], conflicts=["K27"]),
    dict(id="B-CAGE", level=2, scope="process", title="Small fragile parts in a protection cage",
         sources=["HP56 p37", "PB (volume threshold)"],
         rule="Parts or areas thinner than 3 mm are fragile; enclose small parts in a protection grid (cage).",
         impl="Parts below cage_volume are packed into a printed cage.", terms=[], conflicts=[]),
    dict(id="B-ENV", level=2, scope="process", title="Environment and powder", sources=["HP56 p4", "HP56 p33-35"],
         rule="20-30 deg C, 50-70 % RH for PA12; powder quality; fresh ratio as specified (porosity).",
         impl="Checklist in the report.", terms=[], conflicts=[]),
]
# The partner documents were read as search excerpts only (see the module docstring): every rule source taken from
# one of them carries the mark, so RULES.md, the app's rule table, the audit rows and the report say so wherever
# they print the source.
EXCERPT_SOURCES = ("HP17", "HPDG", "HPSS", "HP1200", "FAM-TPU")


def _mark_excerpt(src: str) -> str:
    if src.split(" ")[0].rstrip(":") not in EXCERPT_SOURCES or "excerpt" in src:
        return src
    return src[:-1] + "; excerpt)" if src.endswith(")") else src + " (excerpt)"


for _r in RULES:
    _r["sources"] = [_mark_excerpt(s) for s in _r["sources"]]
RULE_BY_ID = {r["id"]: r for r in RULES}

# =========================================================================== conflicts and their resolution
CONFLICTS = [
    # hp: what HP56 says; other: what other HP or HP-partner documents say ('-': nothing); resolution["hp"]: what
    # knapsack does. "USER" = the owner's decision. Ids of v3 conflicts with a shop-handbook source are retired.
    dict(id="K1", title="Big thin flat parts: flat, or tilted against capillarity and stepping",
         hp="HP56 p14: big thin parts flat where warpage is the main concern; p17: angle a flat part slightly against "
            "capillarity if that matters more than its accuracy; p24: a real tilt of 0-1 deg gives clear lines.",
         other="HP17: lay parts flat to limit warpage, tilt them against capillarity on top faces (excerpt).",
         resolution={"hp": "The goal mix decides: accuracy / warpage keeps them flat, look & feel tilts them beyond the "
                           "stair-stepping limits (>= 20-25 deg)."}),
    dict(id="K2", title="Thin & long parts: on the side or flat",
         hp="HP56 p18 flowchart: minimize Z; big part horizontal, small part 'vertical (sideways)' - on its side, as "
            "p15 / p17 explain for small thin parts; p14: along Y.",
         other="HP17: 200 mm as the size threshold (excerpt).",
         resolution={"hp": "Long axis horizontal along Y; a small strip stands on its edge, a big one (> big_part_mm) "
                           "lies flat."}),
    dict(id="K3", title="Start small vs. bulk at the bottom",
         hp="HP56 p28-29 Fig 27: start and finish with small areas (capillarity); p26 Fig 23: a big section above a "
            "narrow base causes thermal bleed - bulk at the bottom. HP56 holds both.",
         other="HP17: start with a small area to fuse and also finish with a small area (excerpt).",
         resolution={"hp": "Both terms on (first area and overhang); the goal weights decide for mushroom shapes."}),
    dict(id="K4", title="Raised (embossed) text: face down or up",
         hp="HP56 p7-8 Fig 4: embossed text face down, debossed face up. HP56 p11 says the opposite for embossed text "
            "(probably a typo; p7 and Fig 4 agree with each other).", other="-",
         resolution={"hp": "Embossed text faces down (p7, Fig 4)."}),
    dict(id="K5", title="Packing density target and how to measure it",
         hp="HP56 p5: 8-12 %; p16 / p19: dense and mechanical jobs 8-10 %; p16: > 20 % strongly discouraged. No "
            "definition of the volume.",
         other="HPSS: density = occupied share of the build volume up to the highest part. HP1200: 'up to 20 % "
               "volumetric' is a material supply figure, not a quality target (excerpts).",
         resolution={"hp": "Advice against 8-12 % (dense / mechanical 8-10 %), measured up to the highest part."}),
    dict(id="K6", title="Identical parts: one level, shuffled",
         hp="HP56 p17: a similar number of parts at each level; shuffle them so they do not line up along the same XY "
            "coordinates; Fig 13: plates side by side. p15: dense parts not in clear array patterns.",
         other="-",
         resolution={"hp": "USER 2026-10-17: grouped copies lie side by side in one neighbourhood with their bottoms in "
                           "one plane; a further level only when one is full, with a similar number of copies; "
                           "no common x / y lines, no copy straight above another. USER 2026-12-07: the bottoms of a "
                           "level may be staggered a few mm (K36)."}),
    dict(id="K7", title="Build height first or part quality first",
         hp="HP56 p15 / p19: short buckets for dense, warpage-prone and mechanical jobs; p18: minimise Z dimension.",
         other="-",
         resolution={"hp": "USER 2026-10-17: the floor rule and build height count only when the volume is scarce; "
                           "with free volume the optimizers may use a bit more height for quality."}),
    dict(id="K8", title="Cosmetic faces: face down, flat or steep",
         hp="HP56 p7: visible part upside down; p24: down-facing faces are smooth when tilted > 10 deg (15 deg) or "
            "exactly flat.", other="-",
         resolution={"hp": "Face down, flat or beyond the down-facing stepping limit."}),
    dict(id="K10", title="Dense, sink-prone parts: low or top quarter",
         hp="HP56 p33: top quarter of the bucket may reduce sinks; p11 / p14: accurate and warpage-prone parts low; "
            "p14: warpage overflow at the top over the core with extra white layers; p38: PA12S lava at the top.",
         other="-",
         resolution={"hp": "No height preference for dense parts unless they are warpage-prone or critical."}),
    dict(id="K11", title="Massive parts in the centre",
         hp="HP56 p7 / p19 / p28: dense parts centred, away from walls; p31 (PA12FR): avoid massive parts in the centre.",
         other="-",
         resolution={"hp": "PA12FR: no centre pull for dense parts; other materials: centre."}),
    dict(id="K13", title="Minimum part-to-part gap 5 or 3 mm",
         hp="HP56 p5: 5 mm minimum.",
         other="HPDG: 3 mm, 2 mm for parts of about 1 cm3; HP1200: about 3 mm (excerpts).",
         resolution={"hp": "Default 5 mm; knapsack never goes below 3 mm (L0)."}),
    dict(id="K14", title="Vertical gap between stacked parts",
         hp="HP56 p5: 5 mm in every direction; p7 / p33: > 10 mm around sink / bubble-prone parts, especially above.",
         other="-",
         resolution={"hp": "The gap is the same in every direction (>= gap); dense parts 10 mm."}),
    dict(id="K15", title="Margin to the walls, floor and top",
         hp="HP56 p39: avoid the 10-15 mm edge (PA12S lava); p5 / p7 / p28: empty margin for big and dense parts. No "
            "number for the floor and the top.",
         other="HP17: avoid the borders (excerpt).",
         resolution={"hp": "10 mm hard limit to the side walls, a soft border band to ~15 mm; floor 5 mm and top "
                           "10 mm are knapsack defaults (adjustable)."}),
    dict(id="K16", title="Many parts want the centre",
         hp="HP56 p7 / p11 / p14 / p28 / p34: critical, warpage-prone, dense and small-feature parts centred; p5: "
            "distribute homogeneously, big parts must not heat small neighbours.", other="-",
         resolution={"hp": "Centre pull by class (critical x3) plus a homogeneity cost: the centre is shared, not packed."}),
    dict(id="K17", title="Small thin parts: sideways or not vertical",
         hp="HP56 p15 / p17 / p18: a small thin part may stand sideways along Y (warpage); p30-34: avoid vertical thin "
            "walls (porosity, bubbles; PA12W colour).", other="-",
         resolution={"hp": "Accuracy weights favour flat or sideways; look & feel and PA12W push away from vertical."}),
    dict(id="K18", title="Holes / features in XY vs. tilting",
         hp="HP56 p11: critical features in XY, pins and holes vertical; p8 / p28: tilt > 20 deg for look and abraded "
            "tops; p15: dense parts at an angle; p9: an explicit trade-off; p40: rotation about Z keeps XY accuracy.",
         other="HP17: cylinders vertical; rotate > 20 deg against stair-stepping (excerpts).",
         resolution={"hp": "The goal mix decides (accuracy: holes vertical; look: tilt); 'holes critical' x3."}),
    dict(id="K19", title="Grouped copies: one orientation or varied Z rotation",
         hp="HP56 p11: keep orientation constant (repeatability); p9: vary rotations about Z for the printheads; p14: "
            "long parts along Y.", other="-",
         resolution={"hp": "Grouped copies share the orientation up to a rotation about Z; long warpage-prone parts keep "
                           "Y."}),
    dict(id="K20", title="Pins vertical vs. long parts horizontal",
         hp="HP56 p11: pins and holes vertical; p18: big thin & long parts horizontal.", other="-",
         resolution={"hp": "Thin & long (>= 10:1): the long rule decides; a load axis or 'holes critical' set on the "
                           "part overrides."}),
    dict(id="K21", title="Flowcharts taken literally skip rules",
         hp="HP56 Fig 6 / Fig 15: some branches skip the small-feature and dense checks.", other="-",
         resolution={"hp": "Rules are additive: every rule applies to every part, weighted by its goal."}),
    dict(id="K23", title="PA12W: cosmetic face down but no faces parallel to the bed",
         hp="HP56 p7: visible faces down; p29-30 (PA12W): avoid down-facing faces parallel to the bed.", other="-",
         resolution={"hp": "PA12W: cosmetic faces down and tilted >= 10-15 deg."}),
    dict(id="K24", title="Fused-area thresholds",
         hp="HP56 p6: avoid drastic changes of the printed area per layer (no number).",
         other="HP17: start and finish with a small area to fuse (no number; excerpt). No HP or partner document gives "
               "a limit per layer.",
         resolution={"hp": "knapsack defaults, adjustable: > 40 % within 1 mm (50 % Fast) and > 25 % within 5 mm are "
                           "jumps; layers above 1.5x the reference area are peaks; the first and last 3 mm should "
                           "stay below the reference area."}),
    dict(id="K25", title="Even layers vs. tapering ends",
         hp="HP56 Fig 2d: a flat plateau.", other="HP17: start and finish small (excerpt).",
         resolution={"hp": "Interior: as even as possible; the first and last layers small. The per-layer band is "
                           "reported for the middle 60 % of the build height only."}),
    dict(id="K27", title="One print mode / cooling / energy per job",
         hp="HP56 p9 / p15 / p19-20: natural cooling, +50 % for warpage-prone, fast cooling for mechanical; p16 Fast "
            "for dense PA12; p33 Standard for sinks; energy up for elephant skin, down for bleed / sinks / hot spots.",
         other="HP17: no fast cooling for parts above 10:1 (excerpt).",
         resolution={"hp": "CONFLICT advice when the parts of one job need opposite settings; split the job."}),
    dict(id="K30", title="Dense gap 10 or 15 mm",
         hp="HP56 p5 / p27 / flowcharts: > 10 mm; p16: > 10-15 mm; Fig 1 drawn at 15 mm.",
         other="HP17: >= 10 mm for dense parts and elephant skin (excerpt).",
         resolution={"hp": "Default 15 mm (setting dense_gap; USER 2026-12-02, HP56 Fig 1, RM ch. 5), never below 10 mm by "
                           "default; the setting may lower it to HP's 10 mm."}),
    dict(id="K32", title="Small start and end vs. a low part",
         hp="HP56 p6: avoid drastic changes of the printed area per layer; p28-29 Fig 27: start and finish with small "
            "areas; p18 flowchart / p19: minimize Z, short jobs. An edge or a corner first makes a part taller.",
         other="RM ch. 5: dense parts at an angle; minimize Z for accuracy. USER 2026-12-02: start and end every part "
               "small, so stacked parts keep the build's area per layer smooth.",
         resolution={"hp": "Both terms count (O-RAMP for every goal, O-HEIGHT mainly for accuracy and strength). The "
                           "quality filter keeps the best orientations with and without O-RAMP: the build's objective J "
                           "(height, fused area per layer) chooses per copy - a small start and end where it smooths the "
                           "build, a low part where the tilt only adds height. Thin & long parts stay low on a staircase "
                           "of bottoms (P-LOW)."}),
    dict(id="K31", title="TPU: large horizontal cross-sections",
         hp="HP56 covers PA12 materials only; for them big thin parts lie flat (p14).",
         other="FAM-TPU (Forward AM, TPU01): large horizontal cross-sections should always be avoided - porous and "
               "weak (excerpt).",
         resolution={"hp": "TPU: the horizontal-area term (O-MATSURF) counts; no TPU-specific gap or density."}),
    dict(id="K33", title="Orientation lock vs. the whole build",
         hp="HP56 p11-18: the orientation rules of each part; p6 / p10: an even fused area per layer; p15 / p19: short "
            "buckets (minimise Z) when the volume is scarce. HP17: dense packing and elephant skin.",
         other="USER 2026-12-02: check how bad a small change in orientation is; loosen the rules where the whole build "
               "gains enough - a lower build, a much smoother cross-section - accepting risks such as elephant skin.",
         resolution={"hp": "LOOSEN (setting loosen, default auto): after the searches a part the rule book orients may "
                           "leave its lock by a band (0.15 + 0.25 x (1 - quality); 'more': twice that) for one of its "
                           "next-best orientations or a 2-10 deg tilt, each rated by the rule book (a tilt within the "
                           "lock is free). J charges the excess at a price (25 x quality; 'more': 10): the compaction and "
                           "the cross-section pass keep such a move only when the build gains more. Your requirements "
                           "(orientation fixed / upright, face roles, load axis, critical holes, grouping, critical "
                           "parts), relaxed copies and the gaps never loosen; the report names each loosened copy's print "
                           "risks, and elephant skin / thermal bleed when the build ends up denser than HP's 8-12 %. "
                           "Flat parts (USER 2026-12-03) never take a small tilt (stair-stepping): upright, or 30 / 60 "
                           "deg in a band 4x as wide, the tilts at twice the price - only for a drastic cross-section "
                           "gain. Reshape (USER 2026-12-03, a 188 x 182 mm plate flat on the floor made a 238 cm2 layer): "
                           "a copy that alone makes a layer above the peak limit takes another up direction of its own "
                           "lock (free; a low quality setting makes the lock wide) or one of its loosened orientations, "
                           "as low as it goes, the parts around and above it put back around it; J decides. The "
                           "cross-section pass searches the lock's other up directions too (USER 2026-12-07: a flat "
                           "frame at quality 0.15 stayed flat on the floor)."}),
    dict(id="K34", title="Parts low and the build short vs. spread over the height",
         hp="HP56 p5 / p16 / p19: packing density 8-12 % (dense and mechanical jobs 8-10 %); p15 / p19: short buckets when "
            "the volume is scarce; p5 / p6 / p9: parts distributed homogeneously, no layers crowded with large "
            "cross-sections.",
         other="USER 2026-12-03: most parts were pressed to the floor while the global optimisation should spread them "
               "out - weighing the cross-section improvement against a density target of 5-8 %. USER 2026-12-07: a "
               "build at 1.3 % 'used extra z axis space for not much benefit but huge damage'; 'a good cross section "
               "isn't about lowest possible area fused but most continuous z-diagram without much jumps'.",
         resolution={"hp": "SPREAD (setting spread_density, default 5-8 %): in a scarce volume the floor comes first "
                           "(P-FLOOR, unchanged). With room (scarcity sc < 1) the reference area of the fused area per "
                           "layer moves, by 1 - sc, to the area of the target's middle density, and the cross-section "
                           "allowance reaches the height of its lower end: J and the cross-section pass weigh a smoother, "
                           "less crowded profile against the (relaxed) height cost. The advice names HP's target and "
                           "the owner's. Below the target: a build whose compact height already gives less than the "
                           "target's lower end counts its height as scarce (fully at half of it): floor weight, J's "
                           "height term and the room allowance as in a full box. Peaks, start and finish are judged "
                           "against the larger of the reference area and the target's middle per layer: a sparse build "
                           "is judged by its continuity (the jumps), not pushed up to make small layers smaller."}),
    dict(id="K35", title="The fused area while placing vs. the quality setting, families on one level and the height",
         hp="HP56 p6 Fig 2: avoid drastic changes of the printed area per layer; HP17: start and finish with a small "
            "area (excerpt); HP56 p17: identical parts side by side, a similar number per level.",
         other="USER 2026-12-07 (build at quality 0.00, 150 parts: 30 clips starting on one layer, three flat frames on "
               "the floor, a 73 % change within 1 mm): 'a good cross section isnt about lowest possible area fused but "
               "most continuous z-diagram without much jumps'; 'if the largest change is 52 % then the algorithm shall "
               "be smart enough to see that the respective [part] shall be tilted by 25-35 degree if possible ... "
               "within the bounds of the penalty of the part'; 'it used extra z axis space for not much benefit'.",
         resolution={"hp": "The placement weighs each candidate orientation and height by what it does to the build's "
                           "fused area per layer for every part, a quality-0 part too while the volume is not scarce "
                           "(quality sets the orientation lock and its price, not whether the build's profile counts; "
                           "a scarce build keeps quality-0 parts dense). Within the lock a part may turn - a flat part "
                           "stand up or tilt - and the parts' bottoms stagger. A grouped family's level (U-GROUP, L1: "
                           "its copies' bottoms in one plane or the stagger band, K36) is chosen with all its copies: the copy that opens a level "
                           "is judged by the copies that will join it, so 30 clips do not start on the layer where one "
                           "clip looked harmless. The term lifts the build at most about 10 mm above the compact "
                           "height + allowance, and no P-LOW / U-CRIT part out of its band. The cross-section pass may "
                           "use the allowance over the compact height only (not again over a layout an earlier stage "
                           "raised; your own extra height for the pass counts over the top as set), and a move that "
                           "raises the build top must lower its cost by twice the share of height it adds."}),
    dict(id="K36", title="Identical copies on one plane vs. a smooth start of the fused area",
         hp="HP56 p17: identical parts at each level, a similar number; p11: keep the orientation constant (repeatable "
            "parts); p6 Fig 2: avoid drastic changes of the printed area per layer.",
         other="USER 2026-10-17: grouped copies side by side, their bottoms in one plane. USER 2026-12-07: 'wouldnt it "
               "help much more to place identical parts (duplicates) next to each other because they fit together most "
               "of the time with a little z axis discrepancy to minimize errors across all duplicates and to optimize z "
               "cross section' - 30 clips starting on one layer made a 73 % jump.",
         resolution={"hp": "Setting group_stagger (default 10 mm; 0 = one plane as before): a grouped family keeps one "
                           "orientation (up to a rotation about Z) and one neighbourhood, and a level holds every copy "
                           "whose bottom lies up to the band (at most the copy's own height, so no copy stacks on one of "
                           "its own level) above the level's lowest. The copy that opens a level judges it with the "
                           "copies that will join it on its own layer and opens it only where the family has room on that "
                           "level (a split level is an L1 unit); the copies that join pick their heights in the band - "
                           "the one that smooths the fused area most. J counts levels by the band; the audit checks it; "
                           "a level merge staggers the merged copies in the band again where J gains."}),
]
CONFLICT_BY_ID = {c["id"]: c for c in CONFLICTS}

END_MM = 3.0         # "last / first area" (O-LAST, O-FIRST, O-BLEED): top / bottom band of a part, see end_band
TALL_MM = 100.0      # PB: "tall in Z" for the Balanced profile (P-CENTER); HP56 p14-15 names no height


def end_band(h: float) -> float:
    """height of the top / bottom band of a part of height h: END_MM, a quarter of h for a part lower than 12 mm"""
    return min(END_MM, 0.25 * h)


def tall_in_z(ext) -> bool:
    """'tall in Z (Balanced)' of UNDEFINED_TERMS for the (x, y, z) extent of a part in its orientation: higher than
    TALL_MM and higher than its XY size. The engine's centre pull and process_advice use this one test."""
    return bool(ext[2] > TALL_MM and ext[2] > max(ext[0], ext[1]))


# Angle limits of the rule book (stair band 25 / 15 or 20 / 10 deg, 0.05 / 1 / 2 / 5 / 15 / 60 deg) are knife edges:
# candidate_orientations tilts big faces exactly onto them, and a rotation rounded to 6 decimals (learning records,
# the editor's moves) or sent as float32 moves such a face by up to ~1e-4 deg. Every comparison of hp_penalty and
# issue_map goes through _below / _above with the one tolerance ANGLE_EPS: a face at a limit, give or take rounding,
# counts as on the limit - i.e. the side the rule allows - so a rounded rotation scores like the exact one.
ANGLE_EPS = 1e-3                 # deg, 10x the rounding of a 6-decimal rotation
XSEC_OFFSET = 2e-3               # mm: O-XSEC slices this far off the round heights (10x the shift of a 6-decimal R)
ORTHO_TOL = 1e-3                 # largest |R R^T - I| of a rotation sent by a client (rounded to 6 decimals: ~1e-6)


def _below(ang, limit):
    """angle(s) below a limit by more than ANGLE_EPS (deg)"""
    return ang < limit - ANGLE_EPS


def _above(ang, limit):
    """angle(s) above a limit by more than ANGLE_EPS (deg)"""
    return ang > limit + ANGLE_EPS


def _sin_below(deg):
    """|n_z| below this: a face normal within deg of horizontal by more than ANGLE_EPS"""
    return math.sin(math.radians(deg - ANGLE_EPS))


def _sin_above(deg):
    """|n_z| above this: a face normal more than deg above / below horizontal by more than ANGLE_EPS"""
    return math.sin(math.radians(deg + ANGLE_EPS))


def nearest_rotation(R):
    """the rotation nearest to R (SVD: U V^T), for rotations rounded or sent by a client. ValueError for anything that
    is not a finite 3x3 matrix, a reflection (det < 0) or a degenerate matrix."""
    try:
        M = np.asarray(R, float)
    except (TypeError, ValueError):
        raise ValueError("a 3x3 rotation matrix expected")
    if M.shape != (3, 3):
        raise ValueError("a 3x3 rotation matrix expected")
    if not np.isfinite(M).all():
        raise ValueError("the rotation has non-finite entries")
    if np.abs(M @ M.T - np.eye(3)).max() < 1e-12:
        if np.linalg.det(M) <= 0:
            raise ValueError("a mirror image (det < 0) is no rotation")
        return M
    U, S, Vt = np.linalg.svd(M)
    if not np.linalg.det(M) > 0:
        raise ValueError("a mirror image or degenerate matrix (det <= 0) is no rotation")
    if S.min() <= 1e-6 * max(S.max(), 1e-300):
        raise ValueError("degenerate matrix: no rotation")
    return U @ Vt


def is_rotation(R, tol=ORTHO_TOL):
    """R is a finite 3x3 matrix with |R R^T - I| <= tol and det > 0"""
    try:
        M = np.asarray(R, float)
    except (TypeError, ValueError):
        return False
    return M.shape == (3, 3) and bool(np.isfinite(M).all()) and float(np.abs(M @ M.T - np.eye(3)).max()) <= tol \
        and float(np.linalg.det(M)) > 0


def _rotation(R):
    """R as a rotation for the scoring functions: an exact one as it is, a rounded one projected (a 6-decimal row
    has a norm of 1 +- 1e-6, which alone turns an exactly flat face 0.1 deg away from flat)"""
    M = np.asarray(R, float)
    if np.abs(M @ M.T - np.eye(3)).max() <= 1e-12:
        return M
    try:
        return nearest_rotation(M)
    except ValueError:
        return M


UNDEFINED_TERMS = {
    "nested part": "Not defined by HP. knapsack (P-NEST): a copy with at least half of its surface (triangle areas) "
                   "inside the convex hull of a larger part (by hull volume) lies in a cavity or recess of that part, "
                   "its host (the smallest such part).",
    "can be taken out (detangled)": "Not defined by HP. knapsack (P-NEST, USER 2026-10-19): a straight path along one "
                                    "of the 26 lattice directions or an axis of either part, along which the copy "
                                    "leaves the other part's bounding box without coming closer to it than the pair's "
                                    "gap (exact FCL sweep); asked of every pair of parts whose bounding boxes overlap, "
                                    "and of the whole layout taken apart part by part (one straight move each, "
                                    "keeping the gap to the parts still there).",
    "closed cavity": "HP56 p11 asks to bead-blast the powder out of small cavities but gives no size. knapsack: an "
                     "enclosed void, or a cavity behind an opening narrower than nest_min_cavity_mm (default 15 mm: "
                     "the cavity that walls thickened by half of it enclose), is closed for other parts.",
    "dense part": "HP56 says walls > 10 mm (flowcharts), > 15 mm (p5), 15-20 mm (p15). knapsack: at least half of the "
                  "material lies inside walls thicker than dense_wall (default 10 mm): the part of the solid that balls "
                  "of that diameter fill (voxel distance transform, near-limit voxels by their distance to the "
                  "surface). Half, because the dense rules are about thermal mass: a part with a few thick bosses but "
                  "4 mm walls elsewhere is not dense.",
    "big part": "HP56 p18 does not define it. knapsack: longest dimension > big_part_mm (default 200 mm, HP17's threshold - "
                "excerpt).",
    "thin & long": "Longest / middle dimension >= 10 (HP56 p13).",
    "flat & thin": "Middle / smallest dimension >= 10 (HP56 p11).",
    "flat panel": "Flat & thin with span >= 100 mm or a planar face >= 80 cm2 (knapsack class, no rule of its own).",
    "small feature / thin wall": "Opposite faces closer than thin_wall_mm (default 2 mm, HP56 p33).",
    "last / first area": "Near-horizontal planar faces reaching into the top / bottom 3 mm of the part (a quarter of "
                         "its height for a part lower than 12 mm).",
    "scarce volume": "Height needed by a compact pre-pack / usable box height (>= 0.8 scarce, <= 0.4 relaxed).",
    "tall in Z (Balanced)": f"Height in the chosen orientation > {TALL_MM:g} mm (knapsack default, PB: HP56 p14-15 "
                            "gives no number) and larger than its XY size.",
    "level (similar number of parts per level)": "Copies of one family whose bottoms lie within 1 mm (one plane) - "
                                                 "or, with the stagger band (setting group_stagger, default 10 mm, USER "
                                                 "2026-12-07), up to the band above the level's lowest bottom.",
    "neighbour": "Copies of one family whose XY footprints are closer than their own size.",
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
    "first":     (0.8, 0.2, 0.3),   # O-FIRST    HP56 p28-29 Fig 27 (capillarity: a look & feel artefact), HP17
    "xsec":      (0.3, 0.8, 1.0),   # O-XSEC     HP56 p6, p13 (warpage at abrupt changes)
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
    "ramp":      (0.6, 0.7, 0.7),   # O-RAMP     HP56 p6 (area per layer), USER 2026-12-02 (thermal, all goals)
    "tiger":     (1.0, 0.2, 0.0),   # O-TIGER    HP56 p31 (PA12S / PA12W only)
    "matsurf":   (1.0, 0.2, 0.0),   # O-MATSURF  HP56 p30 (PA12W / PA12FR), FAM-TPU (TPU: all goals, see part_weights)
    # placement / holistic (used by the packing engine and the optimizers)
    "center":    (0.3, 1.0, 0.3),   # P-CENTER / P-EDGE
    "low":       (0.2, 1.0, 0.3),   # P-LOW
    "layer":     (0.5, 1.0, 0.5),   # P-JUMPS while packing
    "homog":     (0.5, 0.5, 0.5),   # P-HOMOG
    "jobh":      (0.0, 0.3, 1.0),   # short build (HP56 p19); scaled by scarcity in the engine
}
TERM_RULE = {"xsec": "O-XSEC", "stair": "O-STAIR", "top": "O-CAPIL", "last": "O-LAST", "first": "O-FIRST", "bleed": "O-BLEED",
             "height": "O-HEIGHT", "warp": "O-WARP", "long": "O-LONG", "longy": "O-LONGY", "cyl": "O-HOLES",
             "smallup": "O-SMALL", "thinwall": "O-THINWALL", "ribs": "O-RIBS", "hollow": "O-HOLLOW", "dense": "O-DENSE", "ramp": "O-RAMP",
             "tiger": "O-TIGER", "matsurf": "O-MATSURF", "faces": "U-FACE", "load": "U-LOAD", "holes": "U-HOLES",
             "center": "P-CENTER", "low": "P-LOW", "layer": "P-JUMPS", "homog": "P-HOMOG", "jobh": "P-FLOOR"}
ORIENT_TERMS = ("stair", "top", "last", "first", "xsec", "bleed", "height", "warp", "long", "longy", "cyl", "smallup",
                "thinwall", "ribs", "hollow", "dense", "tiger", "matsurf", "ramp")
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
    material = str(_sget(settings, "material", "PA12")).upper()
    if material not in ("PA12S", "PA12W"):
        w["tiger"] = 0.0                                         # HP56 p31: tiger stripes only PA12S / PA12W
    if material == "TPU":
        w["matsurf"] = max(w["matsurf"], 1.0)                    # FAM-TPU: large horizontal sections porous, weak
    elif material not in ("PA12W", "PA12FR"):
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
    lw = (_sget(settings, "learned_weights", None) or {}).get("orient") or {}
    for k, m in lw.items():                                      # learned multipliers (knapsack_learn), L2 / L3 only
        if k in ORIENT_TERMS and k in w:
            w[k] *= float(np.clip(float(m), 0.5, 2.0))
    w["_stair"] = stair_limits(material, _sget(settings, "print_profile", "balanced"))
    w["_material"] = material
    w["_big_mm"] = float(_sget(settings, "big_part_mm", 200.0))
    w["_drop1"] = float(_sget(settings, "jump_1mm", 0.40)) + (0.10 if profile == "fast" else 0.0)   # PB (K24)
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
def _brep_cylinder_axes(shape, holes=None):
    """area-weighted axis directions of cylindrical faces (holes weighted x1.5) - exact for STEP input. holes:
    optional list that receives every concave cylindrical face as dict(axis, radius_mm, point, area_mm2, arc,
    source='brep'), arc = its angular range about the axis (deg, _cyl_arc): merge_holes keeps a hole only when its
    faces go round far enough, so an inside-corner fillet is no hole (the report's hole diameters)."""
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
        if hole and holes is not None:
            loc = cyl.Axis().Location()
            try:
                arc = _cyl_arc(cyl, ad.FirstUParameter(), ad.LastUParameter())
            except Exception:
                arc = None
            holes.append(dict(axis=ax.tolist(), radius_mm=float(cyl.Radius()), point=[loc.X(), loc.Y(), loc.Z()],
                              area_mm2=float(a), arc=arc, source="brep"))
    clusters = []
    for ax, w, hole, r in votes:
        for c in clusters:
            if abs(c["ax"] @ ax) > 0.985:
                c["w"] += w; c["holes"] += int(hole); break
        else:
            clusters.append(dict(ax=ax, w=w, holes=int(hole)))
    return clusters


def _axis_frame(ax):
    """(axis with its largest component positive, e1, e2): a frame about a cylinder axis that does not depend on the
    face it came from, so that the angles of the faces of one hole compare"""
    ax = np.asarray(ax, float) / (np.linalg.norm(ax) + 1e-12)
    ax = ax * (1.0 if ax[int(np.argmax(np.abs(ax)))] > 0 else -1.0)
    e1 = np.cross(ax, [1.0, 0, 0] if abs(ax[0]) < 0.9 else [0, 1.0, 0])
    e1 /= np.linalg.norm(e1)
    return ax, e1, np.cross(ax, e1)


def _cyl_arc(cyl, u0, u1):
    """[start, end] deg of a cylindrical face's angular range u0..u1 (its u parameters, radians) about the axis, in the
    frame of _axis_frame (end - start = the face's span; start may be negative)"""
    pos = cyl.Position()
    X = np.array([pos.XDirection().X(), pos.XDirection().Y(), pos.XDirection().Z()])
    Y = np.array([pos.YDirection().X(), pos.YDirection().Y(), pos.YDirection().Z()])
    d = cyl.Axis().Direction()
    _, e1, e2 = _axis_frame([d.X(), d.Y(), d.Z()])
    u = np.linspace(float(u0), float(u1), max(int(abs(u1 - u0) / math.radians(5.0)) + 2, 3))
    w = np.cos(u)[:, None] * X + np.sin(u)[:, None] * Y
    th = np.degrees(np.unwrap(np.arctan2(w @ e2, w @ e1)))
    return [round(float(th.min()), 3), round(float(th.max()), 3)]


def _patch_arc(normals, ax):
    """[start, end] deg that the facet normals of a cylinder patch go round its axis (the circle minus the largest
    gap between them), in the frame of _axis_frame - as _cyl_arc for a B-rep face"""
    _, e1, e2 = _axis_frame(ax)
    th = np.sort(np.degrees(np.arctan2(normals @ e2, normals @ e1)))
    gaps = np.diff(np.r_[th, th[0] + 360.0])
    i = int(np.argmax(gaps))
    a0, a1 = (th[0], th[-1]) if i == len(th) - 1 else (th[i + 1], th[i] + 360.0)
    return [round(float(a0), 3), round(float(a1), 3)]


def _mesh_hole(mesh, f, ax):
    """the hole of a concave cylinder patch f (axis estimate ax): dict(axis, radius_mm, point, area_mm2, arc,
    source='mesh'), or None when its vertices do not lie on one circle. The axis is refined to the direction all the
    facet normals are perpendicular to (the edge directions behind ax can be a few degrees off, which spreads the
    radii); the radius is measured at the vertices (they lie on the cylinder, the facet centres inside it)."""
    n, a, C = mesh.face_normals[f], mesh.area_faces[f], mesh.triangles_center[f]
    _, _, Vt = np.linalg.svd(n * np.sqrt(a)[:, None], full_matrices=False)
    ax = Vt[-1] * (1.0 if Vt[-1] @ np.asarray(ax, float) >= 0 else -1.0)
    _, u1, u2 = _axis_frame(ax)
    m = np.stack([n @ u1, n @ u2], 1)
    m /= np.linalg.norm(m, axis=1, keepdims=True) + 1e-12
    A = np.zeros((2 * len(f), 3)); A[0::2, 0] = 1; A[1::2, 1] = 1; A[0::2, 2] = m[:, 0]; A[1::2, 2] = m[:, 1]
    c1, c2 = np.linalg.lstsq(A, np.stack([C @ u1, C @ u2], 1).ravel(), rcond=None)[0][:2]
    pt = c1 * u1 + c2 * u2 + float((C @ ax).mean()) * ax
    q = mesh.vertices[np.unique(mesh.faces[f])] - pt
    rr = np.linalg.norm(q - np.outer(q @ ax, ax), axis=1)
    rv = float(rr.mean())
    # one circle: the vertices of a hole lie on it; a patch of several arcs on parallel axes (the two ends of a slot)
    # fits a circle that is none of them - no diameter to measure
    if float(rr.std()) > max(0.05, 0.03 * rv):
        return None
    return dict(axis=ax.tolist(), radius_mm=rv, point=pt.tolist(), area_mm2=float(a.sum()), arc=_patch_arc(n, ax),
                source="mesh")


def _mesh_cylinder_axes(mesh, max_step=50.0, min_cover=150.0, patches=None, holes=None):
    """Cylindrical patches of a tessellated mesh (holes and bosses), clustered by axis like _brep_cylinder_axes.
    Adjacent facets of a tessellated cylinder meet at a small angle along edges parallel to its axis, so the
    adjacency edges are grouped by direction and each connected face patch is tested: normals perpendicular to the
    axis and spread around it (>= min_cover deg, so fillets do not count). A circle fit through the facet centres
    along their normals tells a hole (normals point to the axis) from a boss. Holes weigh x1.5 as for STEP input.
    patches: optional list that receives (axis, face ids, hole) of every accepted patch (issue map); holes: optional
    list that receives every hole patch whose vertices lie on one circle (_mesh_hole: refined axis, the radius at the
    vertices - approximate for an STL, arc as _patch_arc)."""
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
            if hole and holes is not None:
                hh = _mesh_hole(mesh, f, ax)
                if hh is not None:
                    holes.append(hh)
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
    flat_panel = plate and (a >= 100.0 or big_face >= 8000.0)     # knapsack class: span (longest) > 100 mm
    core, tmax = _thickness(m, dense_wall)
    dense = core >= DENSE_SHARE
    hole_faces = []
    cyl = _brep_cylinder_axes(t.shape, hole_faces) if t.shape is not None else _mesh_cylinder_axes(m, holes=hole_faces)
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
        _rib_up=rib_up, _dense_wall=dense_wall, _thin_mm=thin_mm, _holes=merge_holes(hole_faces),
    )
    t.info["classes"] = classes_of(t.info)
    t.planar_groups = None
    return t.info


HOLE_COVER_DEG = 270.0           # a hole goes round at least this far (merge_holes): no fillet, no slot end
HOLE_CLUSTERS = 4                # O-HOLES / U-HOLES and the part report judge this many axis clusters (info _cyl)


def merge_holes(faces, min_cover=HOLE_COVER_DEG):
    """the holes of a part from its concave cylinder faces (_brep_cylinder_axes / _mesh_cylinder_axes holes=): faces
    on one axis line with one radius are one hole (a STEP hole is often two half faces). A hole must go round
    >= min_cover deg (the union of its faces' arcs, B-rep faces and mesh patches alike): an inside-corner fillet or
    the end of a slot is concave too, but no hole to measure, and a STEP and its STL give the same holes.
    [dict(axis, radius_mm, faces = cylinder faces merged, point = a point on the axis, source = 'brep' exact / 'mesh'
    measured on the facets, cover_deg = how far its faces go round, None when not known)], largest radius first."""
    out = []
    for h in faces:
        ax, pt, r = np.asarray(h["axis"], float), np.asarray(h["point"], float), float(h["radius_mm"])
        arc = h.get("arc")
        for o in out:
            d = pt - o["_pt"]
            if abs(o["_ax"] @ ax) > 0.9998 and abs(o["radius_mm"] - r) <= max(0.02, 0.01 * r) \
                    and np.linalg.norm(d - (d @ o["_ax"]) * o["_ax"]) <= max(0.1, 0.05 * r):
                o["faces"] += 1
                o["_arcs"].append(arc)
                break
        else:
            out.append(dict(_ax=ax, _pt=pt, _arcs=[arc], axis=[round(float(x), 6) for x in ax], radius_mm=round(r, 4),
                            faces=1, point=[round(float(x), 4) for x in pt], source=str(h.get("source", "mesh"))))
    keep = []
    for o in out:
        o.pop("_ax"); o.pop("_pt")
        arcs = o.pop("_arcs")
        if any(a is None for a in arcs):              # no arc known (a face OCP could not measure): kept
            o["cover_deg"] = None
        else:
            on = np.zeros(360, bool)                  # union of the arcs, 1 deg bins
            for a0, a1 in arcs:
                on[np.arange(int(math.floor(a0)), int(math.ceil(a1))) % 360] = True
            o["cover_deg"] = int(on.sum())
            if o["cover_deg"] < min_cover:
                continue
        keep.append(o)
    return sorted(keep, key=lambda o: -o["radius_mm"])


def classes_of(info):
    out = [k for k in ("long_thin", "plate", "flat_panel", "cylindrical", "dense", "hollow", "ribbed") if info.get(k)]
    if info.get("thin_share", 0) >= 0.05:
        out.append("thin_walls")
    return out


def reclassify(t, settings):
    """apply a job's thresholds (dense_wall, thin_wall_mm, big_part_mm) - re-analyses only when they changed"""
    dw = float(_sget(settings, "dense_wall", 10.0)); tm = float(_sget(settings, "thin_wall_mm", 2.0))
    if not t.info or t.info.get("_dense_wall") != dw or t.info.get("_thin_mm") != tm:
        c = (t.info or {}).get("color")              # v7: the card colour survives a re-analysis (E7)
        analyze(t, settings)
        if c is not None:                            # v7: (E7)
            t.info["color"] = c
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
    """faces, area, the area-weighted normal (normal: rounded to 4 decimals, for display; normal_exact: unrounded -
    the rounding moves it by up to ~0.005 deg, more than ANGLE_EPS, so every limit test uses normal_exact) and planar"""
    a = mesh.area_faces[faces]
    nrm = (mesh.face_normals[faces] * a[:, None]).sum(0)
    nl = float(np.linalg.norm(nrm))
    ex = (nrm / nl).tolist() if nl > 1e-9 else [0.0, 0.0, 1.0]
    return dict(faces=len(faces), area_mm2=round(float(a.sum()), 1),
                normal=np.round(ex, 4).tolist(), normal_exact=[float(x) for x in ex],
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
         what="a face role picked on the part stands 60 deg or more from the way it should face, or lies in the stair band",
         fix="re-orient or change the face role"),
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
    R = np.eye(3) if R is None else _rotation(R)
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
    band = end_band(max(zmax - zmin, 1e-9))
    tilted, flat = _above(ang, 0.05), _below(ang, 2.0)           # the thresholds of hp_penalty (ANGLE_EPS)
    sin15, sin15_up = _sin_below(15.0), _sin_above(15.0)
    hit = {}
    hit["stair"] = tilted & ((up & _below(ang, th_up)) | (down & _below(ang, th_dn)))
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
    hit["thinwall"] = thin & (np.abs(nz) < sin15)
    zc = m.triangles_center @ R[2]
    hit["smallup"] = thin & (nz > sin15_up) & (zc > float((zc * a).sum() / A))   # high and facing up, as in hp_penalty
    hole = np.zeros(len(a), bool)
    for ax, f, concave in cylinder_patches(t):
        if info.get("long_thin") and not concave:             # thin & long: O-LONG decides the body's axis
            continue
        if _above(_tilt_from((R @ np.asarray(ax, float))[2]), 15.0):
            hole[f] = True
    hit["hole"] = hole
    # a face role is wrong where the audit's U-FACE (knapsack_audit.face_checks) calls it wrong: 60 deg or more from
    # the direction it should face (it stands sideways or points the other way), or inside the stepping band
    face = np.zeros(len(a), bool)
    for role, f in face_role_regions(t):
        want_up = role == "text_debossed"
        nzf, angf = nz[f], ang[f]
        away = ~_below(np.degrees(np.arccos(np.clip(nzf if want_up else -nzf, -1.0, 1.0))), 60.0)
        if want_up:
            bad = away | ((nzf > 0) & _above(angf, 0.05) & _below(angf, th_up))
        else:
            bad = away | ((nzf < 0) & _above(angf, 0.05) & _below(angf, th_dn))
        face[f[bad]] = True
    hit["face"] = face
    tiger = np.zeros(len(a), bool)
    if prio.get("_material", "PA12") in ("PA12S", "PA12W"):
        tiger = (np.abs(n @ R[1]) > 0.9) & _above(ang, 60.0)
    hit["tiger"] = tiger
    mask = np.zeros(len(a), np.uint16)
    rows = []
    for i, d in enumerate(ISSUES):
        h = hit[d["key"]]
        mask |= (h.astype(np.uint16) << np.uint16(i))
        row = dict(d, share=round(float(a[h].sum() / A), 4), faces=int(h.sum()))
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
                    # HP56 > 20 deg (25 deg in Balanced), HP56 p28 abraded tops 45 deg. These tilts put the face exactly
                    # on a limit of hp_penalty (stair 20 / 25, tiger 60 deg): it counts as on it, also after rounding
                    # (ANGLE_EPS), so the candidate keeps its score in a learning record or the editor
                    for tilt in (20, 25, 30, 45, 60):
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
    # plates: small tilts (K1: flat for warpage vs. a slight angle against capillarity) and the stair band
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
        nrm = region_info(mesh, f)["normal_exact"]
        want = [0, 0, 1] if role == "text_debossed" else [0, 0, -1]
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
    # dense parts at an angle (HP56 p15): box diagonal vertical; every other part a corner first and last too (O-RAMP:
    # a small fused area at both ends), fewer spins
    if info.get("_obb_axes") and level in ("normal", "thorough") or info.get("dense") and info.get("_obb_axes"):
        A3 = np.array(info["_obb_axes"])
        n_sp = 6 if info.get("dense") else 3
        for sx in (1, -1):
            for sy in (1, -1):
                rs += zspin(_align(A3[0] + sx * A3[1] + sy * A3[2], [0, 0, 1]), n_sp, 360 // n_sp)
    if level == "thorough":
        rs += list(Rot.random(48, random_state=1))
    mats = []                                    # drop duplicates (first one kept), one array compare per candidate
    keep = np.zeros((len(rs), 3, 3))
    for r in rs:
        M = r.as_matrix()
        if not mats or not (np.abs(keep[:len(mats)] - M).max(axis=(1, 2)) < 1e-3).any():
            keep[len(mats)] = M; mats.append(M)
    return mats


def base_rotation(rules) -> np.ndarray | None:
    """the orientation the user set for the part (rules 'R': the rotation part -> build of a turn in the import
    dialog), or None: the part as imported. It is the part's orientation with 'fixed' and the one its turns about Z
    start from with 'upright'; 'auto' and 'free' do not use it"""
    R = (rules or {}).get("R")
    if R is None:
        return None
    try:
        R = np.asarray(R, float).reshape(3, 3)
    except (TypeError, ValueError):
        return None
    return R if np.all(np.isfinite(R)) else None


def allowed_orientation(R: np.ndarray, rules: dict) -> bool:
    mode = rules.get("orientation", rules.get("orientations", "auto"))
    B = base_rotation(rules)
    if mode == "fixed":
        return np.allclose(R, np.eye(3) if B is None else B, atol=1e-6)
    if mode in ("upright", "z-spin"):
        up = R[2, 2] if B is None else (np.asarray(R, float) @ B.T)[2, 2]
        return abs(up - 1.0) < 1e-6
    return True


def allowed_candidates(t, level: str) -> list[np.ndarray]:
    """the candidate orientations the part's orientation rule allows: 'fixed' the part as imported or in the user's
    orientation (base_rotation), 'upright' the turns about Z of either, 'auto' / 'free' every candidate"""
    rules = t.rules or {}
    mode = rules.get("orientation", rules.get("orientations", "auto"))
    B = base_rotation(rules)
    if mode in ("upright", "z-spin") and getattr(t, "source", None) != CAGE_SRC:   # v7: the operator's tilt, turned
        return v7_turns(t, B if B is not None else np.eye(3), level)              # about Z only (E1, v7_turns)
    if B is not None and mode == "fixed":
        return [B]
    cands = candidate_orientations(t, level)
    if B is not None and mode in ("upright", "z-spin"):
        spins = [R for R in cands if abs(R[2, 2] - 1.0) < 1e-6]           # the candidate set's turns about Z ...
        for a in (0.0, 90.0, 180.0, 270.0):                               # ... and the quarter turns
            c, s_ = np.cos(np.radians(a)), np.sin(np.radians(a))
            spins.append(np.array([[c, -s_, 0.0], [s_, c, 0.0], [0.0, 0.0, 1.0]]))
        out = []
        for S in spins:
            X = S @ B
            if not any(np.allclose(X, Y, atol=1e-6) for Y in out):
                out.append(X)
        return out
    return [R for R in cands if allowed_orientation(R, rules)] or [np.eye(3) if B is None else B]


# =========================================================================== v7: the operator's tilt, turned about Z
# knapsack 7: the operator sets each part's tilt in the part dialog (rules 'R' = B, part -> build); the packer only
# turns it about Z. The poses are S @ B with S a pure turn about Z, so row 2 of every pose is row 2 of B and the tilt
# (arccos R[2][2]) is the same in the dialog, the build and the reports. The set holds the smallest-footprint heading
# of the tilted part and the operator's own heading, each with its quarter turns, on a grid of V7_STEP degrees; it is
# closed under quarter turns, so Packer._add_spins appends nothing. v7_turns orders it by footprint (the decoder's
# best_few and the optimizer's 0.7^rank draw follow list order); v7_order breaks the ties with HP's spin-dependent
# terms (O-LONGY, O-TIGER). Neither is a penalty: no lock and no filter ever drops a turn.
CAGE_SRC = "(generated cage)"    # the source of the small-parts cage templates (knapsack_core imports it from here)
V7_STEP = {"fast": 90.0, "normal": 45.0, "thorough": 15.0}   # deg between the turns, per Settings.orient_level
V7_SNAP_DEG = 0.5                # a best heading this close to the operator's grid snaps onto it (0, 90, 180, 270
V7_SNAP_FOOT = 0.005             # exact), unless the grid's footprint there is more than 0.5 % larger (long parts)
V7_QUARTERS = (0.0, 90.0, 180.0, 270.0)


def _rz(deg):
    """the turn about Z by deg (part -> build, as rules 'R')"""
    c, s_ = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array([[c, -s_, 0.0], [s_, c, 0.0], [0.0, 0.0, 1.0]])


def _hull_points(t):
    """the points of a part that decide its boxes: the convex hull's vertices of a mesh with more than 64 vertices (as
    Packer._fits), else the vertices"""
    m = t.mesh
    return np.asarray(m.convex_hull.vertices if len(m.vertices) > 64 else m.vertices, float)


def min_area_rect_heading(P) -> float:
    """the turn about Z (deg, 0 <= a < 90) that gives the 2-D points P (n x 2) their smallest axis-aligned box: rotating
    calipers over the 2-D convex hull (the smallest enclosing rectangle has a side on a hull edge, so the box is
    measured once per hull edge angle). 0 when P has no 2-D hull (a point or a line)"""
    from scipy.spatial import ConvexHull
    P = np.asarray(P, float)
    try:
        H = P[ConvexHull(P).vertices]
    except Exception:
        return 0.0
    E = np.roll(H, -1, axis=0) - H
    phi = np.unique(np.round(np.degrees(np.arctan2(E[:, 1], E[:, 0])) % 90.0, 9) % 90.0)
    a = (-phi) % 90.0                                    # the turn that lays that edge along X
    c, s_ = np.cos(np.radians(a))[:, None], np.sin(np.radians(a))[:, None]
    x, y = c * H[:, 0] - s_ * H[:, 1], s_ * H[:, 0] + c * H[:, 1]
    return float(a[int(np.argmin(np.ptp(x, axis=1) * np.ptp(y, axis=1)))])


def _v7_footprints(t, poses):
    """XY bounding-box area of the hull of each pose (mm²)"""
    hv = _hull_points(t)
    return [float(np.prod(np.ptp(hv @ np.asarray(R, float).T, axis=0)[:2])) for R in poses]


def v7_turns(t, B, level="normal") -> list[np.ndarray]:
    """the poses of a part whose tilt the operator set (B, part -> build): the turns about Z of the smallest-footprint
    heading th0 of the tilted part on a grid of V7_STEP[level] degrees, plus the operator's own heading and its quarter
    turns, as Rz(a) @ B. Ordered by footprint (smallest first, then the operator's quarter turns, then the angle); at
    most 8 / 12 / 28 poses (fast / normal / thorough), 4 / 8 / 24 when the best heading lies on the operator's grid
    (snapped within V7_SNAP_DEG). The snap is skipped when the grid's heading there has a footprint more than
    V7_SNAP_FOOT larger than th0's: a long tilted part loses up to ~15 % of its tightest box over half a degree, so
    th0 then keeps its own orbit next to the operator's (within the same maxima). No box: poses that cannot fit it are
    dropped by the packer's fit filter. Cached on t (t._v7_turns) per B and level."""
    B = np.asarray(np.eye(3) if B is None else B, float).reshape(3, 3)
    key = (tuple(np.round(B, 9).ravel().tolist()), str(level))
    hit = getattr(t, "_v7_turns", None)
    if hit is not None and hit[0] == key:
        return [R.copy() for R in hit[1]]
    step = V7_STEP.get(str(level), V7_STEP["normal"])
    P = (_hull_points(t) @ B.T)[:, :2]                   # the tilted part seen from above
    th0 = min_area_rect_heading(P)
    r = th0 % step
    if min(r, step - r) < V7_SNAP_DEG:                   # the grid's nearest heading (a multiple of step) ...
        g = th0 - r if r <= step - r else th0 - r + step
        f_g, f_0 = _v7_footprints(t, [_rz(g) @ B, _rz(th0) @ B])
        if f_g <= f_0 * (1.0 + V7_SNAP_FOOT):            # ... is as tight: the grid then holds 0, 90, 180 and 270
            th0 = 0.0
    angles = []
    for a in [(th0 + k * step) % 360.0 for k in range(int(round(360.0 / step)))] + list(V7_QUARTERS):
        if a not in angles:                              # after a snap the two orbits are equal; without one they
            angles.append(a)                             #   differ in angle (and in footprint by > V7_SNAP_FOOT)
    poses = [_rz(a) @ B for a in angles]
    foot = _v7_footprints(t, poses)
    f0 = max(min(foot), 1e-12)
    order = sorted(range(len(angles)), key=lambda i: (round(foot[i] / f0, 2), angles[i] not in V7_QUARTERS, angles[i]))
    poses = [poses[i] for i in order]
    t._v7_turns = (key, poses)
    return [R.copy() for R in poses]


def _v7_base(t, poses, B=None):
    """the operator's rotation the poses turn about Z: B when given, else the one of the last v7_turns call on t when
    these are its poses, else the part's rules 'R' (identity without one)"""
    if B is not None:
        return np.asarray(B, float).reshape(3, 3)
    hit = getattr(t, "_v7_turns", None)
    if hit is not None and len(hit[1]) == len(poses):
        cached = np.asarray(hit[1], float)
        if all(np.abs(cached - np.asarray(R, float)).max(axis=(1, 2)).min() < 1e-9 for R in poses):
            return np.asarray(hit[0][0], float).reshape(3, 3)
    b = base_rotation(t.rules)
    return np.eye(3) if b is None else b


def v7_order(t, poses, prio, B=None) -> list[np.ndarray]:
    """the poses of v7_turns re-sorted (stable) with HP's spin-dependent terms as the tie-break among equal footprints:
    key (footprint / smallest footprint to 2 decimals, spin to 2 decimals, not one of the operator's quarter turns,
    angle), spin = w_longy * O-LONGY + w_tiger * O-TIGER of hp_penalty (no O-XSEC). prio = part_weights(t, settings):
    the material decides whether O-TIGER counts. B: the operator's rotation (default: see _v7_base). Cached on t
    (t._v7_order) per B, poses and the spin weights."""
    poses = [np.asarray(R, float) for R in poses]
    if len(poses) < 2:
        return [R.copy() for R in poses]
    B = _v7_base(t, poses, B)
    info = t.info or {}
    w_long = float(prio.get("longy", 0.0)) if (info.get("long_thin") or (info.get("plate") and info.get("big"))) else 0.0
    w_tiger = float(prio.get("tiger", 0.0)) if prio.get("_material") in ("PA12S", "PA12W") else 0.0
    key = (tuple(np.round(B, 9).ravel().tolist()), np.round(np.asarray(poses), 9).tobytes(), round(w_long, 9),
           round(w_tiger, 9), prio.get("_material"))
    hit = getattr(t, "_v7_order", None)
    if hit is not None and hit[0] == key:
        return [R.copy() for R in hit[1]]
    foot = _v7_footprints(t, poses)
    f0 = max(min(foot), 1e-12)
    ang = []
    for R in poses:
        S = R @ B.T
        ang.append(math.degrees(math.atan2(S[1, 0], S[0, 0])) % 360.0)
    quarter = [min(abs((a - q + 180.0) % 360.0 - 180.0) for q in V7_QUARTERS) < 1e-6 for a in ang]
    spin = [0.0] * len(poses)
    if w_long > 0 or w_tiger > 0:                        # only these two terms change with a turn about Z
        p2 = dict(prio, ramp=0.0)                        # O-RAMP does not change with a turn about Z: not computed
        for i, R in enumerate(poses):
            tm = hp_penalty(t, R, p2)[1]
            spin[i] = w_long * float(tm.get("longy", 0.0)) + w_tiger * float(tm.get("tiger", 0.0))
    order = sorted(range(len(poses)), key=lambda i: (round(foot[i] / f0, 2), round(spin[i], 2), not quarter[i],
                                                       round(ang[i], 6)))
    out = [poses[i] for i in order]
    t._v7_order = (key, out)
    return [R.copy() for R in out]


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
    the part only (its start and end belong to O-FIRST / O-LAST). knapsack defaults (HP gives no number, K24):
    thin/thick < 0.5 between layers, > 25 % per 5 mm."""
    m = t.mesh
    if not m.is_watertight:                       # slices of an open mesh do not close: the profile is meaningless
        return 0.0
    z = m.vertices @ R[2]
    H = float(z.max() - z.min())
    step = max(1.0, H / 100.0)
    try:
        # rounding-proof (a rotation rounded to 6 decimals must give the same term): the planes lie XSEC_OFFSET off
        # the round heights, where a flat step of a CAD part would count on one side or the other, and their number is
        # fixed when H / step is a whole number (always for H >= 100 mm), where the noise of R added an empty plane
        # above the part half of the time - which then took the place of a top plane in the interior (jumps of ~0.4)
        n = max(1, int(math.ceil(H / step - 1e-7)))
        A = area_profile(m, R, step, XSEC_OFFSET)[:n]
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


def ramp_term(t, R):
    """O-RAMP: how big the part's fused area is in its first and its last band (end_band: 3 mm, a quarter of a part
    lower than 12 mm), each sampled by three slices, against the larger of the part's mean cross-section (volume /
    height) and the face of a cube of its volume - both independent of the orientation's footprint, so a plate on
    its edge is not judged like a plate lying flat. 0 = a point or an edge first and last, 1 = a full face; the
    mean of both ends. Open meshes: 0 (no volume, slices do not close). Slices sit XSEC_OFFSET off the band's
    round heights, as O-XSEC's (a rounded rotation must keep the value)."""
    m = t.mesh
    if not m.is_watertight:
        return 0.0
    vol = abs(float(m.volume))
    z = m.vertices @ R[2]
    H = float(z.max() - z.min())
    if vol <= 0 or H <= 1e-6:
        return 0.0
    ref = max(vol / H, vol ** (2.0 / 3.0))
    b = end_band(H)
    fr = np.array([1.0, 3.0, 5.0]) / 6.0
    hs = np.r_[b * fr, H - b * fr[::-1]] + XSEC_OFFSET
    try:
        A = area_profile_at(m, R, np.clip(hs, 0.0, H))
    except Exception:
        return 0.0
    start, end = float(A[:3].mean()), float(A[3:].mean())
    return float(np.clip((min(start / ref, 1.0) + min(end / ref, 1.0)) / 2.0, 0.0, 1.0))


RAMP_FACET = 0.25        # O-RAMP guard: a planar face of at least this x the face of a cube of the part's volume
#                          is a 'main face' (a block's side, a plate's face, a tube's end ring; not a hole's rim)


def _ramp_facets(t):
    """the part's main planar faces (area >= RAMP_FACET x volume^(2/3), the scale O-RAMP measures against):
    [(unit normal in the part frame, area relative to that scale)], largest first; cached on the template"""
    got = getattr(t, "_ramp_fc", None)
    if got is None:
        got = []
        try:
            m = t.mesh
            ref = abs(float(m.volume)) ** (2.0 / 3.0) if m.is_watertight else 0.0
            if ref > 0:
                for area, nrm in zip(m.facets_area, m.facets_normal):
                    if area >= RAMP_FACET * ref:
                        got.append((np.asarray(nrm, float), float(area / ref)))
                for i in np.flatnonzero(m.area_faces >= RAMP_FACET * ref):          # a big single triangle
                    got.append((np.asarray(m.face_normals[i], float), float(m.area_faces[i] / ref)))
        except Exception:
            got = []
        got.sort(key=lambda x: -x[1])
        t._ramp_fc = got
    return got


def _level(R, v, target):
    """R turned by the smallest rotation that takes the part-frame vector v (in the build: R @ v) onto target"""
    return _align(np.asarray(R, float) @ np.asarray(v, float), target).as_matrix() @ np.asarray(R, float)


def ramp_value(t, R, th_up=25.0, th_dn=15.0):
    """O-RAMP of orientation R with HP's guard against token tilts: a small start or end bought by tilting a main
    flat face only a little (within its stair-stepping band: up-facing below th_up, down-facing below th_dn, HP56
    p24 - such a face prints with lines, HP56 p8 / p10 / K1 ask for a real angle) earns nothing: the face is
    levelled for the measurement. A thin & long part is measured with its long axis horizontal: it earns the ramp
    only by a roll about that axis (HP56 p8 Fig 5), never by lifting one end (O-LONG: long parts horizontal)."""
    R = np.asarray(R, float)
    info = t.info or {}
    if info.get("long_thin") and info.get("_long_axis") is not None:
        lw = R @ np.asarray(info["_long_axis"], float)
        if abs(lw[2]) > 1e-9:
            h = np.array([lw[0], lw[1], 0.0])
            R = _level(R, info["_long_axis"], h if np.linalg.norm(h) > 1e-6 else [0.0, 1.0, 0.0])
    v = ramp_term(t, R)
    for nrm, _ in _ramp_facets(t):
        nz = float((R @ nrm)[2])
        ang = math.degrees(math.acos(min(1.0, abs(nz))))
        lim = th_up if nz > 0 else th_dn
        if 0.05 < ang < lim:
            v = max(v, ramp_term(t, _level(R, nrm, [0.0, 0.0, 1.0 if nz > 0 else -1.0])))
            break
    return v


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
    R = _rotation(R)                                                 # a rounded rotation: projected (ANGLE_EPS)
    a = m.area_faces
    A = float(a.sum())
    nz = m.face_normals @ R[2]                                       # only heights matter: the z row of R
    ang = np.degrees(np.arccos(np.clip(np.abs(nz), 0, 1)))           # surface angle to the XY plane
    up, down = nz > 1e-9, nz < -1e-9
    th_up, th_dn = prio.get("_stair", (25.0, 15.0))
    # O-STAIR: shallow up-facing x1, shallow down-facing x0.3, plus x2 for any face tilted 0-1 deg - such a face is
    # also shallow, so it counts x3 facing up and x2.3 facing down (HP56 p24). Limits with ANGLE_EPS (issue_map too).
    tilted = _above(ang, 0.05)
    near0 = tilted & _below(ang, 1.0)
    stair = (a[up & tilted & _below(ang, th_up)].sum() + 0.3 * a[down & tilted & _below(ang, th_dn)].sum()
             + 2.0 * a[near0].sum()) / A
    # near-horizontal faces count as "flat" with a weight that fades out between 2 deg and the stair limit
    wflat = np.clip((th_up - ang) / max(th_up - 2.0, 1e-6), 0.0, 1.0)
    top = float((a * wflat)[up].sum() / A)                            # O-CAPIL
    z = m.vertices @ R[2]
    zmin, zmax = float(z.min()), float(z.max())
    H = max(zmax - zmin, 1e-9)
    band = end_band(H)                                                # "the last / first area" (UNDEFINED_TERMS)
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
                 longy=0.0, cyl=0.0, smallup=0.0, thinwall=0.0, ribs=0.0, hollow=0.0, dense=0.0, tiger=0.0,
                 matsurf=0.0, ramp=0.0, faces=0.0, load=0.0, holes=0.0)
    # O-WARP: flat & thin parts
    if info.get("plate"):
        phi = _tilt_from((R @ np.array(info["_thin_axis"]))[2])      # 0 = flat, 90 = standing
        flat_pen = math.sin(math.radians(phi))                           # HP56 p14: flat
        if info.get("length", 0) > prio.get("_big_mm", 200.0):           # big: flat
            terms["warp"] = flat_pen
        else:                                                            # HP56 p15/p17: small: flat or sideways along Y
            lz = abs((R @ np.array(info["_long_axis"]))[2])
            ly = abs((R @ np.array(info["_long_axis"]))[1])
            side_pen = math.cos(math.radians(phi)) + (1.0 - ly) * 0.5 + lz * 0.5
            terms["warp"] = min(flat_pen, side_pen)
    # O-LONG / O-LONGY: thin & long parts
    if info.get("long_thin"):
        # long axis horizontal (HP56 p14 along Y, p18 starts with 'minimize Z'; 'vertical (sideways)' for small parts
        # means on its side, p15 / p17); a strip stands on its edge when small (p15 / p17), lies flat when big (p14).
        terms["long"] = abs((R @ np.array(info["_long_axis"]))[2])
        d = info.get("dims") or [1.0, 1.0, 1.0]
        if d[1] >= 1.5 * d[2]:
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
        terms["thinwall"] = float(at[nzt < _sin_below(15.0)].sum() / at.sum())
        terms["thinwall"] *= min(1.0, 5.0 * info.get("thin_share", 0.0))
    # O-RIBS
    if info.get("_rib_up") is not None:
        terms["ribs"] = (1.0 - float((R @ np.array(info["_rib_up"]))[2])) / 2.0
    # O-HOLLOW: hot spots on horizontal faces of hollow enclosed parts
    if info.get("hollow"):
        terms["hollow"] = float(a[_below(ang, 5.0)].sum() / A)
    # O-DENSE: not with a box axis vertical
    if info.get("dense") and info.get("_obb_axes"):
        cz = np.abs(np.array(info["_obb_axes"]) @ R[2])
        terms["dense"] = float(cz.max() ** 6)
    # O-RAMP: a small fused area first and last (USER 2026-12-02, HP56 p6), no credit for token tilts
    if prio.get("ramp", 0.0) > 0:
        terms["ramp"] = ramp_value(t, R, th_up, th_dn)
    # material surfaces (HP56 p30-31)
    mat = prio.get("_material", "PA12")
    if mat in ("PA12S", "PA12W"):
        ny = np.abs(m.face_normals @ R[1])
        terms["tiger"] = float(a[(ny > 0.9) & _above(ang, 60.0)].sum() / A)
    if mat == "PA12W":
        terms["matsurf"] = float(a[down & _below(ang, 5.0)].sum() / A)
    elif mat == "TPU":                                                 # FAM-TPU: no large horizontal cross-sections
        terms["matsurf"] = float(a[_below(ang, 5.0)].sum() / A)
    # L1: face roles and load axis
    regs = face_role_regions(t)
    if regs:
        pens = []
        for role, f in regs:
            af = a[f]; nzf = nz[f]; angf = ang[f]
            if role == "text_debossed":
                wrong = (1.0 - nzf) / 2.0
                band_ = (nzf > 0) & _above(angf, 0.05) & _below(angf, th_up)
            else:
                wrong = (1.0 + nzf) / 2.0
                band_ = (nzf < 0) & _above(angf, 0.05) & _below(angf, th_dn)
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
    Rs = allowed_candidates(t, _sget(settings, "orient_level", "normal"))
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


# hp_penalty terms whose problem sits on faces (issue_map colours them); the others concern the whole part
FACE_TERMS = ("stair", "top", "first", "bleed", "thinwall", "smallup", "cyl", "faces", "tiger")


def explain_rows(explain):
    """explain_terms rows as dicts for the browser: {term, rule, title, value, weight, contribution, face (the issue
    map colours its faces)}, the order kept"""
    return [dict(term=k, rule=rid, title=RULE_BY_ID.get(rid, {}).get("title", k), value=round(float(v), 4),
                 weight=round(float(w), 4), contribution=round(float(c), 4), face=k in FACE_TERMS)
            for k, rid, v, w, c in explain]


def rate_orientation(t, R, settings=None, prio=None, with_xsec=True, mask=True, issues=True):
    """the rating of part t in orientation R: one function for the app's issue views, the layout editor and the
    learning views, built on hp_penalty, explain_terms and issue_map - the numbers the packer computes for the same R.
    R is projected to the nearest rotation (ValueError for a non-finite matrix or a mirror image). with_xsec=False
    leaves out the slow O-XSEC term (an estimate, e.g. while a part is dragged); mask=False leaves out the face mask,
    issues=False the issue map. Returns dict(penalty, terms, explain: [{term, rule, title, value, weight,
    contribution, face}] largest contribution first, L1 terms with their weight L1_WEIGHT; top: the first explain row
    when it costs anything, else None; xsec: O-XSEC included; issues: [{key, label, rule, share, faces}] (the area
    share of each face problem); mask: uint16 per face, bit i = ISSUES[i] (as issue_map); R: the rotation rated)."""
    R = nearest_rotation(R)
    if not getattr(t, "info", None):
        analyze(t, settings)
    prio = prio or part_weights(t, settings)
    pen, terms = hp_penalty(t, R, prio, with_xsec=with_xsec)
    ex = explain_rows(explain_terms(terms, prio))
    out = dict(penalty=float(pen), terms=terms, explain=ex, top=ex[0] if ex and ex[0]["contribution"] > 0 else None,
               xsec=bool(with_xsec and prio.get("xsec", 0.0) > 0), R=R.tolist())
    if issues or mask:
        im = issue_map(t, R, settings, prio)
        out["issues"] = [dict(key=d["key"], label=d["label"], rule=d["rule"], share=d["share"], faces=d["faces"])
                         for d in im["issues"]]
        if mask:
            out["mask"] = im["mask"]
    return out


# =========================================================================== process advice
def process_advice(templates, placed, settings, density=None):
    """build-level advice (print profile, cooling, density, environment). Print mode and cooling are ONE setting per
    job, so the goals of all parts interact here."""
    adv = []
    used = list({id(p.template): p.template for p in placed}.values())
    if not used:
        return adv
    material = str(_sget(settings, "material", "PA12")).upper()
    profile = str(_sget(settings, "print_profile", "balanced")).lower()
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
    # print profile (HP56 p14-16, p33-34)
    fast = bool(dense and material == "PA12" and not acc)
    if fast and thin:
        adv.append(f"CONFLICT print profile: Fast helps dense parts ({short(dense)}) - less time at high temperature - "
                   f"but thin walls ({short(thin)}) need Standard against porosity. Choose by the more critical parts "
                   f"or split the job. [HP56 p16, p33-34]")
    elif fast:
        adv.append(f"Print profile: Fast helps dense parts ({short(dense)}): it shortens the time they spend at high "
                   f"temperature; short bucket. [HP56 p16]")
    if dense and material == "PA12" and profile == "balanced":
        adv.append(f"Sinks on dense parts ({short(dense)}): the Balanced profile is more prone to them - enable 'Inner Lid "
                   f"depletion - Fusing Agent' (lateral), lower the build platform temperature, or use the Standard "
                   f"profile or PA12S. [HP56 p33]")
    tall = sorted({p.template.name for p in placed if p.R is not None
                   and tall_in_z(np.ptp(p.template.mesh.vertices @ np.asarray(p.R).T, axis=0))})
    if tall and profile == "balanced":
        adv.append(f"Balanced profile: parts taller in Z than {TALL_MM:g} mm (knapsack default) and than their XY size "
                   f"({short(tall)}) belong in the centre; Standard reduces lateral warpage. [HP56 p14-15]")
    if thin and material in ("PA12", "PA12W") and not fast:
        adv.append(f"Porosity on thin walls ({short(thin)}): keep RH well above 50 %, small features in the centre, "
                   f"Standard profile for PA12, recoater delay in Balanced. [HP56 p33-34]")
    # density (K5): occupied share of the box up to the highest part (HPSS)
    if density is not None:
        lo, hi = (0.08, 0.10) if (dense or mech) else (0.08, 0.12)
        d = float(density)
        src = "HP56 p5, p16, p19"
        if d > 0.20 and dense:
            adv.append(f"Packing density {100 * d:.1f} % - above 20 % is strongly discouraged for dense parts. [HP56 p16]")
        elif d < lo:
            adv.append(f"Packing density {100 * d:.1f} % is below the target {100 * lo:.0f}-{100 * hi:.0f} %: add parts or use a shorter bucket. [{src}]")
        elif d > hi:
            adv.append(f"Packing density {100 * d:.1f} % is above the target {100 * lo:.0f}-{100 * hi:.0f} %. [{src}]")
        else:
            adv.append(f"Packing density {100 * d:.1f} % is within the target {100 * lo:.0f}-{100 * hi:.0f} %. [{src}]")
        band = _sget(settings, "spread_density", None)
        if band and len(band) == 2:                          # SPREAD: the owner's target for roomy builds
            a, b = float(band[0]), float(band[1])
            where = "below" if d < a - 1e-9 else "above" if d > b + 1e-9 else "within"
            adv.append(f"Your spread target {100 * a:.0f}-{100 * b:.0f} % (a roomy build spreads its parts over the height "
                       f"towards it, weighed against the fused area per layer): {100 * d:.1f} % is {where} it. [USER 2026-12-03]")
    if dense:
        adv.append(f"Dense parts ({short(dense)}): >= {_sget(settings, 'dense_gap', 15.0):g} mm apart, centred, consider hollowing "
                   f"(2 mm walls, two 5 mm drain holes) or lattices. [HP56 p5, p15, p21]")
    if hollow:
        adv.append(f"Hollow enclosed parts ({short(hollow)}): perforate them (escape holes) against hot spots. [HP56 p35-36]")
    if look:
        adv.append(f"Look & feel ({short(look)}): visible faces down, no up-facing areas below 20-25 deg, small last area. [HP56 p7, p24]")
    if mech and acc:
        adv.append(f"Mechanical ({short(mech)}) and accurate parts ({short(acc)}) share one profile and cooling: check the trade-off or split. [HP56 p6]")
    if material == "TPU":
        adv.append("TPU (not covered by HP56): TPU material profile; avoid large horizontal cross-sections - they can "
                   "be porous and weak. [FAM-TPU, excerpt]")
    if material == "PA12FR":
        adv.append("PA12FR: avoid massive parts in the centre (yellowish hue). [HP56 p31]")
    if material == "TPU":
        adv.append("Environment: keep the room and powder conditions of the TPU material profile.")
    else:
        adv.append(f"Environment: 20-30 deg C, 50-70 % RH for {MATERIALS.get(material, material)}; "
                   f"fresh powder ratio as specified. [HP56 p4]")
    adv.append("Repeat jobs: keep the orientation and print configuration constant for repeatability. [HP56 p11]")
    return adv


def rulebook_json(settings=None):
    """everything the UI, the report and the visualisation need about the rules (JSON-safe)"""
    return dict(version=RULEBOOK_VERSION, sources=SOURCES, levels=LEVELS, rules=RULES, conflicts=CONFLICTS,
                undefined=UNDEFINED_TERMS, goals=GOAL_LABELS,
                weights={k: dict(zip(GOALS, w)) for k, w in TERM_WEIGHTS.items()}, term_rule=TERM_RULE,
                l1_weight=L1_WEIGHT, holes_critical_x=HOLES_CRITICAL_X, face_roles=FACE_ROLES, grouping=GROUPING,
                materials=MATERIALS, profiles=PRINT_PROFILES, issues=ISSUES, issue_precedence=list(ISSUE_PRECEDENCE))
