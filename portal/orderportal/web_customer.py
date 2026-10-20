"""customer pages: home, ordering (upload, suggestions, quote, place), orders, payment, approvals, workload,
"Our workflow"."""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import or_, select

from . import catalog, security as sec, services, suggestions, workload
from .app import Ctx, HTTPError, csrf_ctx, get_ctx, redirect, render
from .models import Group, Order, Payment, PaymentEvent, Upload, now
from .payments import ProviderError

router = APIRouter()


@router.get("/")
def home(c: Ctx = Depends(get_ctx)):
    return render(c, "home.html", materials=catalog.MATERIALS, finishes=catalog.FINISHES,
                  matrix=catalog.get(c.db, "finish_matrix"))


@router.get("/workflow")
def workflow(c: Ctx = Depends(get_ctx)):
    return render(c, "workflow.html")


@router.get("/workload")
def workload_page(c: Ctx = Depends(get_ctx)):
    return render(c, "workload.html", w=workload.compute(c.db))


@router.get("/api/workload")
def workload_api(c: Ctx = Depends(get_ctx)):
    w = workload.compute(c.db)
    return {m: {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in d.items()}
            for m, d in w["materials"].items()}


# ------------------------------------------------------------------ orders
def visible_order(c: Ctx, oid):
    u = c.need_user()
    o = c.db.get(Order, oid)
    if o is None:
        raise HTTPError(404, "Order not found.")
    if o.user_id == u.id or u.staff or (u.is_group_admin and u.membership.group_id == o.group_id):
        return o
    raise HTTPError(404, "Order not found.")


@router.get("/orders")
def orders(c: Ctx = Depends(get_ctx)):
    u = c.need_user()
    q = select(Order).where(Order.user_id == u.id)
    if u.is_group_admin:
        q = select(Order).where(or_(Order.user_id == u.id, Order.group_id == u.membership.group_id))
    rows = c.db.scalars(q.order_by(Order.id.desc())).all()
    return render(c, "orders.html", orders=rows)


@router.get("/orders/new")
def new_order(c: Ctx = Depends(get_ctx)):
    u = c.need_user()
    pending = c.db.scalars(select(Upload).where(Upload.user_id == u.id, Upload.order_id.is_(None))
                           .order_by(Upload.id)).all()
    pk = catalog.get(c.db, "packing")
    return render(c, "order_new.html", uploads=pending, materials=catalog.MATERIALS, finishes=catalog.FINISHES,
                  matrix=catalog.get(c.db, "finish_matrix"), prices=catalog.get(c.db, "prices"),
                  lead=pk["standard_lead_workdays"], w=workload.compute(c.db), max_mb=c.portal.cfg.max_upload_mb)


def upload_json(up: Upload):
    parts = []
    for p in up.parts or []:
        q = dict(p)
        q["counts"] = {m: suggestions.counts(p.get("suggestions") or {}, m) for m in catalog.MATERIALS}
        parts.append(q)
    return dict(id=up.id, name=up.original_name, size=up.size, status=up.status, error=up.error, parts=parts)


@router.post("/api/uploads")
async def upload(request: Request, c: Ctx = Depends(csrf_ctx)):
    u = c.need_user()
    c.limit("upload", f"u{u.id}")
    form = await request.form()
    f = form.get("file")
    if f is None or not hasattr(f, "read"):
        raise HTTPError(400, "No file.")
    n_open = len(c.db.scalars(select(Upload.id).where(Upload.user_id == u.id, Upload.order_id.is_(None))).all())
    if n_open >= c.portal.cfg.max_files_per_order:
        raise HTTPError(400, f"At most {c.portal.cfg.max_files_per_order} files per order.")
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
    up = Upload(user_id=u.id, original_name=name, stored_name=stored, size=size, sha256=h.hexdigest(), kind=kind)
    c.db.add(up)
    c.db.flush()
    services.enqueue(c.db, "analyse", ref=up.id)
    services.audit(c.db, u, "upload", name, c.ip, size=size, kind=kind)
    c.db.commit()
    return upload_json(up)


def own_upload(c: Ctx, uid):
    u = c.need_user()
    up = c.db.get(Upload, uid)
    if up is None or (up.user_id != u.id and not u.staff):
        raise HTTPError(404, "Upload not found.")
    return up


@router.get("/api/uploads/{uid}")
def upload_status(uid: int, c: Ctx = Depends(get_ctx)):
    return upload_json(own_upload(c, uid))


@router.delete("/api/uploads/{uid}")
def upload_delete(uid: int, c: Ctx = Depends(csrf_ctx)):
    up = own_upload(c, uid)
    if up.order_id is not None:
        raise HTTPError(409, "This file belongs to an order.")
    (c.portal.cfg.data_dir / "uploads" / up.stored_name).unlink(missing_ok=True)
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
                            grouped=bool(ln.get("grouped"))))
        except (KeyError, TypeError, ValueError):
            raise HTTPError(400, "bad line")
    return out


@router.post("/api/quote")
async def quote(request: Request, c: Ctx = Depends(csrf_ctx)):
    u = c.need_user()
    c.limit("quote", f"u{u.id}")
    lines = _lines(await request.json())
    pm = u.group.payment_method if u.group else "twint"
    try:
        q, _, _ = services.quote_lines(c.db, u, lines, pm)
    except services.Refused as ex:
        raise HTTPError(400, str(ex))
    return dict(q, payment_method=pm)


@router.post("/api/orders")
async def place(request: Request, c: Ctx = Depends(csrf_ctx)):
    u = c.need_user()
    body = await request.json()
    lines = _lines(body)
    desired = None
    if body.get("desired_date"):
        try:
            desired = datetime.strptime(str(body["desired_date"])[:10], "%Y-%m-%d")
        except ValueError:
            raise HTTPError(400, "bad date")
    try:
        o = services.place_order(c.db, u, lines, desired, str(body.get("comment") or ""), c.ip)
    except services.Refused as ex:
        raise HTTPError(400, str(ex))
    c.db.commit()
    workload.invalidate()
    return {"ok": True, "order": o.number, "url": f"/orders/{o.id}" + ("?pay=1" if o.payment_method == "twint" else "")}


@router.get("/orders/{oid}")
def order_page(oid: int, c: Ctx = Depends(get_ctx)):
    o = visible_order(c, oid)
    from .models import AuditLog
    events = c.db.scalars(select(AuditLog).where(AuditLog.target == o.number).order_by(AuditLog.id)).all()
    return render(c, "order.html", o=o, events=events, can_approve=services.can_approve(c.user, o),
                  matrix=catalog.get(c.db, "finish_matrix"))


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
    done = c.db.scalars(select(Order).where(Order.group_id == u.membership.group_id,
                                            Order.payment_status.in_(("approved", "rejected")))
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
