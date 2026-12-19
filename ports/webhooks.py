"""Webhook signatures (S5, #181, ADR 0087): the one module that imports
`standardwebhooks`.

A webhook is checked with the Standard Webhooks library: the `webhook-id`,
`webhook-timestamp` and `webhook-signature` headers, an HMAC over the id, the
timestamp and the body with the source's `whsec_` secret, and the library's
five-minute timestamp tolerance either way. Header names match in any case; a
`webhook-signature` may carry several signatures, and one match is enough. The
`webhook-id` is the start route's idempotency key, so a redelivery starts
nothing new.
"""

import json
from collections.abc import Mapping

from pydantic import JsonValue

from contract.extras import extra_imports

with extra_imports("server"):
    from standardwebhooks.webhooks import Webhook, WebhookVerificationError


class WebhookRejected(Exception):
    """A bad or missing signature, or a timestamp outside the tolerance."""


def verify_webhook(secret: str, headers: Mapping[str, str], body: bytes) -> JsonValue:
    """The body's JSON when its signature is valid; raises WebhookRejected.

    A secret that isn't base64 (with or without its `whsec_` prefix) is a
    configuration error, raised as ValueError; so is a signed body that isn't
    JSON, which says nothing about who sent it."""
    hook = Webhook(secret)
    try:
        hook.verify(body, dict(headers), json_parse=False)
    except WebhookVerificationError as error:
        raise WebhookRejected(str(error)) from error
    return json.loads(body)
