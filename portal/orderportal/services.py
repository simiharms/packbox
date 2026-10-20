"""the order life cycle (SPEC section 6): placing, check, approval, payment, queueing, state roll-up from the builds,
QM, shipping - with the audit log and the customer emails."""
from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta

from sqlalchemy import func, select

from . import catalog
from .models import (STATE_LABELS, AuditLog, Build, BuildCopy, Group, Job, Membership, Order, OrderItem, Upload,
                     User, now, ORDER_STATES, BUILD_TO_ORDER)

log = logging.getLogger("portal.services")


class Refused(Exception):
    """a request the rules do not allow (shown to the user)"""


def audit(db, user, action, target="", ip="", **detail):
    db.add(AuditLog(user_id=getattr(user, "id", user), action=action, target=target, detail=detail, ip=ip or ""))


def enqueue(db, kind, ref="", delay_s=0, **payload):
    """a worker job (unless an equal one is already waiting)"""
    dup = db.scalar(select(Job).where(Job.kind == kind, Job.ref == str(ref), Job.status == "queued"))
    if dup is not None:
        return dup
    j = Job(kind=kind, ref=str(ref), payload=payload, run_after=now() + timedelta(seconds=delay_s))
    db.add(j)
    return j


def add_workdays(d: datetime, n: int) -> datetime:
    k = 0
    while k < n:
        d += timedelta(days=1)
        if d.weekday() < 5:
            k += 1
    return d


def invite_code():
    return secrets.token_hex(4).upper()


def next_number(db, prefix, model, col):
    year = now().year
    n = db.scalar(select(func.count()).select_from(model).where(col.like(f"{prefix}-{year}-%"))) or 0
    return f"{prefix}-{year}-{n + 1:05d}"


# ------------------------------------------------------------------ placing an order
def item_figures(upload, part_index):
    parts = upload.parts or []
    if not 0 <= part_index < len(parts):
        raise Refused("unknown part")
    p = parts[part_index]
    return dict(volume_cm3=float(p.get("volume_cm3") or 0.0), box_cm3=float(p.get("box_cm3") or 0.0),
                area_cm2=float(p.get("area_cm2") or 0.0), name=p.get("name") or upload.original_name, part=p)


def quote_lines(db, user, lines, payment_method):
    """lines: [dict(upload_id, part_index, material, finishes, qty)] -> (quote, figures per line)"""
    items, figs = [], []
    for ln in lines:
        up = db.get(Upload, int(ln["upload_id"]))
        if up is None or up.user_id != user.id or up.order_id is not None:
            raise Refused("unknown upload")
        if up.status != "ready":
            raise Refused(f"{up.original_name} is not analysed yet")
        f = item_figures(up, int(ln.get("part_index", 0)))
        qty = int(ln.get("qty", 1))
        if not 1 <= qty <= 1000:
            raise Refused("the quantity must be between 1 and 1000")
        if ln.get("material") not in catalog.MATERIALS:
            raise Refused("choose PA12 or TPU")
        fin = sorted(set(ln.get("finishes") or []))
        items.append(dict(f, material=ln["material"], finishes=fin, qty=qty))
        figs.append((up, f))
    try:
        q = catalog.quote(db, items, payment_method)
    except ValueError as ex:
        raise Refused(str(ex))
    return q, figs, items


def place_order(db, user, lines, desired_date=None, comment="", ip=""):
    if not user.email_verified_at:
        raise Refused("Please confirm your email address first.")
    g = user.group
    if g is None:
        raise Refused("Your account is not in a group yet. Enter your group's invite code on your account page, "
                      "or ask us to add you.")
    if not g.active:
        raise Refused("Your group is deactivated; please contact us.")
    if not lines:
        raise Refused("The order has no parts.")
    pm = g.payment_method
    q, figs, items = quote_lines(db, user, lines, pm)
    pk = catalog.get(db, "packing")
    placed = now()
    due = add_workdays(placed, int(pk["standard_lead_workdays"]))
    if desired_date and desired_date > due:
        due = desired_date
    o = Order(number=next_number(db, "P", Order, Order.number), user_id=user.id, group_id=g.id, status="received",
              payment_method=pm, payment_status="pending" if pm == "twint" else "awaiting_approval",
              cost_center=g.cost_center if pm == "kostenstelle" else None, due_date=due, desired_date=desired_date,
              comment=(comment or "")[:4000], totals=q, placed_at=placed)
    db.add(o)
    db.flush()
    for k, ((up, f), it, row) in enumerate(zip(figs, items, q["lines"]), 1):
        ln = lines[k - 1]
        db.add(OrderItem(order_id=o.id, upload_id=up.id, part_index=int(ln.get("part_index", 0)), pos=k,
                         name=f["name"][:200], material=it["material"], finishes=it["finishes"], qty=it["qty"],
                         goal=ln.get("goal") if ln.get("goal") in ("balanced", "look", "accuracy", "mechanical")
                         else "balanced", holes_critical=bool(ln.get("holes_critical")),
                         grouped=bool(ln.get("grouped")), volume_cm3=f["volume_cm3"], unit_price=row["unit"],
                         line_total=row["total"], analysis=f["part"], status="received"))
    for up, _ in figs:
        up.order_id = o.id
    db.flush()
    db.refresh(o)
    audit(db, user, "order.placed", o.number, ip, total=q["gross"], payment=pm)
    notify(db, "placed", o)
    if pm == "kostenstelle":
        if not g.approval_required or user.is_group_admin:
            approve(db, o, user, auto=True)
        else:
            for m in g.members:
                if m.is_group_admin and m.user.active:
                    notify(db, "approval_needed", o, to=m.user)
    auto_check(db, o)
    return o


def blocking(item):
    return [s["title"] for s in ((item.analysis or {}).get("suggestions") or {}).get("general") or []
            if s["severity"] == "block"]


def auto_check(db, o):
    """the automatic check: every part passed the analysis without a blocking finding (SPEC 13.2)"""
    if o.status != "received":
        return False
    probs = {it.pos: blocking(it) for it in o.items}
    if any(probs.values()):
        o.check_notes = "Needs a manual check: " + "; ".join(f"item {k}: {', '.join(v)}" for k, v in probs.items() if v)
        return False
    o.status, o.checked_at = "checked", now()
    o.check_notes = "Automatic check passed (no blocking finding in the analysis)."
    for it in o.items:
        it.status = "checked"
    audit(db, None, "order.checked", o.number, auto=True)
    maybe_queue(db, o)
    return True


def manual_check(db, o, staff, ok, note="", ip=""):
    if o.status != "received":
        raise Refused("only received orders are checked")
    if ok:
        o.status, o.checked_at = "checked", now()
        o.check_notes = (o.check_notes + "\n" if o.check_notes else "") + f"Checked by {staff.name}. {note}".strip()
        for it in o.items:
            it.status = "checked"
        audit(db, staff, "order.checked", o.number, ip, note=note)
        maybe_queue(db, o)
    else:
        reject(db, o, staff, note or "The parts cannot be printed as uploaded.", ip)


def reject(db, o, by, reason, ip=""):
    o.status, o.rejected_reason = "rejected", reason[:2000]
    for it in o.items:
        it.status = "rejected"
    audit(db, by, "order.rejected", o.number, ip, reason=reason)
    notify(db, "rejected", o)


def approve(db, o, by, auto=False, ip=""):
    if o.payment_method != "kostenstelle":
        raise Refused("not a Kostenstelle order")
    if o.payment_status not in ("awaiting_approval",):
        raise Refused("this order is not waiting for approval")
    if o.status in ("rejected", "cancelled"):
        raise Refused("this order is closed")
    o.payment_status, o.approved_by, o.approved_at = "approved", by.id, now()
    audit(db, by, "order.approved", o.number, ip, auto=auto, cost_center=o.cost_center)
    if not auto:
        notify(db, "approved", o)
    maybe_queue(db, o)


def reject_approval(db, o, by, reason, ip=""):
    if o.payment_status != "awaiting_approval":
        raise Refused("this order is not waiting for approval")
    o.payment_status = "rejected"
    reject(db, o, by, f"Not approved by the group: {reason}", ip)


def can_approve(user, o):
    return bool(user and user.is_group_admin and user.membership.group_id == o.group_id and user.active)


def mark_paid(db, o, payment, ip=""):
    if o.payment_status == "paid":
        return
    o.payment_status, o.paid_at = "paid", now()
    audit(db, None, "order.paid", o.number, ip, provider=payment.provider, ref=payment.provider_ref,
          amount=payment.amount_rappen)
    notify(db, "paid", o)
    maybe_queue(db, o)


def maybe_queue(db, o):
    if o.status == "checked" and o.payment_status in ("paid", "approved"):
        o.status = "queued"
        for it in o.items:
            it.status = "queued"
        audit(db, None, "order.queued", o.number)
        enqueue(db, "plan", ref="auto", delay_s=2)
        return True
    return False


def cancel(db, o, by, reason="", ip=""):
    if o.status not in ("received", "checked", "queued") or (not by.staff and o.status == "queued"):
        raise Refused("This order can no longer be cancelled here; please contact us.")
    if any(c.build.status not in ("failed", "cancelled") for it in o.items for c in it.copies):
        raise Refused("Parts of this order are already in a build.")
    o.status, o.cancelled_at = "cancelled", now()
    o.rejected_reason = reason[:2000]
    for it in o.items:
        it.status = "cancelled"
    audit(db, by, "order.cancelled", o.number, ip, reason=reason)
    notify(db, "cancelled", o)


# ------------------------------------------------------------------ state roll-up from the builds
RANK = {s: i for i, s in enumerate(ORDER_STATES)}


def item_state(it):
    """least advanced state of an item's copies (copies not yet in a build: queued)"""
    if it.status in ("rejected", "cancelled", "ready", "shipped"):
        return it.status
    if RANK.get(it.status, 0) < RANK["queued"]:
        return it.status
    states = []
    live = [c for c in it.copies if c.build.status not in ("failed", "cancelled") and (c.placed or c.build.status == "packing")]
    n_in = sum(1 for c in live if c.placed)
    for c in live:
        states.append(BUILD_TO_ORDER.get(c.build.status, "queued") if c.placed else "queued")
    if n_in < it.qty:
        states.append("queued")
    st = min(states, key=lambda s: RANK[s]) if states else "queued"
    return st


def roll_up(db, o):
    """recompute the order's state from its items (after a build changed state)"""
    if o.status in ("rejected", "cancelled", "ready", "shipped", "received", "checked"):
        return o.status
    old = o.status
    for it in o.items:
        it.status = item_state(it)
    st = min((it.status for it in o.items), key=lambda s: RANK.get(s, 0))
    o.status = st
    if st != old:
        audit(db, None, "order.state", o.number, old=old, new=st)
        if st == "packed" and RANK[old] < RANK["packed"]:
            notify(db, "packed", o)
    return st


def orders_of_build(db, b):
    ids = {c.item.order_id for c in b.copies}
    return [db.get(Order, i) for i in sorted(ids)]


BUILD_NEXT = {"review": "released", "released": "printing", "printing": "cooling", "cooling": "post_processing",
              "post_processing": "qm", "qm": "done"}


def set_build_status(db, b, new, by=None, ip=""):
    old = b.status
    if new == "cancelled":
        if old not in ("review", "released", "failed"):
            raise Refused("only builds in review or released can be cancelled")
    elif BUILD_NEXT.get(old) != new:
        raise Refused(f"a build in {old} cannot go to {new}")
    b.status = new
    if hasattr(b, f"{new}_at"):
        setattr(b, f"{new}_at", now())
    audit(db, by, "build.state", b.number, ip, old=old, new=new)
    db.flush()
    for o in orders_of_build(db, b):
        if new == "cancelled":
            for it in o.items:
                if RANK.get(it.status, 0) >= RANK["queued"]:
                    it.status = "queued"
            o.status = "queued" if o.status not in ("rejected", "cancelled") else o.status
        roll_up(db, o)
    if new == "cancelled":
        enqueue(db, "plan", ref="auto", delay_s=2)


def qm_item(db, it, ok, by, note="", ip=""):
    it.qm_status = "pass" if ok else "fail"
    if note:
        it.qm_notes = (it.qm_notes + "\n" if it.qm_notes else "") + note
    audit(db, by, "qm.item", it.order.number, ip, item=it.pos, ok=ok, note=note)


def finish_qm(db, o, by, ip=""):
    """QM passed for every item of the order -> ready, report job (made and emailed by the worker)"""
    if o.status != "qm":
        raise Refused("the order is not in the quality check (all its builds must be in QM or done)")
    bad = [it.pos for it in o.items if it.qm_status != "pass"]
    if bad:
        raise Refused("QM is not passed for item(s) " + ", ".join(map(str, bad)))
    o.status, o.ready_at = "ready", now()
    for it in o.items:
        it.status = "ready"
    audit(db, by, "order.ready", o.number, ip)
    enqueue(db, "report", ref=o.id, send=True)


def ship(db, o, by, note="", ip=""):
    if o.status != "ready":
        raise Refused("only ready orders can be shipped")
    o.status, o.shipped_at = "shipped", now()
    for it in o.items:
        it.status = "shipped"
    audit(db, by, "order.shipped", o.number, ip, note=note)
    notify(db, "shipped", o)


# ------------------------------------------------------------------ groups and members
def set_membership(db, user, group, is_admin=False):
    m = user.membership
    if group is None:
        if m is not None:
            db.delete(m)
        return None
    if m is None:
        m = Membership(user_id=user.id, group_id=group.id, is_group_admin=bool(is_admin))
        db.add(m)
    else:
        m.group_id, m.is_group_admin = group.id, bool(is_admin)
    db.flush()
    db.refresh(user)
    return m


def join_by_code(db, user, code):
    g = db.scalar(select(Group).where(Group.invite_code == (code or "").strip().upper()))
    if g is None or not g.active:
        raise Refused("This invite code is not valid.")
    if user.membership is not None:
        raise Refused("You are already in a group; ask us to move you.")
    set_membership(db, user, g, False)
    audit(db, user, "group.joined", g.name, code=True)
    return g


# ------------------------------------------------------------------ emails
def notify(db, event, o, to=None):
    """queue the customer email of an order event (sent by the worker)"""
    enqueue(db, "email", ref=f"{event}:{o.id}:{getattr(to, 'id', '')}:{secrets.token_hex(3)}", event=event,
            order_id=o.id, to_user=getattr(to, "id", None))


def email_text(db, cfg, event, o, to_user=None):
    """(to, subject, body, cc) of an order event"""
    u = to_user or o.user
    url = f"{cfg.base_url}/orders/{o.id}"
    total = f"{o.totals.get('currency', 'CHF')} {o.totals.get('gross', 0):.2f}"
    T = {
        "placed": (f"Order {o.number} received",
                   f"Thank you - we received your order {o.number} ({len(o.items)} item(s), {total}).\n"
                   + ("Your group admin approves it (Kostenstelle {}).".format(o.cost_center)
                      if o.payment_status == "awaiting_approval" else
                      "Please pay it with TWINT on the order page." if o.payment_method == "twint" else "")),
        "approval_needed": (f"Approval needed: order {o.number}",
                            f"{o.user.name} ({o.user.email}) placed order {o.number} for {total} on Kostenstelle "
                            f"{o.cost_center}. Please approve or reject it: {cfg.base_url}/approvals"),
        "approved": (f"Order {o.number} approved", f"Your order {o.number} was approved for Kostenstelle {o.cost_center}."),
        "paid": (f"Payment received for {o.number}", f"We received your TWINT payment of {total} for order {o.number}."),
        "rejected": (f"Order {o.number} rejected", f"Your order {o.number} was rejected: {o.rejected_reason}"),
        "cancelled": (f"Order {o.number} cancelled", f"Your order {o.number} was cancelled. {o.rejected_reason}"),
        "packed": (f"Order {o.number} is scheduled", f"Your parts of order {o.number} are packed into a build and "
                                                      f"wait for the printer. Due date: {o.due_date:%d.%m.%Y}."),
        "ready": (f"Order {o.number} is ready", f"Your order {o.number} passed the quality check and is ready. The "
                                                 f"QM report is attached and on the order page."),
        "shipped": (f"Order {o.number} shipped", f"Your order {o.number} was shipped / handed over."),
    }
    subj, body = T[event]
    body = f"Hello {u.name},\n\n{body}\n\nOrder page: {url}\n\n-- \nYour 3D print service (HP Multi Jet Fusion)\n"
    cc = []
    if event == "ready" and o.payment_method == "kostenstelle" and o.group:
        cc = [m.user.email for m in o.group.members if m.is_group_admin and m.user_id != o.user_id]
    return u.email, subj, body, cc


STATE_TEXT = STATE_LABELS
