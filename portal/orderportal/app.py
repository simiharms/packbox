"""the web application: FastAPI, server-rendered Jinja2 pages, sessions, CSRF, security headers.

    from orderportal.app import create_app
    app = create_app()                      # reads PORTAL_* from the environment
"""
from __future__ import annotations

import base64
import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_, select
from starlette.middleware.base import BaseHTTPMiddleware

from . import __version__, security as sec
from .context import Portal
from .models import (BUILD_LABELS, PAYMENT_LABELS, STATE_LABELS, Popup, PopupSeen, Session, User, now)

log = logging.getLogger("portal.app")
HERE = Path(__file__).parent
IDLE = timedelta(hours=8)
ABSOLUTE = timedelta(days=7)
ANON_CSRF = "pcsrf"
# three.js (knapsack's vendored copy) is loaded as plain ES modules: the add-ons' bare 'three' imports are rewritten to
# the file's URL when they are served (see vendor_file), so no import map (an inline script) is needed - it failed in
# some browsers and blocked the upload page
VENDOR_THREE = "/vendor/three.module.min.js"
_BARE = re.compile(r"""(\bfrom\s*|\bimport\s*\(?\s*)(['"])three\2""")
FLASH = "pflash"


class HTTPError(Exception):
    def __init__(self, code, msg=""):
        self.code, self.msg = code, msg


class Redirect(Exception):
    def __init__(self, url):
        self.url = url


def cookie_name(cfg):
    return "__Host-psession" if cfg.secure_cookies else "psession"


def client_ip(request):
    cfg = request.app.state.portal.cfg
    if cfg.trust_proxy:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "")[:64]


# ------------------------------------------------------------------ sessions
def start_session(request, response, db, user):
    cfg = request.app.state.portal.cfg
    old = request.cookies.get(cookie_name(cfg))
    if old:                                            # rotate: the pre-login session never survives a login
        s = db.scalar(select(Session).where(Session.token_hash == sec.token_hash(old)))
        if s is not None:
            db.delete(s)
    tok = sec.new_token()
    db.add(Session(token_hash=sec.token_hash(tok), user_id=user.id, csrf_token=sec.new_token(24),
                   expires_at=now() + ABSOLUTE, ip=client_ip(request),
                   user_agent=(request.headers.get("user-agent") or "")[:300]))
    response.set_cookie(cookie_name(cfg), tok, httponly=True, samesite="lax", secure=cfg.secure_cookies, path="/",
                        max_age=int(ABSOLUTE.total_seconds()))


def end_session(request, response, db):
    cfg = request.app.state.portal.cfg
    tok = request.cookies.get(cookie_name(cfg))
    if tok:
        s = db.scalar(select(Session).where(Session.token_hash == sec.token_hash(tok)))
        if s is not None:
            db.delete(s)
    response.delete_cookie(cookie_name(cfg), path="/")


def load_session(request, db):
    cfg = request.app.state.portal.cfg
    tok = request.cookies.get(cookie_name(cfg))
    if not tok:
        return None
    s = db.scalar(select(Session).where(Session.token_hash == sec.token_hash(tok)))
    if s is None:
        return None
    t = now()
    if s.expires_at < t or s.last_seen_at + IDLE < t or not s.user.active:
        db.delete(s)
        db.commit()
        return None
    if (t - s.last_seen_at).total_seconds() > 60:
        s.last_seen_at = t
        db.commit()
    return s


# ------------------------------------------------------------------ middleware
def csp(cfg, frame_src=None):
    """the Content-Security-Policy of the portal's pages (frame_src: the knapsack page embeds knapsack's app)"""
    return ("default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'"
            + (" https://*.payrexx.com" if cfg.payment_provider == "payrexx" else "") + "; "
            + (f"frame-src {frame_src}; " if frame_src else "")
            + "frame-ancestors 'none'")


class Headers(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        cfg = request.app.state.portal.cfg
        anon = request.cookies.get(ANON_CSRF)
        request.state.anon_csrf = anon if anon and len(anon) >= 20 else sec.new_token(24)
        resp = await call_next(request)
        if not anon or anon != request.state.anon_csrf:
            resp.set_cookie(ANON_CSRF, request.state.anon_csrf, httponly=True, samesite="strict",
                            secure=cfg.secure_cookies, path="/")
        h = resp.headers
        h.setdefault("Content-Security-Policy", csp(cfg))
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if cfg.production:
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.url.path.startswith(("/admin", "/orders", "/account", "/approvals", "/api")):
            h.setdefault("Cache-Control", "no-store")
        return resp


# ------------------------------------------------------------------ request helpers (used by the routers)
class Ctx:
    """per-request: database session, session, user"""

    def __init__(self, request):
        self.request = request
        self.portal: Portal = request.app.state.portal
        self.db = self.portal.Session()
        self.session = load_session(request, self.db)
        self.user: User | None = self.session.user if self.session else None
        self.ip = client_ip(request)

    @property
    def csrf(self):
        return self.session.csrf_token if self.session else self.request.state.anon_csrf

    def close(self):
        self.db.close()

    async def check_csrf(self):
        r = self.request
        tok = r.headers.get("x-csrf-token")
        if tok is None:
            ctype = r.headers.get("content-type", "")
            if ctype.startswith(("application/x-www-form-urlencoded", "multipart/form-data")):
                tok = (await r.form()).get("csrf_token")
        if not tok or not sec.same(tok, self.csrf):
            raise HTTPError(403, "The form expired or came from another site. Please reload the page and try again.")

    def need_user(self, verified=False):
        if self.user is None:
            raise Redirect("/login?next=" + quote(self.request.url.path))
        if verified and not self.user.email_verified_at:
            raise Redirect("/account?verify=1")
        return self.user

    def need_staff(self, admin=False):
        u = self.need_user()
        if not u.staff or (admin and u.role != "admin"):
            raise HTTPError(403, "This page is for staff only.")
        return u

    def limit(self, name, key=None):
        n, w = sec.LIMITS[name]
        if not self.portal.limiter.hit(f"{name}:{key or self.ip}", n, w):
            raise HTTPError(429, "Too many requests - please wait a few minutes and try again.")


def flash(resp, msg, kind="ok"):
    v = base64.urlsafe_b64encode(json.dumps([kind, msg[:300]]).encode()).decode()
    resp.set_cookie(FLASH, v, httponly=True, samesite="lax", path="/", max_age=60)
    return resp


def redirect(url, msg=None, kind="ok"):
    r = RedirectResponse(url, status_code=303)
    if msg:
        flash(r, msg, kind)
    return r


def active_popups(db, user):
    if user is None:
        return []
    t = now()
    rows = db.scalars(select(Popup).where(Popup.active.is_(True), Popup.starts_at <= t, Popup.ends_at >= t)
                      .order_by(Popup.starts_at)).all()
    seen = set(db.scalars(select(PopupSeen.popup_id).where(PopupSeen.user_id == user.id)).all())
    gid = user.membership.group_id if user.membership else None
    return [p for p in rows if p.id not in seen and (p.target == "all" or (gid is not None and gid in (p.group_ids or [])))]


def first_order_ahead(db, user):
    """a customer without orders yet: messages show as a banner, not as a window in front of the first upload (v0.5)"""
    from .models import Order
    return not user.staff and db.scalar(select(Order.id).where(Order.user_id == user.id).limit(1)) is None


def render(ctx: Ctx, name, code=200, **kw):
    tpl = ctx.request.app.state.templates
    fl = None
    raw = ctx.request.cookies.get(FLASH)
    if raw:
        try:
            fl = json.loads(base64.urlsafe_b64decode(raw.encode()))
        except Exception:
            fl = None
    try:
        from . import workload
        nxt = workload.compute(ctx.db)["next_print"]
    except Exception:
        nxt = None
    popups = active_popups(ctx.db, ctx.user) if ctx.user and ctx.request.url.path != "/tutorial" \
        and ctx.request.query_params.get("tour") != "1" else []                  # no popup over a tour
    data = dict(request=ctx.request, user=ctx.user, csrf=ctx.csrf, flash=fl, cfg=ctx.portal.cfg, next_print=nxt,
                popups=popups, popup_banner=bool(popups) and first_order_ahead(ctx.db, ctx.user),
                STATE=STATE_LABELS,
                PAYMENT=PAYMENT_LABELS, BUILD=BUILD_LABELS, path=ctx.request.url.path)
    data.update(kw)
    resp = tpl.TemplateResponse(ctx.request, name, data, status_code=code)
    if raw:
        resp.delete_cookie(FLASH, path="/")
    return resp


TZ = {"zone": None}


def local(v):
    """a stored (naive UTC) time in the portal's time zone"""
    from datetime import timezone as _tz
    if v is None:
        return None
    z = TZ["zone"]
    return v.replace(tzinfo=_tz.utc).astimezone(z) if z else v


def to_utc(v):
    """a local time typed in a form -> naive UTC"""
    from datetime import timezone as _tz
    z = TZ["zone"]
    return v.replace(tzinfo=z).astimezone(_tz.utc).replace(tzinfo=None) if z else v


def fmt_dt(v, f="%d.%m.%Y %H:%M"):
    return local(v).strftime(f) if v else "–"


def fmt_stamp(st, by=True, f="%d.%m. %H:%M"):
    """a step's stamp {by, at (ISO, UTC)} as 'dd.mm. HH:MM · name' in local time"""
    if not st or not st.get("at"):
        return ""
    try:
        t = datetime.fromisoformat(str(st["at"])[:19])
    except ValueError:
        return ""
    return fmt_dt(t, f) + (f" · {st.get('by')}" if by and st.get("by") else "")


def fmt_chf(v):
    try:
        return f"{float(v):,.2f}".replace(",", "'")
    except (TypeError, ValueError):
        return "–"


def item_sugs(it, notes=False):
    """the suggestion rows of an order item for its material and finishes (warnings first; notes with notes=True)"""
    sug = (it.analysis or {}).get("suggestions") or {}
    rows = list(sug.get("general") or []) + list((sug.get("material") or {}).get(it.material) or [])
    for f in it.finishes or []:
        rows += list((sug.get("finish") or {}).get(f) or [])
    if not notes:
        rows = [r for r in rows if r.get("severity") != "info" or not r.get("title", "").startswith("Text")]
    order = {"block": 0, "warn": 1, "info": 2}
    return sorted(rows, key=lambda r: order.get(r.get("severity"), 3))


def create_app(portal: Portal | None = None, start_worker=None):
    portal = portal or Portal()
    try:
        from zoneinfo import ZoneInfo
        TZ["zone"] = ZoneInfo(portal.cfg.timezone)
    except Exception:
        TZ["zone"] = None
    app = FastAPI(title="3D print order portal", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.portal = portal
    tpl = Jinja2Templates(directory=str(HERE / "templates"))
    tpl.env.filters["dt"] = fmt_dt
    tpl.env.filters["chf"] = fmt_chf
    tpl.env.filters["d"] = lambda v: fmt_dt(v, "%d.%m.%Y")
    tpl.env.filters["local"] = local
    tpl.env.filters["stamp"] = fmt_stamp
    tpl.env.globals["now"] = now
    tpl.env.globals["version"] = __version__
    tpl.env.globals["item_sugs"] = item_sugs
    app.state.templates = tpl
    app.add_middleware(Headers)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    from . import config as _c
    vendor_dir = (_c.REPO_DIR / "web" / "vendor").resolve()
    vendor_cache = {}

    @app.get("/vendor/{rel:path}", include_in_schema=False)
    def vendor_file(rel: str):
        """knapsack's vendored three.js; the add-ons' bare 'three' imports point at the file itself"""
        f = (vendor_dir / rel).resolve()
        if vendor_dir not in f.parents or not f.is_file() or f.suffix not in (".js", ".txt"):
            raise HTTPError(404, "not found")
        if f not in vendor_cache:
            text = f.read_text(encoding="utf-8")
            if f.suffix == ".js":
                text = _BARE.sub(lambda m: f"{m.group(1)}{m.group(2)}{VENDOR_THREE}{m.group(2)}", text)
            vendor_cache[f] = text.encode("utf-8")
        media = "text/javascript; charset=utf-8" if f.suffix == ".js" else "text/plain; charset=utf-8"
        return Response(vendor_cache[f], media_type=media, headers={"Cache-Control": "public, max-age=3600"})

    @app.exception_handler(HTTPError)
    async def _http_error(request: Request, ex: HTTPError):
        if request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", "") \
                or request.headers.get("x-csrf-token"):
            return JSONResponse({"error": ex.msg}, status_code=ex.code)
        ctx = Ctx(request)
        try:
            return render(ctx, "error.html", code=ex.code, errcode=ex.code, message=ex.msg)
        finally:
            ctx.close()

    @app.exception_handler(Redirect)
    async def _redirect(request: Request, ex: Redirect):
        return RedirectResponse(ex.url, status_code=303)

    from . import web_auth, web_customer, web_admin, web_knapsack
    app.include_router(web_auth.router)
    app.include_router(web_customer.router)
    app.include_router(web_knapsack.router)
    app.include_router(web_admin.router)

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return RedirectResponse("/static/favicon.svg", status_code=301)

    @app.get("/healthz")
    def healthz():
        """run_portal.py asks it whether the program on its port is an order portal (and which)"""
        return {"ok": True, "app": "order-portal", "version": __version__,
                "control": bool(getattr(app.state, "control_token", None))}

    @app.post("/api/control/shutdown", include_in_schema=False)
    def control_shutdown(request: Request):
        """a newer start (run_portal.py) stops this portal: only from this computer, with the token run_portal.py
        wrote to the data folder (portal.pid, readable by this user only)"""
        tok = getattr(app.state, "control_token", None)
        server = getattr(app.state, "server", None)
        host = request.client.host if request.client else ""
        if not tok or server is None or host not in ("127.0.0.1", "::1") \
                or not sec.same(request.headers.get("x-portal-control", ""), tok):
            raise HTTPError(404, "not found")
        log.warning("stopped by a newer start of the portal")
        server.should_exit = True
        return {"ok": True}

    mode = portal.cfg.worker if start_worker is None else ("thread" if start_worker else "off")
    if portal.worker is None:
        from .worker import Worker
        portal.worker = Worker(portal)                 # mode off: not started, tests drive it with drain()
    if mode == "thread":
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def lifespan(_app):
            portal.worker.start()
            try:
                yield
            finally:
                portal.worker.stop()
        app.router.lifespan_context = lifespan
    return app


# ------------------------------------------------------------------ dependencies
def get_ctx(request: Request):
    c = Ctx(request)
    try:
        yield c
    finally:
        c.close()


async def _csrf(c):
    await c.check_csrf()
    return c


def csrf_ctx_dep():
    from fastapi import Depends

    async def dep(c: Ctx = Depends(get_ctx)):
        return await _csrf(c)
    return dep


csrf_ctx = csrf_ctx_dep()
