"""demo data for screenshots and trying the portal: groups (ETH Kostenstellen and startups), users, uploads analysed
(design check), orders in every step, print jobs made by hand (one done with QM and its report, one printing, two
planned with a part that did not fit moved into the next job), parts waiting for print, a popup.

    python portal/run_portal.py --seed-only

All names, Kostenstelle numbers and emails are made up. Passwords are printed at the end."""
from __future__ import annotations

import hashlib
import secrets
import shutil
from datetime import timedelta

from sqlalchemy import func, select

from . import catalog, config, services, production
from .models import AuditLog, Build, Group, Message, Order, Payment, Popup, QMRecord, Upload, User, now
from .security import hash_password

PARTS = config.REPO_DIR / "test"
PASSWORD = "demo-portal-2026"
STAFF_PASSWORD = "demo-staff-2026!"


def empty(portal):
    with portal.Session() as db:
        return (db.scalar(select(func.count()).select_from(User).where(User.role != "guest")) or 0) == 0   # v0.5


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
        user(db, "operator@print.example.org", "Oliver Operator", "operator")
        user(db, "olga@print.example.org", "Olga Operator", "operator")
        anna = user(db, "anna@pdl.example.org", "Anna Keller", group=pdl, admin=True)
        ben = user(db, "ben@pdl.example.org", "Ben Huber", group=pdl)
        eva = user(db, "eva@space.example.org", "Eva Steiner", group=space)
        lena = user(db, "lena@space.example.org", "Lena Frei", group=space, admin=True)
        clara = user(db, "clara@alpine.example.org", "Clara Meier", group=alp, admin=True)
        dana = user(db, "dana@flexgrip.example.org", "Dana Rossi", group=flex, admin=True)
        user(db, "new.customer@example.org", "Noah Neu")              # waits for a group
        ups = dict(
            bracket=upload(P, db, ben, "rules/bracket_holes.stl"), plate=upload(P, db, ben, "rules/plate_150x100x3.stl"),
            tube=upload(P, db, clara, "rules/tube_60x40.step"), cup=upload(P, db, dana, "traps/cup_46x46x30.stl"),
            block=upload(P, db, anna, "rules/block_60.stl"), box=upload(P, db, ben, "traps/closed_box_120x120x70.stl"),
            rod=upload(P, db, eva, "rules/rod_150.stl"), ring=upload(P, db, clara, "traps/ring_OD50_ID40_H20.stl"),
            plate2=upload(P, db, lena, "rules/plate_150x100x3.stl"),
            block2=upload(P, db, clara, "rules/block_60.stl"),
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
    log("seed: analysing the demo parts (design check, about a minute) ...")
    W.drain(kinds=["analyse"])

    def line(key, material, qty, finishes=(), goal="balanced", holes=False, grouped=False):
        return dict(upload_id=ids[key], part_index=0, material=material, qty=qty, finishes=list(finishes), goal=goal,
                    holes_critical=holes, grouped=grouped)

    def paid(db, o):
        ref = "seed_" + secrets.token_hex(6)
        p = Payment(order_id=o.id, provider="mock", provider_ref=ref, amount_rappen=int(round(o.totals["gross"] * 100)),
                    status="paid")
        db.add(p)
        db.flush()
        services.mark_paid(db, o, p)

    with P.Session() as db:
        g = lambda e: db.scalar(select(User).where(User.email == e))
        op, op2 = g("operator@print.example.org"), g("olga@print.example.org")
        # ---- orders
        tube = line("tube", "PA12", 4, ["vapor_smoothing"], "look")
        tube["critical_dims"] = [dict(text="outer diameter", nominal=60, tol=0.3)]
        o_tube = services.place_order(db, g("clara@alpine.example.org"), [tube], comment="Housing tubes for the gripper.")
        paid(db, o_tube)
        o_ring = services.place_order(db, g("clara@alpine.example.org"), [line("ring", "PA12", 6, ["dyeing", "vapor_smoothing"])])
        paid(db, o_ring)
        o_block = services.place_order(db, g("anna@pdl.example.org"), [line("block", "PA12", 2, goal="mechanical")])
        o_br = services.place_order(db, g("ben@pdl.example.org"), [line("bracket", "PA12", 6, ["dyeing"], "accuracy", True),
                                                                     line("plate", "PA12", 2)],
                                    comment="Brackets for the test rig; bores are press fits.")
        o_cup = services.place_order(db, g("dana@flexgrip.example.org"), [line("cup", "TPU", 8, ["vapor_smoothing"], grouped=True)])
        paid(db, o_cup)
        services.post_message(db, o_cup, g("dana@flexgrip.example.org"), "Hi! Can you print the cups in a darker "
                              "colour? Smoothing is fine as it is.")
        services.post_message(db, o_cup, op, "Hello Dana - TPU is not dyed in our shop (the TPU station has no dye "
                              "bath), so they stay light grey. We vapor smooth them as ordered.")
        services.post_message(db, o_cup, op, "Answered colour question; customer OK with light grey.", internal=True)
        services.assign(db, o_cup, op, op)
        services.set_next_step(db, o_cup, "Pack the TPU cups together in netfabb (keep together).", op)
        services.place_order(db, g("ben@pdl.example.org"), [line("box", "PA12", 1)], comment="Housing, must stay closed.")
        o_rod = services.place_order(db, g("eva@space.example.org"), [line("rod", "PA12", 10, goal="accuracy")])
        o_pl = services.place_order(db, g("lena@space.example.org"), [line("plate2", "PA12", 3)])
        services.place_order(db, g("clara@alpine.example.org"), [line("block2", "TPU", 3, ["vapor_smoothing"])],
                             comment="Damper blocks (TWINT, paid later).")
        services.post_message(db, o_rod, g("eva@space.example.org"), "Could the rods be ready by Friday? Thanks!")
        db.commit()
        oid = {k: v.id for k, v in dict(tube=o_tube, ring=o_ring, block=o_block, br=o_br, cup=o_cup, rod=o_rod,
                                        pl=o_pl).items()}
    W.drain(kinds=["email"])

    def picks(db, *keys):
        out = []
        for k in keys:
            o = db.get(Order, oid[k])
            out += [(it, production.free_copies(it)) for it in o.items]
        return out

    day = lambda n, h=8, m=0: _at(n, h, m)
    log("seed: print jobs (made by hand, as after packing in netfabb) ...")
    with P.Session() as db:
        op = db.scalar(select(User).where(User.email == "operator@print.example.org"))
        op2 = db.scalar(select(User).where(User.email == "olga@print.example.org"))
        # 1) PA12 job printed yesterday, through post-processing and QM: the tube and ring orders
        j1 = production.create_job(db, "PA12", picks(db, "tube", "ring"), op, planned_start=day(-1, 7, 30))
        production.set_job_state(db, j1, "printing", op, unit="BU 1 (PA12)")
        production.set_job_state(db, j1, "cooling", op2)
        production.set_job_state(db, j1, "post_processing", op)
        for o in (db.get(Order, oid["tube"]), db.get(Order, oid["ring"])):
            for it in o.items:
                for k, _label in production.item_steps(it):
                    production.mark_step(db, it, k, op if k != "smoothed" else op2)
        production.set_job_state(db, j1, "qm", op)
        from . import qm
        for o in (db.get(Order, oid["tube"]), db.get(Order, oid["ring"])):
            for it in o.items:
                for k, m in enumerate(qm.make_plan(db, it)):          # measured close to nominal
                    qm.record(db, m, m.nominal + (0.08, -0.05, 0.12, -0.1)[k % 4], op2)
                db.add(QMRecord(build_id=j1.id, order_item_id=it.id, author_id=op2.id, kind="note",
                                text="Surface even, no sinks, edges slightly rounded by the smoothing."))
                services.qm_item(db, it, True, op2, "visual check and measurement OK")
        production.set_job_state(db, j1, "done", op2)
        j1.operator_notes = "netfabb: PA12_2026-10-19.fabbproject, Balanced profile, natural cooling. Bead blasted; " \
                            "dyed parts 90 min in the dye bath."
        services.finish_qm(db, db.get(Order, oid["tube"]), op2)
        services.finish_qm(db, db.get(Order, oid["ring"]), op2)
        services.ship(db, db.get(Order, oid["ring"]), op, "picked up by Clara")
        # 2) PA12 job printing now: Anna's blocks
        j2 = production.create_job(db, "PA12", picks(db, "block"), op2, planned_start=day(0, 7, 15))
        production.set_job_state(db, j2, "printing", op2, unit="BU 2 (PA12)")
        # 3) PA12 job planned for the next print day: Ben's brackets and plates - two brackets did not fit in netfabb
        j3 = production.create_job(db, "PA12", picks(db, "br"), op, planned_start=day(1, 8, 0), notify=True)
        br = db.get(Order, oid["br"]).items[0]
        j4 = production.move_copies(db, j3, {br.id: 2}, op, to="next", notify=True)
        # 4) TPU job planned: Dana's cups
        production.create_job(db, "TPU", picks(db, "cup"), op, planned_start=day(1, 13, 0), notify=True)
        db.commit()
        jobs = {"j1": j1.id, "j2": j2.id, "j3": j3.id, "j4": j4.id}
    with P.Session() as db:
        backdate(db, oid, jobs)                              # before the QM reports are written: their dates
        for u in db.scalars(select(User)).all():             # the tutorial offer: only for the newest demo customer
            if u.email != "clara@alpine.example.org":
                u.tutorial_done_at = now()
        db.commit()
    W.drain(kinds=["report", "email"])
    log("seed: done. Logins (password for customers: %s, for staff: %s):" % (PASSWORD, STAFF_PASSWORD))
    for e in ("admin@print.example.org (admin)", "operator@print.example.org (operator)",
              "olga@print.example.org (operator)", "anna@pdl.example.org (ETH group admin)", "ben@pdl.example.org",
              "clara@alpine.example.org (startup, TWINT)", "dana@flexgrip.example.org", "eva@space.example.org",
              "new.customer@example.org (no group yet)"):
        log("   " + e)


def _at(days, h=8, m=0):
    """a working day `days` from today at h:m local time (Zurich), as naive UTC"""
    from .app import TZ, to_utc
    from datetime import datetime, timezone
    if TZ["zone"] is None:
        try:
            from zoneinfo import ZoneInfo
            TZ["zone"] = ZoneInfo(config.load().timezone)
        except Exception:
            pass
    z = TZ["zone"]
    today = datetime.now(z or timezone.utc).date()
    d = today
    while days <= 0 and d.weekday() >= 5:           # a weekend: "today" of the demo's past is the last working day
        d -= timedelta(days=1)
    step = 1 if days >= 0 else -1
    k = 0
    while k < abs(days):
        d += timedelta(days=step)
        if d.weekday() < 5:
            k += 1
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return to_utc(datetime(d.year, d.month, d.day, h, m))


def backdate(db, oid, jobs):
    """the demo's history over the last days instead of all at the same minute: the orders were placed some days
    ago, the done print job printed yesterday"""
    shift_days = {"tube": 5, "ring": 5, "block": 3, "br": 2, "cup": 2, "rod": 1, "pl": 5}   # the plate: due tomorrow (flagged)
    for k, days in shift_days.items():
        o = db.get(Order, oid[k])
        dt = timedelta(days=days, hours=3)
        for f in ("placed_at", "created_at", "checked_at", "accepted_at", "paid_at", "approved_at"):
            if getattr(o, f) is not None:
                setattr(o, f, getattr(o, f) - dt)
        o.due_date = services.standard_due(o.placed_at, catalog.get(db, "packing"))          # 7 days
        for e in db.scalars(select(AuditLog).where(AuditLog.target == o.number,
                                                   AuditLog.action.in_(("order.placed", "order.checked", "order.paid",
                                                                        "order.approved", "order.queued")))).all():
            e.created_at -= dt
        for m in db.scalars(select(Message).where(Message.order_id == o.id)).all():
            if m.kind != "status" or m.body.startswith("Status: Accepted"):   # the chat before the print jobs
                m.created_at -= timedelta(hours=days * 6)
    # the done job: planned 2 days ago, printed yesterday morning, then cooling, finishing and QM today
    times = {"planned": _at(-2, 16, 10), "printing": _at(-1, 7, 40), "cooling": _at(-1, 19, 5),
             "post_processing": _at(0, 7, 35), "qm": _at(0, 10, 20), "done": _at(0, 11, 5)}
    j1 = db.get(Build, jobs["j1"])
    j1.created_at = times["planned"]
    st = dict(j1.stamps or {})
    for s_, t in times.items():
        if s_ in st:
            st[s_] = dict(st[s_], at=t.isoformat(timespec="seconds"))
        if hasattr(j1, f"{s_}_at") and getattr(j1, f"{s_}_at") is not None:
            setattr(j1, f"{s_}_at", t)
    j1.stamps = st
    for e in db.scalars(select(AuditLog).where(AuditLog.target == j1.number)).all():
        new = (e.detail or {}).get("new")
        if e.action == "job.state" and new in times:
            e.created_at = times[new]
        elif e.action == "job.created":
            e.created_at = times["planned"]
    for k in ("tube", "ring"):
        o = db.get(Order, oid[k])
        for it in o.items:
            it.steps = {s_: dict(v, at=(times["post_processing"] + timedelta(minutes=40 + 25 * n)).isoformat(timespec="seconds"))
                        for n, (s_, v) in enumerate((it.steps or {}).items())}
            for m in it.plan:
                if m.measured_at is not None:
                    m.measured_at = times["qm"] + timedelta(minutes=10)
        o.ready_at = times["done"] + timedelta(minutes=8)
        for r in db.scalars(select(QMRecord).where(QMRecord.order_item_id.in_([it.id for it in o.items]))).all():
            r.created_at = times["qm"] + timedelta(minutes=25)
        for e in db.scalars(select(AuditLog).where(AuditLog.target == o.number,
                                                   AuditLog.action.in_(("order.planned", "order.state", "item.step",
                                                                        "qm.item", "order.ready")))).all():
            new = (e.detail or {}).get("new")
            e.created_at = {"order.planned": times["planned"], "item.step": times["post_processing"] + timedelta(minutes=50),
                            "qm.item": times["qm"] + timedelta(minutes=20), "order.ready": o.ready_at}.get(
                e.action, times.get({"packed": "planned"}.get(new, new), e.created_at))
    o = db.get(Order, oid["ring"])
    o.shipped_at = times["done"] + timedelta(hours=3)
    j2 = db.get(Build, jobs["j2"])
    t2 = {"planned": _at(-1, 15, 30), "printing": _at(0, 7, 20)}
    j2.created_at, j2.printing_at = t2["planned"], t2["printing"]
    j2.stamps = {k: dict(v, at=t2[k].isoformat(timespec="seconds")) for k, v in (j2.stamps or {}).items() if k in t2}
    for e in db.scalars(select(AuditLog).where(AuditLog.target == j2.number)).all():
        if e.action == "job.state":
            e.created_at = t2["printing"]
