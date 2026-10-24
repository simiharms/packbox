"""the background worker: analysis of uploads, customer reports (PDF), emails.

Jobs live in the database (models.Job), so the worker runs inside the web process (PORTAL_WORKER=thread, the
default) or as its own process:

    python -m orderportal.worker            (from portal/, with the same PORTAL_* environment)

v0.3: no packing runs here any more (the automatic knapsack packing of v0.2 was removed); old plan / pack / export
jobs of an older database are closed without doing anything."""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
import traceback
from datetime import timedelta

from sqlalchemy import delete, select, update

from .models import Job, Upload, Order, now
from . import services

log = logging.getLogger("portal.worker")
MAX_ATTEMPTS = 3
HOUSEKEEP_EVERY = 3600                     # seconds


class Worker:
    def __init__(self, portal):
        self.portal = portal
        self.name = f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident() % 10000}"
        self.stop_ev = threading.Event()
        self.threads = []
        self.last_housekeep = 0.0
        self.handlers = dict(analyse=self.analyse, report=self.report, email=self.email, plan=self.retired,
                             pack=self.retired, export=self.retired)

    # ------------------------------------------------------------ loop
    def start(self):
        self.recover()
        t = threading.Thread(target=self.loop, name="portal-worker", daemon=True)
        t.start()
        self.threads.append(t)

    def stop(self, timeout=5):
        self.stop_ev.set()
        for t in self.threads:
            t.join(timeout)

    def recover(self):
        """jobs left running by a stopped worker go back to the queue"""
        with self.portal.Session() as db:
            db.execute(update(Job).where(Job.status == "running").values(status="queued", locked_by=""))
            db.commit()

    def housekeep(self):
        """hourly (v0.5): guest uploads nobody ordered within 24 hours, login codes expired for a day"""
        from . import guests
        from .models import EmailCode
        self.last_housekeep = time.monotonic()
        with self.portal.Session() as db:
            n = guests.cleanup(self.portal, db)
            db.execute(delete(EmailCode).where(EmailCode.expires_at < now() - timedelta(days=1)))
            db.commit()
        return n

    def loop(self, kinds=None):
        while not self.stop_ev.is_set():
            try:
                if time.monotonic() - self.last_housekeep > HOUSEKEEP_EVERY:
                    self.housekeep()
                if not self.run_one(kinds):
                    self.stop_ev.wait(1.0)
            except Exception:
                log.exception("worker loop")
                self.stop_ev.wait(2.0)

    def claim(self, kinds=None):
        with self.portal.Session() as db:
            q = select(Job).where(Job.status == "queued", Job.run_after <= now()).order_by(Job.id).limit(10)
            if kinds:
                q = q.where(Job.kind.in_(kinds))
            for j in db.scalars(q).all():
                r = db.execute(update(Job).where(Job.id == j.id, Job.status == "queued")
                               .values(status="running", locked_by=self.name, locked_at=now(), attempts=Job.attempts + 1))
                db.commit()
                if r.rowcount == 1:
                    return j.id
        return None

    def run_one(self, kinds=None):
        jid = self.claim(kinds)
        if jid is None:
            return False
        with self.portal.Session() as db:
            j = db.get(Job, jid)
            kind, ref, payload, attempts = j.kind, j.ref, dict(j.payload or {}), j.attempts
        try:
            res = self.handlers[kind](ref, **payload) or {}
            with self.portal.Session() as db:
                j = db.get(Job, jid)
                j.status, j.result, j.finished_at = "done", res, now()
                db.commit()
        except Exception as ex:
            log.exception("job %s %s failed", kind, ref)
            with self.portal.Session() as db:
                j = db.get(Job, jid)
                j.error = f"{type(ex).__name__}: {ex}\n{traceback.format_exc()[-3000:]}"
                retry = attempts < MAX_ATTEMPTS and kind in ("email", "report", "export")
                j.status = "queued" if retry else "failed"
                j.run_after = now() + timedelta(seconds=30 * attempts)
                j.finished_at = None if retry else now()
                db.commit()
        return True

    def drain(self, kinds=None, limit=200):
        """run every due job now (tests, the seed script)"""
        n = 0
        while n < limit and self.run_one(kinds):
            n += 1
        return n

    # ------------------------------------------------------------ handlers
    def analyse(self, ref, **_):
        from . import analysis
        P = self.portal
        with P.Session() as db:
            up = db.get(Upload, int(ref))
            if up is None:
                return
            up.status = "analysing"
            db.commit()
            path = P.cfg.data_dir / "uploads" / up.stored_name
            kind, name = up.kind, up.original_name
        try:
            parts = analysis.analyse_file(path, kind, name, out_dir=P.cfg.data_dir / "uploads",
                                          max_triangles=P.cfg.max_triangles)
            with P.Session() as db:
                up = db.get(Upload, int(ref))
                up.parts, up.status, up.error = parts, "ready", ""
                db.commit()
        except Exception as ex:
            with P.Session() as db:
                up = db.get(Upload, int(ref))
                up.status = "failed"
                up.error = f"The file could not be read: {type(ex).__name__}: {str(ex)[:300]}"
                db.commit()
        return {}

    def retired(self, ref, **_):
        """v0.2's automatic build planning, packing and exports (jobs left in an old database are closed)"""
        return dict(note="automatic packing was removed in v0.3")

    def report(self, ref, send=False, **_):
        from . import reports
        P = self.portal
        path = reports.make_report(P, int(ref))
        with P.Session() as db:
            o = db.get(Order, int(ref))
            o.report_path = str(path)
            db.commit()
            if send:
                to, subj, body, cc = services.email_text(db, P.cfg, "ready", o)
                P.mailer.send(to, subj, body, cc=cc,
                              attachments=[(f"QM-report-{o.number}.pdf", path.read_bytes(), "application/pdf")])
                o.report_sent_at = now()
                db.commit()
        return dict(path=str(path))

    def email(self, ref, event=None, order_id=None, to_user=None, to_email=None, to_name=None, extra=None, **_):
        from .models import User
        P = self.portal
        with P.Session() as db:
            o = db.get(Order, int(order_id))
            u = db.get(User, int(to_user)) if to_user else None
            ex = dict(extra or {})
            if to_email:
                ex.update(to_email=to_email, name=to_name or to_email)
            to, subj, body, cc = services.email_text(db, P.cfg, event, o, u, ex)
            P.mailer.send(to, subj, body, cc=cc)
        return {}


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    from .context import Portal
    p = Portal()
    w = Worker(p)
    w.recover()
    log.info("portal worker %s started (data %s)", w.name, p.cfg.data_dir)
    try:
        w.loop()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
