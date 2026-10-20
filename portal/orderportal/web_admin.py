"""the backend for operators and admins: dashboard, orders, builds (review, layout editor, release, states, exports),
QM, groups, users, prices, materials / finishes, settings, popup messages, accounting, audit log"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy import func, select

from . import accounting, catalog, packing, services, workload
from .app import Ctx, HTTPError, csrf_ctx, get_ctx, redirect, render
from .models import (ROLES, AuditLog, Build, BuildCopy, Group, Job, Membership, Order, OrderItem, Popup, PopupSeen,
                     QMRecord, User, now, ORDER_STATES, BUILD_STATES)

router = APIRouter(prefix="/admin")


def staff(c: Ctx, admin=False):
    return c.need_staff(admin)


@router.get("")
def dashboard(c: Ctx = Depends(get_ctx)):
    staff(c)
    counts = dict(c.db.execute(select(Order.status, func.count()).group_by(Order.status)).all())
    bcounts = dict(c.db.execute(select(Build.status, func.count()).group_by(Build.status)).all())
    jobs = c.db.scalars(select(Job).order_by(Job.id.desc()).limit(12)).all()
    to_check = c.db.scalars(select(Order).where(Order.status == "received").order_by(Order.id)).all()
    from .models import Message
    unread = c.db.scalars(select(Order).where(Order.messages.any((Message.read_by_staff.is_(False)) &
                                                                  (Message.author_id.is_not(None))))
                          .order_by(Order.id.desc()).limit(20)).all()
    me = c.need_user()
    mine = c.db.scalars(select(Order).where(Order.assignee_id == me.id, Order.status.notin_(
        ("shipped", "rejected", "cancelled"))).order_by(Order.due_date)).all()
    return render(c, "admin/dashboard.html", counts=counts, bcounts=bcounts, jobs=jobs, to_check=to_check,
                  unread=unread, mine=mine,
                  w=workload.compute(c.db), states=ORDER_STATES, bstates=BUILD_STATES)


# ------------------------------------------------------------------ orders
@router.get("/orders")
def orders(c: Ctx = Depends(get_ctx), status: str = "", material: str = "", group: int = 0, mine: int = 0,
           unread: int = 0):
    u = staff(c)
    q = select(Order).order_by(Order.id.desc())
    if mine:
        q = q.where(Order.assignee_id == u.id)
    if unread:
        from .models import Message
        q = q.where(Order.messages.any((Message.read_by_staff.is_(False)) & (Message.internal.is_(False))))
    if status:
        q = q.where(Order.status == status)
    if group:
        q = q.where(Order.group_id == group)
    if material:
        q = q.where(Order.items.any(OrderItem.material == material))
    rows = c.db.scalars(q.limit(300)).all()
    groups = c.db.scalars(select(Group).order_by(Group.name)).all()
    return render(c, "admin/orders.html", orders=rows, status=status, material=material, group=group, groups=groups,
                  mine=mine, unread=unread,
                  states=list(ORDER_STATES) + ["rejected", "cancelled"])


@router.get("/orders/{oid}")
def order(oid: int, c: Ctx = Depends(get_ctx)):
    staff(c)
    o = c.db.get(Order, oid)
    if o is None:
        raise HTTPError(404, "Order not found.")
    events = c.db.scalars(select(AuditLog).where(AuditLog.target == o.number).order_by(AuditLog.id)).all()
    staff_users = c.db.scalars(select(User).where(User.role.in_(("operator", "admin")), User.active.is_(True))
                               .order_by(User.name)).all()
    return render(c, "admin/order.html", o=o, events=events, staff_users=staff_users,
                  all_states=list(ORDER_STATES) + ["rejected", "cancelled"])


@router.post("/orders/{oid}/action")
def order_action(oid: int, c: Ctx = Depends(csrf_ctx), action: str = Form(""), note: str = Form(""),
                 assignee: int = Form(0), status: str = Form("")):
    u = staff(c)
    o = c.db.get(Order, oid)
    if o is None:
        raise HTTPError(404, "Order not found.")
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
        elif action == "mark_paid" and u.role == "admin":
            if o.payment_method != "twint" or o.payment_status == "paid":
                raise services.Refused("not a pending TWINT order")
            o.payment_status, o.paid_at = "paid", now()
            services.audit(c.db, u, "order.paid_manually", o.number, c.ip, note=note)
            services.maybe_queue(c.db, o)
        else:
            raise HTTPError(400, "unknown action")
    except services.Refused as ex:
        return redirect(f"/admin/orders/{oid}", str(ex), "bad")
    c.db.commit()
    workload.invalidate()
    return redirect(f"/admin/orders/{oid}", "Done.")


@router.get("/uploads/{uid}/file")
def upload_file(uid: int, c: Ctx = Depends(get_ctx)):
    staff(c)
    from .models import Upload
    up = c.db.get(Upload, uid)
    if up is None:
        raise HTTPError(404, "not found")
    return FileResponse(c.portal.cfg.data_dir / "uploads" / up.stored_name, media_type="application/octet-stream",
                        filename=up.original_name)


# ------------------------------------------------------------------ builds
@router.get("/builds")
def builds(c: Ctx = Depends(get_ctx), status: str = ""):
    staff(c)
    q = select(Build).order_by(Build.id.desc())
    if status:
        q = q.where(Build.status == status)
    rows = c.db.scalars(q.limit(200)).all()
    queues = {m: packing.queue(c.db, m) for m in catalog.MATERIALS}
    return render(c, "admin/builds.html", builds=rows, status=status, queues=queues,
                  pk=catalog.get(c.db, "packing"), vb=packing.box_volume_cm3(catalog.get(c.db, "packing")))


@router.post("/builds/plan")
def plan(c: Ctx = Depends(csrf_ctx), material: str = Form(""), force: str = Form("")):
    u = staff(c)
    if material and material not in catalog.MATERIALS:
        raise HTTPError(400, "bad material")
    services.enqueue(c.db, "plan", ref=f"manual-{material or 'all'}-{secrets.token_hex(2)}", material=material or None,
                     force=bool(force))
    services.audit(c.db, u, "build.plan_requested", material or "all", c.ip, force=bool(force))
    c.db.commit()
    return redirect("/admin/builds", "Planning started - the worker packs the build in the background.")


def get_build(c, bid):
    b = c.db.get(Build, bid)
    if b is None:
        raise HTTPError(404, "Build not found.")
    return b


@router.get("/builds/{bid}")
def build(bid: int, c: Ctx = Depends(get_ctx)):
    staff(c)
    b = get_build(c, bid)
    orders = services.orders_of_build(c.db, b)
    recs = c.db.scalars(select(QMRecord).where(QMRecord.build_id == b.id).order_by(QMRecord.id)).all()
    if b.status in ("post_processing", "qm", "done"):
        from . import qm
        made = False
        for it in {cp.item.id: cp.item for cp in b.copies if cp.placed}.values():
            if not it.plan:
                qm.make_plan(c.db, it)
                made = True
        if made:
            c.db.commit()
    return render(c, "admin/build.html", b=b, orders=orders, recs=recs, S=b.summary or {},
                  nxt=services.BUILD_NEXT.get(b.status))


@router.get("/builds/{bid}/layout.json")
def build_layout(bid: int, c: Ctx = Depends(get_ctx)):
    staff(c)
    b = get_build(c, bid)
    names = {}
    for cp in b.copies:
        if cp.placed:
            names[cp.knapsack_name] = dict(order=cp.item.order.number, item=cp.item.pos, copy=cp.copy_no,
                                           customer=cp.item.order.user.name, part=cp.item.name)
    S = b.summary or {}
    return dict(number=b.number, status=b.status, box=S.get("settings", {}).get("box") or [380, 284, 380],
                walls=[S.get("settings", {}).get(k) for k in ("wall_xy", "wall_z", "wall_top")],
                moves=b.edit_moves or [], copies=names, glb=f"/admin/builds/{b.id}/view.glb",
                colors=S.get("colors") or {}, editable=b.status == "review")


@router.get("/builds/{bid}/view.glb")
def build_glb(bid: int, c: Ctx = Depends(get_ctx)):
    staff(c)
    b = get_build(c, bid)
    f = (b.files or {}).get("glb")
    if f and Path(f).exists():
        return FileResponse(f, media_type="model/gltf-binary")
    raise HTTPError(404, "no 3D view")


@router.post("/builds/{bid}/validate")
async def build_validate(bid: int, request: Request, c: Ctx = Depends(csrf_ctx)):
    staff(c)
    b = get_build(c, bid)
    body = await request.json()
    import knapsack_edit as ke
    try:
        moves = ke.clean_moves(body.get("moves"))
        res = packing.validate(c.portal, b, moves)
    except (ValueError, LookupError) as ex:
        raise HTTPError(400, str(ex))
    return packing.jsonable(dict(ok=res["ok"], invalid=res["invalid"],
                                 parts=[dict(name=p["name"], ok=p["ok"], reasons=p["reasons"],
                                             min_gap_mm=p.get("min_gap_mm"), poses=p.get("poses"))
                                        for p in res["parts"]],
                                 summary={k: (res.get("summary") or {}).get(k) for k in
                                          ("used_height_mm", "min_gap_mm", "density", "placed")}))


@router.post("/builds/{bid}/save")
async def build_save(bid: int, request: Request, c: Ctx = Depends(csrf_ctx)):
    u = staff(c)
    b = get_build(c, bid)
    body = await request.json()
    try:
        packing.save_edit(c.portal, c.db, b, body.get("moves") or [], u)
    except (ValueError, LookupError, services.Refused) as ex:
        raise HTTPError(409, str(ex))
    c.db.commit()
    return {"ok": True}


@router.post("/builds/{bid}/action")
def build_action(bid: int, c: Ctx = Depends(csrf_ctx), action: str = Form(""), unit: str = Form(""),
                 notes: str = Form(""), start: str = Form("")):
    u = staff(c)
    b = get_build(c, bid)
    try:
        if action == "release":
            packing.release(c.portal, c.db, b, u)
        elif action == "notes":
            b.operator_notes = notes[:5000]
        elif action == "plan_start":
            from .app import to_utc
            if start:
                try:
                    b.planned_start = to_utc(datetime.strptime(start[:16], "%Y-%m-%dT%H:%M"))
                except ValueError:
                    raise services.Refused("date and time expected")
            else:
                b.planned_start = None
            services.audit(c.db, u, "build.planned_start", b.number, c.ip, start=start)
        elif action == "unit":
            b.build_unit = unit[:50]
        elif action == "cancel":
            services.set_build_status(c.db, b, "cancelled", u, c.ip)
        elif action == "repack":
            if b.status not in ("failed",):
                raise services.Refused("only failed builds are re-planned")
            services.enqueue(c.db, "plan", ref=f"repack-{b.id}", material=b.material, force=True)
        elif action in BUILD_STATES:
            if action == "printing" and unit:
                b.build_unit = unit[:50]
            services.set_build_status(c.db, b, action, u, c.ip)
        else:
            raise HTTPError(400, "unknown action")
    except (services.Refused, LookupError) as ex:
        return redirect(f"/admin/builds/{bid}", str(ex), "bad")
    c.db.commit()
    workload.invalidate()
    return redirect(f"/admin/builds/{bid}", "Done.")


@router.get("/builds/{bid}/file/{kind}")
def build_file(bid: int, kind: str, c: Ctx = Depends(get_ctx)):
    staff(c)
    b = get_build(c, bid)
    f = (b.files or {}).get(kind)
    if kind not in ("3mf", "step", "pdf", "csv", "json") or not f or not Path(f).exists():
        raise HTTPError(404, "not available")
    media = {"pdf": "application/pdf", "csv": "text/csv", "json": "application/json"}.get(kind, "application/octet-stream")
    return FileResponse(f, media_type=media, filename=f"{b.number}{'_report' if kind in ('pdf', 'csv', 'json') else ''}.{kind}")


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
    return render(c, "admin/group.html", g=g, free=free)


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
    else:
        raise HTTPError(400, "bad action")
    services.audit(c.db, u, f"group.{action}", g.name, c.ip, user=m_user.email)
    c.db.commit()
    return redirect(f"/admin/groups/{gid}", "Saved.")


@router.get("/users")
def users(c: Ctx = Depends(get_ctx), q: str = ""):
    staff(c, admin=True)
    s = select(User).order_by(User.created_at.desc())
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
                  site_model=(c.portal.cfg.data_dir / "site" / "site.glb").exists())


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
        for k in ("fill_target", "candidate_cap", "due_margin_days", "gap_mm"):
            pos(v[k], k)
        if not 0 < v["fill_target"] <= v["candidate_cap"] <= 0.5:
            raise ValueError("0 < fill_target <= candidate_cap <= 0.5")
        if v["gap_mm"] < 3:
            raise ValueError("gap_mm must be at least 3 mm (knapsack's C-GAP)")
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


@router.get("/audit")
def audit_log(c: Ctx = Depends(get_ctx)):
    staff(c, admin=True)
    rows = c.db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(300)).all()
    return render(c, "admin/audit.html", rows=rows)
