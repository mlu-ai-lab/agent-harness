"""WH1 (M2b, #181): webhook signatures through the Standard Webhooks library (S5).

The cases are the library's own: its spec's published vector, a valid signature
in each of the forms it accepts, and each way it refuses one. Signatures are
made here with the standard library's HMAC by the scheme Standard Webhooks
specifies (tests/webhooks_kit.py checks the signer against the published
vector), so the test doesn't trust the module under test to sign.
"""

import json
import time

import pytest

from tests.support import stub_xfail
from tests.webhooks_kit import SECRET, headers, sign

pytestmark = stub_xfail("#181")

BODY = json.dumps({"event": "report.ready", "id": 42}).encode()
MINUTE = 60


def verify(secret, given, body=BODY):
    from ports.webhooks import verify_webhook

    return verify_webhook(secret, given, body)


@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "header names in any case",
        "one of several signatures",
        "secret without its prefix",
        "four minutes old",
        "four minutes ahead",
    ],
)
def test_WH1_valid_signatures_are_accepted(case):
    now = int(time.time())
    given = headers(SECRET, "msg_1", now, BODY)
    secret = SECRET
    if case == "header names in any case":
        given = {k.title(): v for k, v in given.items()}
    elif case == "one of several signatures":
        wrong = sign("whsec_" + "A" * 32, "msg_1", now, BODY)
        given["webhook-signature"] = f"{wrong} {given['webhook-signature']}"
    elif case == "secret without its prefix":
        secret = SECRET.removeprefix("whsec_")
    elif case in ("four minutes old", "four minutes ahead"):
        at = now - 4 * MINUTE if case == "four minutes old" else now + 4 * MINUTE
        given = headers(SECRET, "msg_1", at, BODY)
    assert verify(secret, given) == {"event": "report.ready", "id": 42}


@pytest.mark.parametrize(
    "case",
    [
        "another secret",
        "tampered body",
        "another message id",
        "another version",
        "truncated signature",
        "stale timestamp",
        "timestamp too far ahead",
        "timestamp not a number",
        "missing webhook-id",
        "missing webhook-timestamp",
        "missing webhook-signature",
    ],
)
def test_WH1_invalid_signatures_are_refused(case):
    from ports.webhooks import WebhookRejected

    now = int(time.time())
    given, body = headers(SECRET, "msg_1", now, BODY), BODY
    if case == "another secret":
        given = headers("whsec_" + "B" * 32, "msg_1", now, BODY)
    elif case == "tampered body":
        body = BODY.replace(b"42", b"43")
    elif case == "another message id":
        given["webhook-id"] = "msg_2"
    elif case == "another version":
        given["webhook-signature"] = "v2," + given["webhook-signature"][3:]
    elif case == "truncated signature":
        given["webhook-signature"] = given["webhook-signature"][:-4]
    elif case == "stale timestamp":
        given = headers(SECRET, "msg_1", now - 6 * MINUTE, BODY)
    elif case == "timestamp too far ahead":
        given = headers(SECRET, "msg_1", now + 6 * MINUTE, BODY)
    elif case == "timestamp not a number":
        given["webhook-timestamp"] = "soon"
    else:
        del given[case.removeprefix("missing ")]
    with pytest.raises(WebhookRejected):
        verify(SECRET, given, body)
