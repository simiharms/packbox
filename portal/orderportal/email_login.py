"""login with a one-time code or link sent to the ETH address (v0.5): no password, no separate registration.

A customer enters their ETH address and gets an email with a 6-digit code and a link (valid 15 minutes, single
use). Entering the code - or opening the link and confirming - logs them in; an address without an account gets
one then (the address is proven by the code). A code (no link: it is typed into the order page) confirms a guest's
address at the checkout (TWINT orders without an account, see guests.py). Codes and links are stored only as
hashes; a code allows 5 tries, sending is rate limited per address and per network address, and the answers never
tell whether an account exists. Staff accounts (operators, admins) log in with their password only. A password stays
possible for customers (Account) and the password login stays as it was."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from sqlalchemy import select

from . import security as sec, services
from .models import EmailCode, User, now
from .services import Refused

MINUTES = 15
MAX_TRIES = 5
NO_PASSWORD = "!"                       # an account without a password (not an argon2 hash: never matches)


def _code_hash(secret, email, code):
    return hmac.new(secret.encode(), f"{email}:{code}".encode(), hashlib.sha256).hexdigest()


def norm_email(email):
    return (email or "").strip().lower()[:254]


def name_from_email(email):
    """'anna.muster@ethz.ch' -> 'Anna Muster' (the customer can change it in Account)"""
    local = email.split("@", 1)[0]
    parts = [p for p in re.split(r"[._\-+]+", local) if p and not p.isdigit()]
    return " ".join(p.capitalize() for p in parts)[:200] or local[:200]


def request_code(db, cfg, email, purpose="login", name="", next_="", ip="", invite=""):
    """a new code and link for the address: (code, link token). Earlier unused codes of the address and purpose
    stop working. The caller checks the domain and sends the email."""
    email = norm_email(email)
    for old in db.scalars(select(EmailCode).where(EmailCode.email == email, EmailCode.purpose == purpose,
                                                  EmailCode.used_at.is_(None))).all():
        old.used_at = now()
    code = f"{secrets.randbelow(1_000_000):06d}"
    link = sec.new_token()
    db.add(EmailCode(email=email, purpose=purpose, code_hash=_code_hash(cfg.secret_key, email, code),
                     link_hash=sec.token_hash(link), name=(name or "").strip()[:200], next=(next_ or "")[:300], invite=(invite or "").strip()[:40],
                     expires_at=now() + timedelta(minutes=MINUTES), ip=(ip or "")[:64]))
    return code, link


def deliver(db, cfg, mailer, email, purpose="login", name="", next_="", ip="", invite=""):
    """the code email to a (checked) address: a code for a customer or a new address, a hint to log in with the
    password for staff, nothing for a deactivated account - the caller shows the same page in every case"""
    u = db.scalar(select(User).where(User.email == email))
    if u is not None and u.active and u.staff:
        mailer.send(email, "Log in with your password",
                    "Someone asked for a code for your address. Staff accounts log in with their password: "
                    f"{cfg.base_url}/login?pw=1 (forgot it? {cfg.base_url}/password/forgot)\n")
    elif u is None or u.active:
        code, link = request_code(db, cfg, email, purpose, name, next_, ip, invite)
        mailer.send(email, *mail_text(cfg.base_url, code, link, purpose))


def check_code(db, cfg, email, code, purpose="login"):
    """the code row when the code is right (it is used up), else Refused"""
    email = norm_email(email)
    code = re.sub(r"\D", "", code or "")
    row = db.scalar(select(EmailCode).where(EmailCode.email == email, EmailCode.purpose == purpose,
                                            EmailCode.used_at.is_(None)).order_by(EmailCode.id.desc()))
    if row is None or row.expires_at < now():
        raise Refused("This code is not valid any more - ask for a new one.")
    if not hmac.compare_digest(row.code_hash, _code_hash(cfg.secret_key, email, code)):
        row.tries += 1
        if row.tries >= MAX_TRIES:
            row.used_at = now()
            raise Refused("Too many wrong codes - ask for a new one.")
        raise Refused(f"That code is not right - {MAX_TRIES - row.tries} tries left.")
    row.used_at = now()
    return row


def link_row(db, token, purpose=None):
    """the unused, unexpired code row of a link (not used up yet), or None"""
    row = db.scalar(select(EmailCode).where(EmailCode.link_hash == sec.token_hash(token or "")))
    if row is None or row.used_at is not None or row.expires_at < now() or (purpose and row.purpose != purpose):
        return None
    return row


def user_for(db, email, name="", ip=""):
    """the account of a proven address: found (and confirmed), or made now without a password. Refused for a
    deactivated account and for staff (they log in with their password)"""
    email = norm_email(email)
    u = db.scalar(select(User).where(User.email == email))
    if u is None:
        u = User(email=email, name=(name or "").strip()[:200] or name_from_email(email), password_hash=NO_PASSWORD,
                 role="customer", email_verified_at=now())
        db.add(u)
        db.flush()
        services.audit(db, u, "user.registered", u.email, ip, by="email code")
        return u
    if not u.active:
        raise Refused("This account is deactivated. Please contact the print service.")
    if u.staff:
        raise Refused("Staff accounts log in with their password.")
    u.email_verified_at = u.email_verified_at or now()
    return u


def has_password(u):
    return bool(u.password_hash) and u.password_hash != NO_PASSWORD


def mail_text(base_url, code, link, purpose):
    """(subject, body) of the code email; the checkout's has no link (the code is typed into the order page)"""
    pretty = f"{code[:3]} {code[3:]}"
    if purpose == "checkout":
        return (f"Your order code: {pretty}",
                f"Hello,\n\nyour code to confirm your email address and place your order:\n\n    {pretty}\n\n"
                f"Type it into the order page; it is valid for {MINUTES} minutes. Your account is made with the order "
                f"(no password needed) - you follow the order and get its QM report there.\n\nIf you did not order "
                f"anything, ignore this email - nothing is ordered without the code.\n")
    return (f"Your login code: {pretty}",
            f"Hello,\n\nyour code to log in to the 3D print order portal:\n\n    {pretty}\n\nIt is valid for "
            f"{MINUTES} minutes. Or open this link (best in the browser where you asked for the code - your uploads "
            f"there come along):\n{base_url}/login/link/{link}\n\nIf you did not ask for it, ignore this email - "
            f"nobody can log in without the code.\n")


def mask(email):
    """'anna.muster@ethz.ch' -> 'a…r@ethz.ch' (shown on the code page)"""
    local, _, dom = email.partition("@")
    return (local[:1] + "…" + local[-1:] if len(local) > 2 else local[:1] + "…") + "@" + dom
