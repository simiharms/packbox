"""the automatic QM measurement plan (SPEC 12, v0.2): per order item the customer's critical dimensions plus
dimensions the portal picks at random from the part's geometry (overall dimensions, hole diameters), each with its
nominal and tolerance. The operator measures them and types the values on the build page; an item passes QM only
when every planned dimension is measured (a value out of tolerance needs a note); the plan is part of the report.

The random pick is reproducible (seeded by the order number and item) so the plan never changes once made, but an
operator cannot know in advance which dimensions will be asked."""
from __future__ import annotations

import random

from . import catalog
from .models import Measurement, now

OVERALL = ("overall length (longest side)", "overall width (middle side)", "overall thickness / height (shortest side)")


def tolerance(db, nominal):
    q = catalog.get(db, "qm")
    return round(max(float(q["tol_abs_mm"]), float(q["tol_rel"]) * float(nominal)), 3)


def candidates(item):
    a = item.analysis or {}
    out = []
    for k, d in enumerate((a.get("dims") or [])[:3]):
        if d and d > 1:
            out.append(dict(feature=f"{OVERALL[k]}", nominal=round(float(d), 2),
                            how="caliper across the part's extreme faces (bounding box of the part)"))
    seen = set()
    for h in a.get("hole_list") or []:
        key = round(float(h["d"]), 1)
        if key in seen or key < 1:
            continue
        seen.add(key)
        ax = h.get("axis") or [0, 0, 1]
        out.append(dict(feature=f"hole Ø{key:g} mm (depth {h.get('depth', 0):g} mm)", nominal=key,
                        how="pin gauge or inside caliper; axis ({:.2f}, {:.2f}, {:.2f}) in the part's file".format(*ax)))
    return out


def make_plan(db, item):
    """the plan of an item (made once)"""
    if item.plan:
        return item.plan
    q = catalog.get(db, "qm")
    rnd = random.Random(f"{item.order.number}/{item.pos}/{item.id}")
    rows = []
    for d in item.critical_dims or []:
        rows.append(Measurement(order_item_id=item.id, source="customer", feature=d["text"], nominal=d["nominal"],
                                tol=d["tol"] or tolerance(db, d["nominal"]), how="the customer's critical dimension",
                                copy_no=1))
    cand = candidates(item)
    rnd.shuffle(cand)
    n = int(q.get("random_dims", 3))
    for c in cand[:n]:
        rows.append(Measurement(order_item_id=item.id, source="random", feature=c["feature"], nominal=c["nominal"],
                                tol=tolerance(db, c["nominal"]), how=c["how"],
                                copy_no=rnd.randint(1, max(1, item.qty))))
    for r in rows:
        db.add(r)
    db.flush()
    db.refresh(item)
    return item.plan


def record(db, m, value, user):
    m.value = None if value is None else round(float(value), 4)
    m.measured_by, m.measured_at = (user.id, now()) if value is not None else (None, None)


def open_rows(item):
    return [m for m in item.plan if m.value is None]


def failed_rows(item):
    return [m for m in item.plan if m.ok is False]
