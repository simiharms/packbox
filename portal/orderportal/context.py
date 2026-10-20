"""the portal's shared objects: configuration, database, mailer, rate limiter, payment provider"""
from __future__ import annotations

import logging

from . import config as config_mod
from .mailer import Mailer
from .models import Base, make_engine, make_sessionmaker
from .security import RateLimiter

log = logging.getLogger("portal")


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


class Portal:
    def __init__(self, cfg=None, **over):
        self.cfg = cfg or config_mod.load(**over)
        self.engine = make_engine(self.cfg.db_url)
        Base.metadata.create_all(self.engine)
        upgrade_schema(self.engine)
        self.Session = make_sessionmaker(self.engine)
        self.mailer = Mailer(self.cfg)
        self.limiter = RateLimiter()
        self.limiter.enabled = self.cfg.rate_limits
        self._provider = None
        self.worker = None

    @property
    def provider(self):
        if self._provider is None:
            from .payments import get_provider
            self._provider = get_provider(self.cfg)
        return self._provider

    def dir(self, sub):
        return self.cfg.data_dir / sub
