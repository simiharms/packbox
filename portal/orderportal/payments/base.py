from __future__ import annotations

from dataclasses import dataclass


class ProviderError(Exception):
    pass


@dataclass
class WebhookEvent:
    event_id: str            # unique per delivery content (idempotency)
    ref: str                 # the provider reference of the checkout
    status_hint: str         # what the webhook claims; the portal re-checks with fetch_status
    payload: dict


class PaymentProvider:
    name = "base"
    method_label = "TWINT"

    def __init__(self, cfg):
        self.cfg = cfg

    def create_checkout(self, order_number: str, amount_rappen: int, currency: str, urls: dict) -> tuple[str, str]:
        raise NotImplementedError

    def parse_webhook(self, headers: dict, body: bytes) -> WebhookEvent:
        raise NotImplementedError

    def fetch_status(self, ref: str) -> str:
        raise NotImplementedError
