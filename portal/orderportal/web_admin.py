"""the backend for operators and admins: the production overview, orders (open first, history below), Plan print
(waiting parts -> netfabb download -> print job), print jobs with their steps, QM, groups, users, prices, materials /
finishes, settings, popup messages, accounting, audit log"""
from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote_plus

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy import func, or_, select

from . import accounting, catalog, production, services, workload
from .app import Ctx, HTTPError, csrf_ctx, get_ctx, redirect, render
from .models import (ROLES, AuditLog, Build, Group, Job, Order, OrderItem, Popup, PopupSeen, QMRecord, User, now,
                     ORDER_STATES, BUILD_STATES, STATE_LABELS)

router = APIRouter(prefix="/admin")


def staff(c: Ctx, admin=False):
    return c.need_staff(admin)


def unread_orders(db, limit=50):
    from .models import Message
    return db.scalars(select(Order).where(Order.messages.any((Message.read_by_staff.is_(False)) &
                                                             (Message.author_id.is_not(None))))
                      .order_by(Order.id.desc()).limit(limit)).all()


def pending_requests(db):
    """the customers' project group requests to answer (v0.6), with what the Kostenstelle registry says"""
    from . import costcenters
    from .models import GroupRequest
    rows = db.scalars(select(GroupRequest).where(GroupRequest.status == "pending").order_by(GroupRequest.id)).all()
    for r in rows:                                     # what Accept will do now (a group may have changed meanwhile)
        r.match = r.group if r.group is not None else services.match_group(db, r.name, r.cost_center)
    return rows, {r.id: costcenters.lookup(db, r.cost_center)[0] for r in rows if r.cost_center}


@router.get("/requests")
def requests_page(c: Ctx = Depends(get_ctx)):
    """project group requests: the open ones (Accept / Deny) and the last answers"""
    from .models import GroupRequest
    staff(c)
    rows, reg = pending_requests(c.db)
    done = c.db.scalars(select(GroupRequest).where(GroupRequest.status != "pending")
                        .order_by(GroupRequest.decided_at.desc()).limit(50)).all()
    return render(c, "admin/requests.html", requests=rows, registry=reg, done=done)


@router.post("/requests/{rid}")
def request_decide(rid: int, c: Ctx = Depends(csrf_ctx), action: str = Form(""), back: str = Form("")):
    """one click: Accept (the customer joins the group, or the new group is made) or Deny; the customer gets an
    email"""
    from .models import GroupRequest
    me = staff(c)
    r = c.db.get(GroupRequest, rid)
    if r is None:
        raise HTTPError(404, "not found")
    if action not in ("accept", "deny"):
        raise HTTPError(400, "bad action")
    target = back if back.startswith("/admin") and not back.startswith("//") else "/admin/requests"
    try:
        g = services.decide_request(c.db, r, me, action == "accept", c.ip)
    except services.Refused as ex:
        return redirect(target, str(ex), "bad")
    base = c.portal.cfg.base_url
    if g is not None:
        c.portal.mailer.send(r.user.email, f"Project group: {g.name}",
                             f"Hello {r.user.name},\n\nyou can now order for {g.name}"
                             + (f" (Kostenstelle {g.cost_center})" if g.cost_center else "")
                             + f". Choose it as the project group when you order: {base}/orders/new\n")
    else:
        c.portal.mailer.send(r.user.email, f"Your request: {r.name}",
                             f"Hello {r.user.name},\n\nwe could not add you to {r.name}. Please contact the print "
                             f"service if you have questions.\n")
    c.db.commit()
    return redirect(target, f"{r.user.name}: {r.name} {'accepted' if g is not None else 'denied'}.")


@router.get("")
def dashboard(c: Ctx = Depends(get_ctx)):
    """the production overview: the steps with their counts, what needs an operator, the waiting parts per
    material, the print jobs, and the open orders as a board"""
    me = staff(c)
    db = c.db
    open_orders = production.sort_open(db.scalars(select(Order).where(Order.status.in_(production.OPEN_STATES))).all())
    unread = unread_orders(db)
    to_check = [o for o in open_orders if o.status == "received" and production.next_action(o)[1] == "you"]
    overdue = [o for o in open_orders if o.due_date < now() and o.status not in ("ready",)]
    fd = production.flag_days(db)
    deadline = int(catalog.get(db, "packing")["deadline_days"])
    soon = [o for o in open_orders if o.status == "packed" and production.urgency(o, fd) == "due"]
    jobs = db.scalars(select(Build).where(Build.status.in_(("planned", "printing", "cooling", "post_processing", "qm")))
                      .order_by(Build.planned_start.is_(None), Build.planned_start, Build.id)).all()
    board = {k: [] for k, _, _ in production.PIPELINE if k != "done"}
    for o in open_orders:
        board.setdefault(production.STEP_OF.get(o.status, "new"), []).append(o)
    mine = [o for o in open_orders if o.assignee_id == me.id]
    recent_jobs = db.scalars(select(Job).order_by(Job.id.desc()).limit(10)).all()
    failed_jobs = db.scalar(select(func.count()).select_from(Job).where(Job.status == "failed")) or 0
    reqs, reg = pending_requests(db)
    return render(c, "admin/dashboard.html", pipe=production.pipeline(db), unread=unread, to_check=to_check,
                  requests=reqs, registry=reg,
                  overdue=overdue, soon=soon, waiting=production.waiting_summary(db), jobs=jobs, board=board,
                  mine=mine, P=production, recent_jobs=recent_jobs, failed_jobs=failed_jobs,
                  ready=[o for o in open_orders if o.status == "ready"],
                  finishing=[b for b in jobs if b.status == "post_processing"],
                  qm_jobs=[b for b in jobs if b.status == "qm"], rule=production.worth_rule(db), fd=fd,
                  deadline=deadline)


# ------------------------------------------------------------------ orders
HISTORY_LIMIT = 50


def parse_day(v):
    """'2026-09-30' -> datetime, or None"""
    try:
        return datetime.strptime(str(v or "")[:10], "%Y-%m-%d")
    except ValueError:
        return None


def month_choices(n=12):
    """the last n months as (value, label), the current one first: ('2026-10', 'October 2026')"""
    t = now()
    y, m, out = t.year, t.month, []
    for _ in range(n):
        out.append((f"{y}-{m:02d}", datetime(y, m, 1).strftime("%B %Y")))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out


def order_filters(db, u, f):
    """the orders of the Orders page and its CSV export: (open, done) for the filters f (dict of the query):
    q (order number, customer, email, Kostenstelle), customer (name or email), material, group (-1: no group),
    step, mine, unread, month (YYYY-MM) or start / end (days) - for open orders the day placed, for the history the
    day finished. Every filter given applies (they combine)."""
    from sqlalchemy import and_
    s_ = select(Order)
    if f.get("mine"):
        s_ = s_.where(Order.assignee_id == u.id)
    if f.get("unread"):
        ids = [o.id for o in unread_orders(db, 500)]
        s_ = s_.where(Order.id.in_(ids or [-1]))
    if f.get("status"):
        s_ = s_.where(Order.status == f["status"])
    if f.get("step"):
        states = next((st for k, _, st in production.PIPELINE if k == f["step"]), ())
        s_ = s_.where(Order.status.in_(states))
    g = int(f.get("group") or 0)
    if g == -1:
        s_ = s_.where(Order.group_id.is_(None))
    elif g:
        s_ = s_.where(Order.group_id == g)
    if f.get("material") in catalog.MATERIALS:
        s_ = s_.where(Order.items.any(OrderItem.material == f["material"]))
    if (f.get("customer") or "").strip():
        t = f"%{f['customer'].strip()}%"
        s_ = s_.where(Order.user.has(or_(User.name.ilike(t), User.email.ilike(t))))
    q = (f.get("q") or "").strip()
    if q:
        t = f"%{q}%"
        num = re.sub(r"[^0-9]", "", q)
        conds = [Order.number.ilike(t), Order.user.has(User.name.ilike(t)), Order.user.has(User.email.ilike(t)),
                 Order.cost_center.ilike(t)]
        if num:
            conds.append(Order.number.ilike(f"%{num[-5:]}%"))
        s_ = s_.where(or_(*conds))
    start, end = period(f)
    if start or end:
        finished = func.coalesce(Order.shipped_at, Order.cancelled_at, Order.checked_at, Order.placed_at)
        is_open = Order.status.in_(production.OPEN_STATES)
        conds_open, conds_done = [is_open], [~is_open]
        if start:
            conds_open.append(Order.placed_at >= start)
            conds_done.append(finished >= start)
        if end:
            conds_open.append(Order.placed_at < end)
            conds_done.append(finished < end)
        s_ = s_.where(or_(and_(*conds_open), and_(*conds_done)))
    rows = db.scalars(s_.order_by(Order.id.desc()).limit(5000)).all()
    open_ = production.sort_open([o for o in rows if o.status in production.OPEN_STATES])
    done = sorted([o for o in rows if o.status not in production.OPEN_STATES],
                  key=lambda o: production.finished_at(o) or o.placed_at, reverse=True)
    return open_, done


def period(f):
    """(start, end) of the filters: a month (YYYY-MM), else the days from / to (to: including that day)"""
    from .app import to_utc                             # the days are local days; the times are stored in UTC
    m = re.fullmatch(r"(\d{4})-(\d{2})", str(f.get("month") or ""))
    if m and 1 <= int(m.group(2)) <= 12:
        y, mo = int(m.group(1)), int(m.group(2))
        return to_utc(datetime(y, mo, 1)), to_utc(datetime(y + (mo == 12), mo % 12 + 1, 1))
    start, end = parse_day(f.get("start")), parse_day(f.get("end"))
    return (to_utc(start) if start else None), (to_utc(end + timedelta(days=1)) if end else None)


def filter_args(request):
    """the Orders filters of a request, cleaned (an empty or 'all' filter is left out)"""
    keys = ("q", "customer", "material", "group", "step", "status", "mine", "unread", "month", "start", "end")
    f = {k: str(request.query_params.get(k, "") or "").strip()[:200] for k in keys}
    if not re.fullmatch(r"-?\d+", f["group"]) or f["group"] == "0":
        f["group"] = ""
    for k in ("start", "end"):
        if f[k] and parse_day(f[k]) is None:
            f[k] = ""
    return f


@router.get("/orders")
def orders(request: Request, c: Ctx = Depends(get_ctx), history: int = 0):
    """open orders on top (the earliest step first: not handled yet at the top), the history below"""
    u = staff(c)
    f = filter_args(request)
    open_, done = order_filters(c.db, u, f)
    groups = c.db.scalars(select(Group).order_by(Group.name)).all()
    qs = "&".join(f"{k}={quote_plus(str(v))}" for k, v in f.items() if v)
    return render(c, "admin/orders.html", open_orders=open_, done=done if history else done[:HISTORY_LIMIT],
                  n_done=len(done), f=f, step=f["step"], q=f["q"], groups=groups, history=history,
                  pipe=production.pipeline(c.db), P=production, unread_ids={o.id for o in unread_orders(c.db, 500)},
                  months=month_choices(), filtered=any(f.values()), qs=qs,
                  states=list(ORDER_STATES) + ["rejected", "cancelled"])


@router.get("/orders/export.csv")
def orders_export(request: Request, c: Ctx = Depends(get_ctx), scope: str = "history"):
    """the order history (or every order, scope=all) of the filters as CSV (semicolons, UTF-8, for Excel)"""
    import csv
    import io
    from .accounting import cell
    from .app import local
    u = staff(c)
    f = filter_args(request)
    open_, done = order_filters(c.db, u, f)
    rows = done + (open_ if scope == "all" else [])
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["order", "status", "placed", "finished", "due", "customer", "email", "group", "payment",
                "Kostenstelle", "materials", "parts", "items", "print jobs", "net CHF", "gross CHF"])
    day = lambda t: local(t).strftime("%Y-%m-%d") if t else ""
    for o in rows:
        fin = production.finished_at(o)
        items = " | ".join(f"{it.qty}x {it.name} {it.material}"
                           + ("".join(" +" + {"dyeing": "dyed", "vapor_smoothing": "smoothed"}.get(x, x)
                                      for x in it.finishes or [])) for it in o.items)
        w.writerow([cell(v) for v in (
            o.number, STATE_LABELS.get(o.status, o.status), day(o.placed_at), day(fin), day(o.due_date), o.user.name,
            o.user.email, o.group.name if o.group else "", o.payment_method, o.cost_center or "",
            "+".join(sorted({it.material for it in o.items})), sum(it.qty for it in o.items), items,
            " ".join(b.number for b, _ in production.order_jobs(o)),
            f"{float((o.totals or {}).get('net', 0)):.2f}", f"{float((o.totals or {}).get('gross', 0)):.2f}")])
    services.audit(c.db, u, "orders.exported", f"{len(rows)} order(s)", c.ip, scope=scope,
                   filters={k: v for k, v in f.items() if v})
    c.db.commit()
    name = "orders-" + ("all" if scope == "all" else "history") + "-" + now().strftime("%Y%m%d-%H%M") + ".csv"
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/orders/{oid}")
def order(oid: int, c: Ctx = Depends(get_ctx)):
    staff(c)
    o = c.db.get(Order, oid)
    if o is None:
        raise HTTPError(404, "Order not found.")
    events = production.order_events(c.db, o)
    staff_users = c.db.scalars(select(User).where(User.role.in_(("operator", "admin")), User.active.is_(True))
                               .order_by(User.name)).all()
    planned = c.db.scalars(select(Build).where(Build.status == "planned").order_by(Build.planned_start, Build.id)).all()
    return render(c, "admin/order.html", o=o, events=events, staff_users=staff_users, P=production,
                  timeline_rows=production.order_timeline(c.db, o, events), planned_jobs=planned,
                  all_states=list(ORDER_STATES) + ["rejected", "cancelled"])


@router.post("/orders/{oid}/action")
def order_action(oid: int, c: Ctx = Depends(csrf_ctx), action: str = Form(""), note: str = Form(""),
                 assignee: int = Form(0), status: str = Form(""), item: int = Form(0), step: str = Form(""),
                 done: str = Form(""), back: str = Form("")):
    u = staff(c)
    o = c.db.get(Order, oid)
    if o is None:
        raise HTTPError(404, "Order not found.")
    to = back if back.startswith("/admin/") else f"/admin/orders/{oid}"
    try:
        if action == "check":
            services.manual_check(c.db, o, u, True, note, c.ip)
        elif action == "reject":
            services.manual_check(c.db, o, u, False, note, c.ip)
        elif action == "cancel":
            services.cancel(c.db, o, u, note or "cancelled by the print service", c.ip)
        elif action == "qm_done":
            services.finish_qm(c.db, o, u, c.ip)
        elif action == "ship":
            services.ship(c.db, o, u, note, c.ip)
        elif action == "assign":
            a = c.db.get(User, assignee) if assignee else None
            if a is not None and not a.staff:
                raise services.Refused("only staff can be assigned")
            services.assign(c.db, o, a, u, c.ip)
        elif action == "take":
            services.assign(c.db, o, u, u, c.ip)
        elif action == "next_step":
            services.set_next_step(c.db, o, note, u, c.ip)
        elif action == "set_status":
            services.set_status(c.db, o, status, u, note, c.ip)
        elif action == "report":
            services.enqueue(c.db, "report", ref=o.id, send=False)
        elif action == "step":
            it = c.db.get(OrderItem, item)
            if it is None or it.order_id != o.id:
                raise HTTPError(400, "unknown item")
            production.mark_step(c.db, it, step, u, done == "1", c.ip)
        elif action == "mark_paid" and u.role == "admin":
            if o.payment_method != "twint" or o.payment_status == "paid":
                raise services.Refused("not a pending TWINT order")
            o.payment_status, o.paid_at = "paid", now()
            services.audit(c.db, u, "order.paid_manually", o.number, c.ip, note=note)
            services.maybe_queue(c.db, o)
        else:
            raise HTTPError(400, "unknown action")
    except services.Refused as ex:
        return redirect(to, str(ex), "bad")
    c.db.commit()
    workload.invalidate()
    return redirect(to, "Saved.")


@router.get("/uploads/{uid}/file")
def upload_file(uid: int, c: Ctx = Depends(get_ctx)):
    staff(c)
    from .models import Upload
    up = c.db.get(Upload, uid)
    if up is None:
        raise HTTPError(404, "not found")
    return FileResponse(c.portal.cfg.data_dir / "uploads" / up.stored_name, media_type="application/octet-stream",
                        filename=up.original_name)


# ------------------------------------------------------------------ Plan print (netfabb)
@router.get("/plan")
def plan_page(c: Ctx = Depends(get_ctx)):
    """the parts waiting for print per material: tick them, download them for netfabb, make the print job"""
    staff(c)
    db = c.db
    planned = db.scalars(select(Build).where(Build.status == "planned")
                         .order_by(Build.planned_start.is_(None), Build.planned_start, Build.id)).all()
    return render(c, "admin/plan.html", waiting={m: production.waiting(db, m) for m in catalog.MATERIALS},
                  summary=production.waiting_summary(db), planned=planned, new_orders=production.not_accepted(db),
                  P=production, worth=production.worth_cm3(db), default_start=default_start(),
                  rule=production.worth_rule(db))


def default_start():
    """the next workday at 08:00 local time (the form's default)"""
    from .app import local
    t = local(now()) + timedelta(days=1)
    while t.weekday() >= 5:
        t += timedelta(days=1)
    return t.strftime("%Y-%m-%dT08:00")


def parse_start(start):
    from .app import to_utc
    if not start:
        return None
    try:
        return to_utc(datetime.strptime(start[:16], "%Y-%m-%dT%H:%M"))
    except ValueError:
        raise services.Refused("Date and time expected for the print start.")


def selection(form, db, material):
    """the ticked parts of a Plan print form: [(item, [copy numbers])]"""
    pairs = []
    for iid in form.getlist("sel"):
        if not str(iid).isdigit():
            continue
        n = str(form.get(f"n_{iid}") or "0").strip()
        pairs.append((int(iid), int(n) if n.isdigit() else 0))
    return production.parse_picks(db, material, pairs)


@router.post("/plan")
async def plan_action(request: Request, c: Ctx = Depends(csrf_ctx)):
    u = staff(c)
    form = await request.form()
    material = str(form.get("material") or "")
    action = str(form.get("action") or "")
    if material not in catalog.MATERIALS:
        raise HTTPError(400, "bad material")
    try:
        picks = selection(form, c.db, material)
        if not picks:
            raise services.Refused("Tick the parts first.")
        if action == "zip":
            return parts_zip(c, u, picks, f"Plan print {material}")
        start = parse_start(str(form.get("start") or ""))
        notify = bool(form.get("notify"))
        target = str(form.get("target") or "new")
        if action == "create" and target != "new":
            b = c.db.get(Build, int(target)) if target.isdigit() else None
            if b is None:
                raise services.Refused("Choose a planned print job.")
            production.add_to_job(c.db, b, picks, u, notify=notify, ip=c.ip)
            if start and not b.planned_start:
                production.set_planned_start(c.db, b, start, u, ip=c.ip)
        elif action == "create":
            b = production.create_job(c.db, material, picks, u, planned_start=start, notify=notify, ip=c.ip)
        else:
            raise HTTPError(400, "unknown action")
    except services.Refused as ex:
        return redirect(f"/admin/plan#{material}", str(ex), "bad")
    c.db.commit()
    workload.invalidate()
    return redirect(f"/admin/builds/{b.id}", f"Print job {b.number}: {b.n_copies} parts. Parts that do not fit the "
                                             f"build: move them to the next print job below.")


def parts_zip(c, u, picks, title):
    from . import netfabb
    pairs = [(it, len(cs)) for it, cs in picks]
    data, missing = netfabb.make_zip(c.portal.cfg.data_dir, pairs, title=title, made_by=u.name)
    for it, _ in pairs:
        production.mark_step(c.db, it, "downloaded", u, True, c.ip)
    services.audit(c.db, u, "parts.downloaded", title, c.ip, items=len(pairs), missing=missing,
                   parts=[it.part_id for it, _ in pairs])
    c.db.commit()
    stamp_ = now().strftime("%Y%m%d-%H%M")
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", title)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}_{stamp_}.zip"'})


# ------------------------------------------------------------------ print jobs
@router.get("/builds")
def builds(c: Ctx = Depends(get_ctx), status: str = "", history: int = 0):
    staff(c)
    q = select(Build)
    if status:
        q = q.where(Build.status == status)
    rows = c.db.scalars(q.order_by(Build.id.desc()).limit(1000)).all()
    active = sorted([b for b in rows if b.status in ("planned", "printing", "cooling", "post_processing", "qm")],
                    key=lambda b: (BUILD_STATES.index(b.status) * -1, b.planned_start or b.created_at, b.id))
    done = [b for b in rows if b.status not in ("planned", "printing", "cooling", "post_processing", "qm")]
    counts = dict(c.db.execute(select(Build.status, func.count()).group_by(Build.status)).all())
    return render(c, "admin/builds.html", active=active, done=done if history else done[:30], n_done=len(done),
                  status=status, counts=counts, P=production, history=history,
                  summary=production.waiting_summary(c.db))


def get_build(c, bid):
    b = c.db.get(Build, bid)
    if b is None:
        raise HTTPError(404, "Print job not found.")
    return b


@router.get("/builds/{bid}")
def build(bid: int, c: Ctx = Depends(get_ctx)):
    staff(c)
    b = get_build(c, bid)
    orders = production.orders_of(c.db, b)
    recs = c.db.scalars(select(QMRecord).where(QMRecord.build_id == b.id).order_by(QMRecord.id)).all()
    if b.status in ("post_processing", "qm", "done"):
        from . import qm
        made = False
        for it in {cp.item.id: cp.item for cp in b.placed_copies}.values():
            if not it.plan:
                qm.make_plan(c.db, it)
                made = True
        if made:
            c.db.commit()
    items = {}
    for cp in b.placed_copies:
        items.setdefault(cp.order_item_id, [cp.item, []])[1].append(cp.copy_no)
    rows = sorted(items.values(), key=lambda x: (x[0].order.due_date, x[0].order_id, x[0].pos))
    events = c.db.scalars(select(AuditLog).where(AuditLog.target == b.number).order_by(AuditLog.id)).all()
    others = c.db.scalars(select(Build).where(Build.status == "planned", Build.material == b.material,
                                              Build.id != b.id).order_by(Build.planned_start, Build.id)).all()
    worth = production.worth_cm3(c.db)
    return render(c, "admin/build.html", b=b, orders=orders, recs=recs, rows=rows, events=events, P=production,
                  nxt=production.NEXT.get(b.status), others=others, ready_est=production.ready_estimate(c.db, b),
                  fill=b.volume_cm3 / worth if worth else 0, worth=worth, rule=production.worth_rule(c.db))


@router.get("/builds/{bid}/file/{kind}")
def build_file(bid: int, kind: str, c: Ctx = Depends(get_ctx)):
    """knapsack's layout of a print job: its 3MF (for HP SmartStream) or its report (PDF), saved at the take-over"""
    staff(c)
    b = get_build(c, bid)
    name = (b.files or {}).get(kind) if kind in ("3mf", "pdf") else None
    folder = (c.portal.cfg.data_dir / "builds" / b.number).resolve()
    f = (folder / name).resolve() if name else None
    if f is None or folder not in f.parents or not f.is_file():
        raise HTTPError(404, "No such file for this print job.")
    media = {"3mf": "model/3mf", "pdf": "application/pdf"}[kind]
    return FileResponse(f, media_type=media, filename=f.name)


@router.post("/builds/{bid}/action")
async def build_action(bid: int, request: Request, c: Ctx = Depends(csrf_ctx)):
    u = staff(c)
    b = get_build(c, bid)
    form = await request.form()
    action = str(form.get("action") or "")
    try:
        if action == "notes":
            b.operator_notes = str(form.get("notes") or "")[:5000]
            services.audit(c.db, u, "job.notes", b.number, c.ip)
        elif action == "plan_start":
            production.set_planned_start(c.db, b, parse_start(str(form.get("start") or "")), u,
                                         notify=bool(form.get("notify")), ip=c.ip)
        elif action == "unit":
            b.build_unit = str(form.get("unit") or "")[:50]
        elif action == "cancel":
            production.set_job_state(c.db, b, "cancelled", u, c.ip)
        elif action == "undo":
            production.undo_job_state(c.db, b, u, str(form.get("reason") or ""), c.ip)
        elif action in ("move", "unplan"):
            counts = {}
            for k, v in form.items():
                if k.startswith("mv_") and k[3:].isdigit() and str(v).strip().isdigit() and int(v) > 0:
                    counts[int(k[3:])] = int(v)
            dest = production.move_copies(c.db, b, counts, u, to="waiting" if action == "unplan" else
                                          str(form.get("to") or "next"), notify=bool(form.get("notify")), ip=c.ip)
            c.db.commit()
            workload.invalidate()
            if dest is not None:
                return redirect(f"/admin/builds/{bid}", f"Moved to {dest.number}"
                                + (f" (print {production.fmt_day(dest.planned_start)})" if dest.planned_start else "")
                                + (" - the customers get an email." if form.get("notify") else "."))
            return redirect(f"/admin/builds/{bid}", "Back to the waiting list.")
        elif action == "steps":                               # tick a finishing step for several items at once
            step = str(form.get("step") or "")
            n = 0
            for it in {cp.item.id: cp.item for cp in b.placed_copies}.values():
                if step in {k for k, _ in production.item_steps(it)} and step not in (it.steps or {}):
                    production.mark_step(c.db, it, step, u, True, c.ip)
                    n += 1
            c.db.commit()
            return redirect(f"/admin/builds/{bid}#parts", f"{n} item(s) ticked.")
        elif action == "step":
            it = c.db.get(OrderItem, int(form.get("item") or 0))
            if it is None or not any(cp.build_id == b.id for cp in it.copies):
                raise HTTPError(400, "the item is not in this print job")
            production.mark_step(c.db, it, str(form.get("step") or ""), u, form.get("done") == "1", c.ip)
            c.db.commit()
            return redirect(f"/admin/builds/{bid}#parts", "Saved.")
        elif action == "zip":
            groups = {}
            for cp in b.placed_copies:
                groups.setdefault(cp.order_item_id, (cp.item, []))[1].append(cp.copy_no)
            return parts_zip(c, u, list(groups.values()), f"Print job {b.number}")
        elif action in BUILD_STATES:
            production.set_job_state(c.db, b, action, u, c.ip, unit=str(form.get("unit") or ""))
        else:
            raise HTTPError(400, "unknown action")
    except (services.Refused, LookupError) as ex:
        return redirect(f"/admin/builds/{bid}", str(ex), "bad")
    c.db.commit()
    workload.invalidate()
    return redirect(f"/admin/builds/{bid}", "Done.")


# ------------------------------------------------------------------ QM
@router.post("/builds/{bid}/qm")
async def qm(bid: int, request: Request, c: Ctx = Depends(csrf_ctx)):
    u = staff(c)
    b = get_build(c, bid)
    form = await request.form()
    kind = form.get("kind")
    item_id = int(form.get("item") or 0) or None
    item = c.db.get(OrderItem, item_id) if item_id else None
    if item is not None and not any(cp.build_id == b.id for cp in item.copies):
        raise HTTPError(400, "the item is not in this build")
    try:
        if kind in ("pass", "fail"):
            if item is None:
                raise HTTPError(400, "item expected")
            services.qm_item(c.db, item, kind == "pass", u, str(form.get("text") or "")[:2000], c.ip)
        elif kind == "note":
            c.db.add(QMRecord(build_id=b.id, order_item_id=item_id, author_id=u.id, kind="note",
                              text=str(form.get("text") or "")[:4000]))
        elif kind == "measurement":
            def num(k):
                v = str(form.get(k) or "").replace(",", ".").strip()
                return float(v) if v else None
            c.db.add(QMRecord(build_id=b.id, order_item_id=item_id, author_id=u.id, kind="measurement",
                              text=str(form.get("text") or "")[:300], nominal=num("nominal"), value=num("value"),
                              tol=num("tol"), unit=str(form.get("unit") or "mm")[:10]))
        elif kind == "photo":
            f = form.get("photo")
            data = await f.read(15_000_001) if f is not None else b""
            if not data or len(data) > 15_000_000:
                raise HTTPError(400, "a photo of at most 15 MB expected")
            ext = ".png" if data[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg" if data[:3] == b"\xff\xd8\xff" else None
            if ext is None:
                raise HTTPError(400, "PNG or JPEG photos only")
            rel = Path("photos") / f"{b.number}_{secrets.token_hex(6)}{ext}"
            (c.portal.cfg.data_dir / rel).write_bytes(data)
            c.db.add(QMRecord(build_id=b.id, order_item_id=item_id, author_id=u.id, kind="photo",
                              text=str(form.get("text") or "")[:300], file_path=str(rel)))
        else:
            raise HTTPError(400, "unknown QM entry")
    except ValueError:
        return redirect(f"/admin/builds/{bid}#qm", "Numbers expected for nominal, value and tolerance.", "bad")
    c.db.commit()
    return redirect(f"/admin/builds/{bid}#qm", "Saved.")


@router.post("/builds/{bid}/measure")
async def measure(bid: int, request: Request, c: Ctx = Depends(csrf_ctx)):
    """the measured values of the QM plan (fields m_<id>; empty = not measured)"""
    u = staff(c)
    b = get_build(c, bid)
    from . import qm
    from .models import Measurement
    form = await request.form()
    items = {cp.order_item_id for cp in b.copies}
    n = 0
    for k, v in form.items():
        if not k.startswith("m_"):
            continue
        m = c.db.get(Measurement, int(k[2:]) if k[2:].isdigit() else -1)
        if m is None or m.order_item_id not in items:
            raise HTTPError(400, "unknown measurement")
        v = str(v).replace(",", ".").strip()
        try:
            val = float(v) if v else None
        except ValueError:
            return redirect(f"/admin/builds/{bid}#qm", f"Not a number: {v}", "bad")
        if val != m.value:
            qm.record(c.db, m, val, u)
            n += 1
    services.audit(c.db, u, "qm.measured", b.number, c.ip, values=n)
    c.db.commit()
    return redirect(f"/admin/builds/{bid}#qm", f"{n} value(s) saved.")


@router.get("/photos/{rid}")
def photo(rid: int, c: Ctx = Depends(get_ctx)):
    staff(c)
    r = c.db.get(QMRecord, rid)
    if r is None or r.kind != "photo":
        raise HTTPError(404, "not found")
    return FileResponse(c.portal.cfg.data_dir / r.file_path)


# ------------------------------------------------------------------ groups and users (admin)
@router.get("/groups")
def groups(c: Ctx = Depends(get_ctx)):
    staff(c, admin=True)
    rows = c.db.scalars(select(Group).order_by(Group.active.desc(), Group.name)).all()
    return render(c, "admin/groups.html", groups=rows)


@router.get("/groups/{gid}")
def group(gid: int, c: Ctx = Depends(get_ctx)):
    staff(c, admin=True)
    g = c.db.get(Group, gid) if gid else None
    if gid and g is None:
        raise HTTPError(404, "Group not found.")
    free = c.db.scalars(select(User).where(~User.membership.has(), User.role == "customer").order_by(User.name)).all()
    from .models import ProjectAccess
    projects = c.db.scalars(select(ProjectAccess).where(ProjectAccess.group_id == gid)
                            .order_by(ProjectAccess.created_at)).all() if g else []
    return render(c, "admin/group.html", g=g, free=free, projects=projects)


@router.post("/groups/{gid}")
def group_save(gid: int, c: Ctx = Depends(csrf_ctx), name: str = Form(""), kind: str = Form("startup"),
               cost_center: str = Form(""), payment_method: str = Form(""), approval_required: str = Form(""),
               billing_name: str = Form(""), billing_email: str = Form(""), billing_address: str = Form(""),
               notes: str = Form(""), active: str = Form("")):
    u = staff(c, admin=True)
    g = c.db.get(Group, gid) if gid else None
    name, cost_center = name.strip()[:200], cost_center.strip()[:40]
    if not name:
        return redirect(f"/admin/groups/{gid}", "A name is required.", "bad")
    if kind not in ("startup", "eth"):
        raise HTTPError(400, "bad kind")
    if kind == "eth" and not cost_center:
        return redirect(f"/admin/groups/{gid}", "An ETH group needs its Kostenstelle number.", "bad")
    other = c.db.scalar(select(Group).where(Group.cost_center == cost_center)) if cost_center else None
    if other is not None and (g is None or other.id != g.id):
        return redirect(f"/admin/groups/{gid}", f"Kostenstelle {cost_center} already has a group ({other.name}).", "bad")
    pm = payment_method or ("kostenstelle" if kind == "eth" else "twint")
    if pm not in ("kostenstelle", "twint") or (pm == "kostenstelle" and not cost_center):
        return redirect(f"/admin/groups/{gid}", "Kostenstelle payment needs a Kostenstelle number.", "bad")
    if g is None:
        g = Group(invite_code=services.invite_code())
        c.db.add(g)
    g.name, g.kind, g.cost_center, g.payment_method = name, kind, cost_center or None, pm
    g.approval_required = bool(approval_required)
    g.billing_name, g.billing_email, g.billing_address = billing_name[:200], billing_email[:254], billing_address[:2000]
    g.notes = notes[:4000]
    g.active = bool(active) if gid else True
    c.db.flush()
    services.audit(c.db, u, "group.saved", g.name, c.ip, kind=kind, cost_center=cost_center, active=g.active)
    c.db.commit()
    return redirect(f"/admin/groups/{g.id}", "Group saved.")


@router.post("/groups/{gid}/members")
def group_members(gid: int, c: Ctx = Depends(csrf_ctx), action: str = Form(""), user_id: int = Form(0)):
    u = staff(c, admin=True)
    g = c.db.get(Group, gid)
    m_user = c.db.get(User, user_id)
    if g is None or m_user is None:
        raise HTTPError(404, "not found")
    if action == "add":
        services.set_membership(c.db, m_user, g, False)
    elif action == "remove":
        services.set_membership(c.db, m_user, None)
    elif action in ("admin_on", "admin_off"):
        if m_user.membership is None or m_user.membership.group_id != g.id:
            raise HTTPError(400, "not a member")
        m_user.membership.is_group_admin = action == "admin_on"
    elif action == "new_code":
        g.invite_code = services.invite_code()
    elif action == "remove_project":                    # v0.6: a project member (an accepted request) leaves
        try:
            services.remove_project(c.db, m_user, g, u, c.ip)
        except services.Refused as ex:
            return redirect(f"/admin/groups/{gid}", str(ex), "bad")
        c.db.commit()
        return redirect(f"/admin/groups/{gid}", f"{m_user.name} no longer orders for {g.name}.")
    else:
        raise HTTPError(400, "bad action")
    services.audit(c.db, u, f"group.{action}", g.name, c.ip, member=m_user.email)
    c.db.commit()
    return redirect(f"/admin/groups/{gid}", "Saved.")


@router.get("/users")
def users(c: Ctx = Depends(get_ctx), q: str = ""):
    staff(c, admin=True)
    s = select(User).where(User.role != "guest").order_by(User.created_at.desc())    # not the guests' system user
    if q:
        s = s.where(User.email.contains(q.lower()) | User.name.contains(q))
    rows = c.db.scalars(s.limit(300)).all()
    groups_ = c.db.scalars(select(Group).where(Group.active.is_(True)).order_by(Group.name)).all()
    return render(c, "admin/users.html", users=rows, groups=groups_, q=q, roles=ROLES)


@router.post("/users/{uid}")
def user_save(uid: int, c: Ctx = Depends(csrf_ctx), role: str = Form(""), group_id: int = Form(0),
              group_admin: str = Form(""), active: str = Form(""), verify: str = Form("")):
    a = staff(c, admin=True)
    u = c.db.get(User, uid)
    if u is None:
        raise HTTPError(404, "not found")
    if role not in ROLES:
        raise HTTPError(400, "bad role")
    if u.id == a.id and (role != "admin" or not active):
        return redirect("/admin/users", "You cannot remove your own admin role or deactivate yourself.", "bad")
    old = (u.role, u.membership.group_id if u.membership else None, u.active)
    u.role, u.active = role, bool(active)
    g = c.db.get(Group, group_id) if group_id else None
    services.set_membership(c.db, u, g, bool(group_admin))
    if verify and not u.email_verified_at:
        u.email_verified_at = now()
    if not u.active:
        from .models import Session
        for s in c.db.scalars(select(Session).where(Session.user_id == u.id)).all():
            c.db.delete(s)
    services.audit(c.db, a, "user.saved", u.email, c.ip, old=list(old), role=role, group=group_id,
                   group_admin=bool(group_admin), active=bool(active))
    c.db.commit()
    return redirect("/admin/users", f"{u.email} saved.")


# ------------------------------------------------------------------ catalogue and settings (admin)
@router.get("/prices")
def prices(c: Ctx = Depends(get_ctx)):
    staff(c, admin=True)
    return render(c, "admin/settings.html", key="prices", title="Prices", value=catalog.get(c.db, "prices"),
                  help="All prices in CHF. The defaults are PLACEHOLDERS - replace them before going live. "
                       "per_cm3: part volume; per_cm3_box: the part's bounding box (space in the build); finishes per "
                       "part plus per cm² of surface; quantity_discount: [[copies, share], ...].")


@router.get("/materials")
def materials(c: Ctx = Depends(get_ctx)):
    staff(c, admin=True)
    return render(c, "admin/settings.html", key="finish_matrix", title="Materials and finishes",
                  value=catalog.get(c.db, "finish_matrix"),
                  help="Which finish goes with which material ('both' = dyeing and vapor smoothing together) and the "
                       "note customers see. ok: true / false.")


@router.get("/settings")
def settings(c: Ctx = Depends(get_ctx)):
    staff(c, admin=True)
    return render(c, "admin/settings_all.html", sets=[(k, catalog.get(c.db, k)) for k in
                                                      ("pickup", "kostenstelle", "qm", "packing", "durations", "room", "workflow")],
                  site_model=(c.portal.cfg.data_dir / "site" / "site.glb").exists(),
                  worth=round(production.worth_cm3(c.db)))


@router.get("/emails")
def emails(c: Ctx = Depends(get_ctx)):
    staff(c, admin=True)
    return render(c, "admin/settings.html", key="emails", title="Automatic emails", value=catalog.get(c.db, "emails"),
                  help="Sent automatically by the worker: placed, accepted (paid or Kostenstelle accepted), "
                       "approval_needed (group-admin mode only), ks_owner (information to the Kostenstelle's "
                       "responsible person), rejected, cancelled, ready (ready for pickup, with the QM report), "
                       "shipped (picked up), message (a new chat message from the print service). Placeholders: "
                       "{name} {order} {url} {total} {payment} {cost_center} {cost_center_name} {due} {estimate} "
                       "{reason} {customer} {customer_email} {pickup_location} {pickup_hours} {pickup_note} "
                       "{message} {author}.")


@router.get("/costcenters")
def costcenters_page(c: Ctx = Depends(get_ctx), q: str = ""):
    staff(c, admin=True)
    from . import costcenters
    from .models import CostCenter
    s_ = select(CostCenter).order_by(CostCenter.number)
    if q:
        s_ = s_.where(CostCenter.number.contains(costcenters.norm(q)) | CostCenter.name.contains(q) |
                      CostCenter.unit.contains(q))
    return render(c, "admin/costcenters.html", rows=c.db.scalars(s_.limit(300)).all(), q=q,
                  total=costcenters.count(c.db), sql=bool(c.portal.cfg.ks_sql_url),
                  pol=catalog.get(c.db, "kostenstelle"))


@router.post("/costcenters/import")
async def costcenters_import(request: Request, c: Ctx = Depends(csrf_ctx)):
    u = staff(c, admin=True)
    from . import costcenters
    form = await request.form()
    f = form.get("file")
    data = await f.read(20_000_001) if f is not None and hasattr(f, "read") else b""
    if not data or len(data) > 20_000_000:
        return redirect("/admin/costcenters", "A CSV file of at most 20 MB expected.", "bad")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    try:
        rows = costcenters.parse_csv(text)
        res = costcenters.upsert(c.db, rows, "csv", replace=bool(form.get("replace")))
    except ValueError as ex:
        return redirect("/admin/costcenters", f"Not imported: {ex}", "bad")
    services.audit(c.db, u, "costcenters.imported", "csv", c.ip, **res)
    c.db.commit()
    return redirect("/admin/costcenters", f"Imported: {res['new']} new, {res['updated']} updated, "
                                          f"{res['deactivated']} deactivated.")


@router.post("/costcenters/sync")
def costcenters_sync(c: Ctx = Depends(csrf_ctx)):
    u = staff(c, admin=True)
    from . import costcenters
    cfg = c.portal.cfg
    if not cfg.ks_sql_url or not cfg.ks_sql_query:
        return redirect("/admin/costcenters", "Set PORTAL_KS_SQL_URL and PORTAL_KS_SQL_QUERY for the sync.", "bad")
    try:
        res = costcenters.sync_sql(c.db, cfg.ks_sql_url, cfg.ks_sql_query)
    except Exception as ex:
        return redirect("/admin/costcenters", f"Sync failed: {type(ex).__name__}: {str(ex)[:200]}", "bad")
    services.audit(c.db, u, "costcenters.synced", "sql", c.ip, **res)
    c.db.commit()
    return redirect("/admin/costcenters", f"Synced: {res['new']} new, {res['updated']} updated, "
                                          f"{res['deactivated']} deactivated.")


@router.post("/workflow-model")
async def workflow_model_upload(request: Request, c: Ctx = Depends(csrf_ctx)):
    """a 3D model of the real production site (GLB) for "Our workflow" (replaces the built-in drawing)"""
    u = staff(c, admin=True)
    form = await request.form()
    f = form.get("file")
    d = c.portal.cfg.data_dir / "site"
    d.mkdir(parents=True, exist_ok=True)
    if form.get("remove"):
        (d / "site.glb").unlink(missing_ok=True)
        services.audit(c.db, u, "workflow.model_removed", "site", c.ip)
        c.db.commit()
        return redirect("/admin/settings", "The built-in drawing is shown again.")
    data = await f.read(50_000_001) if f is not None and hasattr(f, "read") else b""
    if not data.startswith(b"glTF") or len(data) > 50_000_000:
        return redirect("/admin/settings", "A binary glTF (.glb) of at most 50 MB expected.", "bad")
    (d / "site.glb").write_bytes(data)
    services.audit(c.db, u, "workflow.model_uploaded", "site", c.ip, size=len(data))
    c.db.commit()
    return redirect("/admin/settings", "Model saved - set the camera views of the steps in the 'workflow' setting.")


VALID_KEYS = ("workflow", "prices", "finish_matrix", "packing", "durations", "room", "emails", "pickup", "kostenstelle", "qm")


@router.post("/settings/{key}")
def settings_save(key: str, c: Ctx = Depends(csrf_ctx), value: str = Form("")):
    u = staff(c, admin=True)
    if key not in VALID_KEYS:
        raise HTTPError(404, "unknown setting")
    back = {"prices": "/admin/prices", "finish_matrix": "/admin/materials", "emails": "/admin/emails"}.get(
        key, "/admin/settings")
    try:
        v = json.loads(value)
        if not isinstance(v, dict):
            raise ValueError("an object expected")
        merged = catalog._merge(catalog.DEFAULTS[key], v)
        _check_setting(key, merged)
    except (ValueError, KeyError, TypeError) as ex:
        return redirect(back, f"Not saved: {ex}", "bad")
    catalog.put(c.db, key, merged)
    services.audit(c.db, u, "settings.saved", key, c.ip)
    c.db.commit()
    workload.invalidate()
    return redirect(back, "Saved.")


def _check_setting(key, v):
    def pos(x, name):
        if not isinstance(x, (int, float)) or x < 0:
            raise ValueError(f"{name} must be a number >= 0")
    if key == "prices":
        for m in catalog.MATERIALS:
            for k in ("per_cm3", "per_cm3_box", "min_per_part"):
                pos(v["materials"][m][k], f"{m}.{k}")
        for f in catalog.FINISHES:
            for k in ("per_part", "per_cm2"):
                pos(v["finishes"][f][k], f"{f}.{k}")
        pos(v["order_fee"], "order_fee")
        pos(v["vat_rate"], "vat_rate")
    elif key == "finish_matrix":
        for m in catalog.MATERIALS:
            for k in ("dyeing", "vapor_smoothing", "both"):
                if not isinstance(v[m][k].get("ok"), bool):
                    raise ValueError(f"{m}.{k}.ok must be true or false")
    elif key == "packing":
        for k in ("worth_density", "worth_height_share", "full_density", "deadline_days", "flag_days"):
            pos(v[k], k)
        if not 1 <= v["deadline_days"] <= 120 or int(v["deadline_days"]) != v["deadline_days"]:
            raise ValueError("deadline_days: whole days between 1 and 120 (7 = a week)")
        if v["flag_days"] > v["deadline_days"]:
            raise ValueError("flag_days: at most deadline_days")
        if not 0 < v["worth_density"] <= 0.5:
            raise ValueError("worth_density: the packing density of a build worth printing, 0 - 0.5 (0.05 = 5 %)")
        if not 0 < v["worth_height_share"] <= 1:
            raise ValueError("worth_height_share: the share of the build height, 0 - 1 (0.5 = half the height)")
        if not 0 < v["full_density"] <= 0.5:
            raise ValueError("full_density: what a full build holds, 0 - 0.5 (0.08 = 8 %)")
        if len(v["box"]) != 3 or any(not isinstance(x, (int, float)) or x <= 0 for x in v["box"]):
            raise ValueError("box: [x, y, z] in mm")
    elif key == "durations":
        for k, x in v.items():
            pos(x, k)
    elif key == "emails":
        from .services import _Safe
        for ev, t in v.items():
            if not isinstance(t, dict) or not isinstance(t.get("subject"), str) or not isinstance(t.get("body"), str):
                raise ValueError(f"{ev}: subject and body (text) expected")
            try:
                t["subject"].format_map(_Safe()); t["body"].format_map(_Safe())
            except (ValueError, IndexError, AttributeError) as ex:
                raise ValueError(f"{ev}: placeholder error ({ex}) - use {{name}}, write {{{{ for a brace")
    elif key == "kostenstelle":
        if v.get("approval") not in ("auto", "group_admin"):
            raise ValueError("approval: auto or group_admin")
    elif key == "qm":
        pos(v["random_dims"], "random_dims"); pos(v["tol_abs_mm"], "tol_abs_mm"); pos(v["tol_rel"], "tol_rel")
        if v["random_dims"] > 10:
            raise ValueError("random_dims: at most 10")


# ------------------------------------------------------------------ popup messages
@router.get("/popups")
def popups(c: Ctx = Depends(get_ctx)):
    staff(c, admin=True)
    rows = c.db.scalars(select(Popup).order_by(Popup.id.desc())).all()
    seen = dict(c.db.execute(select(PopupSeen.popup_id, func.count()).group_by(PopupSeen.popup_id)).all())
    groups_ = c.db.scalars(select(Group).order_by(Group.name)).all()
    return render(c, "admin/popups.html", popups=rows, seen=seen, groups=groups_,
                  today=now().strftime("%Y-%m-%d"), week=(now() + timedelta(days=7)).strftime("%Y-%m-%d"))


@router.post("/popups")
async def popup_save(request: Request, c: Ctx = Depends(csrf_ctx)):
    u = staff(c, admin=True)
    f = await request.form()
    pid = int(f.get("id") or 0)
    p = c.db.get(Popup, pid) if pid else None
    if f.get("action") == "toggle" and p is not None:
        p.active = not p.active
    else:
        try:
            start = datetime.strptime(str(f.get("starts_at")), "%Y-%m-%d")
            end = datetime.strptime(str(f.get("ends_at")), "%Y-%m-%d") + timedelta(hours=23, minutes=59)
        except ValueError:
            return redirect("/admin/popups", "Dates as YYYY-MM-DD.", "bad")
        title, body = str(f.get("title") or "").strip()[:200], str(f.get("body") or "").strip()[:5000]
        if not title or not body or end < start:
            return redirect("/admin/popups", "Title, text and a valid period are required.", "bad")
        target = "groups" if f.get("target") == "groups" else "all"
        gids = [int(x) for x in f.getlist("group_ids") if str(x).isdigit()]
        if target == "groups" and not gids:
            return redirect("/admin/popups", "Choose at least one group.", "bad")
        if p is None:
            p = Popup(created_by=u.id, title=title, body=body, starts_at=start, ends_at=end)
            c.db.add(p)
        p.title, p.body, p.starts_at, p.ends_at, p.target, p.group_ids = title, body, start, end, target, gids
    services.audit(c.db, u, "popup.saved", str(pid or "new"), c.ip)
    c.db.commit()
    return redirect("/admin/popups", "Saved.")


# ------------------------------------------------------------------ accounting, audit
@router.get("/accounting")
def accounting_page(c: Ctx = Depends(get_ctx), month: str = ""):
    staff(c, admin=True)
    t = now()
    if not month:
        month = f"{t.year}-{t.month:02d}"
    try:
        y, m = (int(x) for x in month.split("-"))
        rows = accounting.orders_for(c.db, y, m)
    except ValueError:
        raise HTTPError(400, "month as YYYY-MM")
    return render(c, "admin/accounting.html", rows=rows, month=month,
                  total=sum(float(o.totals.get("net", 0)) for o in rows))


@router.post("/accounting/export")
def accounting_export(c: Ctx = Depends(csrf_ctx), month: str = Form("")):
    u = staff(c, admin=True)
    try:
        y, m = (int(x) for x in month.split("-"))
        data, n, total = accounting.export_csv(c.db, y, m, mark=True)
    except ValueError:
        raise HTTPError(400, "month as YYYY-MM")
    services.audit(c.db, u, "accounting.exported", month, c.ip, orders=n, total=round(total, 2))
    c.db.commit()
    return Response(data.encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="kostenstelle-{month}.csv"'})


@router.get("/funnel")
def funnel(c: Ctx = Depends(get_ctx), days: int = 30):
    """how many customers reach each step of ordering, per day (v0.5): where do they stop before the order?"""
    from datetime import timedelta
    from .app import local
    from .models import FunnelCount
    staff(c, admin=True)
    days = max(7, min(int(days or 30), 365))
    today = local(now()).date()
    first = (today - timedelta(days=days - 1)).isoformat()
    counts = {}
    for r in c.db.scalars(select(FunnelCount).where(FunnelCount.day >= first)).all():
        counts.setdefault(r.day, {})[r.step] = r.n
    rows = [((today - timedelta(days=k)).isoformat(), counts.get((today - timedelta(days=k)).isoformat(), {}))
            for k in range(days)]
    total = {k: sum(d.get(k, 0) for _, d in rows) for k, _ in services.FUNNEL}
    return render(c, "admin/funnel.html", rows=rows, total=total, steps=services.FUNNEL, days=days)


@router.get("/audit")
def audit_log(c: Ctx = Depends(get_ctx)):
    staff(c, admin=True)
    rows = c.db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(300)).all()
    return render(c, "admin/audit.html", rows=rows)
