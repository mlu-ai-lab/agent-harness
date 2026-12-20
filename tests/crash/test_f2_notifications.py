"""F2-N2 (#441), recovery of delivered and pending run notifications."""

import subprocess
import sys
from collections import Counter

import pytest

from server.notifications import NotificationDelivery, install_notification_routes
from tests.f2_notifications import (
    AGENT_FILES,
    ALL_ENABLED,
    CRASH_EXIT,
    DEVICE,
    KINDS,
    FakeSender,
    publish,
    register,
    run_event,
    scripted_model,
)
from tests.support import ROOT, backends, stub_xfail

pytestmark = stub_xfail("#441")


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("crash", ["before", "after"])
async def test_F2_N2_restart_recovers_each_notification_once(
    api_client, tmp_path, kind, crash
):
    api = await api_client(AGENT_FILES, scripted_model(), tools=[publish])
    path = tmp_path / "sends.jsonl"
    sender = FakeSender(path)
    delivery = NotificationDelivery(api.database, sender=sender, enabled=ALL_ENABLED)
    install_notification_routes(api.app, delivery=delivery)
    owner = api.client()
    assert (await register(owner)).is_success
    sent = await run_event(api, owner, kind)
    delivery.deliver_pending()
    assert sender.attempts.counts() == {sent: 1}
    pending = await run_event(api, owner, kind)

    def worker(when):
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.f2_notifications",
                str(api.database),
                str(path),
                when,
            ],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )

    killed = worker(crash)
    assert killed.returncode == CRASH_EXIT, killed.stderr
    assert [item["run_id"] for item in sender.sends()] == (
        [sent] if crash == "before" else [sent, pending]
    )
    for _ in range(2):
        restarted = worker("")
        assert restarted.returncode == 0, restarted.stderr

    assert Counter(
        (item["run_id"], item["kind"], item["device_token"]) for item in sender.sends()
    ) == {(sent, kind, DEVICE): 1, (pending, kind, DEVICE): 1}
    # A send with a durable receipt must never reach the provider again.
    assert sender.attempts.counts()[sent] == 1
