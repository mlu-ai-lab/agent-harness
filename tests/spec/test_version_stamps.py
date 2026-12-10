"""U36 (M1a): version stamps on LangGraph (K9, K8, ADR 0025).

Every agent that starts, sub-agents included, records its stamp. After a pause a
prompt-only change finishes on the old prompt with the stamp unchanged; a model
change and a tool schema change each raise `VersionChanged` with the diff, and
`accept_new_version=True` continues on the new version and records both stamps.
A higher state version without an `upgrades` step raises even when accepted; with
one the run resumes.
"""

import json

import pytest

from agents.toolloop import ToolLoopBrain, delegate_spec
from contract.approvals import ApprovalsExtension
from contract.sqlite import SQLiteApprovalStore
from kernel.brain import Pins
from kernel.effects import Decision
from kernel.ports import Finished, Paused
from kernel.version import VersionChanged, stamp
from ports.jsonschema import JsonSchemaValidator
from tests.harness import host
from tests.support import ScriptBrain, ScriptedModel, State, call, response, spec

pytestmark = pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#47")

TASK = "Why did signups drop?"
SEND = spec("send", requires_approval=True)
SEND_V2 = SEND.model_copy(
    update={
        "input_schema": {
            "type": "object",
            "properties": {"value": {"type": "string"}, "urgent": {"type": "boolean"}},
            "additionalProperties": False,
        }
    }
)
SCRIPT = {
    ("llm:0",): response(calls=[("call_0", "ask_helper", {"task": "look it up"})]),
    ("agent:0.0", "llm:0"): response(
        calls=[("call_0", "final_answer", {"answer": "found"})]
    ),
    ("llm:1",): response(calls=[("call_0", "send", {"value": "report"})]),
    ("llm:2",): response(calls=[("call_0", "final_answer", {"answer": "sent"})]),
}


def lead(prompt="Old prompt.", model="model-a", send=SEND):
    return ToolLoopBrain(
        "lead",
        prompt,
        [delegate_spec("ask_helper", "Looks things up."), send],
        delegates={"ask_helper": "helper"},
        settings={"model": model},
    )


def helper():
    return ToolLoopBrain("helper", "Helper prompt.", [], settings={"model": "model-a"})


def langgraph(root, brains, model):
    approvals = ApprovalsExtension(SQLiteApprovalStore(root / "harness.sqlite"))
    return host(
        root,
        brains,
        runtime="langgraph",
        model=model,
        extensions=[approvals],
        validator=JsonSchemaValidator(),
    )


def approve(paused):
    return {
        r.approval_id: Decision(approved=True, args_hash=r.args_hash, approver="mi")
        for r in paused.requests
    }


def stamps_of(h):
    return {name: stamp(agent, Pins()) for name, agent in h.registry.agents.items()}


async def paused_run(root, model):
    first = langgraph(root, [lead(), helper()], model)
    paused = await first.start("t", "lead", TASK)
    assert isinstance(paused, Paused)
    return first, paused, await first.stamps("t")


async def test_U36_every_agent_records_its_stamp(tmp_path):
    first, _, recorded = await paused_run(tmp_path, ScriptedModel(SCRIPT))
    old = stamps_of(first)
    assert recorded == {(): [old["lead"]], ("agent:0.0",): [old["helper"]]}
    assert old["lead"].agent == "lead" and old["lead"].model == "model-a"
    assert set(old["lead"].tool_schemas) == {"ask_helper", "send"}


async def test_U36_a_prompt_change_finishes_on_the_old_prompt(tmp_path):
    model = ScriptedModel(SCRIPT)
    first, paused, recorded = await paused_run(tmp_path, model)
    second = langgraph(tmp_path, [lead(prompt="New prompt."), helper()], model)
    assert stamps_of(second)["lead"].prompt_hash != stamps_of(first)["lead"].prompt_hash
    done = await second.resume("t", approve(paused))
    assert isinstance(done, Finished) and done.result.answer == "sent"
    last = model.requests[-1]
    assert last.path == ("llm:2",)
    assert "Old prompt." in json.dumps(last.messages)
    assert "New prompt." not in json.dumps(last.messages)
    assert await second.stamps("t") == recorded


async def test_U36_a_model_change_needs_accepting(tmp_path):
    model = ScriptedModel(SCRIPT)
    _, paused, recorded = await paused_run(tmp_path, model)
    second = langgraph(tmp_path, [lead(model="model-b"), helper()], model)
    with pytest.raises(VersionChanged) as changed:
        await second.resume("t", approve(paused))
    assert changed.value.diff == {"model": ("model-a", "model-b")}
    done = await second.resume("t", approve(paused), accept_new_version=True)
    assert isinstance(done, Finished) and done.result.answer == "sent"
    assert model.requests[-1].settings["model"] == "model-b"
    after = await second.stamps("t")
    assert after[()] == [*recorded[()], stamps_of(second)["lead"]]
    assert after[("agent:0.0",)] == recorded[("agent:0.0",)]


async def test_U36_a_tool_schema_change_needs_accepting(tmp_path):
    model = ScriptedModel(SCRIPT)
    _, paused, recorded = await paused_run(tmp_path, model)
    second = langgraph(tmp_path, [lead(send=SEND_V2), helper()], model)
    with pytest.raises(VersionChanged) as changed:
        await second.resume("t", approve(paused))
    assert set(changed.value.diff) == {"tool_schemas"}
    before, now = changed.value.diff["tool_schemas"]
    assert before["send"] != now["send"]
    assert before["ask_helper"] == now["ask_helper"]
    done = await second.resume("t", approve(paused), accept_new_version=True)
    assert isinstance(done, Finished)
    assert (await second.stamps("t"))[()] == [
        *recorded[()],
        stamps_of(second)["lead"],
    ]


class StateV2(State):
    v: int = 2


class UpgradedBrain(ScriptBrain):
    State = StateV2


def gated(cls=ScriptBrain, upgrades=None):
    brain = cls([[call("send", args={"value": "x"})]], name="lead", tools=[SEND])
    if upgrades is not None:
        brain.upgrades = upgrades
    return brain


async def test_U36_a_state_version_change_needs_an_upgrade_step(tmp_path):
    model = ScriptedModel({})
    first = langgraph(tmp_path, [gated()], model)
    paused = await first.start("t", "lead", TASK)
    assert isinstance(paused, Paused)
    assert [s.state_version for s in (await first.stamps("t"))[()]] == [1]

    second = langgraph(tmp_path, [gated(UpgradedBrain, upgrades={})], model)
    for accept in (False, True):
        with pytest.raises(VersionChanged) as changed:
            await second.resume("t", approve(paused), accept_new_version=accept)
        assert changed.value.diff == {"state_version": (1, 2)}

    upgrades = {1: lambda state: state | {"v": 2}}
    third = langgraph(tmp_path, [gated(UpgradedBrain, upgrades=upgrades)], model)
    done = await third.resume("t", approve(paused), accept_new_version=True)
    assert isinstance(done, Finished) and done.result.answer == "finished"
