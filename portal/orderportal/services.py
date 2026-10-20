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


def clean_orientation(o):
    """the customer's locked orientation of a line: {R, locked: true} or {} (not locked)"""
    if not isinstance(o, dict) or not o.get("locked"):
        return {}
    from .analysis import clean_rotation
    try:
        R = clean_rotation(o.get("R"))
    except ValueError as ex:
        raise Refused(f"Orientation: {ex}")
    return dict(R=[[round(float(x), 6) for x in r] for r in R], locked=True)


def clean_dims(dims):
    """the customer's critical dimensions of a part: [{text, nominal, tol}] (at most 10, numbers > 0)"""
    out = []
    for d in (dims or [])[:10]:
        try:
            nom, tol = float(d.get("nominal")), float(d.get("tol") or 0)
        except (TypeError, ValueError, AttributeError):
            raise Refused("A critical dimension needs a number (mm).")
        if not 0 < nom < 1000 or not 0 <= tol < 50:
            raise Refused("A critical dimension must be between 0 and 1000 mm, its tolerance below 50 mm.")
        out.append(dict(text=str(d.get("text") or "dimension")[:200], nominal=round(nom, 3), tol=round(tol, 3)))
    return out


def payment_choice(db, cfg, user, payment_method, cost_center):
    """(method, Kostenstelle row or None) of a new order - TWINT for everyone, Kostenstelle only when it is in the
    registry (or, without registry, the user's group's number)"""
    from . import costcenters
    g = user.group
    pm = payment_method or (g.payment_method if g else "twint")
    if pm not in ("twint", "kostenstelle"):
        raise Refused("Choose TWINT or Kostenstelle.")
    if pm == "twint":
        return pm, None
    pol = catalog.get(db, "kostenstelle")
    number = cost_center or (g.cost_center if g else "")
    if pol.get("require_registry", True):
        cc, why = costcenters.lookup(db, number)
        if cc is None:
            raise Refused(why)
        return pm, cc
    if not costcenters.norm(number):
        raise Refused("Please enter your Kostenstelle.")
    return pm, None


def place_order(db, user, lines, desired_date=None, comment="", ip="", payment_method=None, cost_center=None,
                cfg=None):
    from . import costcenters
    if not user.email_verified_at:
        raise Refused("Please confirm your email address first.")
    domains = cfg.allowed_email_domains if cfg is not None else ("*",)
    from .security import email_allowed
    if not user.staff and not email_allowed(user.email, domains):
        raise Refused("Orders are open to ETH addresses only (" + ", ".join("@" + d for d in domains) + ").")
    g = user.group
    if g is not None and not g.active:
        raise Refused("Your group is deactivated; please contact us.")
    if not lines:
        raise Refused("The order has no parts.")
    pm, cc = payment_choice(db, cfg, user, payment_method, cost_center)
    q, figs, items = quote_lines(db, user, lines, pm)
    dims = [clean_dims(ln.get("critical_dims")) for ln in lines]
    orients = [clean_orientation(ln.get("orientation")) for ln in lines]
    pk = catalog.get(db, "packing")
    placed = now()
    due = add_workdays(placed, int(pk["standard_lead_workdays"]))
    if desired_date and desired_date > due:
        due = desired_date
    number = cc.number if cc is not None else (costcenters.norm(cost_center or (g.cost_center if g else "")) or None)
    o = Order(number=next_number(db, "P", Order, Order.number), user_id=user.id, group_id=g.id if g else None,
              status="received", payment_method=pm,
              payment_status="pending" if pm == "twint" else "awaiting_approval",
              cost_center=number if pm == "kostenstelle" else None,
              cost_center_name=(cc.name if cc is not None else "")[:200], due_date=due, desired_date=desired_date,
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
                         line_total=row["total"], analysis=f["part"], status="received", critical_dims=dims[k - 1],
                         orientation=orients[k - 1]))
    for up, _ in figs:
        up.order_id = o.id
    db.flush()
    db.refresh(o)
    audit(db, user, "order.placed", o.number, ip, total=q["gross"], payment=pm, cost_center=o.cost_center)
    notify(db, "placed", o)
    if pm == "kostenstelle":
        pol = catalog.get(db, "kostenstelle")
        waits = pol.get("approval") == "group_admin" and g is not None and g.cost_center == o.cost_center \
            and g.approval_required and not user.is_group_admin
        if waits:
            for m in g.members:
                if m.is_group_admin and m.user.active:
                    notify(db, "approval_needed", o, to=m.user)
        else:
            approve(db, o, user, auto=True)
        if cc is not None and cc.owner_email and pol.get("notify_owner", True):
            enqueue(db, "email", ref=f"ks_owner:{o.id}", event="ks_owner", order_id=o.id, to_email=cc.owner_email,
                    to_name=cc.owner_name)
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
    maybe_queue(db, o)


def maybe_queue(db, o):
    if o.status == "checked" and o.payment_status in ("paid", "approved"):
        o.status = "queued"
        for it in o.items:
            it.status = "queued"
        audit(db, None, "order.queued", o.number)
        if o.accepted_at is None:
            o.accepted_at = now()
            notify(db, "accepted", o)
            system_message(db, o, "Status: Accepted - waiting for the next build")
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
        system_message(db, o, f"Status: {STATE_LABELS.get(st, st)}")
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
    if new in ("post_processing", "qm"):
        from . import qm
        for it in {c.item.id: c.item for c in b.copies if c.placed}.values():
            qm.make_plan(db, it)


def qm_item(db, it, ok, by, note="", ip=""):
    from . import qm
    if ok:
        qm.make_plan(db, it)
        if qm.open_rows(it):
            raise Refused(f"Item {it.pos}: measure the {len(qm.open_rows(it))} planned dimension(s) first.")
        if qm.failed_rows(it) and not (note or "").strip():
            raise Refused(f"Item {it.pos}: a planned dimension is out of tolerance - pass it only with a note "
                          f"(why it is acceptable).")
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
    system_message(db, o, "Status: Ready for pickup")
    enqueue(db, "report", ref=o.id, send=True)


def ship(db, o, by, note="", ip=""):
    if o.status != "ready":
        raise Refused("only ready orders can be shipped")
    o.status, o.shipped_at = "shipped", now()
    for it in o.items:
        it.status = "shipped"
    audit(db, by, "order.shipped", o.number, ip, note=note)
    system_message(db, o, "Status: Picked up / shipped")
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
def notify(db, event, o, to=None, extra=None):
    """queue the email of an order event (sent by the worker; the templates are in Settings > Emails)"""
    enqueue(db, "email", ref=f"{event}:{o.id}:{getattr(to, 'id', '')}:{secrets.token_hex(3)}", event=event,
            order_id=o.id, to_user=getattr(to, "id", None), extra=extra or {})


class _Safe(dict):
    def __missing__(self, k):
        return "{" + k + "}"


def email_text(db, cfg, event, o, to_user=None, extra=None):
    """(to, subject, body, cc) of an order event, from the templates in Settings > Emails"""
    tpl = catalog.get(db, "emails").get(event)
    if tpl is None:
        raise KeyError(f"no email template {event}")
    u = to_user or o.user
    pk = catalog.get(db, "pickup")
    est = ""
    try:
        from . import workload
        w = workload.compute(db)
        mats = {it.material for it in o.items}
        est = max(w["materials"][m]["estimate_ready"] for m in mats).strftime("%d.%m.%Y")
    except Exception:
        pass
    vals = _Safe(name=u.name, order=o.number, url=f"{cfg.base_url}/orders/{o.id}", items=len(o.items),
                 total=f"{o.totals.get('currency', 'CHF')} {o.totals.get('gross', 0):.2f}",
                 cost_center=o.cost_center or "", cost_center_name=o.cost_center_name or "",
                 payment="Kostenstelle " + (o.cost_center or "") if o.payment_method == "kostenstelle" else "TWINT",
                 due=o.due_date.strftime("%d.%m.%Y"), estimate=est or o.due_date.strftime("%d.%m.%Y"),
                 reason=o.rejected_reason or "", customer=o.user.name, customer_email=o.user.email,
                 pickup_location=pk.get("location", ""), pickup_hours=pk.get("hours", ""),
                 pickup_note=pk.get("note", ""), approvals=f"{cfg.base_url}/approvals")
    vals.update(extra or {})
    subj = tpl["subject"].format_map(vals)
    body = tpl["body"].format_map(vals)
    to = (extra or {}).get("to_email") or u.email
    cc = []
    if event == "ready" and o.payment_method == "kostenstelle" and o.group:
        cc = [m.user.email for m in o.group.members if m.is_group_admin and m.user_id != o.user_id]
    return to, subj, body, cc


STATE_TEXT = STATE_LABELS


# ------------------------------------------------------------------ chat, handover, manual status (v0.2)
def post_message(db, o, author, body, internal=False):
    """a chat message on the order; the customer is emailed when the print service writes (not for internal
    notes), the assigned operator when the customer writes"""
    body = (body or "").strip()
    if not body:
        raise Refused("The message is empty.")
    if len(body) > 4000:
        raise Refused("The message is too long (4000 characters at most).")
    staff = bool(author and author.staff)
    if internal and not staff:
        raise Refused("Only staff write internal notes.")
    from .models import Message
    m = Message(order_id=o.id, author_id=author.id if author else None, body=body, internal=bool(internal),
                kind="note" if internal else "message", read_by_staff=staff, read_by_customer=not staff)
    db.add(m)
    db.flush()
    if staff and not internal:
        notify(db, "message", o, extra=dict(message=body, author=f"{author.name} (print service)"))
    elif not staff and o.assignee is not None and o.assignee.active:
        notify(db, "message", o, to=o.assignee, extra=dict(message=body, author=f"{author.name} (customer)"))
    audit(db, author, "order.note" if internal else "order.message", o.number, chars=len(body))
    return m


def system_message(db, o, text):
    from .models import Message
    db.add(Message(order_id=o.id, author_id=None, body=text, internal=False, kind="status", read_by_staff=True,
                   read_by_customer=False))


def assign(db, o, staff_user, by, ip=""):
    o.assignee_id = staff_user.id if staff_user else None
    audit(db, by, "order.assigned", o.number, ip, to=staff_user.email if staff_user else None)


def set_next_step(db, o, text, by, ip=""):
    o.next_step = (text or "").strip()[:2000]
    audit(db, by, "order.next_step", o.number, ip, text=o.next_step)


def set_status(db, o, new, by, reason="", ip=""):
    """an operator sets the order's state by hand (any state, with a reason): the items follow, the customer is
    told (a status line in the chat; the emails of accepted / ready / picked up / rejected / cancelled)"""
    from .models import ORDER_STATES, END_STATES, STATE_LABELS
    if new not in ORDER_STATES and new not in END_STATES:
        raise Refused("unknown state")
    if not (reason or "").strip():
        raise Refused("Please give a reason for setting the state by hand.")
    old = o.status
    if new == old:
        return
    o.status = new
    for it in o.items:
        it.status = new
    t = now()
    if new == "checked" and not o.checked_at:
        o.checked_at = t
    if new in ("rejected", "cancelled"):
        o.rejected_reason = reason
        if new == "cancelled":
            o.cancelled_at = t
    audit(db, by, "order.state_manual", o.number, ip, old=old, new=new, reason=reason)
    system_message(db, o, f"Status: {STATE_LABELS[new]}")
    if new == "queued" and o.accepted_at is None:
        o.accepted_at = t
        notify(db, "accepted", o)
    elif new == "ready":
        o.ready_at = o.ready_at or t
        enqueue(db, "report", ref=o.id, send=True)
    elif new == "shipped":
        o.shipped_at = o.shipped_at or t
        notify(db, "shipped", o)
    elif new in ("rejected", "cancelled"):
        notify(db, new, o)
