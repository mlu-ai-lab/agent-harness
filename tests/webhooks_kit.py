"""Standard Webhooks signatures made with the standard library (WH1, U68).

The scheme (standardwebhooks.com): the base64 HMAC-SHA256, keyed by the base64
part of a `whsec_` secret, of `<webhook-id>.<webhook-timestamp>.<body>`, sent as
`v1,<signature>` in `webhook-signature`; several are separated by spaces.
`PUBLISHED` is the spec's own example, which `sign` must reproduce.
"""

import base64
import hashlib
import hmac

SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
# The Standard Webhooks spec's example: secret, id, timestamp, body, signature.
PUBLISHED = (
    SECRET,
    "msg_p5jXN8AQM9LWM0D4loKWxJek",
    1614265330,
    b'{"test": 2432232314}',
    "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=",
)


def sign(secret: str, message_id: str, timestamp: int, body: bytes) -> str:
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{message_id}.{timestamp}.".encode() + body
    digest = hmac.new(key, signed, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode()


def headers(secret: str, message_id: str, timestamp: int, body: bytes) -> dict:
    return {
        "webhook-id": message_id,
        "webhook-timestamp": str(timestamp),
        "webhook-signature": sign(secret, message_id, timestamp, body),
    }
