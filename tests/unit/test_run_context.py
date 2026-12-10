"""K6 beyond U41: the run context on PlainHost, secrets at use, and the third cap.

U41 runs on LangGraph through a pause; these pin what a caller of either host
sees: the context in every tool and observer, `ctx.secret` through the host's
resolver, a missing secret as a `permanent` failure, `budget_usd` as a cost
cap, a replay that stops where the budget stopped the run, and checkpoints
that hold the handle but never the secret.
"""

import math
from pathlib import Path

import pytest

from agents.harness import Harness
from agents.tools import tool
from kernel.context import CredentialMissing, CredentialsHandle, RunContext
from kernel.ids import RunScope
from kernel.ports import Finished, Paused, ToolContext
from ports.credentials import EnvCredentials
from tests.support import (
    PRICE,
    FakeCredentials,
    ScriptedModel,
    final,
    response,
    spec,
    text,
)

CONTEXT = RunContext(
    user_id="u42", tenant_id="acme", credentials=CredentialsHandle(ref="user:42")
)
LEAD = """---
description: Leads
tools: [whoami, fetch, fetch_missing, publish]
delegates: [helper]
---
You lead.
"""
HELPER = """---
description: Helps
tools: [whoami]
---
You help.
"""


class Log:
    """What tools and observers saw, and each secret a tool resolved."""

    def __init__(self):
        self.tools: list[RunContext] = []
        self.runs: list[RunContext] = []
        self.secrets: list[str] = []

    def tool_set(self):
        @tool
        def whoami(ctx: ToolContext) -> str:
            """Who this run acts for."""
            self.tools.append(ctx.run_context)
            return ctx.run_context.user_id or "nobody"

        @tool(risk="write")
        async def fetch(ctx: ToolContext) -> str:
            """Fetch with the user's token."""
            self.secrets.append((await ctx.secret("token")).get_secret_value())
            return "fetched"

        @tool(risk="write")
        async def fetch_missing(ctx: ToolContext) -> str:
            """Fetch with a token nobody has."""
            await ctx.secret("absent")
            return "unreachable"

        @tool(risk="write", approval=True)
        def publish(text: str) -> str:
            """Publish a report."""
            return "published"

        return [whoami, fetch, fetch_missing, publish]

    def run_started(self, run):
        self.runs.append(run.context)

    def run_finished(self, run, outcome):
        self.runs.append(run.context)

    def effect_started(self, ctx, effect):
        pass

    def effect_finished(self, ctx, effect, result, usage):
        pass

    def human_requested(self, ctx, request):
        pass

    def human_resolved(self, ctx, request, decision):
        pass


def build(root: Path, log: Log, script, **options) -> Harness:
    folder = root / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "lead.md").write_text(LEAD)
    (folder / "helper.md").write_text(HELPER)
    model = script if isinstance(script, ScriptedModel) else ScriptedModel(script)
    return Harness.from_dir(
        folder,
        model=model,
        tools=log.tool_set(),
        home=root / "home",
        observers=[log],
        **options,
    )


SCRIPT = {
    ("llm:0",): response(
        calls=[
            ("call_0", "whoami", {}),
            ("call_1", "ask_helper", {"task": "Check who asks."}),
            ("call_2", "fetch", {}),
            ("call_3", "fetch_missing", {}),
        ]
    ),
    ("agent:0.1", "llm:0"): response(calls=[("call_0", "whoami", {})]),
    ("agent:0.1", "llm:1"): final("checked"),
    ("llm:1",): final("done"),
}


def tool_results(model: ScriptedModel, path: tuple[str, ...]) -> list[dict]:
    """The tool results the model call at `path` was sent."""
    [request] = [r for r in model.requests if r.path == path]
    return [
        part
        for message in request.messages
        if message["role"] == "tool"
        for part in message["parts"]
    ]


async def test_plain_host_gives_every_tool_and_observer_the_context(tmp_path):
    log, credentials = Log(), FakeCredentials(missing={"absent"})
    model = ScriptedModel(SCRIPT)
    h = build(tmp_path, log, model, credentials=credentials)
    status = await h.run("lead", "Who asks?", context=CONTEXT)
    assert isinstance(status, Finished) and status.result.status == "done"
    assert log.tools == [CONTEXT, CONTEXT]  # the lead's whoami and the helper's
    assert log.runs == [CONTEXT, CONTEXT]
    # The secret came from the harness's resolver, with the run's handle.
    assert log.secrets == [credentials.sentinel("token", "user:42")]
    assert credentials.lookups == [("user:42", "token"), ("user:42", "absent")]


async def test_a_missing_secret_is_permanent_and_names_the_handle_and_name(tmp_path):
    log, credentials = Log(), FakeCredentials(missing={"absent"})
    model = ScriptedModel(SCRIPT)
    h = build(tmp_path, log, model, credentials=credentials)
    await h.run("lead", "Who asks?", context=CONTEXT)
    missing = tool_results(model, ("llm:1",))[3]
    assert missing["is_error"] is True
    shown = text({"role": "tool", "parts": [missing]})
    # A write tool, yet `permanent`: nothing was sent, so not unknown_outcome.
    assert shown.startswith("Error (permanent)")
    assert "'absent'" in shown and "'user:42'" in shown
    assert "no such secret" not in shown  # the resolver's own words never pass


async def test_without_a_context_tools_and_observers_see_an_empty_one(tmp_path):
    log, credentials = Log(), FakeCredentials()
    h = build(tmp_path, log, SCRIPT, credentials=credentials)
    await h.run("lead", "Who asks?")
    assert log.tools == [RunContext()] * 2 and log.runs == [RunContext()] * 2
    assert credentials.lookups == [(None, "token"), (None, "absent")]


async def test_tool_context_secret_asks_the_resolver_with_the_handle():
    credentials = FakeCredentials(missing={"absent"})
    ctx = ToolContext(
        scope=RunScope(thread_id="t", run_id="r", path=("tool:0.0",)),
        idempotency_key="k",
        attempt=1,
        spec=spec(),
        run_context=CONTEXT,
        credentials=credentials,
    )
    secret = await ctx.secret("token")
    assert secret.get_secret_value() == credentials.sentinel("token", "user:42")
    with pytest.raises(CredentialMissing, match=r"'absent'.*'user:42'"):
        await ctx.secret("absent")
    # The resolver is never part of what a ToolContext dumps or shows.
    assert "credentials" not in ctx.model_dump() and "Fake" not in repr(ctx)


async def test_tool_context_without_a_resolver_has_no_secrets():
    ctx = ToolContext(
        scope=RunScope(thread_id="t", run_id="r", path=("tool:0.0",)),
        idempotency_key="k",
        attempt=1,
        spec=spec(),
    )
    with pytest.raises(CredentialMissing, match="'token'"):
        await ctx.secret("token")


async def test_env_credentials_read_the_variable_and_ignore_the_handle(monkeypatch):
    monkeypatch.setenv("HARNESS_TEST_TOKEN", "from-the-environment")
    monkeypatch.delenv("HARNESS_TEST_ABSENT", raising=False)
    env = EnvCredentials()
    for handle in (None, CredentialsHandle(ref="user:42")):
        secret = await env.resolve(handle, "HARNESS_TEST_TOKEN")
        assert secret.get_secret_value() == "from-the-environment"
    with pytest.raises(CredentialMissing, match="HARNESS_TEST_ABSENT"):
        await env.resolve(None, "HARNESS_TEST_ABSENT")


class Always(dict):
    def __missing__(self, path):
        return response(calls=[("call_0", "whoami", {})])


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_budget_usd_stops_the_run_on_either_host(tmp_path, runtime):
    log = Log()
    model = ScriptedModel(Always())
    h = build(tmp_path, log, model, runtime=runtime)
    status = await h.run("lead", "Loop", context=RunContext(budget_usd=0.02))
    assert isinstance(status, Finished)
    assert (status.result.status, status.result.error) == (
        "stopped",
        "cost budget spent",
    )
    assert status.result.usage.cost_usd == 2 * PRICE
    assert len(model.requests) == 2


@pytest.mark.parametrize("budget", [0, -1.0, math.nan, math.inf])
@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_a_bad_budget_fails_before_anything_runs(tmp_path, runtime, budget):
    log = Log()
    model = ScriptedModel(Always())
    h = build(tmp_path, log, model, runtime=runtime)
    with pytest.raises(ValueError, match="budget_usd"):
        await h.run("lead", "Loop", context=RunContext(budget_usd=budget))
    assert model.requests == [] and log.runs == []


async def test_a_replay_stops_where_the_budget_stopped_the_run(tmp_path):
    h = build(tmp_path, Log(), ScriptedModel(Always()))
    stopped = await h.run("lead", "Loop", context=RunContext(budget_usd=0.03))
    report = await h.replay(stopped.run_id)
    assert report.first_divergence is None and report.live_calls == 0
    assert report.result == stopped.result


async def test_langgraph_saves_the_handle_never_the_secret(tmp_path):
    log, credentials = Log(), FakeCredentials(missing={"absent"})
    script = {
        **SCRIPT,
        ("llm:1",): response(calls=[("call_0", "publish", {"text": "draft"})]),
        ("llm:2",): response(calls=[("call_0", "fetch", {})]),  # after the resume
        ("llm:3",): final("done"),
    }

    def harness():
        return build(
            tmp_path, log, script, runtime="langgraph", credentials=credentials
        )

    paused = await harness().run("lead", "Who asks?", thread="t1", context=CONTEXT)
    assert isinstance(paused, Paused)
    [request] = paused.requests
    done = await harness().resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.status == "done"
    sentinel = credentials.sentinel("token", "user:42")
    # Looked up at use, again after the resume, with the handle saved at start.
    assert log.secrets == [sentinel, sentinel]
    assert credentials.lookups[-1] == ("user:42", "token")
    files = [p for p in sorted((tmp_path / "home").rglob("*")) if p.is_file()]
    assert not [p for p in files if sentinel.encode() in p.read_bytes()]
    assert [p for p in files if b"user:42" in p.read_bytes()]  # the handle is saved
