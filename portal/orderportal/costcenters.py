"""the registry of valid ETH Kostenstellen (SPEC 7): imported from ETH's list as CSV in the backend, or synced from
ETH's database with a read-only SQL query (PORTAL_KS_SQL_URL / PORTAL_KS_SQL_QUERY). An order on a Kostenstelle that
is in the registry, active and not expired is accepted at once (decision 13.3, v0.2)."""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime

from sqlalchemy import func, select

from .models import CostCenter, now

ALIASES = {
    "number": ("number", "kostenstelle", "ks", "cost_center", "costcenter", "nr", "kst", "psp"),
    "name": ("name", "bezeichnung", "description", "title"),
    "unit": ("unit", "department", "departement", "org", "organisation", "einheit"),
    "owner_name": ("owner_name", "owner", "responsible", "verantwortlich", "kostenstellenverantwortlich"),
    "owner_email": ("owner_email", "email", "e-mail", "mail", "responsible_email"),
    "valid_until": ("valid_until", "gueltig_bis", "gültig_bis", "valid_to", "end", "bis"),
    "active": ("active", "aktiv", "status"),
}


def norm(number: str) -> str:
    """a Kostenstelle as typed by a customer, compared without spaces, dots and case"""
    return re.sub(r"[\s.]", "", str(number or "")).upper()[:40]


def key_of(number: str) -> str:
    """the number without any separator: '1-234 567', '1234567' and '1.234.567' are the same Kostenstelle"""
    return re.sub(r"[^0-9A-Z]", "", norm(number))


def lookup(db, number):
    """(CostCenter or None, reason when not usable)"""
    n = norm(number)
    if not n:
        return None, "Please enter your Kostenstelle."
    cc = db.get(CostCenter, n) or db.scalar(select(CostCenter).where(CostCenter.key == key_of(n)))
    if cc is None:
        return None, f"Kostenstelle {n} is not in the list of ETH Kostenstellen we have. Check the number with your " \
                     f"institute's administration, or pay with TWINT."
    if not cc.active or (cc.valid_until is not None and cc.valid_until < now()):
        return None, f"Kostenstelle {n} is no longer active."
    return cc, ""


def count(db):
    return db.scalar(select(func.count()).select_from(CostCenter)) or 0


def _date(v):
    v = str(v or "").strip()
    for f in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(v, f)
        except ValueError:
            pass
    return None


def _active(v):
    v = str(v if v is not None else "1").strip().lower()
    return v not in ("0", "no", "nein", "false", "inactive", "inaktiv", "closed", "geschlossen")


def upsert(db, rows, source, replace=False):
    """rows: dicts with the ALIASES keys; replace=True deactivates every number of this source not in rows"""
    seen, n_new, n_upd = set(), 0, 0
    for r in rows:
        n = norm(r.get("number"))
        if not n or n in seen:
            continue
        seen.add(n)
        cc = db.get(CostCenter, n)
        if cc is None:
            cc = CostCenter(number=n)
            db.add(cc)
            n_new += 1
        else:
            n_upd += 1
        cc.key = key_of(n)
        cc.name = str(r.get("name") or "")[:300]
        cc.unit = str(r.get("unit") or "")[:200]
        cc.owner_name = str(r.get("owner_name") or "")[:200]
        cc.owner_email = str(r.get("owner_email") or "")[:254]
        cc.valid_until = r.get("valid_until") if isinstance(r.get("valid_until"), datetime) else _date(r.get("valid_until"))
        cc.active = _active(r.get("active"))
        cc.source, cc.imported_at = source, now()
    n_off = 0
    if replace:
        for cc in db.scalars(select(CostCenter).where(CostCenter.source == source)).all():
            if cc.number not in seen and cc.active:
                cc.active = False
                n_off += 1
    return dict(new=n_new, updated=n_upd, deactivated=n_off, rows=len(seen))


def parse_csv(text):
    """rows of a CSV export (';' or ',' or tab separated; header names in English or German, see ALIASES)"""
    text = text.lstrip("﻿")
    try:
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=";,\t")
    except csv.Error:
        dialect = csv.excel
        dialect.delimiter = ";"
    rd = csv.reader(io.StringIO(text), dialect)
    rows = list(rd)
    if not rows:
        raise ValueError("the file is empty")
    head = [h.strip().lower() for h in rows[0]]
    idx = {}
    for key, names in ALIASES.items():
        for i, h in enumerate(head):
            if h in names:
                idx[key] = i
                break
    if "number" not in idx:
        raise ValueError("no column with the Kostenstelle number (header: number / kostenstelle / ks)")
    out = []
    for r in rows[1:]:
        if not any(x.strip() for x in r):
            continue
        out.append({k: (r[i].strip() if i < len(r) else "") for k, i in idx.items()})
    return out


def sync_sql(db, url, query):
    """read the registry from ETH's database (a read-only account; the query returns columns named as ALIASES)"""
    from sqlalchemy import create_engine, text
    eng = create_engine(url, future=True)
    try:
        with eng.connect() as con:
            res = con.execute(text(query))
            keys = [k.lower() for k in res.keys()]
            rows = []
            for r in res:
                d = dict(zip(keys, r))
                rows.append({k: next((d[a] for a in names if a in d), None) for k, names in ALIASES.items()})
    finally:
        eng.dispose()
    return upsert(db, rows, "sql", replace=True)
