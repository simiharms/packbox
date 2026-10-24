"""the portal's shared objects: configuration, database, mailer, rate limiter, payment provider"""
from __future__ import annotations

import logging
import os

from . import config as config_mod
from .mailer import Mailer
from .models import Base, make_engine, make_sessionmaker
from .security import RateLimiter

log = logging.getLogger("portal")
# knapsack's own learning folder, before a Portal points KNAPSACK_LEARN_DIR at its private one: knapsack's app, which
# runs next to the portal (knapsack_bridge), starts with it - as when knapsack is started by itself
ORIGINAL_LEARN_DIR = os.environ.get("KNAPSACK_LEARN_DIR")


def upgrade_schema(engine):
    """add the columns a newer version of the models has to existing tables (create_all only creates missing
    tables). New columns are added nullable with their scalar default; enough between minor versions, a real
    migration tool (Alembic) is the step for larger changes."""
    from sqlalchemy import inspect, text
    insp = inspect(engine)
    with engine.begin() as con:
        for t in Base.metadata.sorted_tables:
            if not insp.has_table(t.name):
                continue
            have = {c["name"] for c in insp.get_columns(t.name)}
            for col in t.columns:
                if col.name in have:
                    continue
                typ = col.type.compile(dialect=engine.dialect)
                d = col.default.arg if col.default is not None and not callable(col.default.arg) else None
                lit = "" if d is None else (" DEFAULT " + (("TRUE" if d else "FALSE") if isinstance(d, bool) else
                                                           repr(d) if isinstance(d, (int, float)) else
                                                           "'" + str(d).replace("'", "''") + "'"))
                con.execute(text(f'ALTER TABLE {t.name} ADD COLUMN {col.name} {typ}{lit}'))
                log.info("schema: added %s.%s", t.name, col.name)


def migrate_data(engine):
    """data changes between versions: v0.3 - print jobs replace the automatic knapsack builds (old states mapped,
    copies of builds that never printed stay with their now cancelled build and go back to waiting)"""
    from sqlalchemy import inspect, text
    from .models import OLD_BUILD_STATES
    if not inspect(engine).has_table("builds"):
        return
    with engine.begin() as con:
        for old, new in OLD_BUILD_STATES.items():
            n = con.execute(text("UPDATE builds SET status = :new WHERE status = :old"), dict(new=new, old=old)).rowcount
            if n:
                log.info("data: %d build(s) %s -> %s", n, old, new)


class Portal:
    def __init__(self, cfg=None, **over):
        self.cfg = cfg or config_mod.load(**over)
        # the portal process uses knapsack's rule book read-only (design check) and never packs; knapsack's learning
        # data must stay untouched by it: should a knapsack call in this process try to log or read learning data, it
        # lands in an unused private folder. (Packing happens in knapsack's own app, with its own learning folder.)
        os.environ["KNAPSACK_LEARN_DIR"] = str(self.cfg.data_dir / "knapsack-learning-unused")
        self.engine = make_engine(self.cfg.db_url)
        Base.metadata.create_all(self.engine)
        upgrade_schema(self.engine)
        migrate_data(self.engine)
        self.Session = make_sessionmaker(self.engine)
        from . import guests
        with self.Session() as db:                     # the owner of the guests' uploads (v0.5), made once
            guests.system_user(db)
            db.commit()
        self.mailer = Mailer(self.cfg)
        self.limiter = RateLimiter()
        self.limiter.enabled = self.cfg.rate_limits
        self._provider = None
        self.worker = None
        self.knapsack_url = None                       # knapsack's app (run_portal.py, knapsack_bridge)
        self.knapsack_proc = None

    @property
    def provider(self):
        if self._provider is None:
            from .payments import get_provider
            self._provider = get_provider(self.cfg)
        return self._provider

    def dir(self, sub):
        return self.cfg.data_dir / sub
