"""The sandbox block through the Harness (#160, F7, ADR 0096), beyond U48 and
U49: default backends, one sandbox per run, replay and clean-up failures."""

import pytest

from agents.harness import Harness
from agents.tools import tool
from contract.sandbox import sandbox_name
from contract.sqlite import SQLiteSandboxLog
from features.sandbox import SandboxExtension
from kernel.ports import Finished
from ports.harness import DockerSandbox, E2BSandbox
from tests.blocks import FakeSandboxBackend, agent_files, blocks_harness, seen
from tests.support import ScriptedModel, final, response

AGENT = """---
description: {name} runs commands
{extra}
---
You run commands.
"""


def agent(name="runner", extra="sandbox: {}"):
    return {name: AGENT.format(name=name, extra=extra)}


def run(call_id, text):
    return (call_id, "run_command", {"command": text})


def test_with_no_backend_given_agents_get_docker_or_e2b_shared_per_image(tmp_path):
    files = {
        **agent("a", "sandbox: {image: 'python:3.14-slim'}"),
        **agent("b", "sandbox: {image: 'python:3.14-slim', network: true}"),
        **agent("c", "sandbox: {backend: e2b}"),
        **agent("plain", ""),
    }
    h = Harness.from_dir(agent_files(tmp_path, files), model=None, home=tmp_path)
    a, b, c = (
        next(
            e
            for e in h.registry.agents[n].extensions
            if isinstance(e, SandboxExtension)
        )
        for n in "abc"
    )
    assert (
        isinstance(a.backend, DockerSandbox) and a.backend.image == "python:3.14-slim"
    )
    assert b.backend is a.backend and b.network and not a.network
    assert isinstance(c.backend, E2BSandbox) and c.backend.template is None
    plain = h.registry.agents["plain"]
    assert not any(isinstance(e, SandboxExtension) for e in plain.extensions)
    explained = h.explain()["agents"]["a"]
    kinds = [e["type"] for e in explained["extensions"]]
    assert "SandboxExtension" in kinds and "_Reattach" in kinds
    [command] = [t for t in explained["tools"] if t["name"] == "run_command"]
    assert command["risk"] == "contained"


def test_agents_that_share_a_run_must_agree_on_the_sandbox(tmp_path, fake_sandbox):
    lead = AGENT.format(name="lead", extra="delegates: [helper]\nsandbox: {}")
    files = {"lead": lead, **agent("helper", "sandbox: {network: true}")}
    with pytest.raises(ValueError, match="share one sandbox per run"):
        blocks_harness(tmp_path, files, None, sandbox=fake_sandbox)
    files["helper"] = AGENT.format(name="helper", extra="sandbox: {ttl_s: 60}")
    blocks_harness(tmp_path, files, None, sandbox=fake_sandbox)  # ttl_s may differ


async def test_a_delegate_works_in_its_parents_sandbox(tmp_path, fake_sandbox):
    lead = AGENT.format(name="lead", extra="delegates: [helper]\nsandbox: {}")
    files = {"lead": lead, **agent("helper")}
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[run("c0", "echo one > /f")]),
            ("llm:1",): response(calls=[("c1", "ask_helper", {"task": "Append."})]),
            ("agent:1.0", "llm:0"): response(calls=[run("c0", "echo two >> /f")]),
            ("agent:1.0", "llm:1"): final("appended"),
            ("llm:2",): response(calls=[run("c2", "cat /f")]),
            ("llm:3",): final("done"),
        }
    )
    h = blocks_harness(tmp_path, files, model, sandbox=fake_sandbox)
    status = await h.run("lead", "Work.", thread="t1")
    assert isinstance(status, Finished) and status.result.status == "done"
    assert '"stdout": "one\\ntwo\\n"' in seen(model.requests[-1])
    assert {n for n, _ in fake_sandbox.history()} == {sandbox_name("t1", status.run_id)}
    assert fake_sandbox.created() == 1 and fake_sandbox.names() == []


async def test_a_replay_serves_run_command_from_the_recording(tmp_path, fake_sandbox):
    script = {
        ("llm:0",): response(calls=[run("c0", "echo hello")]),
        ("llm:1",): final("done"),
    }
    h = blocks_harness(tmp_path, agent(), ScriptedModel(script), sandbox=fake_sandbox)
    done = await h.run("runner", "Say hello.", thread="t1")
    events = len(fake_sandbox.events())
    report = await h.replay(done.run_id)
    assert report.first_divergence is None and report.live_calls == 0
    assert report.result is not None and report.result.answer == "done"
    assert len(fake_sandbox.events()) == events  # the replay touched no sandbox


class Undeletable(FakeSandboxBackend):
    async def delete(self, name):
        raise RuntimeError("the daemon went away")


async def test_a_failed_delete_keeps_the_result_and_leaves_it_for_the_sweep(tmp_path):
    backend = Undeletable(tmp_path / "sandboxes")
    script = {
        ("llm:0",): response(calls=[run("c0", "echo hello")]),
        ("llm:1",): final("done"),
    }
    h = blocks_harness(tmp_path, agent(), ScriptedModel(script), sandbox=backend)
    done = await h.run("runner", "Say hello.", thread="t1")
    assert isinstance(done, Finished) and done.result.answer == "done"
    name = sandbox_name("t1", done.run_id)
    assert backend.names() == [name]
    assert SQLiteSandboxLog(h.database).tracked(name) == "Undeletable"


async def test_a_plain_runtime_run_also_deletes_its_sandbox(tmp_path, fake_sandbox):
    script = {
        ("llm:0",): response(calls=[run("c0", "echo hello")]),
        ("llm:1",): final("done"),
    }
    h = blocks_harness(
        tmp_path, agent(), ScriptedModel(script), sandbox=fake_sandbox, runtime="plain"
    )
    done = await h.run("runner", "Say hello.")
    assert done.result.status == "done"
    assert fake_sandbox.created() == 1 and fake_sandbox.names() == []


def test_a_tool_of_its_own_called_run_command_clashes_with_the_sandboxes(
    tmp_path, fake_sandbox
):
    @tool
    def run_command(command: str) -> str:
        """Run a command on this machine."""
        return command

    files = agent(extra="tools: [run_command]\nsandbox: {}")
    with pytest.raises(ValueError, match="used twice"):
        blocks_harness(tmp_path, files, None, sandbox=fake_sandbox, tools=[run_command])


@pytest.mark.parametrize(("config", "expected"), [("{}", 86400), ("{ttl_s: 60}", 60)])
def test_sandbox_idle_ttl_from_agent_file(tmp_path, fake_sandbox, config, expected):
    h = blocks_harness(
        tmp_path, agent(extra=f"sandbox: {config}"), None, sandbox=fake_sandbox
    )
    extension = next(
        e
        for e in h.registry.agents["runner"].extensions
        if isinstance(e, SandboxExtension)
    )
    assert extension.ttl_s == expected
