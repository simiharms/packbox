"""customer pages: home, ordering (upload, suggestions, quote, place), orders, payment, approvals, workload,
"Our workflow"."""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import or_, select

from . import catalog, guests, security as sec, services, suggestions, workload
from .app import Ctx, HTTPError, csrf_ctx, get_ctx, redirect, render, start_session
from .models import Group, Order, Payment, PaymentEvent, Upload, now
from .payments import ProviderError

router = APIRouter()


@router.get("/")
def home(c: Ctx = Depends(get_ctx)):
    """the first screen (v0.5): one way in - drop a part, see the price; no account needed"""
    return guests.ensure(c, render(c, "home.html", materials=catalog.MATERIALS, finishes=catalog.FINISHES,
                                   matrix=catalog.get(c.db, "finish_matrix"), ex=catalog.examples(c.db),
                                   lead=catalog.get(c.db, "packing")["deadline_days"],
                                   max_mb=c.portal.cfg.max_upload_mb))


@router.get("/workflow")
def workflow(c: Ctx = Depends(get_ctx)):
    site = catalog.get(c.db, "workflow")
    if (c.portal.cfg.data_dir / "site" / "site.glb").exists():
        site = dict(site, model="/workflow/site.glb")
    return render(c, "workflow.html", site=site)


@router.get("/workflow/site.glb")
def workflow_model(c: Ctx = Depends(get_ctx)):
    f = c.portal.cfg.data_dir / "site" / "site.glb"
    if not f.exists():
        raise HTTPError(404, "no site model")
    return FileResponse(f, media_type="model/gltf-binary")


@router.get("/workload")
def workload_page(c: Ctx = Depends(get_ctx)):
    """the workload (v0.6: for staff only): PA12 and TPU as build unit height"""
    from . import production
    c.need_staff()
    return render(c, "workload.html", w=workload.compute(c.db), units=production.unit_heights(c.db), P=production,
                  rule=production.worth_rule(c.db))


@router.get("/api/next-print")
def next_print(c: Ctx = Depends(get_ctx)):
    n = dict(workload.compute(c.db)["next_print"])
    n["at"] = n["at"].isoformat() + "Z" if n.get("at") else None
    return n


@router.get("/api/workload")
def workload_api(c: Ctx = Depends(get_ctx)):
    c.need_staff()
    w = workload.compute(c.db)
    return {m: {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in d.items()}
            for m, d in w["materials"].items()}


# ------------------------------------------------------------------ orders
def visible_order(c: Ctx, oid):
    """the customer's own order (staff: any). v0.6: a group admin opens another member's order only while it waits
    for their approval - customers never see somebody else's orders"""
    u = c.need_user()
    o = c.db.get(Order, oid)
    if o is None:
        raise HTTPError(404, "Order not found.")
    if o.user_id == u.id or u.staff or (services.can_approve(u, o) and services.waits_for_approval(o)):
        return o
    raise HTTPError(404, "Order not found.")


OPEN_STATES = ("received", "checked", "queued", "packed", "printing", "cooling", "post_processing", "qm", "ready")


@router.get("/orders")
def orders(c: Ctx = Depends(get_ctx)):
    """the customer's own orders: the current ones, then the previous ones (to order again)"""
    u = c.need_user()
    rows = c.db.scalars(select(Order).where(Order.user_id == u.id).order_by(Order.id.desc())).all()
    from . import production
    return render(c, "orders.html", current=[o for o in rows if o.status in OPEN_STATES],
                  previous=[o for o in rows if o.status not in OPEN_STATES], P=production,
                  when={o.id: production.when_text(c.db, o) for o in rows})


THUMB_NONE = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="8" '
              'fill="#1b2840"/><path d="M18 42l14-20 14 20z" fill="#3c4d6b"/></svg>')


@router.get("/orders/{oid}/thumb")
def order_thumb(oid: int, c: Ctx = Depends(get_ctx)):
    """a small picture of the order's first part (v0.6): the analysis' picture of it in its material"""
    o = visible_order(c, oid)
    it = o.items[0] if o.items else None
    img = (((it.analysis or {}).get("materials") or {}).get(it.material) or {}).get("image") if it else None
    f = c.portal.cfg.data_dir / "uploads" / img if img and "/" not in img and "\\" not in img else None
    head = {"Cache-Control": "private, max-age=86400"}
    if f is None or not f.exists():
        return Response(THUMB_NONE, media_type="image/svg+xml", headers=head)
    return FileResponse(f, media_type="image/png", headers=head)


@router.get("/reports")
def reports(c: Ctx = Depends(get_ctx)):
    u = c.need_user()
    rows = [o for o in c.db.scalars(select(Order).where(Order.user_id == u.id).order_by(Order.id.desc())).all()
            if o.report_path]
    return render(c, "reports.html", orders=rows)


@router.get("/design-check")
def design_check(c: Ctx = Depends(get_ctx)):
    """the playground - for guests too (v0.5: no account needed until the order)"""
    pending = page_uploads(c, "check")
    return guests.ensure(c, render(c, "design_check.html", uploads=pending, materials=catalog.MATERIALS,
                                   finishes=catalog.FINISHES, matrix=catalog.get(c.db, "finish_matrix"),
                                   max_mb=c.portal.cfg.max_upload_mb))


@router.get("/upload")
def upload_short():
    """the short link for posters and emails"""
    return redirect("/orders/new")


@router.get("/orders/new")
def new_order(c: Ctx = Depends(get_ctx)):
    """New order - for guests too (v0.5): they upload, get the price and order with TWINT, confirming their ETH
    address with a code at the checkout; a Kostenstelle needs a login"""
    pending = page_uploads(c, "order")
    pk = catalog.get(c.db, "packing")
    services.count(c.db, "view")
    c.db.commit()
    return guests.ensure(c, render(c, "order_new.html", uploads=pending, materials=catalog.MATERIALS,
                                   finishes=catalog.FINISHES, matrix=catalog.get(c.db, "finish_matrix"),
                                   prices=catalog.get(c.db, "prices"), lead=pk["deadline_days"],
                                   w=workload.compute(c.db), max_mb=c.portal.cfg.max_upload_mb,
                                   ex=catalog.examples(c.db)))


def page_uploads(c, purpose):
    """the open uploads of the visitor (user or guest) for one page"""
    if c.user is not None:
        return open_uploads(c.db, c.user, purpose)
    gk = guests.key(c)
    return guests.uploads(c.db, gk, purpose) if gk else []


def open_uploads(db, u, purpose, guest=None):
    """the user's (or with guest: the guest's) uploads not yet in an order, of one page: New order ('order') or
    Design check ('check')"""
    if guest:
        return guests.uploads(db, guest, purpose)
    return db.scalars(select(Upload).where(Upload.user_id == u.id, Upload.order_id.is_(None),
                                           Upload.purpose == purpose).order_by(Upload.id)).all()


def uploader(c: Ctx):
    """who uploads: (the user, None) when logged in, else (the guests' system user, the guest key); a visitor without
    a guest key (an old tab, cookies off) is asked to reload"""
    if c.user is not None:
        return c.user, None
    gk = guests.key(c)
    if gk is None:
        raise HTTPError(400, "Please reload the page to upload (cookies must be on), or log in.")
    return guests.system_user(c.db), gk


def upload_json(up: Upload):
    parts = []
    for p in up.parts or []:
        q = dict(p)
        q["counts"] = {m: suggestions.counts(p.get("suggestions") or {}, m) for m in catalog.MATERIALS}
        parts.append(q)
    return dict(id=up.id, name=up.original_name, size=up.size, status=up.status, error=up.error, parts=parts,
                prefill=up.prefill or None)


@router.post("/api/uploads")
async def upload(request: Request, c: Ctx = Depends(csrf_ctx)):
    u, gk = uploader(c)
    if gk:
        c.limit("guest_upload")                          # per network address
        c.limit("guest_upload_all", "all")               # and for all guests together (the disk)
    else:
        c.limit("upload", f"u{u.id}")
    form = await request.form()
    f = form.get("file")
    if f is None or not hasattr(f, "read"):
        raise HTTPError(400, "No file.")
    purpose = "check" if form.get("purpose") == "check" else "order"
    n_open = sum(1 for x in open_uploads(c.db, u, purpose, gk) if x.status != "failed")
    if n_open >= c.portal.cfg.max_files_per_order:
        raise HTTPError(400, f"{n_open} files are already waiting on this page - remove some (or press Remove all) "
                             f"to upload more (at most {c.portal.cfg.max_files_per_order} at a time).")
    name = sec.safe_name(f.filename or "part")
    stored = secrets.token_hex(16)
    path = c.portal.cfg.data_dir / "uploads" / stored
    cap = c.portal.cfg.max_upload_mb * 1_000_000
    h = hashlib.sha256()
    size, head = 0, b""
    with open(path, "wb") as out:
        while True:
            chunk = await f.read(1 << 20)
            if not chunk:
                break
            size += len(chunk)
            if size > cap:
                out.close()
                path.unlink(missing_ok=True)
                raise HTTPError(413, f"The file is larger than {c.portal.cfg.max_upload_mb} MB.")
            if len(head) < 4096:
                head += chunk[:4096 - len(head)]
            h.update(chunk)
            out.write(chunk)
    try:
        kind = sec.check_upload(name, head, path, size, cap, c.portal.cfg.max_triangles)
    except sec.UploadRejected as ex:
        path.unlink(missing_ok=True)
        raise HTTPError(400, str(ex))
    up = Upload(user_id=u.id, original_name=name, stored_name=stored, size=size, sha256=h.hexdigest(), kind=kind,
                purpose=purpose, guest_key=gk)
    c.db.add(up)
    c.db.flush()
    services.enqueue(c.db, "analyse", ref=up.id)
    services.audit(c.db, u, "upload", name, c.ip, size=size, kind=kind, guest=bool(gk))
    services.count(c.db, "upload")
    if gk:
        services.count(c.db, "upload_guest")
    c.db.commit()
    return upload_json(up)


def own_upload(c: Ctx, uid):
    """an upload of the visitor: the user's (staff: any), or the guest's by the guest key"""
    up = c.db.get(Upload, uid)
    u = c.user
    if up is not None and u is not None and (up.user_id == u.id and up.guest_key is None or u.staff):
        return up
    gk = guests.key(c) if u is None else None
    if up is not None and gk and up.guest_key == gk:
        return up
    raise HTTPError(404, "Upload not found.")


@router.post("/api/uploads/to-order")
def uploads_to_order(c: Ctx = Depends(csrf_ctx)):
    """Design check -> New order: the parts checked on the playground move to the order page"""
    u, gk = uploader(c)
    rows = open_uploads(c.db, u, "check", gk)
    for up in rows:
        up.purpose = "order"
    c.db.commit()
    return {"moved": len(rows)}


@router.post("/api/uploads/clear")
async def uploads_clear(request: Request, c: Ctx = Depends(csrf_ctx)):
    """Remove all: every upload of the page that is not in an order"""
    u, gk = uploader(c)
    body = await request.json()
    purpose = "check" if body.get("purpose") == "check" else "order"
    rows = open_uploads(c.db, u, purpose, gk)
    for up in rows:
        remove_upload_files(c.portal, up)
        c.db.delete(up)
    c.db.commit()
    return {"removed": len(rows)}


def remove_upload_files(portal, up):
    base = portal.cfg.data_dir / "uploads"
    for name in (up.stored_name, up.stored_name + ".step", up.stored_name + ".stl", up.stored_name + ".3mf"):
        (base / name).unlink(missing_ok=True)                 # the file and the alias the analysis reads
    for p in up.parts or []:
        for name in [p.get("glb")] + [md.get("image") for md in (p.get("materials") or {}).values()]:
            if name and "/" not in name and "\\" not in name:
                (base / name).unlink(missing_ok=True)


@router.get("/api/uploads/{uid}")
def upload_status(uid: int, c: Ctx = Depends(get_ctx)):
    return upload_json(own_upload(c, uid))


@router.delete("/api/uploads/{uid}")
def upload_delete(uid: int, c: Ctx = Depends(csrf_ctx)):
    up = own_upload(c, uid)
    if up.order_id is not None:
        raise HTTPError(409, "This file belongs to an order.")
    remove_upload_files(c.portal, up)
    c.db.delete(up)
    c.db.commit()
    return {"ok": True}


@router.get("/api/uploads/{uid}/image/{name}")
def upload_image(uid: int, name: str, c: Ctx = Depends(get_ctx)):
    up = own_upload(c, uid)
    names = {md.get("image") for p in up.parts or [] for md in (p.get("materials") or {}).values()}
    if name not in names:
        raise HTTPError(404, "no image")
    return FileResponse(c.portal.cfg.data_dir / "uploads" / name, media_type="image/png")


@router.get("/api/uploads/{uid}/part/{k}.glb")
def upload_glb(uid: int, k: int, c: Ctx = Depends(get_ctx)):
    """the part's 3D view (made at the analysis; for older uploads made now, once)"""
    up = own_upload(c, uid)
    if up.status != "ready" or not 0 <= k < len(up.parts or []):
        raise HTTPError(404, "no 3D view")
    base = c.portal.cfg.data_dir / "uploads"
    name = (up.parts[k] or {}).get("glb") or f"{up.stored_name}_p{k}.glb"
    f = base / name
    if not f.exists():
        from . import analysis
        try:
            t = analysis.load_template(c.portal.cfg.data_dir, up, k, {})
            if analysis.write_glb(t, f) is None:
                raise HTTPError(404, "the part is too large for the 3D view")
        except HTTPError:
            raise
        except Exception:
            raise HTTPError(404, "no 3D view")
    return FileResponse(f, media_type="model/gltf-binary")


from collections import OrderedDict as _OD
import threading as _th
_PARTS, _PARTS_LOCK = _OD(), _th.Lock()


def cached_part(portal, up, k):
    """the knapsack template of an uploaded part (a few kept in memory for the orientation checks)"""
    from . import analysis
    key = (up.id, k)
    with _PARTS_LOCK:
        t = _PARTS.get(key)
        if t is not None:
            _PARTS.move_to_end(key)
            return t
    cache = {}
    t = analysis.load_template(portal.cfg.data_dir, up, k, cache)
    with _PARTS_LOCK:
        _PARTS[key] = t
        while len(_PARTS) > 8:
            _PARTS.popitem(last=False)
    return t


@router.post("/api/uploads/{uid}/part/{k}/orient")
async def orient_check(uid: int, k: int, request: Request, c: Ctx = Depends(csrf_ctx)):
    """the print risks of the part in the customer's orientation, compared with the rule book's"""
    from . import analysis
    up = own_upload(c, uid)
    c.limit("quote", f"orient{c.user.id if c.user else c.ip}")
    if up.status != "ready" or not 0 <= k < len(up.parts or []):
        raise HTTPError(404, "unknown part")
    body = await request.json()
    mat = body.get("material") if body.get("material") in catalog.MATERIALS else "PA12"
    try:
        R = analysis.clean_rotation(body.get("R"))
    except ValueError as ex:
        raise HTTPError(400, str(ex))
    t = cached_part(c.portal, up, k)
    return packing_json(analysis.issues_in(t, R, mat))


def packing_json(d):
    from .util import jsonable
    return jsonable(d)


def _lines(body):
    lines = body.get("lines") if isinstance(body, dict) else None
    if not isinstance(lines, list) or len(lines) > 100:
        raise HTTPError(400, "lines expected")
    out = []
    for ln in lines:
        if not isinstance(ln, dict):
            raise HTTPError(400, "bad line")
        try:
            out.append(dict(upload_id=int(ln["upload_id"]), part_index=int(ln.get("part_index", 0)),
                            material=str(ln.get("material", "")), qty=int(ln.get("qty", 1)),
                            finishes=[str(f) for f in (ln.get("finishes") or [])][:2],
                            goal=str(ln.get("goal", "balanced")), holes_critical=bool(ln.get("holes_critical")),
                            grouped=bool(ln.get("grouped")),
                            critical_dims=ln.get("critical_dims") if isinstance(ln.get("critical_dims"), list) else [],
                            orientation=ln.get("orientation") if isinstance(ln.get("orientation"), dict) else {}))
        except (KeyError, TypeError, ValueError):
            raise HTTPError(400, "bad line")
    return out


@router.post("/api/quote")
async def quote(request: Request, c: Ctx = Depends(csrf_ctx)):
    u, gk = uploader(c)
    c.limit("quote", f"g{c.ip}" if gk else f"u{u.id}")
    body = await request.json()
    lines = _lines(body)
    pm = body.get("payment_method") if body.get("payment_method") in ("twint", "kostenstelle") else \
        (u.primary_group.payment_method if u.primary_group else "twint")
    if gk:
        pm = "twint"                                     # guests pay with TWINT (a Kostenstelle needs a login)
    try:
        q, _, _ = services.quote_lines(c.db, u, lines, pm, guest=gk)
    except services.Refused as ex:
        raise HTTPError(400, str(ex))
    return dict(q, payment_method=pm)


@router.get("/api/costcenter")
def costcenter_check(number: str = "", c: Ctx = Depends(get_ctx)):
    """is a Kostenstelle in the registry? Only its name and unit are shown (rate limited against enumeration)"""
    from . import costcenters
    u = c.need_user()
    c.limit("quote", f"ks{u.id}")
    cc, why = costcenters.lookup(c.db, number)
    if cc is None:
        return {"ok": False, "error": why}
    return {"ok": True, "number": cc.number, "name": cc.name, "unit": cc.unit}


@router.post("/api/client-error")
async def client_error(request: Request, c: Ctx = Depends(csrf_ctx)):
    """a script error or a failed upload in a visitor's browser (portal.js): into the audit log, with the browser"""
    c.limit("client_error")
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    clean = lambda v: re.sub(r"[\x00-\x1f\x7f]", " ", v)                 # no line breaks into the logs
    cut = lambda k, n=300: clean(str(body.get(k) or "")[:n])
    page = cut("page", 200)
    page = page if page.startswith("/") else ""                         # a path, never an order's number
    ua = clean((request.headers.get("user-agent") or "")[:200])
    services.audit(c.db, c.user, "browser.error", "browser", c.ip, page=page, kind=cut("kind", 20),
                   message=cut("message", 500), source=cut("source", 200), file=cut("file", 80), size=cut("size", 20),
                   type=cut("type", 60), browser=ua)
    c.db.commit()
    import logging
    logging.getLogger("portal.browser").warning("%s on %s: %s (%s)", cut("kind", 20), page, cut("message", 300), ua[:120])
    return {"ok": True}


@router.post("/api/guest/code")
async def guest_code(request: Request, c: Ctx = Depends(csrf_ctx)):
    """a guest's checkout: the code to their ETH address (the same answer whether an account exists or not)"""
    from . import email_login as el
    if c.user is not None:
        raise HTTPError(400, "You are logged in - place the order directly.")
    if guests.key(c) is None:
        raise HTTPError(400, "Please reload the page (cookies must be on).")
    body = await request.json()
    email = el.norm_email(str(body.get("email") or ""))
    c.limit("code_send")
    if not sec.valid_email(email):
        raise HTTPError(400, "Please enter a valid email address.")
    domains = c.portal.cfg.allowed_email_domains
    if not sec.email_allowed(email, domains):
        raise HTTPError(400, "Orders are open to ETH addresses (" + ", ".join("@" + d for d in domains) + ").")
    c.limit("code_email", email)
    el.deliver(c.db, c.portal.cfg, c.portal.mailer, email, "checkout", str(body.get("name") or ""), "", c.ip)
    services.count(c.db, "code")
    c.db.commit()
    return {"ok": True, "shown": el.mask(email), "minutes": el.MINUTES}


def guest_place(c: Ctx, body, lines, desired, comment):
    """a guest's order (TWINT): the code proves the address, the account is found or made (no password), the guest's
    uploads move to it, the order is placed and the guest is logged in - to pay and follow the order"""
    from . import email_login as el
    gk = guests.key(c)
    if gk is None:
        raise HTTPError(400, "Your guest session expired - please reload the page.")
    g = body.get("guest") if isinstance(body.get("guest"), dict) else {}
    email = el.norm_email(str(g.get("email") or ""))
    c.limit("code_check")
    try:
        row = el.check_code(c.db, c.portal.cfg, email, str(g.get("code") or ""), "checkout")
    except services.Refused as ex:
        c.db.commit()                                     # the wrong try counts
        raise HTTPError(400, str(ex))
    try:
        u = el.user_for(c.db, email, str(g.get("name") or "") or row.name, c.ip)
        guests.adopt_key(c.db, gk, u)
        o = services.place_order(c.db, u, lines, desired, comment, c.ip, payment_method="twint", cfg=c.portal.cfg)
    except services.Refused as ex:
        c.db.rollback()                                   # nothing happened: the code stays valid
        raise HTTPError(400, str(ex))
    u.last_login_at = now()
    resp = JSONResponse({"ok": True, "order": o.number, "url": f"/orders/{o.id}?pay=1"})
    start_session(c.request, resp, c.db, u)
    guests.forget(c, resp)
    services.audit(c.db, u, "login", u.email, c.ip, by="order code")
    services.count(c.db, "order_guest")
    c.db.commit()
    workload.invalidate()
    return resp


@router.post("/api/orders")
async def place(request: Request, c: Ctx = Depends(csrf_ctx)):
    body = await request.json()
    lines = _lines(body)
    desired = None
    if body.get("desired_date"):
        try:
            desired = datetime.strptime(str(body["desired_date"])[:10], "%Y-%m-%d")
        except ValueError:
            raise HTTPError(400, "bad date")
    if c.user is None:
        return guest_place(c, body, lines, desired, str(body.get("comment") or ""))
    u = c.user
    raw = str(body.get("group_id") or "").strip()
    if raw and not re.fullmatch(r"[0-9]{1,9}", raw):
        raise HTTPError(400, "Choose one of your project groups.")
    group_id = int(raw) if raw else None
    try:
        o = services.place_order(c.db, u, lines, desired, str(body.get("comment") or ""), c.ip,
                                 group_id=group_id,
                                 payment_method=str(body.get("payment_method") or "") or None,
                                 cost_center=str(body.get("cost_center") or "")[:40] or None, cfg=c.portal.cfg)
    except services.Refused as ex:
        raise HTTPError(400, str(ex))
    c.db.commit()
    workload.invalidate()
    return {"ok": True, "order": o.number, "url": f"/orders/{o.id}" + ("?pay=1" if o.payment_method == "twint" else "")}


@router.get("/orders/{oid}")
def order_page(oid: int, c: Ctx = Depends(get_ctx)):
    o = visible_order(c, oid)
    from .models import AuditLog
    from . import production
    events = [e for e in c.db.scalars(select(AuditLog).where(AuditLog.target == o.number).order_by(AuditLog.id)).all()
              if e.action in CUSTOMER_EVENTS]
    jobs = production.order_jobs(o)
    seen = [m for m in o.messages if not m.internal]
    # the panel opens by itself for what the print service wrote - not for the status lines of the steps
    unread = sum(1 for m in seen if not m.read_by_customer and m.kind == "message" and m.author_id is not None
                 and m.author_id != c.user.id) if o.user_id == c.user.id else 0
    plan_at = min((b.planned_start for b, _ in jobs if b.status == "planned" and b.planned_start), default=None)
    return render(c, "order.html", o=o, events=events, can_approve=services.can_approve(c.user, o),
                  matrix=catalog.get(c.db, "finish_matrix"), P=production, jobs=jobs,
                  ready_est=production.ready_when(c.db, o), plan_at=plan_at,
                  when=production.when_text(c.db, o), pickup=catalog.get(c.db, "pickup"),
                  n_msgs=len(seen), unread=unread)


# what the customer's order history lists (the backend shows everything)
CUSTOMER_EVENTS = {"order.placed", "order.checked", "order.approved", "order.paid", "order.paid_manually",
                   "order.queued", "order.state", "order.state_manual", "order.planned", "order.job_moved",
                   "order.ready", "order.shipped", "order.cancelled", "order.rejected"}


@router.post("/orders/{oid}/cancel")
def order_cancel(oid: int, c: Ctx = Depends(csrf_ctx), reason: str = Form("")):
    o = visible_order(c, oid)
    if o.user_id != c.user.id and not c.user.staff:
        raise HTTPError(403, "Only the person who placed the order can cancel it.")
    try:
        services.cancel(c.db, o, c.user, reason or "cancelled by the customer", c.ip)
    except services.Refused as ex:
        return redirect(f"/orders/{oid}", str(ex), "bad")
    c.db.commit()
    return redirect(f"/orders/{oid}", "The order was cancelled.")


@router.post("/orders/{oid}/again")
def order_again(oid: int, c: Ctx = Depends(csrf_ctx)):
    """Order again (v0.5): the order's files come back to New order as new uploads (analysed again), each part
    with its settings - material, finish, quantity, orientation, critical dimensions"""
    import shutil
    o = visible_order(c, oid)
    if o.user_id != c.user.id:
        raise HTTPError(403, "Only the person who placed the order can order it again.")
    c.limit("upload", f"u{c.user.id}")
    base = c.portal.cfg.data_dir / "uploads"
    made, missing = {}, []
    for it in o.items:
        src = c.db.get(Upload, it.upload_id)
        if src is None or not (base / src.stored_name).exists():
            missing.append(it.name)
            continue
        up = made.get(src.id)
        if up is None:
            stored = secrets.token_hex(16)
            shutil.copyfile(base / src.stored_name, base / stored)
            up = Upload(user_id=c.user.id, original_name=src.original_name, stored_name=stored, size=src.size,
                        sha256=src.sha256, kind=src.kind, purpose="order", prefill={})
            c.db.add(up)
            c.db.flush()
            services.enqueue(c.db, "analyse", ref=up.id)
            made[src.id] = up
        up.prefill = dict(up.prefill or {}, **{str(it.part_index): dict(
            material=it.material, finishes=list(it.finishes or []), qty=it.qty, goal=it.goal,
            holes_critical=bool(it.holes_critical), grouped=bool(it.grouped),
            critical_dims=[dict(text=d.get("text", ""), nominal=d.get("nominal", ""), tol=d.get("tol", ""))
                           for d in it.critical_dims or []],
            orientation=it.orientation or None)})
    services.audit(c.db, c.user, "order.again", o.number, c.ip, files=len(made))
    c.db.commit()
    if not made:
        return redirect(f"/orders/{oid}", "The files of this order are not kept any more - please upload them "
                                          "again.", "bad")
    return redirect("/orders/new", f"The parts of {o.number} are on the page again with their settings"
                    + (f" (not kept any more: {', '.join(missing)})" if missing else "") + ". Check them and order.")


@router.get("/orders/{oid}/report.pdf")
def order_report(oid: int, c: Ctx = Depends(get_ctx)):
    o = visible_order(c, oid)
    if not o.report_path or not Path(o.report_path).exists():
        raise HTTPError(404, "The report is not ready yet.")
    return FileResponse(o.report_path, media_type="application/pdf", filename=f"QM-report-{o.number}.pdf")


# ------------------------------------------------------------------ payment
@router.post("/orders/{oid}/pay")
def pay(oid: int, c: Ctx = Depends(csrf_ctx)):
    o = visible_order(c, oid)
    if o.user_id != c.user.id:
        raise HTTPError(403, "Only the person who placed the order pays it.")
    if o.payment_method != "twint" or o.payment_status not in ("pending", "failed"):
        return redirect(f"/orders/{oid}", "This order needs no payment.", "bad")
    if o.status in ("rejected", "cancelled"):
        return redirect(f"/orders/{oid}", "This order is closed.", "bad")
    amount = int(round(float(o.totals.get("gross", 0)) * 100))
    base = c.portal.cfg.base_url
    urls = dict(success=f"{base}/payments/return/{o.id}?r=success", failed=f"{base}/payments/return/{o.id}?r=failed",
                cancel=f"{base}/payments/return/{o.id}?r=cancel")
    try:
        ref, url = c.portal.provider.create_checkout(o.number, amount, o.currency, urls)
    except ProviderError as ex:
        return redirect(f"/orders/{oid}", f"The payment could not be started: {ex}", "bad")
    c.db.add(Payment(order_id=o.id, provider=c.portal.provider.name, provider_ref=ref, amount_rappen=amount,
                     currency=o.currency, status="pending", redirect_url=url, raw=dict(urls=urls)))
    services.audit(c.db, c.user, "payment.started", o.number, c.ip, ref=ref, amount=amount)
    c.db.commit()
    return redirect(url)


def settle(c: Ctx, pay_row: Payment, status: str):
    """apply a provider status (re-checked with the provider) to the payment and its order"""
    o = pay_row.order
    pay_row.updated_at = now()
    if status == "paid":
        amt = getattr(c.portal.provider, "amount_of", lambda r: None)(pay_row.provider_ref)
        if amt is not None and int(amt) != int(pay_row.amount_rappen):
            services.audit(c.db, None, "payment.amount_mismatch", o.number, ref=pay_row.provider_ref, amount=amt)
            pay_row.status = "failed"
            return
        pay_row.status = "paid"
        services.mark_paid(c.db, o, pay_row, c.ip)
    elif status in ("failed", "cancelled") and pay_row.status != "paid":
        pay_row.status = status
        if o.payment_status == "pending":
            o.payment_status = "failed" if status == "failed" else "pending"
        services.audit(c.db, None, f"payment.{status}", o.number, ref=pay_row.provider_ref)


@router.post("/payments/webhook/{provider}")
async def webhook(provider: str, request: Request, c: Ctx = Depends(get_ctx)):
    c.limit("webhook")
    P = c.portal
    if provider != P.provider.name:
        raise HTTPError(404, "unknown provider")
    body = await request.body()
    if len(body) > 200_000:
        raise HTTPError(413, "too large")
    try:
        ev = P.provider.parse_webhook({k.lower(): v for k, v in request.headers.items()}, body)
    except ProviderError as ex:
        services.audit(c.db, None, "payment.webhook_rejected", provider, c.ip, error=str(ex))
        c.db.commit()
        raise HTTPError(400, "rejected")
    if c.db.scalar(select(PaymentEvent).where(PaymentEvent.event_id == ev.event_id)) is not None:
        return {"ok": True, "duplicate": True}
    pay_row = c.db.scalar(select(Payment).where(Payment.provider == provider, Payment.provider_ref == ev.ref))
    c.db.add(PaymentEvent(provider=provider, event_id=ev.event_id, payment_id=pay_row.id if pay_row else None,
                          payload=ev.payload))
    if pay_row is not None:
        try:
            status = P.provider.fetch_status(ev.ref)          # never trust the webhook alone
        except ProviderError as ex:
            c.db.commit()
            raise HTTPError(502, f"status check failed: {ex}")
        settle(c, pay_row, status)
    c.db.commit()
    workload.invalidate()
    return {"ok": True}


@router.get("/payments/return/{oid}")
def pay_return(oid: int, r: str = "", c: Ctx = Depends(get_ctx)):
    o = visible_order(c, oid)
    pay_row = o.payments[-1] if o.payments else None
    if pay_row is not None and pay_row.status == "pending":
        try:
            settle(c, pay_row, c.portal.provider.fetch_status(pay_row.provider_ref))
            c.db.commit()
        except ProviderError:
            pass
    msg = {"success": "Thank you - your payment is being confirmed.", "cancel": "The payment was cancelled.",
           "failed": "The payment failed - you can try again."}.get(r, "")
    return redirect(f"/orders/{oid}", msg or None, "ok" if r == "success" else "bad")


# the mock provider's hosted page (development / tests only)
@router.get("/pay/mock/{ref}")
def mock_page(ref: str, c: Ctx = Depends(get_ctx)):
    if c.portal.provider.name != "mock":
        raise HTTPError(404, "not found")
    st = c.portal.provider.checkout(ref)
    if st is None:
        raise HTTPError(404, "unknown checkout")
    return render(c, "pay_mock.html", ref=ref, st=st)


@router.post("/pay/mock/{ref}")
def mock_action(ref: str, request: Request, c: Ctx = Depends(csrf_ctx), action: str = Form("")):
    P = c.portal
    if P.provider.name != "mock":
        raise HTTPError(404, "not found")
    st = P.provider.checkout(ref)
    if st is None:
        raise HTTPError(404, "unknown checkout")
    status = {"pay": "paid", "cancel": "cancelled", "fail": "failed"}.get(action)
    if status is None:
        raise HTTPError(400, "bad action")
    body, sig = P.provider.complete(ref, status)
    # deliver the webhook like the provider would (in-process, same code path as an HTTP delivery)
    import json as _json
    ev = P.provider.parse_webhook({"x-mock-signature": sig}, body)
    if c.db.scalar(select(PaymentEvent).where(PaymentEvent.event_id == ev.event_id)) is None:
        pay_row = c.db.scalar(select(Payment).where(Payment.provider == "mock", Payment.provider_ref == ref))
        c.db.add(PaymentEvent(provider="mock", event_id=ev.event_id, payment_id=pay_row.id if pay_row else None,
                              payload=_json.loads(body)))
        if pay_row is not None:
            settle(c, pay_row, P.provider.fetch_status(ref))
        c.db.commit()
    key = {"paid": "success", "cancelled": "cancel", "failed": "failed"}[status]
    return redirect(st["urls"][key].replace(P.cfg.base_url, "") or "/")


# ------------------------------------------------------------------ approvals (group admins)
@router.get("/approvals")
def approvals(c: Ctx = Depends(get_ctx)):
    u = c.need_user()
    if not u.is_group_admin:
        raise HTTPError(403, "Only group admins approve orders.")
    rows = c.db.scalars(select(Order).where(Order.group_id == u.membership.group_id,
                                            Order.payment_status == "awaiting_approval",
                                            Order.status.notin_(("rejected", "cancelled"))).order_by(Order.id)).all()
    done = c.db.scalars(select(Order).where(Order.group_id == u.membership.group_id, Order.approved_by == u.id,
                                            Order.user_id != u.id)                   # what this admin approved
                        .order_by(Order.id.desc()).limit(20)).all()
    return render(c, "approvals.html", orders=rows, done=done)


@router.post("/approvals/{oid}")
def approve(oid: int, c: Ctx = Depends(csrf_ctx), action: str = Form(""), reason: str = Form("")):
    u = c.need_user()
    o = c.db.get(Order, oid)
    if o is None or not services.can_approve(u, o):
        raise HTTPError(404, "Order not found.")
    try:
        if action == "approve":
            services.approve(c.db, o, u, ip=c.ip)
            msg = f"Order {o.number} approved for Kostenstelle {o.cost_center}."
        elif action == "reject":
            if not reason.strip():
                return redirect("/approvals", "Please give a reason for the rejection.", "bad")
            services.reject_approval(c.db, o, u, reason.strip(), c.ip)
            msg = f"Order {o.number} rejected."
        else:
            raise HTTPError(400, "bad action")
    except services.Refused as ex:
        return redirect("/approvals", str(ex), "bad")
    c.db.commit()
    workload.invalidate()
    return redirect("/approvals", msg)


# ------------------------------------------------------------------ chat (v0.2)
def message_json(m, staff):
    return dict(id=m.id, body=m.body, internal=m.internal, kind=m.kind, time=m.created_at.strftime("%d.%m.%Y %H:%M"),
                author=(m.author.name if m.author else "system"),
                side=("system" if m.author is None else "staff" if m.author.staff else "customer"),
                mine=False)


@router.get("/api/orders/{oid}/messages")
def messages(oid: int, c: Ctx = Depends(get_ctx), read: str = ""):
    """the chat; the customer's messages count as read only when shown (read=1: the panel is open, v0.6)"""
    o = visible_order(c, oid)
    staff = c.user.staff
    rows = [m for m in o.messages if staff or not m.internal]
    changed = False
    for m in rows:
        if staff and not m.read_by_staff:
            m.read_by_staff, changed = True, True
        if not staff and read == "1" and o.user_id == c.user.id and not m.read_by_customer:
            m.read_by_customer, changed = True, True
    if changed:
        c.db.commit()
    out = []
    for m in rows:
        d = message_json(m, staff)
        d["mine"] = m.author_id == c.user.id
        out.append(d)
    return {"messages": out, "staff": staff}


@router.post("/api/orders/{oid}/messages")
async def message_post(oid: int, request: Request, c: Ctx = Depends(csrf_ctx)):
    o = visible_order(c, oid)
    c.limit("quote", f"msg{c.user.id}")
    body = await request.json()
    try:
        services.post_message(c.db, o, c.user, str(body.get("body") or ""), bool(body.get("internal")))
    except services.Refused as ex:
        raise HTTPError(400, str(ex))
    c.db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ the interactive tutorial (v0.2)
TUTORIAL = Path(__file__).parent / "static" / "tutorial" / "sample.json"
_SAMPLE = {}


def sample_part():
    if "p" not in _SAMPLE:
        import json as _j
        _SAMPLE["p"] = _j.loads(TUTORIAL.read_text())
    return _SAMPLE["p"]


@router.get("/tutorial")
def tutorial(c: Ctx = Depends(get_ctx)):
    """a sandbox of the ordering pages with a sample part and coach marks: nothing is saved or ordered"""
    if c.user is not None and c.user.tutorial_done_at is None:
        c.user.tutorial_done_at = now()
        c.db.commit()
    pk = catalog.get(c.db, "packing")
    return render(c, "tutorial.html", sample=sample_part(), materials=catalog.MATERIALS, finishes=catalog.FINISHES,
                  matrix=catalog.get(c.db, "finish_matrix"), lead=pk["deadline_days"],
                  w=workload.compute(c.db))


@router.post("/tutorial/done")
def tutorial_done(c: Ctx = Depends(csrf_ctx)):
    u = c.need_user()
    if u.tutorial_done_at is None:
        u.tutorial_done_at = now()
        c.db.commit()
    return {"ok": True}


@router.post("/api/tutorial/quote")
async def tutorial_quote(request: Request, c: Ctx = Depends(csrf_ctx)):
    """the real price logic for the tutorial's sample part (no upload, no account needed)"""
    c.limit("quote", f"tq:{c.ip}")
    body = await request.json()
    p = sample_part()
    items = []
    for ln in (body.get("lines") or [])[:3]:
        items.append(dict(material=str(ln.get("material", "PA12")), finishes=[str(f) for f in (ln.get("finishes") or [])][:2],
                          qty=max(1, min(1000, int(ln.get("qty", 1) or 1))), volume_cm3=float(p["volume_cm3"]),
                          box_cm3=float(p["box_cm3"]), area_cm2=float(p["area_cm2"]), name=p["name"]))
    pm = "kostenstelle" if body.get("payment_method") == "kostenstelle" else "twint"
    try:
        q = catalog.quote(c.db, items, pm)
    except ValueError as ex:
        raise HTTPError(400, str(ex))
    return dict(q, payment_method=pm)


@router.post("/api/tutorial/orient")
async def tutorial_orient(request: Request, c: Ctx = Depends(csrf_ctx)):
    from . import analysis
    import knapsack_core as _pc
    c.limit("quote", f"to:{c.ip}")
    body = await request.json()
    try:
        R = analysis.clean_rotation(body.get("R"))
    except ValueError as ex:
        raise HTTPError(400, str(ex))
    mat = body.get("material") if body.get("material") in catalog.MATERIALS else "PA12"
    if "t" not in _SAMPLE:
        _SAMPLE["t"] = _pc.load_file(Path(__file__).parent / "tutorial_sample.stl", 1, "solid", None, "sample_bracket")[0]
    return packing_json(analysis.issues_in(_SAMPLE["t"], R, mat))
