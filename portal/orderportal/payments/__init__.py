"""payment providers (SPEC section 7): TWINT through a hosted payment page with webhook confirmation.

    provider = get_provider(cfg)
    ref, url = provider.create_checkout(order_number, amount_rappen, currency, urls)   # redirect the customer to url
    event = provider.parse_webhook(headers, body)          # -> WebhookEvent or ProviderError
    status = provider.fetch_status(ref)                     # "paid" | "pending" | "failed" | "cancelled"

The portal marks an order paid only after fetch_status says "paid" (the webhook alone is never trusted)."""
from .base import PaymentProvider, ProviderError, WebhookEvent  # noqa: F401


def get_provider(cfg):
    name = (cfg.payment_provider or "mock").lower()
    if name == "mock":
        from .mock import MockProvider
        return MockProvider(cfg)
    if name == "payrexx":
        from .payrexx import PayrexxProvider
        return PayrexxProvider(cfg)
    raise ValueError(f"unknown payment provider {name!r} (PORTAL_PAYMENT_PROVIDER: mock | payrexx)")
