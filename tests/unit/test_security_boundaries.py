import pytest

from contract.forks import ForkAccessDenied, check_fork_access
from kernel.context import RunContext
from kernel.ports import _redact_credentials


def test_fork_access_matches_both_parts_of_the_saved_principal():
    alice = RunContext(tenant_id="acme", user_id="alice")
    check_fork_access(alice, ("acme", "alice"))
    for principal in [("acme", "bob"), ("other", "alice")]:
        with pytest.raises(ForkAccessDenied):
            check_fork_access(alice, principal)


def test_credential_redaction_preserves_public_json():
    assert _redact_credentials(
        {"status": "complete", "details": ["key=demo-token", 3]}, {"demo-token"}
    ) == {"status": "complete", "details": ["key=[redacted:credential]", 3]}


async def test_http_fork_runs_with_the_callers_original_principal(api_client):
    from tests.support import ScriptedModel, final

    api = await api_client(
        {"lead": "---\ndescription: Greets\n---\nGreet the user.\n"},
        ScriptedModel({("llm:0",): final("hello")}),
    )
    caller = api.client("alice", "acme")
    thread, run, _ = await api.start(caller, "lead", "Say hi")
    await api.wait(caller, thread, run, "done")

    response = await caller.post(f"/threads/{thread}/fork", json={"from_step": 1})
    assert response.status_code == 200, response.text
    fork = response.json()
    assert fork["thread_id"] != thread
    assert fork["run_id"] != run
    await api.wait(caller, fork["thread_id"], fork["run_id"], "done")
