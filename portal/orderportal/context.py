"""the portal's shared objects: configuration, database, mailer, rate limiter, payment provider"""
from __future__ import annotations

import logging

from . import config as config_mod
from .mailer import Mailer
from .models import Base, make_engine, make_sessionmaker
from .security import RateLimiter

log = logging.getLogger("portal")


class Portal:
    def __init__(self, cfg=None, **over):
        self.cfg = cfg or config_mod.load(**over)
        self.engine = make_engine(self.cfg.db_url)
        Base.metadata.create_all(self.engine)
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
