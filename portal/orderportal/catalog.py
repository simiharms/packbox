"""configurable catalogue: prices, materials and finishes, packing and duration settings (stored in the Setting table,
edited in the backend). Every default here is a PLACEHOLDER or a shop default named in SPEC section 13."""
from __future__ import annotations

import copy
import math

from .models import Setting

MATERIALS = {
    "PA12": dict(name="PA12", long="HP 3D High Reusability PA 12", knapsack="PA12", plain="stiff and strong - most parts",
                 blurb="Strong, stiff, grey nylon; the standard MJF material. Fine detail, good chemical resistance."),
    "TPU": dict(name="TPU", long="BASF Ultrasint TPU01 (flexible)", knapsack="TPU", plain="flexible, rubber-like",
                blurb="Flexible, rubber-like (about 88A). Dampers, seals, grips, lattices. Not covered by HP's PA12 "
                      "guide; rules from Forward AM's TPU01 overview (excerpt)."),
}
FINISHES = {
    "dyeing": dict(name="Dyeing (black)", plain="deep black instead of grey", blurb="The grey MJF part is dyed through its surface layer; deep black."),
    "vapor_smoothing": dict(name="Vapor smoothing", plain="smooth, sealed, washable", blurb="A solvent vapour melts the surface skin: smooth, sealed, "
                                                         "washable, slightly glossy."),
}

SIG = ("\n\n-- \nYour 3D print service (HP Multi Jet Fusion)\nThis email was sent automatically; answer on the "
       "order page: {url}\n")

DEFAULTS = {
    # SPEC 10: which finish goes with which material, with the reason shown to customers
    "finish_matrix": {
        "PA12": {
            "dyeing": {"ok": True, "note": "PA12 takes dark colours well; we dye black (the parts are grey)."},
            "vapor_smoothing": {"ok": True, "note": "Listed for HP 3D HR PA 12 in the HP-AMT post-processing "
                                                    "alliance (AMT PostPro; partner announcement, excerpt)."},
            "both": {"ok": True, "note": "Dyed first, then vapor smoothed (the smoothing keeps the colour)."},
        },
        "TPU": {
            "dyeing": {"ok": False, "note": "Not offered: our TPU processing station has no dye bath (shop "
                                            "decision; TPU can be dyed in principle)."},
            "vapor_smoothing": {"ok": True, "note": "Listed for BASF Ultrasint TPU01 in the HP-AMT post-processing "
                                                    "alliance (partner announcement, excerpt)."},
            "both": {"ok": False, "note": "Not offered, because dyeing TPU is not offered."},
        },
    },
    # PLACEHOLDER prices in CHF - replace before going live
    "prices": {
        "placeholder": True,
        "currency": "CHF",
        "order_fee": 15.0,
        "materials": {
            "PA12": {"per_cm3": 0.80, "per_cm3_box": 0.06, "min_per_part": 5.0},
            "TPU": {"per_cm3": 1.20, "per_cm3_box": 0.08, "min_per_part": 7.0},
        },
        "finishes": {
            "dyeing": {"per_part": 3.0, "per_cm2": 0.02},
            "vapor_smoothing": {"per_part": 6.0, "per_cm2": 0.04},
        },
        "quantity_discount": [[10, 0.10], [50, 0.20]],          # copies of one item >= n: discount
        "vat_rate": 0.081,                                      # TWINT (external) orders
        "vat_on_kostenstelle": False,                           # internal ETH orders: no VAT (decision)
    },
    "packing": {
        "box": [380.0, 284.0, 380.0],     # HP Jet Fusion 5600 build unit (mm)
        # a build is worth printing when its parts fill half the build height at 5 % packing density (the owner's
        # rule, v0.4): part volume >= worth_density x worth_height_share x build volume (1025 cm³ here); the meters
        # of Production, Plan print and knapsack show it, and knapsack's result is judged by it
        "worth_density": 0.05,
        "worth_height_share": 0.5,
        "full_density": 0.08,             # what a full build typically holds (HP: 8-12 %) - the workload estimate
        "deadline_days": 7,               # the due date of a new order: 7 days after it is placed (the owner's
                                          # deadline; a weekend moves it to the Monday); a later desired date wins
        "flag_days": 2,                   # an order is flagged 2 days before its due date: its build is worth
                                          # printing now, full or not (Production, Plan print, knapsack, the board)
    },
    "durations": {                        # PLACEHOLDER durations for the lead-time estimate
        "print_base_h": 2.0,
        "print_h_per_cm": 1.1,
        "cooling_factor": 1.0,            # cooling = factor x print time (natural cooling)
        "cooling_factor_warp": 1.5,       # +50 % for warpage-prone builds (HP56 p15)
        "post_processing_h": 8.0,
        "finish_extra_h": 4.0,
        "qm_h": 4.0,
        "default_height_mm": 250.0,
    },
    "kostenstelle": {
        "approval": "auto",               # auto: a Kostenstelle found in the registry is approved at once
                                          # group_admin: orders of a group with approval wait for its group admin
        "require_registry": True,         # the number must be in the imported ETH list (Admin > Kostenstellen)
        "notify_owner": True,             # the Kostenstelle's responsible person gets an information email
    },
    "pickup": {
        "location": "Print room, building XYZ, room E 12 (PLACEHOLDER - set the real place)",
        "hours": "Mon-Fri 09:00-12:00 and 13:30-17:00",
        "note": "Bring your order number. Parts are kept for 30 days.",
    },
    "qm": {
        "random_dims": 3,                  # dimensions the portal picks at random per item (besides the customer's)
        "tol_abs_mm": 0.3,                 # shop default tolerance: the larger of 0.3 mm and 0.3 % of the nominal
        "tol_rel": 0.003,                  # (PLACEHOLDER - set your measured process capability)
    },
    # automatic emails (Settings > Emails); placeholders: {name} {order} {url} {total} {payment} {cost_center}
    # {cost_center_name} {due} {estimate} {reason} {customer} {customer_email} {pickup_location} {pickup_hours}
    # {pickup_note} {message} {author}; planned / rescheduled also {job} {print_date} {ready_date} {old_date} {parts}
    "emails": {
        "placed": {"subject": "Order {order} received",
                   "body": "Hello {name},\n\nthank you - we received your order {order} ({items} item(s), {total}, "
                           "payment: {payment}). We check the files and confirm the order by email." + SIG},
        "accepted": {"subject": "Order {order} accepted",
                     "body": "Hello {name},\n\nyour order {order} is accepted ({payment}) and waits for the next "
                             "print job - we print as soon as a build is worth it (its parts fill half the build height at "
                             "5 % packing density). Expected ready for pickup around "
                             "{estimate} (due date {due}). We email you as soon as it is ready." + SIG},
        "planned": {"subject": "Order {order}: printing planned for {print_date}",
                    "body": "Hello {name},\n\nyour order {order} is planned for printing on {print_date} (print job "
                            "{job}). Expected ready for pickup around {ready_date}. We email you when it is ready."
                            + SIG},
        "rescheduled": {"subject": "Order {order}: printed in the next build ({print_date})",
                        "body": "Hello {name},\n\nthe build of {old_date} is full, so {parts} of your order {order} "
                                "will be printed in the next build on {print_date} (print job {job}). Expected ready "
                                "for pickup around {ready_date}. Sorry for the wait - we email you when the order is "
                                "ready." + SIG},
        "approval_needed": {"subject": "Approval needed: order {order}",
                            "body": "Hello {name},\n\n{customer} ({customer_email}) placed order {order} for {total} "
                                    "on Kostenstelle {cost_center}. Please approve or reject it: {approvals}" + SIG},
        "ks_owner": {"subject": "Information: order {order} on Kostenstelle {cost_center}",
                     "body": "Hello {name},\n\n{customer} ({customer_email}) placed print order {order} for {total} "
                             "on your Kostenstelle {cost_center} ({cost_center_name}). It is charged with the monthly "
                             "internal accounting. If this order is not authorised, reply to this email or call us "
                             "before {due}." + SIG},
        "rejected": {"subject": "Order {order} rejected",
                     "body": "Hello {name},\n\nwe are sorry - your order {order} was rejected: {reason}" + SIG},
        "cancelled": {"subject": "Order {order} cancelled",
                      "body": "Hello {name},\n\nyour order {order} was cancelled. {reason}" + SIG},
        "ready": {"subject": "Order {order} is ready for pickup",
                  "body": "Hello {name},\n\nyour order {order} passed the quality check and is ready for pickup.\n\n"
                          "Where: {pickup_location}\nWhen: {pickup_hours}\n{pickup_note}\n\nThe QM report is "
                          "attached and in your account." + SIG},
        "shipped": {"subject": "Order {order} picked up",
                    "body": "Hello {name},\n\nyour order {order} was picked up / handed over. Thank you!" + SIG},
        "message": {"subject": "New message about order {order}",
                    "body": "Hello {name},\n\n{author} wrote about your order {order}:\n\n{message}\n\nAnswer on "
                            "the order page: {url}" + SIG},
    },
    # the 3D tour of "Our workflow": camera position / target per step (mm, the site's coordinates); with an
    # uploaded model of the real site (Settings > Workflow model) set the views to its coordinates
    "workflow": {
        "room": {"w": 11600, "d": 6800},
        "overview": {"cam": [5800, -7600, 9800], "target": [5800, 3400, 0],
                     "text": "One HP Jet Fusion 5600 prints PA12 and TPU. Two build units serve PA12, one serves TPU, "
                             "and each material has its own processing station, so the powders never mix. Press "
                             "Play, or pick a step."},
        "steps": [
            {"short": "Upload", "title": "Upload and design check", "cam": [-1010, -3680, 4340], "target": [1200, 1000, 700],
             "part": [1200, 1000, 760], "text": "You upload STEP, STL or 3MF. knapsack measures the part and picks its "
                                                  "print orientation from HP's rule book; the Design check shows tips."},
            {"short": "Order", "title": "Quote, payment, acceptance", "cam": [3540, -3160, 3690], "target": [1200, 1000, 700],
             "part": [1100, 850, 1200], "text": "You order with TWINT or your ETH Kostenstelle (checked against ETH's "
                                                  "list). We check the files and you get the acceptance by email."},
            {"short": "Pack", "title": "Waiting and packing", "cam": [-1110, -3830, 4590], "target": [1100, 850, 950],
             "part": [1100, 850, 1200], "text": "Accepted parts wait with the other parts of their material. When a build "
                                                  "is worth it - its parts fill half the build height at 5 % packing "
                                                  "density - or a due date comes close, an operator packs them with "
                                                  "knapsack or netfabb: every part at least 5 mm apart, traceable by its "
                                                  "order number."},
            {"short": "Plan", "title": "The print job", "cam": [2390, -3380, 4540], "target": [4600, 1300, 900],
             "part": [4300, 1300, 700], "text": "The packed build becomes a print job with a print date - shown as the "
                                                  "countdown in the menu. Parts that do not fit go into the next job, and "
                                                  "you get an email with the new date."},
            {"short": "Print", "title": "Printing", "cam": [2090, -3380, 4840], "target": [4300, 1300, 1200],
             "part": [4300, 1300, 700], "text": "The build unit is filled and printed layer by layer (80 µm): the "
                                                  "carriage sweeps across, fusing the parts."},
            {"short": "Cool", "title": "Cooling", "cam": [700, 1500, 3300], "target": [4600, 4000, 500],
             "part": [3500, 4200, 600], "text": "The build unit rolls into the cooling bay; the parts cool slowly in the "
                                                  "powder - longer for flat and long parts, against warpage."},
            {"short": "Finish", "title": "Unpacking and post-processing", "cam": [6390, -2480, 4540], "target": [8600, 2200, 900],
             "part": [8200, 1200, 1720], "text": "At the station of the material the parts are unpacked, bead blasted and "
                                                   "finished - dyed (PA12) or vapor smoothed if ordered."},
            {"short": "QM", "title": "Quality check", "cam": [6090, 920, 4440], "target": [8300, 5600, 800],
             "part": [8300, 5600, 830], "text": "We check every part and measure your critical dimensions plus a few "
                                                  "picked at random; everything goes into your QM report."},
            {"short": "Pickup", "title": "Ready for pickup", "cam": [8490, 620, 4640], "target": [10700, 5300, 1000],
             "part": [10700, 5300, 1080], "text": "You get an email with the QM report and the pickup place; collect the "
                                                   "parts here."},
        ],
    },
    "room": {"printers": 1, "build_units": {"PA12": 2, "TPU": 1}, "stations": {"PA12": 1, "TPU": 1}},
}


def get(db, key):
    row = db.get(Setting, key)
    base = copy.deepcopy(DEFAULTS.get(key))
    if row is None:
        return base
    if isinstance(base, dict) and isinstance(row.value, dict):
        return _merge(base, row.value)
    return row.value


def _merge(a, b):
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(a[k], v) if isinstance(a.get(k), dict) and isinstance(v, dict) else v
    return out


def put(db, key, value):
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value


def finish_combo(finishes):
    f = sorted(set(finishes or []))
    if not f:
        return None
    return "both" if len(f) == 2 else f[0]


def finish_allowed(db, material, finishes, matrix=None):
    """(ok, note) of a material / finish combination"""
    m = matrix or get(db, "finish_matrix")
    if material not in MATERIALS:
        return False, "unknown material"
    for f in finishes or []:
        if f not in FINISHES:
            return False, f"unknown finish {f}"
    combo = finish_combo(finishes)
    if combo is None:
        return True, ""
    d = (m.get(material) or {}).get(combo) or {"ok": False, "note": "not offered"}
    return bool(d.get("ok")), str(d.get("note", ""))


def round5(x):
    """Swiss rounding to 5 Rappen"""
    return math.floor(x * 20 + 0.5 + 1e-9) / 20


def price_item(prices, material, finishes, qty, volume_cm3, box_cm3, area_cm2):
    """(unit price, line total, detail lines) of one item - the placeholder price logic of SPEC 4"""
    pm = prices["materials"][material]
    unit = max(pm["min_per_part"], pm["per_cm3"] * volume_cm3 + pm["per_cm3_box"] * box_cm3)
    lines = [f"{material}: {volume_cm3:.1f} cm³ × {pm['per_cm3']:.2f} + bounding box {box_cm3:.0f} cm³ × "
             f"{pm['per_cm3_box']:.2f} (min {pm['min_per_part']:.2f})"]
    for f in finishes or []:
        pf = prices["finishes"][f]
        add = pf["per_part"] + pf["per_cm2"] * area_cm2
        unit += add
        lines.append(f"{FINISHES[f]['name']}: {pf['per_part']:.2f} + {area_cm2:.0f} cm² × {pf['per_cm2']:.2f}")
    disc = 0.0
    for n, d in sorted(prices.get("quantity_discount") or []):
        if qty >= n:
            disc = d
    if disc:
        lines.append(f"quantity discount {100 * disc:.0f} % from {qty} copies")
    unit = round5(unit * (1 - disc))
    return unit, round5(unit * qty), lines


# example parts for the prices shown before an upload (v0.5): name, x, y, z (mm), volume (cm³), surface (cm²)
EXAMPLES = [("a small bracket", 40, 30, 20, 8.0, 40.0), ("a housing", 120, 80, 40, 60.0, 420.0)]


def examples(db):
    """example prices from the current price settings (each part raw, one copy; the order fee comes once per order)"""
    prices = get(db, "prices")
    rows = [dict(name=name, dims=f"{x} × {y} × {z} mm", volume=vol,
                 price={m: price_item(prices, m, [], 1, vol, x * y * z / 1000.0, area)[0] for m in MATERIALS})
            for name, x, y, z, vol, area in EXAMPLES]
    return dict(rows=rows, fee=float(prices["order_fee"]), vat_rate=float(prices["vat_rate"]),
                currency=prices.get("currency", "CHF"), placeholder=bool(prices.get("placeholder", True)))


def quote(db, items, payment_method):
    """items: [dict(material, finishes, qty, volume_cm3, box_cm3, area_cm2, name)] -> totals dict"""
    prices = get(db, "prices")
    rows, net = [], 0.0
    for it in items:
        ok, note = finish_allowed(db, it["material"], it.get("finishes"))
        if not ok:
            raise ValueError(f"{it.get('name', 'part')}: {note}")
        unit, total, detail = price_item(prices, it["material"], it.get("finishes"), int(it["qty"]),
                                         float(it["volume_cm3"]), float(it["box_cm3"]), float(it["area_cm2"]))
        rows.append(dict(name=it.get("name", ""), qty=int(it["qty"]), unit=unit, total=total, detail=detail))
        net += total
    fee = float(prices["order_fee"]) if items else 0.0
    net = round5(net + fee)
    vat_rate = float(prices["vat_rate"]) if (payment_method != "kostenstelle" or prices.get("vat_on_kostenstelle")) else 0.0
    vat = round5(net * vat_rate)
    return dict(lines=rows, order_fee=fee, net=net, vat_rate=vat_rate, vat=vat, gross=round5(net + vat),
                currency=prices.get("currency", "CHF"), placeholder=bool(prices.get("placeholder", True)))
