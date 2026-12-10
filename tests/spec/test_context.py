"""U41 and U42 (M1b): the run context and credentials (K6, K11, F8, S4, ADR 0049).

Both run on LangGraph through the Harness: the context is given once, at start,
and a new Harness on the same home resumes the run with nothing re-supplied.
"""

import json
from pathlib import Path

import pytest

from agents.harness import Harness
from agents.tools import tool
from kernel.context import CredentialsHandle, RunContext
from kernel.ports import Finished, Paused, ToolContext
from tests.support import (
    PRICE,
    ScriptedModel,
    final,
    response,
    stub_xfail,
    text,
)

TASK = "Why did signups drop?"
CONTEXT = RunContext(
    user_id="u42",
    tenant_id="acme",
    credentials=CredentialsHandle(ref="user:42"),
)
LEAD = """---
description: Investigates
tools: [whoami, publish]
delegates: [helper]
{cap}---
You investigate.
"""
HELPER = """---
description: Helps
tools: [whoami]
---
You help.
"""


class ContextLog:
    """Each tool call's `run_context`, and each run start and end's `RunInfo`."""

    def __init__(self):
        self.tools: list[RunContext] = []
        self.runs: list[RunContext] = []

    def tool_set(self):
        @tool
        def whoami(ctx: ToolContext) -> str:
            """Who this run acts for."""
            self.tools.append(ctx.run_context)
            return ctx.run_context.user_id or "nobody"

        @tool(risk="write", approval=True)
        def publish(text: str, ctx: ToolContext) -> str:
            """Publish a report."""
            self.tools.append(ctx.run_context)
            return "published"

        return [whoami, publish]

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


def agents_dir(root, *, cap=None):
    folder = root / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    capped = "" if cap is None else f"max_cost_usd: {cap}\n"
    (folder / "lead.md").write_text(LEAD.format(cap=capped))
    (folder / "helper.md").write_text(HELPER)
    return folder


CONTEXT_SCRIPT = {
    ("llm:0",): response(
        calls=[
            ("call_0", "whoami", {}),
            ("call_1", "ask_helper", {"task": "Check who asks."}),
            ("call_2", "publish", {"text": "draft"}),
        ]
    ),
    ("agent:0.1", "llm:0"): response(calls=[("call_0", "whoami", {})]),
    ("agent:0.1", "llm:1"): final("checked"),
    ("llm:1",): response(calls=[("call_0", "whoami", {})]),  # after the resume
    ("llm:2",): final("done"),
}


def harness(root, log, script, **options):
    model = script if isinstance(script, ScriptedModel) else ScriptedModel(script)
    return Harness.from_dir(
        agents_dir(root, cap=options.pop("cap", None)),
        model=model,
        tools=log.tool_set(),
        runtime="langgraph",
        home=root / "home",
        observers=[log],
        **options,
    )


@stub_xfail("#99")
async def test_U41_run_context_reaches_every_tool_and_observer_across_a_resume(
    tmp_path,
):
    log = ContextLog()
    paused = await harness(tmp_path, log, CONTEXT_SCRIPT).run(
        "lead", TASK, thread="t1", context=CONTEXT
    )
    assert isinstance(paused, Paused)
    [request] = paused.requests
    # A new process: nothing is re-supplied, the saved context comes back.
    resumed = harness(tmp_path, log, CONTEXT_SCRIPT)
    done = await resumed.resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.status == "done"
    # whoami (lead), whoami (helper), publish, whoami after the resume.
    assert log.tools == [CONTEXT] * 4
    assert log.runs == [CONTEXT] * 4  # two segments, each started and finished
    assert CONTEXT.permissions == () and CONTEXT.memory_scope is None

    # Without a context, tools and observers see RunContext().
    log.tools.clear(), log.runs.clear()
    plain = harness(tmp_path / "plain", log, CONTEXT_SCRIPT)
    paused = await plain.run("lead", TASK, thread="t2")
    [request] = paused.requests
    await plain.resume(paused, {request.approval_id: Harness.approve(request, "Mi")})
    assert log.tools == [RunContext()] * 4
    assert log.runs == [RunContext()] * 4


class Always(dict):
    """A script that answers every model call alike."""

    def __init__(self, answer):
        super().__init__()
        self.answer = answer

    def __missing__(self, path):
        return self.answer


@stub_xfail("#99")
@pytest.mark.parametrize(
    ("agent_cap", "run_cap", "budget", "calls"),
    [
        (None, None, 0.03, 3),  # the context's budget alone stops the run
        (0.10, 0.05, 0.03, 3),  # the context's is the tightest
        (0.10, 0.02, 0.03, 2),  # the run's is the tightest
        (0.01, 0.05, 0.03, 1),  # the agent's is the tightest
    ],
)
async def test_U41_budget_usd_is_a_cost_cap_and_the_tightest_cap_applies(
    tmp_path, agent_cap, run_cap, budget, calls
):
    log = ContextLog()
    model = ScriptedModel(Always(response(calls=[("call_0", "whoami", {})])))
    h = harness(tmp_path, log, model, cap=agent_cap)
    status = await h.run(
        "lead",
        TASK,
        max_cost_usd=run_cap,
        context=RunContext(user_id="u42", budget_usd=budget),
    )
    assert isinstance(status, Finished)
    assert status.result.status == "stopped"
    assert status.result.error == "cost budget spent"
    assert status.result.usage.cost_usd == calls * PRICE
    assert len(model.requests) == calls


SECRET_LEAD = """---
description: Fetches with a token
tools: [fetch, fetch_missing, publish]
---
You fetch.
"""


def secret_tools(seen):
    @tool(risk="write")
    async def fetch(ctx: ToolContext) -> str:
        """Fetch with the user's token."""
        secret = await ctx.secret("token")
        seen.append(secret.get_secret_value())
        return "fetched"  # never the secret

    @tool(risk="write")  # nothing was sent, so permanent, not unknown_outcome
    async def fetch_missing(ctx: ToolContext) -> str:
        """Fetch with a token the user doesn't have."""
        await ctx.secret("absent")
        return "unreachable"

    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a report."""
        return "published"

    return [fetch, fetch_missing, publish]


SECRET_SCRIPT = {
    ("llm:0",): response(
        calls=[
            ("call_0", "fetch", {}),
            ("call_1", "fetch_missing", {}),
            ("call_2", "publish", {"text": "draft"}),
        ]
    ),
    ("llm:1",): response(calls=[("call_0", "fetch", {})]),  # after the resume
    ("llm:2",): final("done"),
}


def files_with(root: Path, needle: str) -> list[str]:
    """Every file under `root` (databases, WAL files, checkpoints) holding `needle`."""
    return [
        str(p.relative_to(root))
        for p in sorted(root.rglob("*"))
        if p.is_file() and needle.encode() in p.read_bytes()
    ]


@stub_xfail("#100")
@pytest.mark.parametrize("content", [False, True], ids=["content_off", "content_on"])
async def test_U42_a_secret_never_leaves_the_tool_that_asked_for_it(
    tmp_path, fake_credentials, span_exporter, content
):
    from ports.otel import OpenTelemetryObserver

    fake_credentials.missing.add("absent")
    sentinel = fake_credentials.sentinel("token", "user:42")
    seen: list[str] = []
    model = ScriptedModel(SECRET_SCRIPT)
    folder = tmp_path / "agents"
    folder.mkdir()
    (folder / "lead.md").write_text(SECRET_LEAD)

    def build():
        return Harness.from_dir(
            folder,
            model=model,
            tools=secret_tools(seen),
            runtime="langgraph",
            home=tmp_path / "home",
            credentials=fake_credentials,
            observers=[OpenTelemetryObserver(span_exporter.provider, content=content)],
        )

    first = build()
    paused = await first.run("lead", TASK, thread="t1", context=CONTEXT)
    assert isinstance(paused, Paused)
    assert sorted(fake_credentials.lookups) == [
        ("user:42", "absent"),
        ("user:42", "token"),
    ]
    [request] = paused.requests
    second = build()
    done = await second.resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.status == "done"
    # Looked up again after the resume, with the handle saved at start.
    assert fake_credentials.lookups[-1] == ("user:42", "token")
    assert seen == [sentinel, sentinel]

    # The missing secret: a permanent failure naming the handle and the name.
    tool_results = [
        part
        for message in model.requests[1].messages
        if message["role"] == "tool"
        for part in message["parts"]
    ]
    missing = tool_results[1]
    assert missing["is_error"] is True
    shown = text({"role": "tool", "parts": [missing]})
    assert shown.startswith("Error (permanent)")
    assert "user:42" in shown and "absent" in shown

    # Nowhere: checkpoints and every store row (one database, plus its WAL),
    # spans, AG-UI events, the model view, explain().
    assert files_with(tmp_path / "home", sentinel) == []
    assert sentinel not in json.dumps(span_exporter.spans())
    assert sentinel not in json.dumps(second.outbox.read())
    assert sentinel not in json.dumps(
        [r.model_dump(mode="json") for r in model.requests]
    )
    assert sentinel not in json.dumps(second.explain(), default=str)
