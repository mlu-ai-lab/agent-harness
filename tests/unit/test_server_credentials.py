import hashlib
import json

import pytest

from agents.tools import tool
from kernel.context import CredentialMissing
from kernel.ports import ToolContext
from ports.secrets import SecretManagerCredentials
from server.app import context_of
from server.auth import Caller
from tests.support import ScriptedModel, final, response

pytestmark = pytest.mark.unit

LEAD = "---\ndescription: Uses a secret\ntools: [read_key]\n---\nUse the key.\n"
TEMPLATE = "{kind}-{id}-{name}"


async def test_api_keys_with_the_same_user_id_read_their_own_secret(
    api_client, fake_secret_manager
):
    seen = []

    @tool
    async def read_key(ctx: ToolContext) -> str:
        """Use the caller's key."""
        seen.append((await ctx.secret("KEY")).get_secret_value())
        return "used"

    tenants = ("acme", "ACME")
    for tenant in tenants:
        digest = hashlib.sha256(json.dumps([tenant, "42"]).encode()).hexdigest()
        fake_secret_manager.put(f"tenant-user-{digest}-KEY", tenant)
    fake_secret_manager.put("user-42-KEY", "legacy")
    api = await api_client(
        {"lead": LEAD},
        ScriptedModel(
            {
                ("llm:0",): response(calls=[("c0", "read_key", {})]),
                ("llm:1",): final("done"),
            }
        ),
        tools=[read_key],
        credentials=SecretManagerCredentials(fake_secret_manager, template=TEMPLATE),
    )
    for tenant in tenants:
        _, key = api.keys.create("42", tenant)
        client = api.anonymous({"X-API-Key": key})
        thread, run, _ = await api.start(client, "lead", "Use the key")
        assert (await api.wait(client, thread, run, "done", "failed"))[
            "status"
        ] == "done"

    assert seen == list(tenants)


@pytest.mark.parametrize("template", ["{name}", "{kind}-{id:.1}-{name}"])
async def test_a_template_cannot_drop_the_scoped_identity(
    fake_secret_manager, template
):
    handle = context_of(
        Caller(user_id="42", tenant_id="acme", via="api_key")
    ).credentials
    resolver = SecretManagerCredentials(fake_secret_manager, template=template)
    with pytest.raises(CredentialMissing):
        await resolver.resolve(handle, "KEY")
    assert fake_secret_manager.lookups == []
