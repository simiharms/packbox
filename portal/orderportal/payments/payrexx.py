"""Payrexx Gateway adapter (hosted payment page, TWINT as payment method).

Configuration (environment): PORTAL_PAYMENT_PROVIDER=payrexx, PAYREXX_INSTANCE (the instance name, the part before
.payrexx.com), PAYREXX_API_SECRET, optionally PAYREXX_BASE_URL. In the Payrexx dashboard set the webhook URL to
<PORTAL_BASE_URL>/payments/webhook/payrexx (JSON) and enable TWINT.

Not tested against the real API here (no credentials): run it in Payrexx's test mode first. The webhook is only a
hint - the portal fetches the gateway's status with the API secret before it marks an order paid, so a forged
webhook cannot mark anything paid. Datatrans / Wallee adapters fit the same interface (base.PaymentProvider)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from urllib.parse import urlencode

import httpx

from .base import PaymentProvider, ProviderError, WebhookEvent

STATUS = {"confirmed": "paid", "authorized": "pending", "reserved": "pending", "waiting": "pending",
          "declined": "failed", "error": "failed", "cancelled": "cancelled", "expired": "cancelled"}


class PayrexxProvider(PaymentProvider):
    name = "payrexx"

    def __init__(self, cfg, client=None):
        super().__init__(cfg)
        if not cfg.payrexx_instance or not cfg.payrexx_api_secret:
            raise ProviderError("PAYREXX_INSTANCE and PAYREXX_API_SECRET must be set")
        self.client = client or httpx.Client(timeout=20)

    def _sign(self, params: list[tuple[str, str]]) -> str:
        q = urlencode(params)
        return base64.b64encode(hmac.new(self.cfg.payrexx_api_secret.encode(), q.encode(), hashlib.sha256).digest()).decode()

    def _url(self, path):
        return f"{self.cfg.payrexx_base}/{path}?instance={self.cfg.payrexx_instance}"

    def create_checkout(self, order_number, amount_rappen, currency, urls):
        params = [("amount", str(int(amount_rappen))), ("currency", currency), ("purpose", f"Order {order_number}"),
                  ("referenceId", order_number), ("successRedirectUrl", urls["success"]),
                  ("failedRedirectUrl", urls["failed"]), ("cancelRedirectUrl", urls["cancel"]), ("pm[]", "twint"),
                  ("skipResultPage", "1")]
        params.append(("ApiSignature", self._sign(params)))
        try:
            r = self.client.post(self._url("Gateway/"), data=params)
            d = r.json()
        except (httpx.HTTPError, ValueError) as ex:
            raise ProviderError(f"payrexx: {ex}")
        if d.get("status") != "success" or not d.get("data"):
            raise ProviderError(f"payrexx: {d.get('message') or d.get('status')}")
        g = d["data"][0]
        return str(g["id"]), str(g["link"])

    def parse_webhook(self, headers, body):
        try:
            d = json.loads(body)
        except ValueError:
            raise ProviderError("bad payload")
        tx = d.get("transaction") or {}
        gid = (tx.get("invoice") or {}).get("paymentRequestId") or tx.get("paymentRequestId")
        if not gid:
            raise ProviderError("no gateway id in the webhook")
        ev = f"payrexx:{tx.get('id')}:{tx.get('status')}"
        return WebhookEvent(event_id=ev, ref=str(gid), status_hint=STATUS.get(str(tx.get("status")), "pending"),
                            payload=d)

    def fetch_status(self, ref):
        params = []
        params.append(("ApiSignature", self._sign(params)))
        try:
            r = self.client.get(self._url(f"Gateway/{int(ref)}/") + "&" + urlencode(params))
            d = r.json()
        except (httpx.HTTPError, ValueError) as ex:
            raise ProviderError(f"payrexx: {ex}")
        if d.get("status") != "success" or not d.get("data"):
            raise ProviderError(f"payrexx: {d.get('message') or d.get('status')}")
        return STATUS.get(str(d["data"][0].get("status")), "pending")

    def amount_of(self, ref):
        return None                                     # Gateway amount is checked at creation
