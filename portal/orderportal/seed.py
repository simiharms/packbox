"""demo data for screenshots and trying the portal: groups (ETH Kostenstellen and startups), users, uploads analysed by
knapsack, orders in every state, two builds packed by knapsack (one released and through QM with its report), a popup.

    python portal/run_portal.py --seed-only

All names, Kostenstelle numbers and emails are made up. Passwords are printed at the end."""
from __future__ import annotations

import hashlib
import secrets
import shutil
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select

from . import config, services, packing
from .models import Build, Group, Order, Payment, Popup, QMRecord, Upload, User, now
from .security import hash_password

PARTS = config.REPO_DIR / "test"
PASSWORD = "demo-portal-2026"
STAFF_PASSWORD = "demo-staff-2026!"


def empty(portal):
    with portal.Session() as db:
        return (db.scalar(select(func.count()).select_from(User)) or 0) == 0


def user(db, email, name, role="customer", group=None, admin=False):
    u = User(email=email, name=name, role=role, password_hash=hash_password(STAFF_PASSWORD if role != "customer" else PASSWORD),
             email_verified_at=now())
    db.add(u)
    db.flush()
    if group is not None:
        services.set_membership(db, u, group, admin)
    return u


def upload(portal, db, u, rel):
    src = PARTS / rel
    stored = secrets.token_hex(16)
    shutil.copyfile(src, portal.cfg.data_dir / "uploads" / stored)
    data = src.read_bytes()
    up = Upload(user_id=u.id, original_name=src.name, stored_name=stored, size=len(data),
                sha256=hashlib.sha256(data).hexdigest(), kind={".stl": "stl", ".step": "step", ".3mf": "3mf"}[src.suffix])
    db.add(up)
    db.flush()
    services.enqueue(db, "analyse", ref=up.id)
    return up


def run(portal, log=print):
    P = portal
    W = P.worker
    if W is None:
        from .worker import Worker
        W = P.worker = Worker(P)
    old_profile = P.cfg.pack_profile
    P.cfg.pack_profile = "test"                       # demo builds pack in seconds
    sent = []
    with P.Session() as db:
        pdl = Group(name="ETH Product Development Lab", kind="eth", cost_center="1-234567", payment_method="kostenstelle",
                    invite_code="PDL-2026", billing_name="Product Development Lab", billing_email="pdl-admin@example.org")
        space = Group(name="ETH Space Systems Lab", kind="eth", cost_center="3-456789", payment_method="kostenstelle",
                      invite_code="SPACE-26", billing_name="Space Systems Lab")
        alp = Group(name="Alpine Robotics (startup)", kind="startup", payment_method="twint", invite_code="ALPINE26",
                    billing_name="Alpine Robotics", billing_address="Technoparkstrasse 1\n8005 Zürich")
        flex = Group(name="FlexGrip Labs (startup)", kind="startup", payment_method="twint", invite_code="FLEX2026")
        old = Group(name="Former Hackathon Team", kind="startup", payment_method="twint", invite_code="OLDTEAM1", active=False)
        db.add_all([pdl, space, alp, flex, old])
        db.flush()
        user(db, "admin@print.example.org", "Simone Admin", "admin")
        op = user(db, "operator@print.example.org", "Oliver Operator", "operator")
        anna = user(db, "anna@pdl.example.org", "Anna Keller", group=pdl, admin=True)
        ben = user(db, "ben@pdl.example.org", "Ben Huber", group=pdl)
        eva = user(db, "eva@space.example.org", "Eva Steiner", group=space)
        user(db, "lena@space.example.org", "Lena Frei", group=space, admin=True)
        clara = user(db, "clara@alpine.example.org", "Clara Meier", group=alp, admin=True)
        dana = user(db, "dana@flexgrip.example.org", "Dana Rossi", group=flex, admin=True)
        user(db, "new.customer@example.org", "Noah Neu")              # waits for a group
        ups = dict(
            bracket=upload(P, db, ben, "rules/bracket_holes.stl"), plate=upload(P, db, ben, "rules/plate_150x100x3.stl"),
            tube=upload(P, db, clara, "rules/tube_60x40.step"), cup=upload(P, db, dana, "traps/cup_46x46x30.stl"),
            block=upload(P, db, anna, "rules/block_60.stl"), box=upload(P, db, ben, "traps/closed_box_120x120x70.stl"),
            rod=upload(P, db, eva, "rules/rod_150.stl"), ring=upload(P, db, clara, "traps/ring_OD50_ID40_H20.stl"),
        )
        db.add(Popup(title="Holiday break 23 Dec - 5 Jan",
                     body="The print room is closed over the holidays. Orders placed after 16 December are printed from "
                          "6 January. Kostenstelle orders: please ask your group admin to approve them before the break.",
                     starts_at=now() - timedelta(days=1), ends_at=now() + timedelta(days=7), target="all"))
        db.add(Popup(title="New: vapor smoothing for TPU", body="TPU parts can now be vapor smoothed (sealed, washable "
                     "surface). PA12 parts can be dyed black and vapor smoothed.", starts_at=now() - timedelta(days=1),
                     ends_at=now() + timedelta(days=7), target="groups", group_ids=[flex.id, alp.id]))
        db.commit()
        from . import costcenters
        costcenters.upsert(db, [
            dict(number="1-234567", name="Product Development Lab", unit="D-MAVT (demo)", owner_name="Anna Keller",
                 owner_email="anna@pdl.example.org"),
            dict(number="3-456789", name="Space Systems Lab", unit="D-MAVT (demo)", owner_name="Lena Frei",
                 owner_email="lena@space.example.org"),
            dict(number="2-222222", name="Materials Testing (demo)", unit="D-MATL (demo)", owner_name="Max Muster",
                 owner_email="max@matl.example.org"),
            dict(number="9-999999", name="Closed project (demo)", unit="demo", active="0"),
        ], "csv")
        db.commit()
        ids = {k: v.id for k, v in ups.items()}
    log("seed: analysing the demo parts with knapsack (about a minute) ...")
    W.drain(kinds=["analyse"])

    def line(key, material, qty, finishes=(), goal="balanced", holes=False, grouped=False):
        return dict(upload_id=ids[key], part_index=0, material=material, qty=qty, finishes=list(finishes), goal=goal,
                    holes_critical=holes, grouped=grouped)

    with P.Session() as db:
        g = lambda e: db.scalar(select(User).where(User.email == e))
        o1 = services.place_order(db, g("ben@pdl.example.org"), [line("bracket", "PA12", 6, ["dyeing"], "accuracy", True),
                                                                   line("plate", "PA12", 2)],
                                  comment="Brackets for the test rig; bores are press fits.")
        tube = line("tube", "PA12", 4, ["vapor_smoothing"], "look")
        tube["critical_dims"] = [dict(text="outer diameter", nominal=60, tol=0.3)]
        o2 = services.place_order(db, g("clara@alpine.example.org"), [tube,
                                                                        line("ring", "PA12", 6, ["dyeing", "vapor_smoothing"])])
        o3 = services.place_order(db, g("dana@flexgrip.example.org"), [line("cup", "TPU", 8, ["vapor_smoothing"], grouped=True)])
        for o in (o2, o3):
            ref = "seed_" + secrets.token_hex(6)
            p = Payment(order_id=o.id, provider="mock", provider_ref=ref,
                        amount_rappen=int(round(o.totals["gross"] * 100)), status="paid")
            db.add(p)
            db.flush()
            services.mark_paid(db, o, p)
        o4 = services.place_order(db, g("anna@pdl.example.org"), [line("block", "PA12", 2, goal="mechanical")])
        opu = g("operator@print.example.org")
        services.post_message(db, o3, g("dana@flexgrip.example.org"), "Hi! Can you print the cups in a darker "
                              "colour? Smoothing is fine as it is.")
        services.post_message(db, o3, opu, "Hello Dana - TPU is not dyed in our shop (the TPU station has no dye "
                              "bath), so they stay light grey. We vapor smooth them as ordered.")
        services.post_message(db, o3, opu, "Answered colour question; customer OK with light grey.", internal=True)
        services.assign(db, o3, opu, opu)
        services.set_next_step(db, o3, "Review the TPU build layout (cups grouped), then release.", opu)
        services.place_order(db, g("ben@pdl.example.org"), [line("box", "PA12", 1)], comment="Housing, must stay closed.")
        services.place_order(db, g("eva@space.example.org"), [line("rod", "PA12", 10, goal="accuracy")])
        db.commit()
        o2_id, o4_id, o1_id = o2.id, o4.id, o1.id
    W.drain(kinds=["email"])
    log("seed: packing the builds with knapsack ...")
    with P.Session() as db:
        packing.plan(db, "PA12", force=True, profile="test")
        packing.plan(db, "TPU", force=True, profile="test")
        db.commit()
    W.drain(kinds=["pack", "plan"])
    with P.Session() as db:
        b = db.scalar(select(Build).where(Build.material == "PA12", Build.status == "review"))
        op = db.scalar(select(User).where(User.email == "operator@print.example.org"))
        if b is not None:
            packing.release(P, db, b, op)
            db.commit()
    log("seed: writing the exports (3MF, STEP, knapsack build report) ...")
    W.drain(kinds=["export"])
    with P.Session() as db:
        b = db.scalar(select(Build).where(Build.material == "PA12", Build.status == "released"))
        op = db.scalar(select(User).where(User.email == "operator@print.example.org"))
        if b is not None:
            b.build_unit = "BU 1 (PA12)"
            for s in ("printing", "cooling", "post_processing", "qm"):
                services.set_build_status(db, b, s, op)
            b.operator_notes = "Printed with the Balanced profile, natural cooling +50 % (flat parts in the build). " \
                               "Bead blasted; dyed parts 90 min in the dye bath."
            db.commit()
            o2 = db.get(Order, o2_id)
            from . import qm
            for it in o2.items:
                if any(c.build_id == b.id for c in it.copies):
                    for k, m in enumerate(qm.make_plan(db, it)):        # the plan: measured close to nominal
                        qm.record(db, m, m.nominal + (0.08, -0.05, 0.12, -0.1)[k % 4], op)
                    db.add(QMRecord(build_id=b.id, order_item_id=it.id, author_id=op.id, kind="note",
                                    text="Surface even, no sinks, edges slightly rounded by the smoothing."))
                    services.qm_item(db, it, True, op, "visual check and measurement OK")
            db.commit()
            o2 = db.get(Order, o2_id)
            if o2.status == "qm":
                services.finish_qm(db, o2, op)
                db.commit()
    with P.Session() as db:
        from datetime import datetime as _dt
        bt = db.scalar(select(Build).where(Build.material == "TPU", Build.status == "review"))
        if bt is not None:                                   # the countdown of the menu: the next print planned
            d = now() + timedelta(days=1)
            while d.weekday() >= 5:
                d += timedelta(days=1)
            bt.planned_start = d.replace(hour=6, minute=0, second=0, microsecond=0)      # 08:00 in Zurich (summer)
        for u in db.scalars(select(User)).all():             # the tutorial offer: only for the newest demo customer
            if u.email != "clara@alpine.example.org":
                u.tutorial_done_at = now()
        db.commit()
    W.drain(kinds=["report", "email"])
    P.cfg.pack_profile = old_profile
    log("seed: done. Logins (password for customers: %s, for staff: %s):" % (PASSWORD, STAFF_PASSWORD))
    for e in ("admin@print.example.org (admin)", "operator@print.example.org (operator)",
              "anna@pdl.example.org (ETH group admin)", "ben@pdl.example.org", "clara@alpine.example.org (startup, TWINT)",
              "dana@flexgrip.example.org", "eva@space.example.org", "new.customer@example.org (no group yet)"):
        log("   " + e)
