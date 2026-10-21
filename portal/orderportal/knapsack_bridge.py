"""knapsack 5 next to the portal (v0.4, SPEC section 18): the operator pulls waiting parts into knapsack's app, packs
them there - on knapsack's own page, as in knapsack 5: its settings, 3D result, layout editor, exports and its
learning data - and takes the result over as a print job. The portal never packs by itself; it adds parts to
knapsack (as if the operator dropped the files in) and reads the result knapsack shows.

knapsack's app (knapsack_app.py, unchanged) runs as its own program on this computer: run_portal.py starts it next to
the portal or uses one that runs already. The portal calls its HTTP API from the server:

    GET    /api/config                      version, work folder, busy (packing)
    POST   /api/upload?name=<file>          a part file -> [part {uid, name, qty, rules}]
    POST   /api/part/<uid>/rules            {orientation, priority, holes_critical, grouping, qty}
    GET    /api/parts                       the parts knapsack holds
    DELETE /api/part/<uid>
    GET    /api/jobs/latest                 the last packing result {id, summary}
    GET    /api/job/<id>                    a result {status, summary}
    POST   /api/job/<id>/export/3mf|pdf     then GET /api/job/<id>/file/3mf|pdf

A part's file is named <part id>_<name>.<ext>, so every copy in knapsack's result maps back to its order item - also
the files of the netfabb download (<part id>_x<copies>_...stl) when the operator drops those into knapsack."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from sqlalchemy import select

from . import catalog, launch, netfabb, production, services
from .models import Build, Order, OrderItem, now
from .services import Refused
from .util import slug

log = logging.getLogger("portal.knapsack")
HEADERS = {"X-Knapsack": "1"}                  # knapsack's guard against cross-site requests (knapsack_app.py)
PART_ID = re.compile(r"^(P\d{5,}-\d+)(?:_|$)")
UPLOAD_TIMEOUT = 600.0                         # knapsack reads and analyses each file before it answers
_LOCK = threading.Lock()
STARTING = {}                                  # {"since": time, "error": str} while / after a start from the page
PULLS = {}                                     # pull id -> progress {status, done, total, current, errors, ...}
FETCHES = {}                                   # print job id -> {status, error} (knapsack's 3MF / PDF of a job)


class Unavailable(Refused):
    """knapsack's app does not answer"""


# ------------------------------------------------------------------ where knapsack runs
def enabled(portal):
    return portal.cfg.knapsack != "off"


def url_of(portal, probe=True):
    """the URL the portal reaches knapsack's app at, or None (off, or not running)"""
    mode = portal.cfg.knapsack
    if mode == "off":
        return None
    if mode.startswith("http"):
        return mode
    u = portal.knapsack_url
    if u and launch.knapsack_at(u, timeout=1.0) is not None:
        return u
    if probe:
        u = launch.find_knapsack()
        portal.knapsack_url = u
        return u
    return None


def public_url(portal, url, host):
    """the URL the operator's browser opens knapsack at: PORTAL_KNAPSACK_PUBLIC_URL, else knapsack's own URL when the
    portal page is opened on this computer too (127.0.0.1 / localhost - knapsack answers only those), else None"""
    if portal.cfg.knapsack_public_url:
        return portal.cfg.knapsack_public_url
    if not url:
        return None
    u = urllib.parse.urlsplit(url)
    if host in ("127.0.0.1", "localhost") and u.hostname in ("127.0.0.1", "localhost"):
        return f"{u.scheme}://{host}:{u.port}"
    return None


def knapsack_env():
    """the environment knapsack's app starts with: the user's own, as when knapsack is started by itself - its
    learning folder is knapsack's usual one (the portal's private KNAPSACK_LEARN_DIR is not passed on)"""
    from .context import ORIGINAL_LEARN_DIR
    env = {k: v for k, v in os.environ.items() if not k.startswith("PORTAL_") and k != "KNAPSACK_LEARN_DIR"}
    if ORIGINAL_LEARN_DIR:
        env["KNAPSACK_LEARN_DIR"] = ORIGINAL_LEARN_DIR
    return env


def start(portal, wait=False, log_=None):
    """start knapsack's app next to the portal (in the background) unless one runs already; True when it was started
    or found. PORTAL_KNAPSACK=auto only."""
    say = log_ or log.info
    if portal.cfg.knapsack != "auto":
        return False
    with _LOCK:
        if STARTING.get("since") and not STARTING.get("done"):
            return True
        STARTING.clear()
        STARTING["since"] = time.time()

    def run():
        try:
            url = launch.find_knapsack()
            if url:
                say(f"order portal: knapsack is already running at {url} - the portal uses it.")
            else:
                from . import config
                say("order portal: starting knapsack next to the portal ...")
                proc, url = launch.start_knapsack(config.REPO_DIR, portal.cfg.data_dir / "knapsack", knapsack_env(),
                                                  portal.cfg.data_dir / "knapsack.log")
                if url:
                    portal.knapsack_proc = proc
                    say(f"order portal: knapsack runs at {url} (its log: {portal.cfg.data_dir / 'knapsack.log'})")
                else:
                    launch.stop_child(proc)
                    STARTING["error"] = f"knapsack did not start - see {portal.cfg.data_dir / 'knapsack.log'}"
                    say(f"order portal: {STARTING['error']}. The portal runs without it.")
            portal.knapsack_url = url
        except Exception as ex:                          # never takes the portal down
            log.exception("starting knapsack")
            STARTING["error"] = f"{type(ex).__name__}: {ex}"
        finally:
            STARTING["done"] = time.time()
    if wait:
        run()
    else:
        threading.Thread(target=run, name="knapsack-start", daemon=True).start()
    return True


def starting():
    return bool(STARTING.get("since")) and not STARTING.get("done")


# ------------------------------------------------------------------ its API
def call(url, path, method="GET", data=None, ctype="application/octet-stream", timeout=30.0, raw=False):
    """one request to knapsack's API: its JSON answer (raw=True: the bytes); knapsack's error text as Refused"""
    body, headers = None, dict(HEADERS)
    if data is not None:
        if isinstance(data, (bytes, bytearray)):
            body = bytes(data)
            headers["Content-Type"] = ctype
        else:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
    elif method in ("POST", "DELETE"):
        body = b""
    req = urllib.request.Request(url + path, data=body, method=method, headers=headers)
    try:
        with launch.LOCAL.open(req, timeout=timeout) as r:
            out = r.read()
    except urllib.error.HTTPError as ex:
        try:
            msg = json.loads(ex.read() or b"{}").get("error")
        except Exception:
            msg = None
        raise Refused(f"knapsack: {msg or ex.reason} (HTTP {ex.code})")
    except (urllib.error.URLError, OSError) as ex:
        raise Unavailable(f"knapsack does not answer at {url} ({getattr(ex, 'reason', ex)}).")
    return out if raw else json.loads(out or b"null")


def need_url(portal):
    url = url_of(portal)
    if not url:
        raise Unavailable("knapsack is not running." + (" Start it on this page." if portal.cfg.knapsack == "auto"
                                                        else ""))
    return url


# ------------------------------------------------------------------ parts <-> order items
def part_id_of(name):
    m = PART_ID.match(Path(str(name or "")).name)
    return m.group(1) if m else None


def item_by_part_id(db, pid, cache=None):
    """the order item of a part id (P202600012-1 = order P-2026-00012, item 1), or None"""
    if cache is not None and pid in cache:
        return cache[pid]
    it = None
    m = re.fullmatch(r"P(\d{4})(\d+)-(\d+)", pid or "")
    if m:
        o = db.scalar(select(Order).where(Order.number == f"P-{m.group(1)}-{m.group(2)}"))
        it = next((x for x in (o.items if o else []) if x.pos == int(m.group(3))), None)
    if cache is not None:
        cache[pid] = it
    return it


def part_file(data_dir, it):
    """(file name, bytes, query) of an item for knapsack: the uploaded STEP itself when it holds only this part and
    the customer did not lock an orientation (exact geometry for knapsack's STEP export), else the part as STL - turned
    to the customer's locked orientation (knapsack then keeps it upright)"""
    up, locked = it.upload, bool((it.orientation or {}).get("locked"))
    base = f"{it.part_id}_{slug(it.name, 40)}"
    src = data_dir / "uploads" / up.stored_name
    single = len(up.parts or []) == 1
    if single and up.kind == "step" and not locked and src.exists():
        return base + ".step", src.read_bytes(), {"step_mode": "file"}
    data = netfabb.part_stl(data_dir, it)
    if data is not None:
        return base + ".stl", data, {}
    if single and not locked and src.exists():
        return base + {"stl": ".stl", "3mf": ".3mf", "step": ".step"}[up.kind], src.read_bytes(), {}
    raise Refused(f"{it.part_id}: no file for knapsack - download its upload from the order page.")


def part_rules(it, qty):
    """knapsack's part settings from the order item: copies, the customer's goal, critical holes, keep together"""
    r = dict(qty=int(qty), orientation="upright" if (it.orientation or {}).get("locked") else "auto")
    if it.goal in ("look", "accuracy", "mechanical"):
        r["priority"] = it.goal
    if it.holes_critical:
        r["holes_critical"] = True
    if it.grouped:
        r["grouping"] = "grouped"
    return r


def held(url, db):
    """the parts knapsack holds now, mapped to the portal: [dict(uid, name, qty, part_id, item)]"""
    cache, out = {}, []
    for p in call(url, "/api/parts") or []:
        pid = part_id_of(p.get("source")) or part_id_of(p.get("name"))
        out.append(dict(uid=p.get("uid"), name=p.get("name"), qty=int(p.get("qty") or 0), part_id=pid,
                        item=item_by_part_id(db, pid, cache) if pid else None))
    return out


# ------------------------------------------------------------------ pull: waiting parts -> knapsack
def pull(portal, picks, by, replace=False):
    """put the picked parts [(item, [copy numbers])] into knapsack (in the background); returns the pull's id. With
    replace, knapsack's parts are removed first. A part knapsack holds already gets the new number of copies."""
    url = need_url(portal)
    pid = f"{int(time.time() * 1000):x}"
    rows = [(it.id, it.part_id, len(cs)) for it, cs in picks if cs]
    if not rows:
        raise Refused("Tick the parts to pull into knapsack.")
    PULLS[pid] = dict(id=pid, status="running", done=0, total=len(rows), current="", errors=[], replace=replace,
                      by=by.name, started=time.time(), parts=[r[1] for r in rows], copies=sum(r[2] for r in rows))
    for k in list(PULLS)[:-20]:                          # the last 20 are kept for the page
        PULLS.pop(k, None)
    threading.Thread(target=_pull, args=(portal, pid, url, rows, by.id, replace), name="knapsack-pull",
                     daemon=True).start()
    return pid


def _pull(portal, pid, url, rows, by_id, replace):
    st = PULLS[pid]
    try:
        with portal.Session() as db:
            from .models import User
            by = db.get(User, by_id)
            if replace:
                for p in call(url, "/api/parts") or []:
                    call(url, f"/api/part/{p['uid']}", method="DELETE")
            have = {h["part_id"]: h for h in held(url, db) if h["part_id"]}
            done = []
            for iid, part_id, n in rows:
                st["current"] = part_id
                it = db.get(OrderItem, iid)
                try:
                    if part_id in have:                  # already in knapsack: the new number of copies
                        uid = have[part_id]["uid"]
                    else:
                        name, data, q = part_file(portal.cfg.data_dir, it)
                        qs = urllib.parse.urlencode(dict(name=name, **q))
                        made = call(url, f"/api/upload?{qs}", method="POST", data=data, timeout=UPLOAD_TIMEOUT)
                        if not made:
                            raise Refused(f"{part_id}: knapsack found no part in the file")
                        uid = made[0]["uid"]
                        for extra in made[1:]:          # one part per file is expected; more are not this item
                            call(url, f"/api/part/{extra['uid']}", method="DELETE")
                    call(url, f"/api/part/{uid}/rules", method="POST", data=part_rules(it, n))
                    steps = dict(it.steps or {})
                    steps["knapsack"] = dict(production.stamp(by), qty=n, uid=uid)
                    it.steps = steps
                    db.commit()
                    done.append(part_id)
                except Unavailable:
                    raise
                except Exception as ex:
                    log.warning("pull %s into knapsack: %s", part_id, ex)
                    st["errors"].append(f"{part_id}: {ex}")
                st["done"] += 1
            services.audit(db, by, "parts.knapsack", f"{len(done)} part(s)", parts=done, replace=replace,
                           errors=st["errors"][:10])
            per = {}
            for iid, part_id, n in rows:                     # on each order's history too
                if part_id in done:
                    it = db.get(OrderItem, iid)
                    per.setdefault(it.order.number, [[], 0])
                    per[it.order.number][0].append(part_id)
                    per[it.order.number][1] += n
            for number, (pids, n) in per.items():
                services.audit(db, by, "order.knapsack", number, parts=pids, copies=n)
            db.commit()
        st["status"] = "done" if not st["errors"] else "done_with_errors"
    except Exception as ex:
        log.exception("pull into knapsack")
        st["errors"].append(str(ex))
        st["status"] = "failed"
    finally:
        st["current"] = ""
        st["finished"] = time.time()


def remove(portal, which, db):
    """remove parts from knapsack: all, or (which='taken') the portal's parts with no copy left waiting"""
    url = need_url(portal)
    n = 0
    for h in held(url, db):
        if which == "all" or (which == "taken" and h["item"] is not None and not production.free_copies(h["item"])):
            call(url, f"/api/part/{h['uid']}", method="DELETE")
            n += 1
    return n


# ------------------------------------------------------------------ the result -> a print job
def verdict(db, summary, urgent=()):
    """is the packed build worth printing? Worth it from the part volume of half the build height at the packing
    density of Settings ▸ packing (5 %): the parts of knapsack's result against that volume. urgent: its orders due
    within flag_days (2) - then the build is worth printing now, full or not (print_now)"""
    pk = catalog.get(db, "packing")
    box = (summary.get("settings") or {}).get("box") or pk["box"]
    worth = production.worth_cm3(db, box=box)
    vol = float(summary.get("part_volume_cm3") or 0.0)
    h = float(summary.get("used_height_mm") or 0.0)
    d = summary.get("density") or {}
    ok = vol >= worth - 1e-9
    return dict(worth=ok, worth_cm3=round(worth), volume_cm3=round(vol, 1),
                share=round(vol / worth, 3) if worth else 0.0, height_mm=round(h, 1),
                height_share=round(h / float(box[2]), 3) if box[2] else 0.0,
                density_used=round(float(d.get("used") or 0.0), 4), density_box=round(float(d.get("box") or 0.0), 4),
                rule=production.worth_rule(db), flag_days=production.flag_days(db),
                urgent=[dict(number=o.number, due=production.due_text(o)) for o in urgent],
                print_now=ok or bool(urgent))


def _counts(summary):
    """per part id: copies placed / not placed in knapsack's result (and the names knapsack shows that are not the
    portal's)"""
    placed, unplaced, foreign = {}, {}, set()
    rows = summary.get("parts")
    if isinstance(rows, list) and rows:
        for r in rows:
            pid = part_id_of(r.get("source")) or part_id_of(r.get("part"))
            if pid is None:
                if not str(r.get("source", "")).startswith("(generated"):     # knapsack's small-parts cage
                    foreign.add(str(r.get("part", "?")).rsplit("_", 1)[0])
                continue
            d = placed if r.get("placed") else unplaced
            d[pid] = d.get(pid, 0) + 1
    else:                                                # an older summary: per part
        for r in summary.get("per_part") or []:
            pid = part_id_of(r.get("name"))
            if pid is None:
                foreign.add(str(r.get("name")))
                continue
            placed[pid] = placed.get(pid, 0) + int(r.get("placed") or 0)
            unplaced[pid] = unplaced.get(pid, 0) + int(r.get("requested") or 0) - int(r.get("placed") or 0)
    return placed, unplaced, sorted(foreign)


def same_material(portal_mat, ks_mat):
    ks = str(ks_mat or "")
    return ks == portal_mat or (portal_mat == "PA12" and ks.startswith("PA12"))


def result(portal, db, job_id=None):
    """knapsack's packing result (the latest, or job_id) mapped to the portal's order items, or None"""
    url = need_url(portal)
    if job_id:
        if not re.fullmatch(r"[\w-]{1,64}", job_id):
            raise Refused("unknown knapsack result")
        j = call(url, f"/api/job/{job_id}")
        if j.get("status") != "done" or not j.get("summary"):
            raise Refused("That knapsack result is not finished.")
        jid, summary, name = job_id, j["summary"], j.get("name")
    else:
        j = call(url, "/api/jobs/latest")
        if not j or not j.get("id"):
            return None
        jid, summary, name = j["id"], j["summary"], (j.get("summary") or {}).get("name")
    placed, unplaced, foreign = _counts(summary)
    cache, items = {}, []
    for pid in sorted(set(placed) | set(unplaced)):
        it = item_by_part_id(db, pid, cache)
        free = production.free_copies(it) if it is not None else []
        n_p, n_u = placed.get(pid, 0), unplaced.get(pid, 0)
        take = min(n_p, len(free))
        items.append(dict(part_id=pid, item=it, placed=n_p, unplaced=n_u, free=len(free), take=take,
                          rest=min(n_u, len(free) - take),
                          problem=("not found in the portal" if it is None else
                                   "not accepted yet" if it.order.status not in ("queued", "packed") else
                                   ("in a print job already" if not free else
                                    f"only {len(free)} cop{'y' if len(free) == 1 else 'ies'} still waiting")
                                   if n_p > len(free) else "")))
    mats = sorted({x["item"].material for x in items if x["item"] is not None})
    s_mat = (summary.get("settings") or {}).get("material")
    fd = production.flag_days(db)
    urgent = sorted({x["item"].order.id: x["item"].order for x in items
                     if x["item"] is not None and x["take"] and production.urgency(x["item"].order, fd)}.values(),
                    key=lambda o: (o.due_date, o.id))
    return dict(id=jid, name=name or jid, summary=summary, rows=items, foreign=foreign, materials=mats,
                material=mats[0] if len(mats) == 1 else None, knapsack_material=s_mat,
                material_ok=len(mats) == 1 and same_material(mats[0], s_mat),
                taken=db.scalar(select(Build).where(Build.summary["knapsack"]["job"].as_string() == jid)
                                .limit(1)) if jid else None,
                placed=sum(x["take"] for x in items), verdict=verdict(db, summary, urgent), url=url)


def brief(summary, keep_rows=True):
    """what a print job keeps of knapsack's summary"""
    keys = ("requested", "placed", "unplaced", "used_height_mm", "part_volume_cm3", "fill_ratio", "density",
            "min_gap_mm", "envelope_mm", "runtime_s", "mean_hp_penalty", "priority_text", "per_part", "advice",
            "cage")
    out = {k: summary.get(k) for k in keys if k in summary}
    s = summary.get("settings") or {}
    out["settings"] = {k: s.get(k) for k in ("box", "gap", "material", "print_profile", "priority") if k in s}
    if keep_rows:
        out["parts"] = [{k: r.get(k) for k in ("part", "source", "placed", "tx", "ty", "tz", "rx_deg", "ry_deg",
                                               "rz_deg", "in_cage", "nested_in", "matrix")}
                        for r in (summary.get("parts") or [])[:5000]]
        out["templates"] = [{k: t.get(k) for k in ("key", "name")} for t in (summary.get("templates") or [])]
    return out


def place_copies(b, summary):
    """each copy of the print job gets its place in knapsack's layout (name, position, rotation), the QM report
    shows it: knapsack's copies of a part in their order onto the job's copy numbers in theirs"""
    rows = {}
    for r in summary.get("parts") or []:
        pid = part_id_of(r.get("source")) or part_id_of(r.get("part"))
        if pid and r.get("placed"):
            rows.setdefault(pid, []).append(r)
    def num(r):                                          # knapsack's copy number: <part>_<n>
        m = re.search(r"_(\d+)$", str(r.get("part", "")))
        return int(m.group(1)) if m else 0
    keys = {t.get("name"): t.get("key") for t in summary.get("templates") or []}
    for lst in rows.values():
        lst.sort(key=num)
    for c in sorted(b.placed_copies, key=lambda c: (c.order_item_id, c.copy_no)):
        lst = rows.get(c.item.part_id)
        if not lst:
            continue
        r = lst.pop(0)
        c.knapsack_name = str(r.get("part", ""))[:300]
        c.pose = dict(t=[r.get("tx"), r.get("ty"), r.get("tz")], euler=[r.get("rx_deg"), r.get("ry_deg"), r.get("rz_deg")],
                      nested_in=r.get("nested_in") or "", in_cage=r.get("in_cage") or "", m=r.get("matrix"),
                      key=keys.get(str(r.get("part", "")).rsplit("_", 1)[0]))


def take_over(portal, db, job_id, by, planned_start=None, notify=True, overflow="waiting", ip="", tidy=True):
    """the print job of knapsack's result: the copies knapsack placed (of parts still waiting); the copies it could
    not place stay waiting (overflow='waiting') or go into the next print job of the material (overflow='next'),
    their customers get an email with that date. Returns (job, next job or None, result)."""
    r = result(portal, db, job_id)
    if r is None:
        raise Refused("knapsack has no packing result yet - press Pack in knapsack first.")
    if r["taken"] is not None:
        raise Refused(f"This knapsack result is already print job {r['taken'].number}.")
    if not r["rows"]:
        raise Refused("knapsack's result holds no part of the portal (their file names start with the part id).")
    if r["material"] is None:
        raise Refused("knapsack's result mixes materials (" + ", ".join(r["materials"]) + ") - a print job holds one.")
    if not r["material_ok"]:
        raise Refused(f"knapsack packed for {r['knapsack_material']}, the parts are {r['material']}: set the material "
                      f"in knapsack's build settings and press Pack again.")
    bad = [x["part_id"] for x in r["rows"] if x["item"] is None or x["problem"] == "not accepted yet"]
    if bad:
        raise Refused("Not waiting for print: " + ", ".join(bad[:8]) + " - remove them in knapsack and pack again.")
    picks, rest = [], []
    for x in r["rows"]:
        free = production.free_copies(x["item"])
        if x["take"]:
            picks.append((x["item"], free[:x["take"]]))
        if x["rest"] and overflow == "next":
            rest.append((x["item"], free[x["take"]:x["take"] + x["rest"]]))
    if not picks:
        raise Refused("knapsack placed none of the waiting parts.")
    b = production.create_job(db, r["material"], picks, by, planned_start=planned_start, notify=notify,
                              reason="knapsack", ip=ip)
    s = r["summary"]
    place_copies(b, s)
    v = r["verdict"]
    b.summary = dict(brief(s), knapsack=dict(job=r["id"], name=r["name"], url=r["url"], taken=now().isoformat(
        timespec="seconds"), by=by.name), worth=v)
    b.settings = b.summary["settings"]
    b.height_mm = float(s.get("used_height_mm") or 0.0)
    b.density = float((s.get("density") or {}).get("used") or 0.0)
    b.packed_at = now()
    nb = None
    if rest:
        nb = production.next_job(db, b, by)
        production.add_copies(db, nb, rest, by, False, ip, created=False)
        if notify:
            per = {}
            for it, cs in rest:
                per[it.order_id] = per.get(it.order_id, 0) + len(cs)
            for oid, n in sorted(per.items()):
                production.notify_planned(db, db.get(Order, oid), nb, "rescheduled", old=b, parts=n)
    services.audit(db, by, "job.knapsack", b.number, ip, knapsack_job=r["id"], placed=b.n_copies,
                   not_placed=sum(x["unplaced"] for x in r["rows"]), next_job=nb.number if nb else None,
                   worth=v["worth"], print_now=v["print_now"], due=[u["number"] for u in v["urgent"]],
                   volume_cm3=v["volume_cm3"], height_mm=v["height_mm"])
    db.flush()
    return b, nb, r


def after_take_over(portal, b_id, url, job_id, tidy=True):
    """in the background: knapsack's 3MF (for the printer) and its PDF report into the print job's folder; the parts
    with no copy left waiting are removed from knapsack (tidy)"""
    FETCHES[b_id] = dict(status="running", error="")

    def run():
        errs = []
        with portal.Session() as db:
            b = db.get(Build, b_id)
            folder = portal.cfg.data_dir / "builds" / b.number
            folder.mkdir(parents=True, exist_ok=True)
            files = dict(b.files or {})
            for kind in ("3mf", "pdf"):
                try:
                    call(url, f"/api/job/{job_id}/export/{kind}", method="POST", timeout=900)
                    data = call(url, f"/api/job/{job_id}/file/{kind}", raw=True, timeout=300)
                    f = folder / f"{b.number}_knapsack.{kind}"
                    f.write_bytes(data)
                    files[kind] = f.name
                except Exception as ex:
                    errs.append(f"{kind.upper()}: {ex}")
            # each part's geometry as knapsack packed it: the customer's QM report draws their copies in the build
            # unit (layout_view) - never the other customers' parts
            geom = dict(files.get("geom") or {})
            for key in sorted({(c.pose or {}).get("key") for c in b.placed_copies} - {None}):
                try:
                    data = call(url, f"/api/job/{job_id}/geom/{urllib.parse.quote(key)}.glb", raw=True, timeout=300)
                    (folder / "geom").mkdir(exist_ok=True)
                    name = re.sub(r"[^\w.-]+", "_", key)[:80] + ".glb"
                    (folder / "geom" / name).write_bytes(data)
                    geom[key] = name
                except Exception as ex:
                    errs.append(f"geometry {key}: {ex}")
            files["geom"] = geom
            b.dir = str(folder)
            b.files = dict(files, fetch_error="; ".join(errs))
            db.commit()
            if tidy:
                try:
                    remove(portal, "taken", db)
                except Exception as ex:
                    errs.append(f"tidy: {ex}")
        FETCHES[b_id] = dict(status="done" if not errs else "done_with_errors", error="; ".join(errs))
    threading.Thread(target=run, name="knapsack-files", daemon=True).start()


# ------------------------------------------------------------------ the page's status
def status(portal, db):
    """what the knapsack page shows: running?, version, busy, the parts it holds (mapped), the latest result"""
    st = dict(enabled=enabled(portal), mode=portal.cfg.knapsack, starting=starting(), start_error=STARTING.get("error"),
              running=False, url=None, version=None, busy=False, parts=[], latest=None, error=None)
    if not st["enabled"]:
        return st
    url = url_of(portal)
    st["url"] = url
    if not url:
        return st
    cfg = launch.knapsack_at(url, timeout=2.0)
    if cfg is None:
        return st
    st.update(running=True, version=cfg.get("version"), busy=bool(cfg.get("busy")), work=cfg.get("work"))
    try:
        st["parts"] = held(url, db)
        lt = call(url, "/api/jobs/latest")
        st["latest"] = lt.get("id") if lt else None
    except Refused as ex:
        st["error"] = str(ex)
    return st
