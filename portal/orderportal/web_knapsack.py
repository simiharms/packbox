"""the backend's knapsack page (v0.4, SPEC section 18): pull waiting orders into knapsack's app, pack there (knapsack's
own page, embedded), take the result over as a print job. Nothing is packed until the operator presses Pack in
knapsack."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse

from . import catalog, knapsack_bridge as ks, production, services, workload
from .app import Ctx, HTTPError, csp, csrf_ctx, get_ctx, redirect, render
from .web_admin import default_start, parse_start, selection, staff

router = APIRouter(prefix="/admin/knapsack")


def page_data(c, request):
    st = ks.status(c.portal, c.db)
    pub = ks.public_url(c.portal, st["url"], request.url.hostname) if st["running"] else None
    res, err = None, None
    if st["running"] and st["latest"]:
        try:
            res = ks.result(c.portal, c.db)
        except services.Refused as ex:
            err = str(ex)
    held = {}
    for h in st["parts"]:
        if h["item"] is not None:
            held[h["item"].id] = h
    return dict(st=st, pub=pub, res=res, res_err=err, held=held, P=production, worth=production.worth_cm3(c.db),
                rule=production.worth_rule(c.db), default_start=default_start())


def by_order(rows):
    """the waiting parts [(item, free copies)] grouped by order, in their order (the earliest due date first)"""
    groups, idx = [], {}
    for it, free in rows:
        if it.order_id not in idx:
            idx[it.order_id] = len(groups)
            groups.append((it.order, []))
        groups[idx[it.order_id]][1].append((it, free))
    return groups


@router.get("")
def knapsack_page(request: Request, c: Ctx = Depends(get_ctx), pull: str = ""):
    staff(c)
    d = page_data(c, request)
    waiting = {m: production.waiting(c.db, m) for m in catalog.MATERIALS}
    resp = render(c, "admin/knapsack.html", waiting=waiting, groups={m: by_order(r) for m, r in waiting.items()},
                  summary=production.waiting_summary(c.db), pull=ks.PULLS.get(pull), pull_id=pull, **d)
    if d["pub"]:                                       # knapsack's own page in a frame
        resp.headers["Content-Security-Policy"] = csp(c.portal.cfg, frame_src=d["pub"])
    return resp


@router.get("/result")
def knapsack_result(request: Request, c: Ctx = Depends(get_ctx)):
    """the take-over panel for knapsack's latest result (the page swaps it in when a new result appears)"""
    staff(c)
    return render(c, "admin/_knapsack_result.html", **page_data(c, request))


@router.get("/state")
def knapsack_state(c: Ctx = Depends(get_ctx), pull: str = ""):
    staff(c)
    st = ks.status(c.portal, c.db)
    p = ks.PULLS.get(pull) if pull else None
    return JSONResponse(dict(running=st["running"], starting=st["starting"], start_error=st["start_error"],
                             busy=st["busy"], version=st["version"], latest=st["latest"], error=st["error"],
                             parts=len(st["parts"]), portal_parts=sum(1 for h in st["parts"] if h["item"] is not None),
                             pull=None if p is None else {k: p.get(k) for k in ("status", "done", "total", "current",
                                                                                 "errors", "copies")}))


@router.post("/start")
def knapsack_start(c: Ctx = Depends(csrf_ctx)):
    u = staff(c)
    if c.portal.cfg.knapsack != "auto":
        return redirect("/admin/knapsack", "knapsack is set up by its URL (PORTAL_KNAPSACK) - start it there.", "bad")
    ks.start(c.portal)
    services.audit(c.db, u, "knapsack.start", "knapsack", c.ip)
    c.db.commit()
    return redirect("/admin/knapsack", "knapsack is starting - this takes up to a minute.")


@router.post("/pull")
async def knapsack_pull(request: Request, c: Ctx = Depends(csrf_ctx)):
    u = staff(c)
    form = await request.form()
    material = str(form.get("material") or "")
    if material not in catalog.MATERIALS:
        raise HTTPError(400, "bad material")
    back = str(form.get("back") or "")
    try:
        picks = selection(form, c.db, material)
        if not picks:
            raise services.Refused("Tick the parts first.")
        production.check_picks(material, picks)
        pid = ks.pull(c.portal, picks, u, replace=bool(form.get("replace")))
    except services.Refused as ex:
        return redirect("/admin/plan#" + material if back == "plan" else "/admin/knapsack#pull", str(ex), "bad")
    n = sum(len(cs) for _, cs in picks)
    return redirect(f"/admin/knapsack?pull={pid}#pull", f"Pulling {len(picks)} part(s), {n} copies, into knapsack ...")


@router.post("/remove")
def knapsack_remove(c: Ctx = Depends(csrf_ctx), which: str = Form("all")):
    u = staff(c)
    try:
        n = ks.remove(c.portal, "taken" if which == "taken" else "all", c.db)
    except services.Refused as ex:
        return redirect("/admin/knapsack", str(ex), "bad")
    services.audit(c.db, u, "knapsack.removed", "knapsack", c.ip, parts=n, which=which)
    c.db.commit()
    return redirect("/admin/knapsack#pack", f"{n} part(s) removed from knapsack - reload knapsack to see it.")


@router.post("/take-over")
async def knapsack_take_over(request: Request, c: Ctx = Depends(csrf_ctx)):
    u = staff(c)
    form = await request.form()
    job = str(form.get("job") or "")
    try:
        start = parse_start(str(form.get("start") or ""))
        overflow = "next" if form.get("overflow") == "next" else "waiting"
        b, nb, r = ks.take_over(c.portal, c.db, job, u, planned_start=start, notify=bool(form.get("notify")),
                                overflow=overflow, ip=c.ip)
        c.db.commit()
    except services.Refused as ex:
        c.db.rollback()
        return redirect("/admin/knapsack#result", str(ex), "bad")
    workload.invalidate()
    ks.after_take_over(c.portal, b.id, r["url"], r["id"], tidy=bool(form.get("tidy")))
    msg = f"Print job {b.number}: {b.n_copies} parts from knapsack's layout."
    if nb is not None:
        msg += f" The {nb.n_copies} that did not fit are in {nb.number}" + (
            f" (print {production.fmt_day(nb.planned_start)})" if nb.planned_start else "") + "."
    elif sum(x["rest"] for x in r["rows"]):
        msg += " The parts that did not fit wait for a later print."
    return redirect(f"/admin/builds/{b.id}", msg + " knapsack's 3MF and report are saved with the job.")
