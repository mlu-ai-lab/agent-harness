"""Webhook signatures (S5, #181, ADR 0087): the one module that imports
`standardwebhooks`.

A webhook is checked with the Standard Webhooks library: the `webhook-id`,
`webhook-timestamp` and `webhook-signature` headers, an HMAC over the id, the
timestamp and the body with the source's `whsec_` secret, and a timestamp
tolerance. The `webhook-id` is the start route's idempotency key, so a
redelivery starts nothing new.
"""

from collections.abc import Mapping

from pydantic import JsonValue


class WebhookRejected(Exception):
    """A bad or missing signature, or a timestamp outside the tolerance."""


def verify_webhook(secret: str, headers: Mapping[str, str], body: bytes) -> JsonValue:
    """The body's JSON when its signature is valid; raises WebhookRejected."""
    raise NotImplementedError("#181: verify_webhook (S5)")
