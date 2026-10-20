"""the design suggestion maker (SPEC section 9): concrete design advice and the issues that could occur, per part,
material and finish, from knapsack's analysis.

Sources: HP56 (the HP Jet Fusion 5600 process guide, page numbers as in knapsack's rule book), HP17 / HPDG / FAM-TPU
(HP and HP-partner documents, read as excerpts - marked so), the HP-AMT post-processing alliance (vapor smoothing).
Numbers no HP document gives are marked "shop default". No other handbook is cited or reconstructed."""
from __future__ import annotations

HP = "HP"
PARTNER = "HP partner document (excerpt)"
SHOP = "shop default"
SMALL_HOLE_MM = 2.0          # shop default: holes below this may keep powder (HP56 p33 names ~2 mm for small features)
FINE_HOLE_SMOOTH_MM = 3.0    # shop default: vapor smoothing narrows holes below this noticeably
TALL_MM = 100.0              # knapsack's 'tall in Z' (PB default; HP56 p14-15 gives no number)


def S(severity, title, what, fix, rule="", source="", basis=HP):
    return dict(severity=severity, title=title, what=what, fix=fix, rule=rule, source=source, basis=basis)


def for_part(d, box):
    g = []
    cls = set(d.get("classes") or [])
    dims = d.get("dims") or [0, 0, 0]
    # ---- blocking findings (the automatic check fails, an operator looks at the part)
    if not d.get("fits"):
        g.append(S("block", "Larger than the build volume",
                   f"The part measures {dims[0]:.0f} × {dims[1]:.0f} × {dims[2]:.0f} mm; the usable volume of the "
                   f"HP Jet Fusion 5600 is about {box[0] - 20:.0f} × {box[1] - 20:.0f} × {box[2] - 15:.0f} mm "
                   "with the clearances to the walls.",
                   "Split the part into pieces that are joined after printing (glue, screws, snap fits), or scale it.",
                   "C-BOX", "HP56 p39 (10-15 mm from the walls); floor / top clearance: knapsack defaults"))
    if d.get("volume_cm3") in (None, 0) or d.get("volume_estimated"):
        g.append(S("block", "The mesh is not closed",
                   "The part has no closed volume: the price uses an estimate"
                   + ("" if d.get("volume_cm3") else " (none was possible)")
                   + " and an operator checks the file by hand before it is printed.",
                   "Export a closed (watertight) mesh or a STEP solid from your CAD system.",
                   "", "knapsack analysis", SHOP))
    # ---- geometry classes of knapsack's rule book
    if d.get("thin_share", 0) >= 0.05 or "thin_walls" in cls:
        g.append(S("warn", "Thin walls and fine features",
                   f"{100 * d.get('thin_share', 0):.0f} % of the surface belongs to walls or features thinner than "
                   "2 mm: they can show porosity and bubbles, and parts or areas thinner than 3 mm are fragile when "
                   "they are unpacked and cleaned.",
                   "Thicken load-bearing walls to at least 2 mm (better 3 mm); give fine pins and ribs a fillet at the "
                   "root; keep fine features on the side that can face down.",
                   "O-THINWALL, O-SMALL, B-CAGE", "HP56 p32-34 (porosity, bubbles: features of ~2 mm or less), HP56 p37 "
                   "(thinner than 3 mm: fragile)"))
    small = [h for h in d.get("hole_list") or [] if h["d"] < SMALL_HOLE_MM]
    if small:
        g.append(S("warn", "Small holes",
                   f"{len(small)} hole(s) below {SMALL_HOLE_MM:g} mm (smallest {small[0]['d']:.1f} mm): powder can stay "
                   "in them and they come out undersized; long thin holes are hard to clean.",
                   f"Make functional holes at least {SMALL_HOLE_MM:g} mm and drill / ream them to size after printing; "
                   "make deep small holes through-holes so they can be blasted from both sides.",
                   "O-HOLES", "HP56 p33 (small features ~2 mm); the 2 mm hole limit is a shop default", SHOP))
    if d.get("holes", 0) and not small:
        g.append(S("info", "Holes and pins",
                   "Holes and pins are most accurate and round when their axis is vertical in the build; in other "
                   "directions they can come out slightly oval and faceted.",
                   "Tick 'holes / threads critical' when a bore must be precise: we then keep its axis vertical. Leave "
                   "about 0.2-0.3 mm machining allowance on precision fits (shop default).",
                   "O-HOLES, U-HOLES", "HP56 p11 Fig 7, HP56 p16"))
    if "plate" in cls or "flat_panel" in cls:
        g.append(S("warn", "Flat panel: warpage",
                   "Flat and thin parts (more than 10 : 1) tend to warp while they cool; large flat areas facing up "
                   "can show capillarity (sink marks).",
                   "Keep the wall thickness even; add ribs on one side (we print them facing down); break very large "
                   "flat areas with a slight curvature or a pattern; avoid thick and thin sections next to each other.",
                   "O-WARP, O-RIBS, O-CAPIL", "HP56 p11 (aspect > 10 : 1), HP56 p14 Fig 11 (ribs face down), HP56 p28"))
    if "long_thin" in cls:
        g.append(S("warn", "Long and thin: warpage and bending",
                   "Parts more than 10 : 1 long may bow while cooling; they get extra cooling time.",
                   "Stiffen the section (a T or U profile instead of a flat bar), avoid abrupt changes of the cross "
                   "section, or split very long parts.",
                   "O-LONG", "HP56 p13 (aspect > 10 : 1), HP56 p18 accuracy flowchart"))
    if "dense" in cls:
        g.append(S("warn", "Massive part: sinks and elephant skin",
                   f"Most of the material lies in walls thicker than 10 mm (thickest {d.get('thick_max_mm') or 0:.0f} mm): "
                   "massive parts can show sinks, bubbles and a rough 'elephant skin' and take long to cool.",
                   "Hollow the part with about 2 mm walls and two escape holes of at least 5 mm for the powder, or "
                   "replace solid sections with ribs or a lattice.",
                   "O-DENSE, C-DENSEGAP", "HP56 p5, p15, p21 (hollowing: 2 mm walls, two 5 mm drain holes), p33"))
    if d.get("cavities", 0):
        g.append(S("warn", "Enclosed cavity: trapped powder and hot spots",
                   f"The part encloses {d.get('cavities')} closed cavit{'y' if d.get('cavities') == 1 else 'ies'}: the "
                   "unfused powder stays inside (extra weight) and the hollow body can get hot spots.",
                   "Add escape holes (at least two, about 5 mm or larger) so the powder can be blasted out; if the "
                   "cavity must stay closed, tell us - the part is then heavier than the quote assumes.",
                   "O-HOLLOW", "HP56 p11 (powder in small cavities), HP56 p21, HP56 p35-36 (perforate hollow parts)"))
    if "ribbed" in cls and "plate" not in cls:
        g.append(S("info", "Ribs",
                   "Ribs on a large flat area are printed facing down so they cool before the thick plane.",
                   "Keep ribs at least 2 mm thick with fillets at the root; ribs thinner than 2 mm can show porosity.",
                   "O-RIBS", "HP56 p14 Fig 11, HP56 p33"))
    for mat, md in (d.get("materials") or {}).items():
        if md.get("height_mm", 0) > TALL_MM and md["height_mm"] > max((md.get("extent_mm") or [0, 0])[:2]):
            g.append(S("info", "Tall in the build",
                       f"In its best orientation the part stands {md['height_mm']:.0f} mm tall. Tall parts are placed "
                       "in the centre of the build; they can show lateral warpage.",
                       "A wide, stable base and an even wall thickness help; avoid a heavy section on a narrow stem.",
                       "P-CENTER, O-BLEED", "HP56 p14-15, HP56 p26 Fig 23; 100 mm is a knapsack default"))
            break
    if dims and dims[0] > 200:
        g.append(S("info", "Big part",
                   f"The part is {dims[0]:.0f} mm long. Big parts need more cooling time and space in the build.",
                   "If it can be split, smaller pieces print faster and more accurately.",
                   "O-LONG", "HP17 (200 mm threshold, excerpt)", PARTNER))
    g.append(S("info", "Text and logos",
               "Text cannot be detected automatically. Raised (embossed) text is printed facing down, recessed "
               "(debossed) text facing up for the cleanest letters.",
               "Make letters at least 1 mm high / deep and strokes at least 0.5 mm wide (shop default); tell us "
               "in the comment which face carries text.",
               "U-FACE", "HP56 p7-8 Fig 4; letter sizes: shop default", SHOP))
    # ---- per material: what the rule-book orientation leaves
    per_mat = {}
    for mat, md in (d.get("materials") or {}).items():
        L = []
        if md.get("error"):
            L.append(S("warn", "Orientation not analysed", md["error"], "We check the part by hand.", "", "", SHOP))
            per_mat[mat] = L
            continue
        for i in md.get("issues") or []:
            if i["share"] < 0.01:
                continue
            sev = "warn" if i["share"] >= 0.05 else "info"
            L.append(S(sev, i["label"], f"{100 * i['share']:.0f} % of the surface in the print orientation: {i['what']}.",
                       DESIGN_FIX.get(i["key"], i["fix"]), i["rule"], ISSUE_SOURCE.get(i["key"], "")))
        if mat == "TPU":
            if "plate" in cls or "flat_panel" in cls or any(t["term"] == "matsurf" and t["contribution"] > 0.05
                                                              for t in md.get("terms") or []):
                L.append(S("warn", "TPU: large horizontal cross-sections",
                           "Large horizontal cross-sections in TPU can be porous and weak.",
                           "Avoid large flat areas, or accept that we tilt the part.",
                           "O-MATSURF", "FAM-TPU (Forward AM, Ultrasint TPU01 overview, excerpt)", PARTNER))
            L.append(S("info", "TPU: flexible material",
                       "TPU parts are flexible (Shore about 88A); thin sections bend easily and dimensions are less "
                       "stable than PA12.",
                       "Design walls of at least 1.5-2 mm for TPU and avoid tight press fits (shop default).",
                       "", "shop default", SHOP))
        per_mat[mat] = L
    # ---- per finish (shop defaults: HP gives no post-processing numbers)
    fin = {
        "dyeing": [S("info", "Dyeing",
                     "The dye colours the surface layer only: machining after dyeing, deep scratches or chipped edges "
                     "show the grey core. Very fine features can look lighter.",
                     "Machine and drill before dyeing (tell us in the comment); avoid sharp edges where wear shows.",
                     "", "shop default (process note)", SHOP)],
        "vapor_smoothing": [S("info", "Vapor smoothing",
                              "Smoothing melts the surface skin: sharp edges and fine text become rounded, small holes "
                              f"(below about {FINE_HOLE_SMOOTH_MM:g} mm) get narrower, dimensions change by a few "
                              "hundredths of a mm; the surface becomes sealed.",
                              "Leave fine text at least 1 mm deep, keep precision holes larger or ream them after "
                              "smoothing; enclosed cavities need escape holes.",
                              "", "HP-AMT post-processing alliance (PA12, TPU01; excerpt); numbers: shop default",
                              SHOP)],
    }
    small_smooth = [h for h in d.get("hole_list") or [] if h["d"] < FINE_HOLE_SMOOTH_MM]
    if small_smooth:
        fin["vapor_smoothing"].append(S("warn", "Small holes and smoothing",
                                        f"{len(small_smooth)} hole(s) below {FINE_HOLE_SMOOTH_MM:g} mm will narrow.",
                                        "Enlarge them or ream them to size after smoothing.", "",
                                        "shop default", SHOP))
    if d.get("thin_share", 0) >= 0.05:
        fin["dyeing"].append(S("info", "Thin walls and dyeing",
                               "Very thin walls can be dyed through and lose a little strength in the bath.",
                               "Keep walls at least 1 mm where strength matters.", "", "shop default", SHOP))
    return dict(general=g, material=per_mat, finish=fin)


DESIGN_FIX = {
    "stair": "Avoid shallow slopes: surfaces tilted less than about 20-25° from horizontal show layer steps. Make them "
             "steeper, exactly flat, or put them on the side that faces down.",
    "capil": "Avoid large flat top areas; a slight angle or a texture hides capillarity marks, and a part that starts "
             "and ends with small areas prints cleaner.",
    "bleed": "Avoid large flat overhangs above the base; chamfer them or move the bulk of the part to the bottom.",
    "thinwall": "Thicken thin walls above 2 mm, or let them lean more than 15° from vertical.",
    "smallup": "Put fine details on a face that can point down, or make them sturdier than 2 mm.",
    "hole": "Holes that must be round: tick 'holes / threads critical' so we keep their axis vertical, or allow "
            "reaming after printing.",
    "face": "Check the face roles.",
    "tiger": "Turn large planes away from the front / back (only PA12S / PA12W).",
}
ISSUE_SOURCE = {"stair": "HP56 p7, p24", "capil": "HP56 p28, p28-29 Fig 27", "bleed": "HP56 p26 Fig 23",
                "thinwall": "HP56 p32-34", "smallup": "HP56 p7, p11, p33", "hole": "HP56 p11 Fig 7, p16",
                "face": "HP56 p7, p24", "tiger": "HP56 p31"}


def counts(sug, material=None, finishes=()):
    """how many warnings / blocking findings apply to a part with this material and these finishes"""
    rows = list(sug.get("general") or [])
    if material:
        rows += (sug.get("material") or {}).get(material) or []
    for f in finishes or ():
        rows += (sug.get("finish") or {}).get(f) or []
    return dict(block=sum(r["severity"] == "block" for r in rows), warn=sum(r["severity"] == "warn" for r in rows),
                info=sum(r["severity"] == "info" for r in rows))
