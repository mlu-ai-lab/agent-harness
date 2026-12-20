"""F2-N1, N3, N4 (#441), through the run API, registration and fake sender."""

from collections import Counter

import pytest

from server.notifications import NotificationDelivery, install_notification_routes
from tests.f2_notifications import (
    AGENT_FILES,
    ALL_ENABLED,
    DEVICE,
    KINDS,
    FakeSender,
    publish,
    register,
    run_event,
    scripted_model,
)
from tests.support import stub_xfail

pytestmark = stub_xfail("#441")


async def setup_notifications(api_client, tmp_path, enabled):
    api = await api_client(AGENT_FILES, scripted_model(), tools=[publish])
    sender = FakeSender(tmp_path / "sends.jsonl")
    delivery = NotificationDelivery(api.database, sender=sender, enabled=enabled)
    install_notification_routes(api.app, delivery=delivery)
    return api, delivery, sender


def received(sender):
    return Counter(
        (row["run_id"], row["kind"], row["device_token"]) for row in sender.sends()
    )


async def test_F2_N1_every_enabled_run_event_sends_once(api_client, tmp_path):
    api, delivery, sender = await setup_notifications(api_client, tmp_path, ALL_ENABLED)
    owner = api.client()
    assert (await register(owner)).is_success
    runs = {kind: await run_event(api, owner, kind) for kind in KINDS}

    delivery.deliver_pending()
    delivery.deliver_pending()
    assert received(sender) == {(run, kind, DEVICE): 1 for kind, run in runs.items()}
    assert sender.attempts.counts() == {run: 1 for run in runs.values()}


@pytest.mark.parametrize("disabled", KINDS)
async def test_F2_N3_each_type_can_be_disabled_independently(
    api_client, tmp_path, disabled
):
    enabled = ALL_ENABLED | {disabled: False}
    api, delivery, sender = await setup_notifications(api_client, tmp_path, enabled)
    owner = api.client()
    assert (await register(owner)).is_success
    runs = {kind: await run_event(api, owner, kind) for kind in KINDS}

    delivery.deliver_pending()
    assert received(sender) == {
        (run, kind, DEVICE): 1 for kind, run in runs.items() if kind != disabled
    }
    assert sender.attempts.counts() == {
        run: 1 for kind, run in runs.items() if kind != disabled
    }


async def test_F2_N4_registration_requires_authentication_and_targets_its_owner(
    api_client, tmp_path
):
    api, delivery, sender = await setup_notifications(api_client, tmp_path, ALL_ENABLED)
    owner = api.client()
    assert (await register(owner)).is_success
    denied = await register(api.anonymous(), "bb" * 32)
    assert denied.status_code in {401, 403}
    assert (await register(api.client("bob", "acme"), "cc" * 32)).is_success
    assert (await register(api.client("alice", "other"), "dd" * 32)).is_success
    run = await run_event(api, owner, "finished")

    delivery.deliver_pending()
    assert received(sender) == {(run, "finished", DEVICE): 1}
    assert sender.attempts.counts() == {run: 1}
