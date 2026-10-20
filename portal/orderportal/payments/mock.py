"""a local stand-in for a hosted TWINT payment page (development and tests only; refused in production).

create_checkout stores the checkout in memory and in the database row (Payment.raw), and returns /pay/mock/<ref>;
that page offers "Pay with TWINT (mock)" and "Cancel". Its buttons call MockProvider.complete(), which sets the state
and sends a webhook signed with PORTAL_PAYMENT_WEBHOOK_SECRET to /payments/webhook/mock - the same path a real
provider takes."""
from __future__ import annotations

import json
import secrets
import threading

from ..security import same, sign
from .base import PaymentProvider, ProviderError, WebhookEvent

_STATE: dict[str, dict] = {}
_LOCK = threading.Lock()


class MockProvider(PaymentProvider):
    name = "mock"

    def create_checkout(self, order_number, amount_rappen, currency, urls):
        if amount_rappen <= 0:
            raise ProviderError("amount must be positive")
        ref = "mock_" + secrets.token_hex(10)
        with _LOCK:
            _STATE[ref] = dict(status="pending", amount=int(amount_rappen), currency=currency, order=order_number,
                               urls=dict(urls))
        return ref, f"{self.cfg.base_url}/pay/mock/{ref}"

    @staticmethod
    def checkout(ref):
        with _LOCK:
            return dict(_STATE[ref]) if ref in _STATE else None

    @staticmethod
    def restore(ref, status, amount, currency, order, urls):
        """a checkout known from the database after a restart"""
        with _LOCK:
            _STATE.setdefault(ref, dict(status=status, amount=amount, currency=currency, order=order, urls=urls))

    def complete(self, ref, status):
        """the customer pressed a button on the mock page: returns (webhook body, signature header)"""
        if status not in ("paid", "cancelled", "failed"):
            raise ProviderError("bad status")
        with _LOCK:
            st = _STATE.get(ref)
            if st is None:
                raise ProviderError("unknown checkout")
            if st["status"] == "pending":
                st["status"] = status
            payload = dict(id="evt_" + secrets.token_hex(8), ref=ref, status=st["status"], amount=st["amount"],
                           currency=st["currency"], order=st["order"])
        body = json.dumps(payload).encode()
        return body, sign(self.cfg.payment_webhook_secret, body)

    def parse_webhook(self, headers, body):
        sig = headers.get("x-mock-signature", "")
        if not same(sig, sign(self.cfg.payment_webhook_secret, body)):
            raise ProviderError("bad signature")
        try:
            d = json.loads(body)
            return WebhookEvent(event_id=f"mock:{d['id']}", ref=str(d["ref"]), status_hint=str(d["status"]), payload=d)
        except (ValueError, KeyError, TypeError):
            raise ProviderError("bad payload")

    def fetch_status(self, ref):
        st = self.checkout(ref)
        if st is None:
            raise ProviderError("unknown checkout")
        return st["status"]

    def amount_of(self, ref):
        st = self.checkout(ref)
        return st and st["amount"]
