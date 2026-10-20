"""accounts: register, email verification, login / logout, password reset, account page, joining a group"""
from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Form
from sqlalchemy import select

from . import security as sec
from . import services
from .app import Ctx, HTTPError, csrf_ctx, end_session, get_ctx, redirect, render, start_session
from .models import Token, User, now

router = APIRouter()
LOCK_AFTER, LOCK_FOR = 10, timedelta(minutes=15)


def safe_next(n):
    """only local paths (no open redirect)"""
    if not n or not n.startswith("/") or n.startswith("//") or urlparse(n).netloc or "\\" in n:
        return "/orders"
    return n


def issue_token(db, user, kind, hours):
    tok = sec.new_token()
    db.add(Token(user_id=user.id, kind=kind, token_hash=sec.token_hash(tok), expires_at=now() + timedelta(hours=hours)))
    return tok


def use_token(db, tok, kind):
    t = db.scalar(select(Token).where(Token.token_hash == sec.token_hash(tok or ""), Token.kind == kind))
    if t is None or t.used_at is not None or t.expires_at < now():
        return None
    t.used_at = now()
    return db.get(User, t.user_id)


def send_verify(c: Ctx, user):
    tok = issue_token(c.db, user, "verify", 24)
    c.portal.mailer.send(user.email, "Confirm your email address",
                         f"Hello {user.name},\n\nplease confirm your email address for the 3D print order portal:\n"
                         f"{c.portal.cfg.base_url}/verify/{tok}\n\nThe link is valid for 24 hours. If you did not "
                         f"register, ignore this email.\n")


@router.get("/register")
def register_page(c: Ctx = Depends(get_ctx), code: str = ""):
    return render(c, "register.html", invite=code[:20], form={})


@router.post("/register")
def register(c: Ctx = Depends(csrf_ctx), name: str = Form(""), email: str = Form(""), password: str = Form(""),
             password2: str = Form(""), code: str = Form(""), accept: str = Form("")):
    c.limit("register")
    email = email.strip().lower()
    name = name.strip()[:200]
    form = dict(name=name, email=email, code=code)
    err = None
    if not name:
        err = "Please enter your name."
    elif not sec.valid_email(email):
        err = "Please enter a valid email address."
    elif not sec.email_allowed(email, c.portal.cfg.allowed_email_domains):
        err = "Registration is open to ETH addresses only (" + ", ".join(
            "@" + d for d in c.portal.cfg.allowed_email_domains) + ")."
    elif password != password2:
        err = "The two passwords differ."
    elif not accept:
        err = "Please accept the terms of the print service."
    else:
        err = sec.password_problem(password, email, name)
    if err:
        return render(c, "register.html", code=400, error=err, form=form, invite=code)
    if c.db.scalar(select(User).where(User.email == email)) is not None:
        # do not reveal that the account exists: same answer, a hint by email instead
        c.portal.mailer.send(email, "Registration attempt",
                             "Someone tried to register with your email address. If it was you: you already have an "
                             f"account - log in or reset your password at {c.portal.cfg.base_url}/password/forgot\n")
        return render(c, "message.html", title="Check your inbox",
                      message="We sent you an email to confirm your address. Follow its link to finish the "
                              "registration.")
    u = User(email=email, name=name, password_hash=sec.hash_password(password), role="customer")
    c.db.add(u)
    c.db.flush()
    if code.strip():
        try:
            services.join_by_code(c.db, u, code)
        except services.Refused:
            pass                                         # the account page offers the code again
    send_verify(c, u)
    services.audit(c.db, u, "user.registered", u.email, c.ip)
    c.db.commit()
    return render(c, "message.html", title="Check your inbox",
                  message="We sent you an email to confirm your address. Follow its link to finish the registration.")


@router.get("/verify/{tok}")
def verify(tok: str, c: Ctx = Depends(get_ctx)):
    c.limit("verify")
    u = use_token(c.db, tok, "verify")
    if u is None:
        return render(c, "message.html", code=400, title="Link not valid",
                      message="This confirmation link is invalid or expired. Log in and request a new one.")
    u.email_verified_at = u.email_verified_at or now()
    services.audit(c.db, u, "user.verified", u.email, c.ip)
    c.db.commit()
    return redirect("/login", "Your email address is confirmed - you can log in now.")


@router.post("/verify/resend")
def verify_resend(c: Ctx = Depends(csrf_ctx)):
    u = c.need_user()
    c.limit("forgot", f"verify:{u.id}")
    if not u.email_verified_at:
        send_verify(c, u)
        c.db.commit()
    return redirect("/account", "We sent you a new confirmation link.")


@router.get("/login")
def login_page(c: Ctx = Depends(get_ctx), next: str = ""):
    return render(c, "login.html", next=safe_next(next), email="")


@router.post("/login")
def login(c: Ctx = Depends(csrf_ctx), email: str = Form(""), password: str = Form(""), next: str = Form("")):
    email = email.strip().lower()
    c.limit("login")
    c.limit("login_account", email)
    u = c.db.scalar(select(User).where(User.email == email))
    bad = render(c, "login.html", code=400, error="Email or password is wrong.", next=safe_next(next), email=email)
    if u is None:
        sec.burn_time(password)
        return bad
    if u.locked_until and u.locked_until > now():
        sec.burn_time(password)
        return render(c, "login.html", code=429, next=safe_next(next), email=email,
                      error="Too many failed attempts: the account is locked for a few minutes.")
    ok, rehash = sec.verify_password(u.password_hash, password)
    if not ok or not u.active:
        u.failed_logins += 1
        if u.failed_logins >= LOCK_AFTER:
            u.locked_until, u.failed_logins = now() + LOCK_FOR, 0
            services.audit(c.db, u, "user.locked", u.email, c.ip)
        services.audit(c.db, u, "login.failed", u.email, c.ip)
        c.db.commit()
        return bad
    if rehash:
        u.password_hash = sec.hash_password(password)
    u.failed_logins, u.locked_until, u.last_login_at = 0, None, now()
    target = safe_next(next)
    if u.staff and target == "/orders":
        target = "/admin"
    resp = redirect(target)
    start_session(c.request, resp, c.db, u)
    services.audit(c.db, u, "login", u.email, c.ip)
    c.db.commit()
    return resp


@router.post("/logout")
def logout(c: Ctx = Depends(csrf_ctx)):
    resp = redirect("/", "You are logged out.")
    end_session(c.request, resp, c.db)
    c.db.commit()
    return resp


@router.get("/password/forgot")
def forgot_page(c: Ctx = Depends(get_ctx)):
    return render(c, "forgot.html")


@router.post("/password/forgot")
def forgot(c: Ctx = Depends(csrf_ctx), email: str = Form("")):
    c.limit("forgot")
    email = email.strip().lower()
    c.limit("forgot", f"acct:{email}")
    u = c.db.scalar(select(User).where(User.email == email))
    if u is not None and u.active:
        tok = issue_token(c.db, u, "reset", 1)
        c.portal.mailer.send(u.email, "Reset your password",
                             f"Hello {u.name},\n\nreset your password here (valid for 1 hour):\n"
                             f"{c.portal.cfg.base_url}/password/reset/{tok}\n\nIf you did not ask for it, ignore "
                             f"this email; your password stays as it is.\n")
        services.audit(c.db, u, "password.reset_requested", u.email, c.ip)
        c.db.commit()
    return render(c, "message.html", title="Check your inbox",
                  message="If an account exists for this address, we sent a link to reset the password.")


@router.get("/password/reset/{tok}")
def reset_page(tok: str, c: Ctx = Depends(get_ctx)):
    return render(c, "reset.html", tok=tok)


@router.post("/password/reset/{tok}")
def reset(tok: str, c: Ctx = Depends(csrf_ctx), password: str = Form(""), password2: str = Form("")):
    c.limit("verify")
    t = c.db.scalar(select(Token).where(Token.token_hash == sec.token_hash(tok), Token.kind == "reset"))
    if t is None or t.used_at is not None or t.expires_at < now():
        return render(c, "message.html", code=400, title="Link not valid",
                      message="This reset link is invalid or expired. Request a new one.")
    u = c.db.get(User, t.user_id)
    err = "The two passwords differ." if password != password2 else sec.password_problem(password, u.email, u.name)
    if err:
        return render(c, "reset.html", code=400, tok=tok, error=err)
    t.used_at = now()
    u.password_hash = sec.hash_password(password)
    u.failed_logins, u.locked_until = 0, None
    u.email_verified_at = u.email_verified_at or now()      # the link proves the address
    from .models import Session
    for s in c.db.scalars(select(Session).where(Session.user_id == u.id)).all():
        c.db.delete(s)                                       # every session ends with a reset
    services.audit(c.db, u, "password.reset", u.email, c.ip)
    c.db.commit()
    return redirect("/login", "Your password was changed - please log in.")


@router.get("/account")
def account(c: Ctx = Depends(get_ctx)):
    c.need_user()
    return render(c, "account.html")


@router.post("/account/password")
def change_password(c: Ctx = Depends(csrf_ctx), current: str = Form(""), password: str = Form(""),
                    password2: str = Form("")):
    u = c.need_user()
    c.limit("login_account", u.email)
    ok, _ = sec.verify_password(u.password_hash, current)
    err = None if ok else "The current password is wrong."
    err = err or ("The two passwords differ." if password != password2 else sec.password_problem(password, u.email))
    if err:
        return render(c, "account.html", code=400, error=err)
    u.password_hash = sec.hash_password(password)
    from .models import Session
    for s in c.db.scalars(select(Session).where(Session.user_id == u.id, Session.id != c.session.id)).all():
        c.db.delete(s)
    services.audit(c.db, u, "password.changed", u.email, c.ip)
    c.db.commit()
    return redirect("/account", "Your password was changed.")


@router.post("/account/join")
def join(c: Ctx = Depends(csrf_ctx), code: str = Form("")):
    u = c.need_user()
    c.limit("verify", f"join:{u.id}")
    try:
        g = services.join_by_code(c.db, u, code)
    except services.Refused as ex:
        return render(c, "account.html", code=400, error=str(ex))
    c.db.commit()
    return redirect("/account", f"You joined {g.name}.")


@router.post("/popups/{pid}/seen")
def popup_seen(pid: int, c: Ctx = Depends(csrf_ctx)):
    from .models import Popup, PopupSeen
    u = c.need_user()
    if c.db.get(Popup, pid) is None:
        raise HTTPError(404, "unknown message")
    if c.db.scalar(select(PopupSeen).where(PopupSeen.popup_id == pid, PopupSeen.user_id == u.id)) is None:
        c.db.add(PopupSeen(popup_id=pid, user_id=u.id))
        c.db.commit()
    return {"ok": True}
