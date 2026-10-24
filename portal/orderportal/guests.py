"""guests (v0.5): upload, get the price and order with TWINT without an account.

A visitor of New order (or Design check, or the home page's drop zone) gets a guest key: a random cookie, valid
24 hours. Their uploads are stored with the key's hash and belong to the portal's system user "guest" (inactive, it
never logs in) until the guest gives their ETH address at the checkout: the code sent there proves the address, the
account is found or made (no password), the uploads move to it, the order is placed with TWINT and the guest is
logged in (to pay and follow the order). A Kostenstelle needs a login - the group and the registry decide it. A
login in the same browser takes the guest's uploads along. Guest uploads nobody ordered are deleted after 24 hours."""
from __future__ import annotations

import logging
import re
from datetime import timedelta

from sqlalchemy import select

from . import security as sec
from .models import Upload, User, now

log = logging.getLogger("portal.guests")
COOKIE = "pguest"
KEEP = timedelta(hours=24)
SYSTEM_EMAIL = "guest@portal.invalid"
_KEY = re.compile(r"^[A-Za-z0-9_-]{30,80}$")


def system_user(db):
    """the inactive user that owns the guests' uploads (an upload needs a user)"""
    u = db.scalar(select(User).where(User.email == SYSTEM_EMAIL))
    if u is None:
        u = User(email=SYSTEM_EMAIL, name="Guest (no account)", password_hash="!", role="guest", active=False)
        db.add(u)
        db.flush()
    return u


def raw_key(c):
    k = c.request.cookies.get(COOKIE) or ""
    return k if _KEY.match(k) else None


def key(c):
    """the hash of the visitor's guest key (what the uploads store), or None"""
    k = raw_key(c)
    return sec.token_hash(k) if k else None


def ensure(c, resp):
    """a guest key for an anonymous visitor of a page that uploads (set on the page's response)"""
    if c.user is None and raw_key(c) is None:
        resp.set_cookie(COOKIE, sec.new_token(), httponly=True, samesite="lax", secure=c.portal.cfg.secure_cookies,
                        path="/", max_age=int(KEEP.total_seconds()))
    return resp


def forget(c, resp):
    if c.request.cookies.get(COOKIE):
        resp.delete_cookie(COOKIE, path="/")
    return resp


def uploads(db, gkey, purpose=None):
    """the guest's uploads that are not in an order"""
    q = select(Upload).where(Upload.guest_key == gkey, Upload.order_id.is_(None))
    if purpose:
        q = q.where(Upload.purpose == purpose)
    return db.scalars(q.order_by(Upload.id)).all()


def adopt_key(db, gkey, u):
    """the guest's uploads become u's: [uploads]"""
    rows = uploads(db, gkey) if gkey else []
    for up in rows:
        up.user_id, up.guest_key = u.id, None
    return rows


def adopt(c, u):
    """at a login: the uploads of this browser's guest key come along"""
    return adopt_key(c.db, key(c), u)


def cleanup(portal, db, older=KEEP):
    """guest uploads nobody ordered, older than 24 hours: deleted with their files; the number"""
    from .web_customer import remove_upload_files
    rows = db.scalars(select(Upload).where(Upload.guest_key.is_not(None), Upload.order_id.is_(None),
                                           Upload.created_at < now() - older)).all()
    for up in rows:
        remove_upload_files(portal, up)
        db.delete(up)
    if rows:
        log.info("removed %d guest uploads older than %s", len(rows), older)
    return len(rows)
