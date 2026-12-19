"""A2UI renderer events resume the existing HTTP pause (F9, S2)."""

import pytest

from contract.approvals import SavedChoice
from kernel.ids import RunScope
from tests.server import Gate
from tests.server_app import journey_harness
from tests.support import ScriptedModel, final, response


async def paused(api, client, agent):
    thread, run, _ = await api.start(client, agent, "Go")
    events = await api.stream(client, thread, run)
    [interrupt] = events[-1].data["outcome"]["interrupts"]
    [card] = [
        event.data["value"] for event in events if event.data.get("name") == "a2ui"
    ]
    return thread, run, interrupt, card[0]["createSurface"]["surfaceId"]


def action(name, surface, **context):
    return {
        "version": "v0.9",
        "action": {
            "name": name,
            "surfaceId": surface,
            "sourceComponentId": name,
            "timestamp": "2026-12-19T00:00:00Z",
            "context": context,
        },
    }


@pytest.mark.parametrize("name", ["approve", "deny"])
async def test_a2ui_decisions_use_the_bound_call_and_authenticated_caller(
    api_client, tmp_path, name
):
    gate = Gate()
    gate.open()
    folder = tmp_path / "journey"
    harness = journey_harness(folder, hold=gate.hold)
    api = await api_client(harness=harness, auth="header")
    client = api.client("alice", "acme")
    thread, run, interrupt, surface = await paused(api, client, "lead")
    url = f"/threads/{thread}/runs/{run}/resume"
    request_id = interrupt["id"]
    approved = name == "approve"
    fields = {
        "approval_id": request_id,
        "args_hash": interrupt["metadata"]["args_hash"],
        "approved": approved,
        "approver": "forged",
        "message": "Reviewed",
    }
    for bad in (
        action("unknown", surface, **fields),
        action(name, "old-run/" + request_id, **fields),
        action(name, surface, **(fields | {"approved": not approved})),
        action(name, f"{run}/missing", **(fields | {"approval_id": "missing"})),
    ):
        rejected = await client.post(url, json=bad)
        assert rejected.status_code == 422, rejected.text
    stranger = api.client("mallory", "other")
    assert (
        await stranger.post(url, json=action(name, surface, **fields))
    ).status_code == 404

    accepted = await client.post(url, json=action(name, surface, **fields))
    assert accepted.status_code == 200, accepted.text
    await api.wait(client, thread, run, "done")
    store = harness._stores.approvals
    decision = store.get(RunScope(thread_id=thread, run_id=run, path=("tool:2.0",)))
    assert decision is not None
    assert decision.approver == "alice" and decision.approved is approved
    assert decision.message == "Reviewed"
    assert (
        "tool publish:signups +4%" in (folder / "executions.log").read_text()
    ) is approved
    late = await client.post(url, json=action(name, surface, **fields))
    assert late.status_code == 409, late.text


@pytest.mark.parametrize("typed", ["", "Use a third route"])
async def test_a2ui_answer_resolves_the_picker_or_free_text(api_client, typed):
    files = {"lead": "---\ndescription: Asks\nask_user: true\n---\nAsk.\n"}
    question = {
        "question": "Which route?",
        "options": [
            {
                "id": "a",
                "label": "First",
                "gets": "Speed",
                "gives_up": "Scope",
                "recommended": True,
            },
            {"id": "b", "label": "Second", "gets": "Scope", "gives_up": "Speed"},
        ],
    }
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "ask_user", question)]),
            ("llm:1",): final("answered"),
        }
    )
    api = await api_client(files, model, auth="header")
    client = api.client("alice", "acme")
    thread, run, interrupt, surface = await paused(api, client, "lead")
    url = f"/threads/{thread}/runs/{run}/resume"
    event = action(
        "answer",
        surface,
        question_id=interrupt["id"],
        option_id=["a"],
        text=typed,
        note="My note",
        answerer="forged",
    )
    accepted = await client.post(url, json=event)
    assert accepted.status_code == 200, accepted.text
    await api.wait(client, thread, run, "done")
    [_, after] = model.requests
    shown = str(after.messages[-1])
    assert (typed or "First") in shown
    store = api.harness._stores.approvals
    saved = store.get(RunScope(thread_id=thread, run_id=run, path=("tool:0.0",)))
    assert isinstance(saved, SavedChoice)
    assert saved.choice.note == "My note" and saved.choice.answerer == "alice"
