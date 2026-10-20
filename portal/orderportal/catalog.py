"""configurable catalogue: prices, materials and finishes, packing and duration settings (stored in the Setting table,
edited in the backend). Every default here is a PLACEHOLDER or a shop default named in SPEC section 13."""
from __future__ import annotations

import copy
import math

from .models import Setting

MATERIALS = {
    "PA12": dict(name="PA12", long="HP 3D High Reusability PA 12", knapsack="PA12",
                 blurb="Strong, stiff, grey nylon; the standard MJF material. Fine detail, good chemical resistance."),
    "TPU": dict(name="TPU", long="BASF Ultrasint TPU01 (flexible)", knapsack="TPU",
                blurb="Flexible, rubber-like (about 88A). Dampers, seals, grips, lattices. Not covered by HP's PA12 "
                      "guide; rules from Forward AM's TPU01 overview (excerpt)."),
}
FINISHES = {
    "dyeing": dict(name="Dyeing (black)", blurb="The grey MJF part is dyed through its surface layer; deep black."),
    "vapor_smoothing": dict(name="Vapor smoothing", blurb="A solvent vapour melts the surface skin: smooth, sealed, "
                                                         "washable, slightly glossy."),
}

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
        "box": [380.0, 284.0, 380.0],
        "fill_target": 0.08,              # propose a build when the queued part volume reaches 8 % of the box volume
        "candidate_cap": 0.14,            # at most this share of the box volume is handed to the packer at once
        "due_margin_days": 1.0,           # propose when the earliest due date is this close (after downstream time)
        "standard_lead_workdays": 10,
        "print_profile": "balanced",
        "gap_mm": 5.0,
        "run_time": "normal",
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
