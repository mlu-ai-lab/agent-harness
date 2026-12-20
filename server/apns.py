"""Apple Push Notification service adapter for the notification sender port."""

import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager

from contract.extras import extra_imports
from server.notifications import DeviceUnregistered, Notification, Platform

with extra_imports("server"):
    import httpx
    import jwt

_ALERTS = {
    "approval": "A run needs your approval.",
    "answer": "A run needs an answer.",
    "finished": "A run finished.",
    "failed": "A run failed.",
}


class ApplePush:
    def __init__(
        self,
        client: httpx.Client,
        *,
        key_id: str,
        team_id: str,
        key: object,
        topics: Mapping[Platform, str],
        sandbox: bool = False,
    ) -> None:
        self._client = client
        self._key = jwt.get_algorithm_by_name("ES256").prepare_key(key)
        self._key_id, self._team_id = key_id, team_id
        self._topics = topics
        self._host = "api.sandbox.push.apple.com" if sandbox else "api.push.apple.com"
        self._credential = ""
        self._renew_at = 0

    def send(self, notification: Notification) -> None:
        now = int(time.time())
        if now >= self._renew_at:
            # Apple keeps a provider token valid for one hour. Reuse it across requests.
            self._credential = jwt.encode(
                {"iss": self._team_id, "iat": now},
                self._key,
                algorithm="ES256",
                headers={"kid": self._key_id},
            )
            self._renew_at = now + 45 * 60
        response = self._client.post(
            f"https://{self._host}/3/device/{notification.device_token}",
            headers={
                "authorization": f"bearer {self._credential}",
                "apns-id": notification.id,
                "apns-collapse-id": notification.id,
                "apns-push-type": "alert",
                "apns-topic": self._topics[notification.platform],
                # Give a briefly offline device a chance to receive the alert.
                "apns-expiration": str(now + 3600),
            },
            json={
                "aps": {
                    "alert": {
                        "title": "Agent Harness",
                        "body": _ALERTS[notification.kind],
                    }
                },
                "thread_id": notification.thread_id,
                "run_id": notification.run_id,
            },
        )
        if response.status_code == 410:
            raise DeviceUnregistered()
        if response.status_code != 200:
            raise ApplePushRejected(response.status_code)


class ApplePushRejected(RuntimeError):
    """APNs rejected a request. Keep the alert pending for a later attempt."""


@contextmanager
def apple_push(
    *,
    key_id: str,
    team_id: str,
    key: str,
    topics: Mapping[Platform, str],
    sandbox: bool,
) -> Generator[ApplePush]:
    with httpx.Client(http2=True, timeout=5) as client:
        yield ApplePush(
            client,
            key_id=key_id,
            team_id=team_id,
            key=key,
            topics=topics,
            sandbox=sandbox,
        )
