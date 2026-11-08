"""print jobs and the production overview (v0.3/v0.4, SPEC sections 17-18).

Parts of accepted orders wait until an operator puts them into a print job - when enough parts justify a build (the
worth-it rule: the parts of half the build height at 5 % packing density, Settings ▸ packing). The operator packs
them in netfabb (Plan print: a zip with one file per part and a manifest) or pulls them into knapsack (the knapsack
page, v0.4) and makes the print job. Every state of a job and every finishing step of an item is stamped with the
operator and the time. Parts that do not fit the build move into the next print job of the material; their
customers get an email with the new print date. The portal never packs by itself."""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from sqlalchemy import func, select

from . import catalog, services
from .models import BUILD_LABELS, BUILD_TO_ORDER, Build, BuildCopy, Order, OrderItem, now
from .services import Refused

# the process steps of an order as the operator sees them (the banner of the backend)
PIPELINE = [
    ("new", "New", ("received", "checked")),
    ("waiting", "Waiting for print", ("queued",)),
    ("planned", "Planned", ("packed",)),
    ("printing", "Printing", ("printing",)),
    ("cooling", "Cooling / unpacking", ("cooling",)),
    ("post_processing", "Post-processing", ("post_processing",)),
    ("qm", "Quality check", ("qm",)),
    ("ready", "Ready for pickup", ("ready",)),
    ("done", "Picked up", ("shipped",)),
]
SHORT = {"cooling": "Cooling", "post_processing": "Post-processing", "ready": "Ready for pickup"}
STEP_OF = {s: key for key, _, states in PIPELINE for s in states}
STEP_LABEL = {key: label for key, label, _ in PIPELINE}
STEP_RANK = {key: k for k, (key, _, _) in enumerate(PIPELINE)}
OPEN_STATES = ("received", "checked", "queued", "packed", "printing", "cooling", "post_processing", "qm", "ready")
DONE_DAYS = 30                                        # the banner counts pickups of the last 30 days

NEXT = {"planned": "printing", "printing": "cooling", "cooling": "post_processing", "post_processing": "qm",
        "qm": "done"}
PREV = {v: k for k, v in NEXT.items()}
# what the operator does to finish a state (the instruction next to the job's one button)
DO = {
    "planned": "Pack the parts in netfabb (Download the parts below) or take knapsack's layout (3MF below), load the "
               "build in HP SmartStream and start the print. Parts that did not fit: move them to the next print job "
               "below. Then press the button.",
    "printing": "When the printer has finished, move the build unit to cooling and press the button.",
    "cooling": "After cooling: unpack the build unit, take the parts out and press the button.",
    "post_processing": "Bead blast every part and do the finishes that were ordered; tick each step below. Then press "
                       "the button for the quality check.",
    "qm": "Measure the planned dimensions and pass or fail every item below. Then close the print job.",
    "done": "Nothing left: hand the orders over when the customers come (Orders ▸ Ready for pickup).",
}
DO_KNAPSACK = ("Load knapsack's 3MF (knapsack's layout, above) in HP SmartStream and start the print. Parts that did "
               "not fit: move them to the next print job below. Then press the button.")
BUTTON = {"printing": "Print started", "cooling": "Print finished → cooling", "post_processing": "Unpacked → post-processing",
          "qm": "Post-processing done → quality check", "done": "Quality check done → close the job"}
# the finishing steps of an item (a step is asked only when its finish was ordered)
ITEM_STEPS = [("blasted", "Unpacked & bead blasted", None), ("dyed", "Dyed black", "dyeing"),
              ("smoothed", "Vapor smoothed", "vapor_smoothing")]


# ------------------------------------------------------------------ helpers
def stamp(user):
    return dict(by=user.name if user else "system", by_id=user.id if user else None, at=now().isoformat(timespec="seconds"))


def item_steps(it):
    return [(k, label) for k, label, fin in ITEM_STEPS if fin is None or fin in (it.finishes or [])]


def open_steps(it):
    return [label for k, label in item_steps(it) if k not in (it.steps or {})]


def open_steps_count(b):
    """finishing steps still to tick in a print job (all its items)"""
    return sum(len(open_steps(it)) for it in {c.item.id: c.item for c in b.placed_copies}.values())


def live_copies(it):
    return [c for c in it.copies if c.placed and c.build.status != "cancelled"]


def free_copies(it):
    used = {c.copy_no for c in live_copies(it)}
    return [k for k in range(1, it.qty + 1) if k not in used]


def item_jobs(it):
    """[(job, number of copies)] of an item's live print jobs, earliest first"""
    n = Counter(c.build_id for c in live_copies(it))
    jobs = {c.build_id: c.build for c in live_copies(it)}
    return sorted(((jobs[k], v) for k, v in n.items()), key=lambda x: (x[0].planned_start or x[0].created_at, x[0].id))


def order_jobs(o):
    jobs = {}
    for it in o.items:
        for b, n in item_jobs(it):
            jobs.setdefault(b.id, [b, 0])[1] += n
    return sorted((tuple(v) for v in jobs.values()), key=lambda x: (x[0].planned_start or x[0].created_at, x[0].id))


def is_split(o):
    """the order's parts are in more than one print job, or some wait while others are in a job"""
    if o.status in ("ready", "shipped", "rejected", "cancelled"):
        return False
    jobs = order_jobs(o)
    waiting = any(free_copies(it) for it in o.items) and o.status in ("queued", "packed")
    return len(jobs) > 1 or (bool(jobs) and waiting)


def orders_of(db, b):
    return [db.get(Order, i) for i in sorted({c.item.order_id for c in b.copies})]


def box_volume_cm3(db=None, pk=None):
    pk = pk or catalog.get(db, "packing")
    X, Y, Z = pk["box"]
    return X * Y * Z / 1000.0


def worth_cm3(db=None, box=None, pk=None):
    """the part volume that makes a build worth printing: the parts of half the build height at 5 % packing density
    (Settings ▸ packing: worth_height_share x worth_density of the build volume; 1025 cm³ in the 380 x 284 x 380 mm
    build unit of the 5600)"""
    pk = pk or catalog.get(db, "packing")
    X, Y, Z = box or pk["box"]
    return float(pk["worth_density"]) * float(pk["worth_height_share"]) * X * Y * Z / 1000.0


def worth_rule(db=None, pk=None):
    """the rule in words: 'half the build height at 5 % packing density'"""
    pk = pk or catalog.get(db, "packing")
    h = round(float(pk["worth_height_share"]), 2)
    height = {0.5: "half the build height", 1.0: "the full build height", 0.25: "a quarter of the build height",
              0.75: "three quarters of the build height"}.get(h, f"{h * 100:g} % of the build height")
    return f"{height} at {float(pk['worth_density']) * 100:g} % packing density"


def finished_at(o):
    """when an order left the open list: picked up, cancelled, or rejected (decided at the check)"""
    if o.status == "shipped":
        return o.shipped_at or o.ready_at or o.placed_at
    if o.status == "cancelled":
        return o.cancelled_at or o.placed_at
    if o.status == "rejected":
        return o.checked_at or o.placed_at
    return None


def flag_days(db=None, pk=None):
    """an order is flagged this many days before its due date (Settings ▸ packing flag_days, 2)"""
    pk = pk or catalog.get(db, "packing")
    return float(pk.get("flag_days", 2))


def flag_days_of(obj):
    """flag_days read through the object's own database session (for the templates and next_action)"""
    from sqlalchemy.orm import object_session
    db = object_session(obj)
    return flag_days(db) if db is not None else 2.0


def urgency(o, days=None, t=None):
    """'overdue', 'due' (its due date is at most `days` days away: flagged, print it now) or '' - for an order that
    is not ready yet"""
    if o.status in ("ready", "shipped", "rejected", "cancelled") or o.due_date is None:
        return ""
    t = t or now()
    if o.due_date < t:
        return "overdue"
    days = flag_days_of(o) if days is None else days
    return "due" if o.due_date <= t + timedelta(days=days) else ""


def due_text(o, t=None):
    """'due today', 'due tomorrow', 'due in 2 days', 'overdue by 1 day'"""
    t = t or now()
    from .app import local
    d = (local(o.due_date).date() - local(t).date()).days
    if d < 0:
        return f"overdue by {-d} day{'s' if d != -1 else ''}"
    return {0: "due today", 1: "due tomorrow"}.get(d, f"due in {d} days")


def fmt_day(t):
    from .app import local
    return local(t).strftime("%a %d.%m.") if t else ""


def ready_estimate(db, b):
    """when the parts of a print job are expected to be ready for pickup (placeholder durations, Settings)"""
    du = catalog.get(db, "durations")
    start = b.printing_at or b.planned_start
    if start is None:
        return None
    h = b.height_mm or du["default_height_mm"]
    pr = du["print_base_h"] + du["print_h_per_cm"] * h / 10.0
    extra = du["finish_extra_h"] if any(c.item.finishes for c in b.copies if c.placed) else 0.0
    t = start + timedelta(hours=pr * (1 + du["cooling_factor"]) + du["post_processing_h"] + extra + du["qm_h"])
    while t.weekday() >= 5:
        t += timedelta(days=1)
    return t


def unit_heights(db):
    """the workload as build unit height (v0.6), per material: how high the waiting parts and each print job fill the
    build unit at the worth-it packing density (5 %); worth printing at half the height (190 of 380 mm)"""
    pk = catalog.get(db, "packing")
    X, Y, Z = (float(v) for v in pk["box"])
    dens = float(pk["worth_density"])
    per_mm = X * Y * dens / 1000.0                       # cm³ of parts per mm of height at that density
    fd = flag_days(db)
    out = {}
    for mat in catalog.MATERIALS:
        q = waiting(db, mat)
        vol = sum(it.volume_cm3 * len(cs) for it, cs in q)
        jobs = db.scalars(select(Build).where(Build.material == mat, Build.status.in_(
            ("planned", "printing", "cooling", "post_processing", "qm"))).order_by(
            Build.planned_start.is_(None), Build.planned_start, Build.id)).all()
        rows = []
        for b in jobs:
            v = sum(c.item.volume_cm3 for c in b.copies if c.placed)
            rows.append(dict(b=b, volume=v, height=float(b.height_mm) if b.height_mm else v / per_mm,
                             measured=bool(b.height_mm)))
        h = vol / per_mm
        out[mat] = dict(box_h=Z, worth_mm=float(pk["worth_height_share"]) * Z, density=dens, waiting_mm=h,
                        full_units=int(h // Z), rest_mm=h % Z, waiting_cm3=vol, parts=sum(len(cs) for _, cs in q),
                        orders=len({it.order_id for it, _ in q}), jobs=rows, flag_days=fd,
                        urgent=sorted({it.order.number for it, _ in q if urgency(it.order, fd)}),
                        overdue=any(urgency(it.order, fd) == "overdue" for it, _ in q))
    return out


def ready_when(db, o):
    """the expected pickup day of an open order: the latest estimate of its print jobs - its due date as well while
    some parts are in no print job (or a job has no print date); None when that day is past (late: no promise)"""
    live = [b for b, _ in order_jobs(o) if b.status in ("planned", "printing", "cooling", "post_processing", "qm")]
    ests = [ready_estimate(db, b) for b in live]
    unplanned = any(e is None for e in ests) or (o.status in ("received", "checked", "queued", "packed")
                                                 and any(free_copies(it) for it in o.items))
    known = [e for e in ests if e is not None]
    if o.due_date is not None and (unplanned or not known):
        known.append(o.due_date)
    t = max(known) if known else None
    return t if t is not None and t >= now() else None


def when_text(db, o):
    """the customer's one line about when (v0.6): (text, css class)"""
    from .models import STATE_LABELS
    if o.status in ("rejected", "cancelled"):
        return STATE_LABELS[o.status], "bad"
    if o.status == "shipped":
        return f"Picked up {fmt_day(o.shipped_at)}".strip(), "done"
    if o.status == "ready":
        return "Ready for pickup", "ok"
    if o.payment_method == "twint" and o.payment_status in ("pending", "failed"):
        return "Pay with TWINT to start", "warn"
    if o.payment_status == "awaiting_approval":
        return "Waiting for approval", "warn"
    t = ready_when(db, o)
    return (f"Ready around {fmt_day(t)}", "") if t else ("Ready soon - we email you", "")


# ------------------------------------------------------------------ the waiting parts
def waiting(db, material=None):
    """[(item, [free copy numbers])] of accepted orders: parts in no print job yet, earliest due date first"""
    q = select(OrderItem).join(Order).where(Order.status.in_(("queued", "packed")),
                                            OrderItem.status.in_(("queued", "packed")))
    if material:
        q = q.where(OrderItem.material == material)
    rows = db.scalars(q.order_by(Order.due_date, Order.id, OrderItem.pos)).all()
    return [(it, f) for it in rows for f in [free_copies(it)] if f]


def not_accepted(db):
    """orders that are new and not accepted yet (to check by hand, waiting for payment or approval)"""
    return db.scalars(select(Order).where(Order.status.in_(("received", "checked"))).order_by(Order.id)).all()


def waiting_summary(db):
    """per material: parts, orders, volume, fill of a worthwhile build, oldest waiting, earliest due, the orders due
    within flag_days (urgent) and whether a build is worth printing now (worth it by volume, or for a due date)"""
    worth = worth_cm3(db)
    fd = flag_days(db)
    out = {}
    for m in catalog.MATERIALS:
        q = waiting(db, m)
        vol = sum(it.volume_cm3 * len(cs) for it, cs in q)
        orders = {it.order_id: it.order for it, _ in q}
        since = [o.accepted_at or o.placed_at for o in orders.values()]
        planned = db.scalars(select(Build).where(Build.material == m, Build.status == "planned")
                             .order_by(Build.planned_start.is_(None), Build.planned_start, Build.id)).all()
        out[m] = dict(material=m, parts=sum(len(cs) for _, cs in q), items=len(q), orders=len(orders),
                      volume_cm3=round(vol, 1), fill=round(vol / worth, 3) if worth else 0.0, worth_cm3=round(worth),
                      oldest=min(since) if since else None, earliest_due=min((o.due_date for o in orders.values()),
                                                                             default=None),
                      waiting_days=round((now() - min(since)).total_seconds() / 86400.0, 1) if since else 0.0,
                      planned_jobs=planned)
        urgent = sorted((o for o in orders.values() if urgency(o, fd)), key=lambda o: (o.due_date, o.id))
        out[m].update(urgent=urgent, overdue=[o for o in urgent if urgency(o, fd) == "overdue"], flag_days=fd,
                      print_now=bool(q) and (out[m]["fill"] >= 1 or bool(urgent)))
    return out


def copy_states(it):
    """how many copies of an item are in which order state (copies split over jobs and the waiting list)"""
    if it.status in ("ready", "shipped", "rejected", "cancelled") or \
            services.RANK.get(it.status, 0) < services.RANK["queued"]:
        return Counter({it.status: it.qty})
    c = Counter()
    for cp in live_copies(it):
        c[BUILD_TO_ORDER.get(cp.build.status, "queued")] += 1
    rest = it.qty - sum(c.values())
    if rest > 0:
        c["queued"] += rest
    return c


def pipeline(db):
    """the banner: per process step the number of orders, of parts (copies) and of print jobs"""
    by_state = dict(db.execute(select(Order.status, func.count()).where(Order.status.in_(OPEN_STATES))
                               .group_by(Order.status)).all())
    since = now() - timedelta(days=DONE_DAYS)
    parts = Counter()
    items = db.scalars(select(OrderItem).join(Order).where(Order.status.in_(OPEN_STATES))).all()
    for it in items:
        for st, n in copy_states(it).items():
            parts[STEP_OF.get(st, st)] += n
    done = db.scalars(select(Order).where(Order.status == "shipped", Order.shipped_at >= since)).all()
    parts["done"] = sum(it.qty for o in done for it in o.items)
    jobs = dict(db.execute(select(Build.status, func.count()).group_by(Build.status)).all())
    out = []
    for key, label, states in PIPELINE:
        n = len(done) if key == "done" else sum(by_state.get(s, 0) for s in states)
        out.append(dict(key=key, label=SHORT.get(key, label), title=label, orders=n, parts=int(parts.get(key, 0)),
                        jobs=jobs.get(key) if key in BUILD_LABELS and key != "done" else None, states=states))
    return out


# ------------------------------------------------------------------ the next action of an order
def next_action(o):
    """(text, kind) - what has to happen next with the order, for the operator's lists and the order page.
    kind: you (an operator acts), wait (someone else: customer, payment, printer), done"""
    s = o.status
    if s == "received":
        if o.payment_status == "awaiting_approval":
            return "Waiting for the group admin's approval", "wait"
        if (o.check_notes or "").startswith("Needs a manual check"):
            return "Check the parts by hand (Mark checked or Reject)", "you"
        if o.payment_status in ("pending", "failed"):
            return "Waiting for the TWINT payment", "wait"
        return "Check the order", "you"
    if s == "checked":
        return ("Waiting for the TWINT payment" if o.payment_method == "twint" else "Waiting for the approval"), "wait"
    if s == "queued":
        days = (now() - (o.accepted_at or o.placed_at)).days
        jobs = order_jobs(o)
        if urgency(o):
            return f"{due_text(o).capitalize()}: put it into a print job now", "you"
        if jobs:
            return f"Partly planned - put the remaining parts into a print job (waiting {days} d)", "you"
        return f"Put into a print job when the build is worth printing (waiting {days} d)", "you"
    if s == "packed":
        b = order_jobs(o)[0][0] if order_jobs(o) else None
        when = f" on {fmt_day(b.planned_start)}" if b is not None and b.planned_start else ""
        return (f"Planned in {b.number}{when}" if b else "Planned for printing"), "wait"
    if s in ("printing", "cooling"):
        b = next((b for b, _ in order_jobs(o) if b.status == s), None)
        return (f"{BUILD_LABELS[s]} in {b.number}" if b else BUILD_LABELS[s]), "wait"
    if s == "post_processing":
        left = sum(len(open_steps(it)) for it in o.items)
        return (f"Finishing: {left} step(s) to tick" if left else "Finishing done - move the job to the quality check"), "you"
    if s == "qm":
        from . import qm as qm_mod
        todo = sum(len(qm_mod.open_rows(it)) for it in o.items)
        undecided = [it.pos for it in o.items if it.qm_status == "open"]
        if todo:
            return f"Quality check: measure {todo} dimension(s)", "you"
        if undecided:
            return "Quality check: pass or fail item(s) " + ", ".join(map(str, undecided)), "you"
        return "QM passed → mark ready for pickup (sends the email with the report)", "you"
    if s == "ready":
        return "Hand over to the customer → Mark picked up", "you"
    if s == "shipped":
        return "Done", "done"
    return STEP_LABEL.get(STEP_OF.get(s, s), s), "done"


def card_line(o):
    """the short next step of an order for the board's cards"""
    s = o.status
    jobs = order_jobs(o)
    if s == "queued":
        days = (now() - (o.accepted_at or o.placed_at)).days
        return f"waits {days} d" + (" · partly planned" if jobs else ""), "you"
    if s == "packed" and jobs:
        b = jobs[0][0]
        return f"{b.number} · {fmt_day(b.planned_start) or 'no print date'}", "wait"
    text, kind = next_action(o)
    return text, kind


def sort_open(orders):
    """open orders: the earliest process step first (not handled yet at the top), then by due date"""
    return sorted(orders, key=lambda o: (STEP_RANK.get(STEP_OF.get(o.status, "done"), 99), o.due_date, o.id))


# ------------------------------------------------------------------ print jobs
def parse_picks(db, material, pairs):
    """[(item id, number of copies)] from the selection forms -> [(item, [copy numbers])]; the lowest free copy
    numbers are taken"""
    picks, seen = [], set()
    for iid, n in pairs:
        if int(iid) in seen:                              # a part ticked twice counts once
            continue
        seen.add(int(iid))
        it = db.get(OrderItem, int(iid))
        if it is None:
            raise Refused("unknown part")
        if it.material != material:
            raise Refused(f"{it.part_id} is {it.material}; a print job holds one material ({material}).")
        free = free_copies(it)
        n = int(n)
        if n <= 0:
            continue
        if n > len(free):
            raise Refused(f"{it.part_id}: only {len(free)} copies are still waiting.")
        picks.append((it, free[:n]))
    return picks


def lock(db, model, ids):
    """row locks for the rest of the transaction (PostgreSQL: two operators cannot plan the same copies at once;
    SQLite serialises its writers anyway and ignores FOR UPDATE), then the locked rows' copies are read again"""
    ids = sorted(set(ids))
    if ids:
        db.execute(select(model.id).where(model.id.in_(ids)).with_for_update())


def check_picks(material, picks, db=None):
    if db is not None:
        lock(db, OrderItem, [it.id for it, _ in picks])
        for it, _ in picks:
            db.expire(it, ["copies"])
    for it, cs in picks:
        if it.order.status not in ("queued", "packed") or it.status not in ("queued", "packed"):
            raise Refused(f"{it.order.number} is not accepted yet - check it and wait for the payment first.")
        if it.material != material:
            raise Refused(f"{it.part_id} is {it.material}; a print job holds one material ({material}).")
        free = set(free_copies(it))
        if any(k not in free for k in cs):
            raise Refused(f"{it.part_id}: a copy is already in a print job.")


def create_job(db, material, picks, by, planned_start=None, notify=False, reason="manual", ip=""):
    """a planned print job from waiting copies: picks [(item, [copy numbers])]"""
    if material not in catalog.MATERIALS:
        raise Refused("unknown material")
    picks = [(it, cs) for it, cs in picks if cs]
    if not picks:
        raise Refused("Tick the parts for the print job.")
    check_picks(material, picks, db)
    b = Build(number=services.next_number(db, material, Build, Build.number), material=material, status="planned",
              reason=reason, planned_start=planned_start, created_by=by.id if by else None,
              stamps={"planned": stamp(by)})
    db.add(b)
    db.flush()
    add_copies(db, b, picks, by, notify, ip, created=True)
    return b


def add_to_job(db, b, picks, by, notify=False, ip=""):
    """more waiting copies into a planned print job"""
    if b.status != "planned":
        raise Refused(f"Parts can only be added to a planned print job ({b.number} is {BUILD_LABELS[b.status].lower()}).")
    picks = [(it, cs) for it, cs in picks if cs]
    if not picks:
        raise Refused("Tick the parts for the print job.")
    lock(db, Build, [b.id])
    check_picks(b.material, picks, db)
    add_copies(db, b, picks, by, notify, ip, created=False)
    return b


def add_copies(db, b, picks, by, notify, ip, created):
    n = 0
    for it, cs in picks:
        for k in cs:
            db.add(BuildCopy(build_id=b.id, order_item_id=it.id, copy_no=k, placed=True))
            n += 1
    db.flush()
    for it, _ in picks:                                   # the items' copies were loaded before: read them again
        db.expire(it, ["copies"])
    db.refresh(b)
    b.n_copies = len(b.placed_copies)
    services.audit(db, by, "job.created" if created else "job.added", b.number, ip, copies=n, reason=b.reason,
                   planned=b.planned_start.isoformat() if b.planned_start else None,
                   orders=sorted({it.order.number for it, _ in picks}))
    when = f" on {fmt_day(b.planned_start)}" if b.planned_start else ""
    for oid in sorted({it.order_id for it, _ in picks}):
        o = db.get(Order, oid)
        db.refresh(o)
        services.audit(db, by, "order.planned", o.number, ip, job=b.number,
                       copies=sum(len(cs) for it, cs in picks if it.order_id == oid),
                       start=b.planned_start.isoformat() if b.planned_start else None)
        services.roll_up(db, o)
        services.system_message(db, o, f"Planned for printing{when} (print job {b.number})")
        if notify and b.planned_start:
            notify_planned(db, o, b, "planned")


def next_job(db, b, by=None):
    """the next planned print job of the material after b (made when there is none): one print day later"""
    q = select(Build).where(Build.material == b.material, Build.status == "planned", Build.id != b.id)
    rows = db.scalars(q).all()
    if b.planned_start is not None:
        later = [x for x in rows if x.planned_start is not None and x.planned_start > b.planned_start]
    else:
        later = [x for x in rows if x.id > b.id]
    if later:
        return min(later, key=lambda x: (x.planned_start or x.created_at, x.id))
    start = None
    if b.planned_start is not None:
        start = services.add_workdays(b.planned_start, 1)
    nb = Build(number=services.next_number(db, b.material, Build, Build.number), material=b.material,
               status="planned", reason="overflow", planned_start=start, created_by=by.id if by else None,
               stamps={"planned": stamp(by)})
    db.add(nb)
    db.flush()
    services.audit(db, by, "job.created", nb.number, reason="overflow", after=b.number)
    return nb


def move_copies(db, b, counts, by, to="next", notify=True, ip=""):
    """copies of a planned job that do not fit the build: counts {item id: number of copies} (the highest copy
    numbers move) into the next planned job (to='next', made if needed), another planned job (to=<job id>) or back
    to the waiting list (to='waiting'). The customers get an email with the new print date."""
    lock(db, Build, [b.id])
    db.refresh(b)
    if b.status != "planned":
        raise Refused(f"Only parts of a planned print job can be moved ({b.number} is {BUILD_LABELS[b.status].lower()}).")
    copies = []
    for iid, n in counts.items():
        mine = sorted((c for c in b.placed_copies if c.order_item_id == int(iid)), key=lambda c: c.copy_no)
        n = int(n)
        if n < 0 or n > len(mine):
            raise Refused(f"Only {len(mine)} copies of that part are in {b.number}.")
        copies += mine[len(mine) - n:] if n else []
    if not copies:
        raise Refused("Enter how many copies of which part did not fit.")
    orders = sorted({c.item.order_id for c in copies})
    per_order = Counter(c.item.order_id for c in copies)
    items = {c.item.id: c.item for c in copies}
    dest = None
    if to == "waiting":
        for c in copies:
            db.delete(c)
    else:
        dest = next_job(db, b, by) if to == "next" else db.get(Build, int(to))
        if dest is None or dest.status != "planned" or dest.material != b.material or dest.id == b.id:
            raise Refused("Choose a planned print job of the same material.")
        for c in copies:
            c.build = dest                                  # the relationship (keeps both jobs' lists right)
    db.flush()
    for it in items.values():
        db.expire(it, ["copies"])
    for x in (b, dest):
        if x is not None:
            db.refresh(x)
            x.n_copies = len(x.placed_copies)
    services.audit(db, by, "job.moved", b.number, ip, copies=len(copies), to=dest.number if dest else "waiting",
                   orders=[db.get(Order, i).number for i in orders])
    for oid in orders:
        o = db.get(Order, oid)
        db.refresh(o)
        n = per_order[oid]
        services.audit(db, by, "order.job_moved", o.number, ip, frm=b.number, to=dest.number if dest else "waiting",
                       copies=n)
        services.roll_up(db, o)
        if dest is not None:
            when = f" on {fmt_day(dest.planned_start)}" if dest.planned_start else ""
            services.system_message(db, o, f"{n} part(s) moved to the next print job {dest.number}{when} - the "
                                           f"build {b.number} is full")
            if notify:
                notify_planned(db, o, dest, "rescheduled", old=b, parts=n)
        else:
            services.system_message(db, o, f"{n} part(s) back to waiting for the next print job")
    return dest


def set_planned_start(db, b, start, by, notify=False, ip=""):
    if b.status != "planned":
        raise Refused("The start can only be planned before printing.")
    old = b.planned_start
    b.planned_start = start
    services.audit(db, by, "job.planned_start", b.number, ip, start=start.isoformat() if start else None,
                   old=old.isoformat() if old else None)
    if notify and start is not None:
        for o in orders_of(db, b):
            notify_planned(db, o, b, "planned")


def set_job_state(db, b, new, by, ip="", unit=""):
    """the next state of a print job (or cancelled while planned); stamped, orders follow, QM plans are made"""
    lock(db, Build, [b.id])                               # two operators pressing the same button: one wins
    db.refresh(b)
    old = b.status
    if new == "cancelled":
        if old != "planned":
            raise Refused("Only a planned print job can be cancelled - its parts go back to waiting.")
    elif NEXT.get(old) != new:
        raise Refused(f"A print job that is {BUILD_LABELS.get(old, old).lower()} cannot go to "
                      f"{BUILD_LABELS.get(new, new).lower()}.")
    if new == "qm":
        left = {}
        for c in b.placed_copies:
            st = open_steps(c.item)
            if st:
                left[c.item.part_id] = st
        if left:
            raise Refused("Tick the finishing steps first: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in
                                                                         list(left.items())[:6]))
    if new == "done":
        open_ = sorted({c.item.part_id for c in b.placed_copies if c.item.qm_status == "open"})
        if open_:
            raise Refused("Pass or fail every item in the quality check first: " + ", ".join(open_[:8]))
    b.status = new
    if hasattr(b, f"{new}_at"):
        setattr(b, f"{new}_at", now())
    if new == "printing" and unit:
        b.build_unit = unit[:50]
    b.stamps = dict(b.stamps or {}, **{new: stamp(by)})
    services.audit(db, by, "job.state", b.number, ip, old=old, new=new, unit=unit or None)
    db.flush()
    for o in orders_of(db, b):
        if new == "cancelled" and o.status not in ("ready", "shipped", "rejected", "cancelled"):
            for it in o.items:
                if services.RANK.get(it.status, 0) >= services.RANK["queued"]:
                    it.status = "queued"
            o.status = "queued"
        services.roll_up(db, o)
        if new == "cancelled":
            services.system_message(db, o, f"Print job {b.number} cancelled - the parts wait for the next print job")
    if new in ("post_processing", "qm"):
        from . import qm
        for it in {c.item.id: c.item for c in b.placed_copies}.values():
            qm.make_plan(db, it)


def undo_job_state(db, b, by, reason, ip=""):
    """back to the previous state (a button pressed by mistake); the reason is kept in the history"""
    lock(db, Build, [b.id])
    db.refresh(b)
    prev = PREV.get(b.status)
    if prev is None:
        raise Refused("There is no step to undo.")
    if not (reason or "").strip():
        raise Refused("Please give a reason for the undo.")
    old = b.status
    b.status = prev
    if hasattr(b, f"{old}_at"):
        setattr(b, f"{old}_at", None)
    st = dict(b.stamps or {})
    st.pop(old, None)
    b.stamps = st
    services.audit(db, by, "job.undo", b.number, ip, old=old, new=prev, reason=reason)
    db.flush()
    for o in orders_of(db, b):
        if o.status in ("ready", "shipped"):
            continue
        for it in o.items:
            if services.RANK.get(it.status, 0) >= services.RANK["queued"]:
                it.status = "queued"
        o.status = "queued"
        services.roll_up(db, o)


def mark_step(db, it, key, by, done=True, ip=""):
    """a finishing step of an item done (or undone), with the operator and the time"""
    if key not in {k for k, _ in item_steps(it)} and key != "downloaded":
        raise Refused("This step does not apply to the item.")
    st = dict(it.steps or {})
    if done:
        st[key] = stamp(by)
    else:
        st.pop(key, None)
    it.steps = st
    services.audit(db, by, "item.step", it.order.number, ip, item=it.pos, step=key, done=bool(done))


def notify_planned(db, o, b, event, old=None, parts=None):
    """the customer's email with the (new) print date of a job and the expected pickup date"""
    rd = ready_estimate(db, b)
    extra = dict(job=b.number, print_date=fmt_day(b.planned_start) or "the next print day",
                 ready_date=fmt_day(rd) or "a few days later",
                 old_date=fmt_day(old.planned_start) if old is not None and old.planned_start else "today",
                 parts=f"{parts} part(s)" if parts else "parts")
    services.notify(db, event, o, extra=extra)


# ------------------------------------------------------------------ the order's steps with who / when (order page)
def _iso(t):
    return t.isoformat(timespec="seconds") if t else None


def order_timeline(db, o, events):
    """the steps of an order with when / who: [dict(key, label, at, by, state: done | now | todo, note)]"""
    from datetime import datetime as _dt
    who = {}
    for e in events:                                   # the operator of each order event (latest wins)
        who[e.action] = e.user.name if e.user else ("automatic" if e.action in ("order.checked", "order.approved",
                                                                                 "order.queued") else "")
    jobs = [b for b, _ in order_jobs(o)]

    def first(state):
        ts = [(b, (b.stamps or {}).get(state)) for b in jobs if (b.stamps or {}).get(state)]
        if not ts:
            return None, "", ""
        b, st = min(ts, key=lambda x: x[1]["at"])
        note = ", ".join(sorted({x.number for x, _ in ts})) if len(ts) > 1 else b.number
        return _dt.fromisoformat(st["at"]), st.get("by", ""), note

    rows = [dict(key="received", label="Received", at=o.placed_at, by=o.user.name, note="")]
    rows.append(dict(key="checked", label="Checked", at=o.checked_at, by=who.get("order.checked", ""),
                     note="" if o.checked_at else (o.check_notes or "")[:120]))
    pay = "TWINT" if o.payment_method == "twint" else f"Kostenstelle {o.cost_center or ''}"
    rows.append(dict(key="queued", label="Accepted", at=o.accepted_at, by="", note=pay))
    for key, label in (("planned", "Planned"), ("printing", "Printing"), ("cooling", "Cooling / unpacking"),
                       ("post_processing", "Post-processing"), ("qm", "Quality check")):
        at, by, note = first(key)
        if key == "planned" and jobs:
            pl = [b for b in jobs if b.planned_start]
            if pl:
                note += " · print " + ", ".join(fmt_day(b.planned_start) for b in pl[:2])
        rows.append(dict(key=key, label=label, at=at, by=by, note=note))
    rows.append(dict(key="ready", label="Ready for pickup", at=o.ready_at, by=who.get("order.ready", ""), note=""))
    rows.append(dict(key="shipped", label="Picked up", at=o.shipped_at, by=who.get("order.shipped", ""), note=""))
    order = ["received", "checked", "queued", "packed", "printing", "cooling", "post_processing", "qm", "ready",
             "shipped"]
    cur = order.index(o.status) if o.status in order else -1
    keys = ["received", "checked", "queued", "planned", "printing", "cooling", "post_processing", "qm", "ready",
            "shipped"]
    for k, r in enumerate(rows):
        r["state"] = "done" if (k < cur or (k == cur and o.status == "shipped")) else "now" if k == cur else "todo"
        r["key"] = keys[k]
    return rows


VERB = {
    "order.placed": "Order placed", "order.checked": "Checked", "order.rejected": "Rejected",
    "order.approved": "Kostenstelle accepted", "order.paid": "Paid with TWINT", "order.paid_manually": "Marked paid by hand",
    "order.queued": "Accepted · waiting for print", "order.state": "Status", "order.state_manual": "Status set by hand",
    "order.assigned": "Assigned", "order.next_step": "Next step noted", "order.message": "Message to / from the customer",
    "order.note": "Internal note", "order.cancelled": "Cancelled", "order.ready": "Ready for pickup (email with the QM report)",
    "order.shipped": "Picked up", "qm.item": "Quality check", "qm.measured": "Measured", "item.step": "Step done",
    "job.created": "Put into print job", "job.added": "Added to print job", "job.moved": "Moved to the next print job",
    "job.state": "Print job", "job.undo": "Print job step undone", "job.planned_start": "Print date set",
    "parts.downloaded": "Downloaded for netfabb", "order.planned": "Planned for printing",
    "order.job_moved": "Moved to another print job", "order.knapsack": "Pulled into knapsack",
    "parts.knapsack": "Pulled into knapsack", "job.knapsack": "Taken over from knapsack",
    "knapsack.start": "knapsack started", "knapsack.removed": "Parts removed from knapsack",
}


def _day_iso(v):
    """'2026-10-22T06:00:00' (UTC) -> '22.10.' in local time"""
    from datetime import datetime as _dt
    try:
        return fmt_day(_dt.fromisoformat(str(v)[:19]))
    except (TypeError, ValueError):
        return str(v or "")[:10]


def describe(e, o=None, customer=False):
    """a readable line for an audit event on the order page: (what, detail); customer=True leaves out the staff's
    internal notes"""
    from .models import STATE_LABELS
    d = e.detail or {}
    a = e.action
    what = VERB.get(a, a.replace(".", " ").replace("_", " "))
    if customer and a == "order.state_manual":
        what = "Status"
    if a == "order.placed":
        return what, f"CHF {d.get('total', 0):.2f} · {d.get('payment', '')}"
    if a == "order.checked":
        if customer:
            return what, ""
        return what, "automatically (no blocking finding)" if d.get("auto") else (d.get("note") or "by hand")
    if a in ("order.state", "order.state_manual"):
        s = f"→ {STATE_LABELS.get(d.get('new'), d.get('new'))}"
        return what, s + (f" ({d['reason']})" if d.get("reason") and not customer else "")
    if a == "order.assigned":
        return what, f"to {d.get('to') or 'nobody'}"
    if a == "order.next_step":
        return what, (d.get("text") or "")[:140]
    if a == "qm.item":
        return what, f"item {d.get('item')} {'passed' if d.get('ok') else 'failed'}" + (f" - {d['note']}" if d.get("note") else "")
    if a == "item.step":
        label = dict((k, lab) for k, lab, _ in ITEM_STEPS).get(d.get("step"), d.get("step"))
        if d.get("step") == "downloaded":
            label = "downloaded for netfabb"
        return ("Step done" if d.get("done") else "Step undone"), f"item {d.get('item')}: {label}"
    if a in ("job.created", "job.added"):
        return what, f"{e.target}" + (f" · print {_day_iso(d['planned'])}" if d.get("planned") else "")
    if a == "job.moved":
        return what, f"{d.get('copies')} part(s) from {e.target} to {d.get('to')}"
    if a == "job.state":
        return what, f"{e.target} → {BUILD_LABELS.get(d.get('new'), d.get('new'))}" + (f" ({d['unit']})" if d.get("unit") else "")
    if a == "job.undo":
        return what, f"{e.target}: back to {BUILD_LABELS.get(d.get('new'), d.get('new'))} ({d.get('reason', '')})"
    if a == "job.planned_start":
        return what, f"{e.target}: {_day_iso(d['start']) if d.get('start') else 'no date'}"
    if a == "parts.downloaded":
        return what, f"{d.get('items', 0)} part file(s)"
    if a == "order.knapsack":
        return what, f"{d.get('copies')} part(s): " + ", ".join(d.get("parts") or [])
    if a == "job.knapsack":
        return what, (f"{d.get('placed')} part(s) placed, {d.get('not_placed') or 0} did not fit"
                      + (f" (→ {d['next_job']})" if d.get("next_job") else "")
                      + (" · worth printing" if d.get("worth") else
                         " · print now for the due dates" if d.get("print_now") else " · not worth printing yet"))
    if a == "order.planned":
        return what, f"{d.get('copies')} part(s) in {d.get('job')}" + (f" · print {_day_iso(d['start'])}" if d.get("start") else "")
    if a == "order.job_moved":
        return what, f"{d.get('copies')} part(s) from {d.get('frm')} to {d.get('to')}"
    if a == "order.cancelled" or a == "order.rejected":
        return what, d.get("reason", "")
    return what, ""


def order_events(db, o):
    """the audit events of an order and of its print jobs (job events that concern it)"""
    from .models import AuditLog
    jobs = {c.build.number for it in o.items for c in it.copies if c.placed}
    rows = db.scalars(select(AuditLog).where(AuditLog.target.in_([o.number] + sorted(jobs))).order_by(AuditLog.id)).all()
    # of the print jobs' own events only the steps (made / moved parts are logged on the order itself)
    return [e for e in rows if e.target == o.number or e.action in ("job.state", "job.undo", "job.planned_start")]
