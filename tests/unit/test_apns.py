"""The Apple sender's HTTP request as seen by a provider transport."""

import json

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from server.apns import ApplePush
from server.notifications import DeviceUnregistered, Notification


def test_apple_sender_routes_to_run_and_keeps_the_same_collapse_id():
    signing_key = ec.generate_private_key(ec.SECP256R1())
    requests = []

    def accept(request):
        requests.append(request)
        return httpx.Response(200)

    with httpx.Client(transport=httpx.MockTransport(accept)) as client:
        sender = ApplePush(
            client,
            key_id="test-key",
            team_id="test-team",
            key=signing_key,
            topics={"ios": "test.ios", "macos": "test.mac"},
        )
        notice = Notification(
            "875c207b-fdb6-4548-a83d-6c3ffd83a92d",
            "run-1",
            "approval",
            "aabb",
            thread_id="thread-1",
            platform="macos",
        )
        sender.send(notice)
        sender.send(notice)

    for request in requests:
        assert str(request.url) == "https://api.push.apple.com/3/device/aabb"
        assert request.headers["apns-topic"] == "test.mac"
        assert (
            request.headers["apns-id"]
            == request.headers["apns-collapse-id"]
            == notice.id
        )
        assert request.headers["apns-push-type"] == "alert"
        token = request.headers["authorization"].split()[1]
        assert jwt.get_unverified_header(token)["kid"] == "test-key"
        assert (
            jwt.decode(token, signing_key.public_key(), algorithms=["ES256"])["iss"]
            == "test-team"
        )
        payload = json.loads(request.content)
        assert (payload["thread_id"], payload["run_id"]) == ("thread-1", "run-1")
    assert requests[0].headers["authorization"] == requests[1].headers["authorization"]


def test_apple_sender_reports_an_inactive_device():
    key = ec.generate_private_key(ec.SECP256R1())
    transport = httpx.MockTransport(lambda request: httpx.Response(410))
    with httpx.Client(transport=transport) as client:
        sender = ApplePush(
            client, key_id="kid", team_id="team", key=key, topics={"ios": "test.ios"}
        )
        with pytest.raises(DeviceUnregistered):
            sender.send(Notification("id", "run", "finished", "aabb"))
