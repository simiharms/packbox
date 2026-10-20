"""the monthly Kostenstelle CSV for ETH internal accounting (SPEC section 7). No ETH API is used: the CSV is handed
to accounting by hand. An order counts in the month it became ready (decision 13.4)."""
from __future__ import annotations

import csv
import io
from datetime import datetime

from sqlalchemy import select

from .models import Order, now

FINISH = {"dyeing": "dyed", "vapor_smoothing": "vapor smoothed"}
COLUMNS = ["order", "order_date", "completed", "kostenstelle", "group", "orderer", "orderer_email", "approved_by",
           "approved_at", "items", "net_chf", "previously_exported"]


def cell(v):
    """a CSV cell that a spreadsheet never runs as a formula (names and part names come from customers)"""
    v = str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def month_range(year, month):
    start = datetime(year, month, 1)
    end = datetime(year + (month == 12), month % 12 + 1, 1)
    return start, end


def orders_for(db, year, month):
    a, b = month_range(year, month)
    return db.scalars(select(Order).where(Order.payment_method == "kostenstelle", Order.payment_status == "approved",
                                          Order.ready_at >= a, Order.ready_at < b,
                                          Order.status.in_(("ready", "shipped"))).order_by(Order.ready_at)).all()


def export_csv(db, year, month, mark=True):
    rows = orders_for(db, year, month)
    buf = io.StringIO()
    buf.write("﻿")                                   # Excel (Swiss locale) reads UTF-8 with a BOM
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(COLUMNS)
    total = 0.0
    for o in rows:
        items = " | ".join(f"{it.qty}x {it.name} {it.material}" + (" " + "+".join(FINISH[f] for f in it.finishes)
                                                                    if it.finishes else "") for it in o.items)
        net = float(o.totals.get("net", 0.0))
        total += net
        w.writerow([cell(x) for x in [o.number, o.placed_at.strftime("%Y-%m-%d"), o.ready_at.strftime("%Y-%m-%d"), o.cost_center or "",
                    o.cost_center_name or (o.group.name if o.group else ""), o.user.name, o.user.email,
                    o.approver.name if o.approver else "", o.approved_at.strftime("%Y-%m-%d") if o.approved_at else "",
                    items, f"{net:.2f}", "yes" if o.accounting_exported_at else "no"]])
        if mark and o.accounting_exported_at is None:
            o.accounting_exported_at = now()
    w.writerow(["TOTAL", "", "", "", "", "", "", "", "", f"{len(rows)} orders", f"{total:.2f}", ""])
    return buf.getvalue(), len(rows), total
