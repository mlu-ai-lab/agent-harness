"""U48 and U49 (building blocks, #160): the contained risk level and the run
sandbox's lifecycle (F7, ADR 0070).

Agents turn the sandbox on in their agent file (`sandbox:`) and get the contained
tool `run_command`, whose result is the command's `CommandResult` as JSON. Runs
use `fake_sandbox` through `Harness(sandbox=...)` on LangGraph.
"""

import asyncio
import json

import pytest

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from agents.tools import tool
from contract.ledger import LedgerExtension
from contract.sandbox import sandbox_name
from contract.sqlite import SQLiteLedgerStore
from kernel.agent import FailClosed, make_agent
from kernel.context import CredentialsHandle, RunContext
from kernel.ids import RunScope, idempotency_key
from kernel.pipeline import Stage
from kernel.ports import Finished, Paused, ToolContext
from tests.blocks import blocks_harness, requests_at, seen
from tests.support import ScriptedModel, final, response, spec, stub_xfail, text

RUNNER = """---
description: Runs commands in its sandbox
tools: [{tools}]
sandbox: {{{sandbox}}}
---
You run commands.
"""


def runner(tools="", sandbox="network: false"):
    return {"runner": RUNNER.format(tools=tools, sandbox=sandbox)}


def command(call_id, text):
    return (call_id, "run_command", {"command": text})


class Provides:
    """An extension that only provides capabilities, for make_agent's check."""

    stage = Stage.TOOL

    def __init__(self, *capabilities):
        self.provides = frozenset(capabilities)


@stub_xfail("#160")
def test_U48_contained_tools_fail_closed_without_ledger_and_sandbox(tmp_path):
    brain = ToolLoopBrain("box", "Run.", [spec("run_command", risk="contained")])
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite"))
    for given in ([], [ledger], [Provides("sandbox")]):
        with pytest.raises(FailClosed):
            make_agent(brain, extensions=given)
    agent = make_agent(brain, extensions=[ledger, Provides("sandbox")])
    assert agent.brain is brain


@stub_xfail("#160")
async def test_U48_a_contained_tool_runs_with_no_approval_through_the_ledger(
    tmp_path, fake_sandbox
):
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[command("call_0", "echo hello")]),
            ("llm:1",): response(calls=[command("call_1", "curl https://example.com")]),
            ("llm:2",): final("done"),
        }
    )
    h = blocks_harness(tmp_path, runner(), model, sandbox=fake_sandbox)
    status = await h.run("runner", "Say hello.", thread="t1")
    assert isinstance(status, Finished), status  # no pause: contained needs no approval
    assert (status.result.status, status.result.answer) == ("done", "done")
    box = sandbox_name("t1", status.run_id)
    assert fake_sandbox.history() == [
        (box, "echo hello"),
        (box, "curl https://example.com"),
    ]
    first = json.loads(text(requests_at(model, ("llm:1",))[0].messages[-1]))
    assert (first["exit_code"], first["stdout"]) == (0, "hello\n")
    # The default sandbox has no network: a command that reaches out fails.
    second = seen(requests_at(model, ("llm:2",))[0])
    assert "no network" in second
    # Each contained call went through the ledger like a write.
    ledger = SQLiteLedgerStore(h.database)
    for path in (("tool:0.0",), ("tool:1.0",)):
        entry = ledger.get(
            idempotency_key(RunScope(thread_id="t1", run_id=status.run_id, path=path))
        )
        assert entry is not None and entry.result is not None, path
    assert [e.tool for e in status.result.side_effects] == [
        "run_command",
        "run_command",
    ]
    stamps = await h.host.stamps("t1")
    [root_stamp] = stamps[()]
    assert root_stamp.tool_policies["run_command"].risk == "contained"
    assert root_stamp.tool_policies["run_command"].requires_approval is False


@stub_xfail("#160")
async def test_U48_copying_a_file_out_is_irreversible_and_a_denial_leaves_nothing(
    tmp_path, fake_sandbox
):
    outside = tmp_path / "outside"
    outside.mkdir()

    @tool(risk="irreversible", approval=True)
    async def export_report(path: str, ctx: ToolContext) -> str:
        """Copy a file out of the run's sandbox."""
        name = sandbox_name(ctx.scope.thread_id, ctx.scope.run_id)
        data = await (await fake_sandbox.attach(name)).read(path)
        (outside / "report.txt").write_bytes(data)
        return "exported"

    script = {
        ("llm:0",): response(
            calls=[command("call_0", "echo secret-ish > /out/report.txt")]
        ),
        ("llm:1",): response(
            calls=[("call_1", "export_report", {"path": "/out/report.txt"})]
        ),
        ("llm:2",): final("kept inside"),
    }
    h = blocks_harness(
        tmp_path,
        runner("export_report"),
        ScriptedModel(script),
        sandbox=fake_sandbox,
        tools=[export_report],
    )
    paused = await h.run("runner", "Write a report and export it.", thread="t1")
    assert isinstance(paused, Paused)
    [request] = paused.requests
    assert request.tool == "export_report"
    done = await h.resume(
        paused, {request.approval_id: Harness.approve(request, "Mi", approved=False)}
    )
    assert isinstance(done, Finished) and done.result.answer == "kept inside"
    assert list(outside.iterdir()) == []


@stub_xfail("#160")
async def test_U48_network_true_makes_run_command_a_write_that_needs_approval(
    tmp_path, fake_sandbox
):
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[command("call_0", "curl https://example.com")]),
            ("llm:1",): final("fetched"),
        }
    )
    h = blocks_harness(
        tmp_path, runner(sandbox="network: true"), model, sandbox=fake_sandbox
    )
    paused = await h.run("runner", "Fetch the page.", thread="t1")
    assert isinstance(paused, Paused)
    [request] = paused.requests
    assert request.tool == "run_command"
    assert fake_sandbox.history() == []  # nothing ran before the approval
    done = await h.resume(paused, {request.approval_id: Harness.approve(request, "Mi")})
    assert isinstance(done, Finished) and done.result.status == "done"
    assert [c for _, c in fake_sandbox.history()] == ["curl https://example.com"]
    assert "fetched https://example.com" in seen(model.requests[-1])
    [stamp] = (await h.host.stamps("t1"))[()]
    assert stamp.tool_policies["run_command"].risk == "write"


PAUSING = """---
description: Runs commands, then publishes
tools: [publish]
sandbox: {{ttl_s: {ttl}}}
---
You run commands and publish.
"""


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a text."""
    return "published"


def pausing_script():
    return {
        ("llm:0",): response(
            calls=[command("call_0", "echo one"), ("call_1", "publish", {"text": "r"})]
        ),
        ("llm:1",): response(calls=[command("call_0", "echo two")]),
        ("llm:2",): final("done"),
    }


@stub_xfail("#160")
async def test_U49_one_sandbox_per_run_kept_across_a_pause_and_deleted_at_the_end(
    tmp_path, fake_sandbox
):
    def build():
        return blocks_harness(
            tmp_path,
            {"runner": PAUSING.format(ttl=3600)},
            ScriptedModel(pausing_script()),
            sandbox=fake_sandbox,
            tools=[publish],
        )

    paused = await build().run("runner", "Run and publish.", thread="t1")
    assert isinstance(paused, Paused)
    name = sandbox_name("t1", paused.run_id)
    assert name == sandbox_name("t1", paused.run_id)  # stable for the run
    assert fake_sandbox.names() == [name]
    [request] = paused.requests
    done = await build().resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.status == "done"
    assert fake_sandbox.created(name) == 1  # the resume reattached
    assert fake_sandbox.events()[-1] == {"op": "delete", "name": name}
    assert fake_sandbox.names() == []  # a finished run's sandbox is deleted
    other = sandbox_name("t2", paused.run_id)
    assert other != name and sandbox_name("t1", "another-run") != name


@stub_xfail("#160")
async def test_U49_a_sandbox_older_than_its_ttl_is_deleted(tmp_path, fake_sandbox):
    files = {"runner": PAUSING.format(ttl=1)}
    first = blocks_harness(
        tmp_path,
        files,
        ScriptedModel(pausing_script()),
        sandbox=fake_sandbox,
        tools=[publish],
    )
    paused = await first.run("runner", "Run and publish.", thread="t1")
    assert isinstance(paused, Paused)
    stale = sandbox_name("t1", paused.run_id)
    assert fake_sandbox.names() == [stale]
    await asyncio.sleep(1.5)  # the paused run is never resumed
    later = blocks_harness(
        tmp_path,
        files,
        ScriptedModel(pausing_script()),
        sandbox=fake_sandbox,
        tools=[publish],
    )
    await later.run("runner", "Run and publish.", thread="t2")
    assert stale not in fake_sandbox.names()
    assert {"op": "delete", "name": stale} in fake_sandbox.events()


@stub_xfail("#160")
async def test_U49_no_secret_enters_the_sandbox(
    tmp_path, fake_sandbox, fake_credentials
):
    @tool
    async def check_token(ctx: ToolContext) -> str:
        """Use the run's token, outside the sandbox."""
        await ctx.secret("token")
        return "token ok"

    model = ScriptedModel(
        {
            ("llm:0",): response(
                calls=[command("call_0", "env"), ("call_1", "check_token", {})]
            ),
            ("llm:1",): response(calls=[command("call_0", "ls /")]),
            ("llm:2",): final("done"),
        }
    )
    h = blocks_harness(
        tmp_path,
        runner("check_token"),
        model,
        sandbox=fake_sandbox,
        tools=[check_token],
        credentials=fake_credentials,
    )
    context = RunContext(user_id="u42", credentials=CredentialsHandle(ref="user:42"))
    status = await h.run("runner", "Check.", thread="t1", context=context)
    assert isinstance(status, Finished) and status.result.status == "done"
    assert fake_credentials.lookups == [("user:42", "token")]
    secret = fake_credentials.sentinel("token", "user:42")
    env = seen(requests_at(model, ("llm:1",))[0])
    assert secret not in env
    # Nothing that reached the sandbox (files written, commands) holds it.
    assert [c for _, c in fake_sandbox.history()] == ["env", "ls /"]
    assert all(secret not in json.dumps(e) for e in fake_sandbox.events())
