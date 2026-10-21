"""current workload and estimated lead time per material, from the real waiting list and print jobs (SPEC 11).

A small simulation of the print room: one printer shared by both materials; a build needs a free build unit of its
material (PA12 2, TPU 1) while it prints and cools; then the material's processing station (one each) for
post-processing and QM. Print jobs in progress keep their place, planned ones start at their planned time; the
waiting parts are cut into full builds (Settings ▸ packing: full_density), the last one prints once it is worth it
(worth_density x worth_height_share of the build volume)."""
from __future__ import annotations

import math
import time
from datetime import timedelta

from sqlalchemy import select

from . import catalog, production
from .models import Build, now

_CACHE = {"t": 0.0, "v": None}


def compute(db, use_cache=True):
    if use_cache and _CACHE["v"] is not None and time.time() - _CACHE["t"] < 60:
        return _CACHE["v"]
    pk, du, room = catalog.get(db, "packing"), catalog.get(db, "durations"), catalog.get(db, "room")
    vb = production.box_volume_cm3(pk=pk)
    per_build = float(pk.get("full_density") or pk.get("fill_target") or 0.08) * vb   # what one build holds
    worth = production.worth_cm3(pk=pk)                                                # what makes it worth printing
    t0 = now()
    mats = {}
    jobs = []                                         # (material, earliest start h, print h, cool h, post h, kind)

    def print_h(height):
        return du["print_base_h"] + du["print_h_per_cm"] * (height or du["default_height_mm"]) / 10.0

    for mat in catalog.MATERIALS:
        q = production.waiting(db, mat)
        copies = sum(len(cs) for _, cs in q)
        vol = sum(it.volume_cm3 * len(cs) for it, cs in q)
        active = db.scalars(select(Build).where(Build.material == mat,
                                                Build.status.in_(("planned", "printing", "cooling",
                                                                  "post_processing", "qm")))).all()
        planned = [b for b in active if b.status == "planned"]
        running = [b for b in active if b.status in ("printing", "cooling", "post_processing", "qm")]
        n_q = math.ceil(vol / per_build) if vol > 0 else 0
        due = min((it.order.due_date for it, _ in q), default=None)
        mats[mat] = dict(material=mat, queued_copies=copies, queued_volume_cm3=round(vol, 1),
                         fill_share=round(vol / worth, 2) if worth else 0.0, builds_planned=len(planned),
                         builds_running=len(running), builds_queue=n_q, earliest_due=due)
        post = du["post_processing_h"] + du["qm_h"]
        for b in running:
            ph = print_h(b.height_mm)
            stage = {"printing": 0.5 * ph, "cooling": ph + 0.5 * ph * du["cooling_factor"],
                     "post_processing": ph * (1 + du["cooling_factor"]) + 0.5 * post,
                     "qm": ph * (1 + du["cooling_factor"]) + post}[b.status]
            jobs.append(dict(mat=mat, ready=0.0, print=ph, cool=ph * du["cooling_factor"], post=post, done=stage,
                             kind="running", ref=b.number))
        for b in planned:
            ph = print_h(b.height_mm)
            ready = 0.0
            if b.planned_start is not None:                # the operator's planned start
                ready = max(0.0, (b.planned_start - t0).total_seconds() / 3600.0)
            jobs.append(dict(mat=mat, ready=ready, print=ph, cool=ph * du["cooling_factor"], post=post, done=0.0,
                             kind="planned", ref=b.number, planned=b.planned_start))
        # the queue: full builds print at once; the last one waits until it is worth printing (the parts of half
        # the build height at 5 % packing density) - or until its earliest due date, at most about a week
        for k in range(n_q):
            ph = print_h(None)
            last = k == n_q - 1
            rest = vol - k * per_build
            wait = 0.0
            if last and rest < worth:
                wait = 24.0 * 5 * (1.0 - rest / worth)    # PLACEHOLDER: until worth printing or due, at most a week
                if due is not None:                    # at the latest flag_days before the due date
                    need = max(ph * (1 + du["cooling_factor"]) + post, 24.0 * production.flag_days(pk=pk))
                    slack = (due - t0).total_seconds() / 3600.0 - need
                    wait = max(0.0, min(wait, slack))
            jobs.append(dict(mat=mat, ready=wait, print=ph, cool=ph * du["cooling_factor"], post=post, done=0.0,
                             kind="queue", ref=f"queue {k + 1}"))
    # ---- simulate
    printer_free = 0.0
    units = {m: [0.0] * int(room["build_units"].get(m, 1)) for m in catalog.MATERIALS}
    station = {m: 0.0 for m in catalog.MATERIALS}
    finish = {m: [] for m in catalog.MATERIALS}
    order = sorted(jobs, key=lambda j: ({"running": 0, "planned": 1, "queue": 2}[j["kind"]], j["ready"]))
    for j in order:
        m = j["mat"]
        if j["kind"] == "running":                      # it occupies its unit / station already
            left = max(0.0, j["print"] + j["cool"] + j["post"] - j["done"])
            if j["done"] < j["print"]:
                printer_free = max(printer_free, j["print"] - j["done"])
            u = min(range(len(units[m])), key=lambda i: units[m][i])
            if j["done"] < j["print"] + j["cool"]:
                units[m][u] = max(units[m][u], j["print"] + j["cool"] - j["done"])
            station[m] = max(station[m], left)
            finish[m].append(left)
            continue
        u = min(range(len(units[m])), key=lambda i: units[m][i])
        start = max(j["ready"], printer_free, units[m][u])
        j["start"] = start
        printer_free = start + j["print"]
        cooled = start + j["print"] + j["cool"]
        units[m][u] = cooled
        ps = max(cooled, station[m])
        station[m] = ps + j["post"]
        finish[m].append(station[m])
    for m, d in mats.items():
        one = (du["print_base_h"] + du["print_h_per_cm"] * du["default_height_mm"] / 10.0)
        alone = one * (1 + du["cooling_factor"]) + du["post_processing_h"] + du["qm_h"]
        tail = max(finish[m], default=0.0)
        # a new order waits for the queue ahead of it (tail) or, with an empty queue, for a build to fill up
        new_h = max(tail, alone + (0 if d["queued_copies"] else 24.0 * 2))
        d["lead_time_h"] = round(new_h, 1)
        d["lead_time_days"] = round(new_h / 24.0, 1)
        d["lead_time_workdays"] = max(1, math.ceil(new_h / 24.0 * 5 / 7))
        d["estimate_ready"] = t0 + timedelta(hours=new_h)
        d["load"] = "high" if d["builds_queue"] + d["builds_planned"] >= 3 else "medium" \
            if d["builds_queue"] + d["builds_planned"] >= 1 else "low"
    # the next print (the countdown of the menu): a build printing now, else the earliest start of the simulation
    # (exact when the operator planned it)
    nxt = dict(kind="none", at=None, material=None, build=None)
    printing = db.scalars(select(Build).where(Build.status == "printing")).all()
    planned = db.scalars(select(Build).where(Build.status == "planned", Build.planned_start.is_not(None),
                                             Build.planned_start > t0 - timedelta(hours=12))
                         .order_by(Build.planned_start)).all()
    starts = [j for j in jobs if j["kind"] != "running" and "start" in j]
    if planned:                                       # the operator's plan wins over the estimate
        b = planned[0]
        nxt = dict(kind="planned", at=b.planned_start, material=b.material, build=b.number)
    elif starts:
        j = min(starts, key=lambda j: j["start"])
        nxt = dict(kind="estimated", at=t0 + timedelta(hours=j["start"]), material=j["mat"], build=None)
    if printing:
        nxt["printing_now"] = [b.number for b in printing]
    res = dict(materials=mats, computed_at=t0, placeholder=True, per_build_cm3=round(per_build), worth_cm3=round(worth),
               worth_rule=production.worth_rule(pk=pk), next_print=nxt)
    _CACHE.update(t=time.time(), v=res)
    return res


def invalidate():
    _CACHE["v"] = None
