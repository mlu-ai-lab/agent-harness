"""Fresh-process investigation driver; crashes exist only in test doubles.

Scenario design adapted from repository-owned reference/prototype/step8 at
83fab9e; no reference imports or third-party source copied.
Licence: not declared by the source repository (NOASSERTION).
"""

import asyncio
import json
import sys
from pathlib import Path

from agents.toolloop import NUDGE, ToolLoopBrain
from contract.outbox import Outbox
from contract.pinning import Pinner
from features.skills import SkillLibrary, SkillSource
from kernel.effects import Decision
from kernel.ports import Paused
from ports.agui import AgUiSink
from ports.jsonschema import JsonSchemaValidator
from tests.harness import host
from tests.support import (
    AutoHuman,
    CrashSink,
    ExecutionLog,
    FakeService,
    ScriptedModel,
    Tools,
    backend_stores,
    crash_at,
    file_traced,
    final,
    response,
    write_skill,
)

TASK = "Signups dropped 18%. Investigate and pause spring_promo."
ANSWER = "SUMMARY | analyst Method v1: paid_search -41%; all countries -18% | fixer: paused spring_promo | data fresh"
# Literal compatibility data: never derive this from a run under test.
GOLDEN_PATHS = [
    ("llm:0",),
    ("agent:0.0",),
    ("agent:0.1",),
    ("tool:0.2",),
    ("agent:0.0", "llm:0"),
    ("agent:0.1", "llm:0"),
    ("agent:0.0", "tool:0.0"),
    ("agent:0.1", "tool:0.0/ask:0"),
    ("agent:0.0", "llm:1"),
    ("agent:0.0", "tool:1.0"),
    ("agent:0.0", "llm:2"),
    ("agent:0.0", "tool:2.0"),
    ("agent:0.0", "llm:3"),
    ("agent:0.1", "tool:0.0"),
    ("agent:0.1", "llm:1"),
    ("llm:1",),
]


def tool_texts(request):
    """The text of every tool result the model was sent since this run's task,
    the last user message that isn't a nudge, in order. A run that continues
    its thread's last run (ADR 0095) also sends that run's transcript first."""
    users = [
        i
        for i, m in enumerate(request.messages)
        if m.get("role") == "user"
        and "".join(p.get("text", "") for p in m.get("parts", [])) != NUDGE
    ]
    turn = request.messages[users[-1] :] if users else request.messages
    return [
        "".join(text["text"] for text in result["parts"])
        for message in turn
        if message.get("role") == "tool"
        for result in message["parts"]
    ]


def check_view(request, *, skills):
    text = str(request.messages)
    names = [t.name for t in request.tools]
    assert ("read_skill" in names) == bool(skills)
    if skills:
        assert "funnel" in text
    assert "EVIL" not in text


def script():
    def root(request):
        check_view(request, skills=False)
        return response(
            calls=[
                ("call_0", "delegate_analyst", {"task": "decompose"}),
                ("call_1", "delegate_fixer", {"task": "pause spring_promo"}),
                ("call_2", "data_quality", {}),
            ]
        )

    def analyst(request):
        check_view(request, skills=True)
        return response(calls=[("call_0", "read_skill", {"name": "funnel"})])

    def analyst_answer(request):
        texts = tool_texts(request)
        version = "v1" if "Method v1" in texts[0] else "v2"
        return final("analyst Method " + version + ": " + "; ".join(texts[1:]))

    return {
        ("llm:0",): root,
        ("llm:1",): lambda r: final("SUMMARY | " + " | ".join(tool_texts(r))),
        ("agent:0.0", "llm:0"): analyst,
        ("agent:0.0", "llm:1"): lambda r: response(
            calls=[("call_0", "query_metrics", {"by": "channel"})]
        ),
        ("agent:0.0", "llm:2"): lambda r: response(
            calls=[("call_0", "query_metrics", {"by": "country"})]
        ),
        ("agent:0.0", "llm:3"): analyst_answer,
        ("agent:0.1", "llm:0"): lambda r: response(
            calls=[("call_0", "pause_campaign", {"campaign": "spring_promo"})]
        ),
        ("agent:0.1", "llm:1"): lambda r: final("fixer: " + tool_texts(r)[-1]),
    }


def object_spec(name, properties, **options):
    from kernel.effects import ToolSpec

    return ToolSpec(
        name=name,
        description=name,
        input_schema={
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
        **options,
    )


class FileObserver:
    """Persist public callbacks across hard kills without a telemetry dependency."""

    def __init__(self, root):
        self.log = ExecutionLog(root / "observer.jsonl")

    def run_started(self, run):
        self.log.append(
            json.dumps({"kind": "run_started", "run": run.model_dump(mode="json")})
        )

    def run_finished(self, run, outcome):
        self.log.append(
            json.dumps({"kind": "run_finished", "run": run.model_dump(mode="json")})
        )

    def effect_started(self, ctx, effect):
        self.log.append(
            json.dumps({"kind": "effect_started", "ctx": ctx.model_dump(mode="json")})
        )

    def effect_finished(self, ctx, effect, result, usage):
        self.log.append(
            json.dumps({"kind": "effect_finished", "ctx": ctx.model_dump(mode="json")})
        )

    def human_requested(self, ctx, request):
        self.log.append(
            json.dumps(
                {
                    "kind": "human_requested",
                    "ctx": ctx.model_dump(mode="json"),
                    "id": request.approval_id,
                }
            )
        )

    def human_resolved(self, ctx, request, decision):
        self.log.append(
            json.dumps(
                {
                    "kind": "human_resolved",
                    "ctx": ctx.model_dump(mode="json"),
                    "id": request.approval_id,
                }
            )
        )


class StartCrashSink(CrashSink):
    def emit(self, scope, key, event):
        super().emit(scope, key, event)
        if event["type"] == "RUN_STARTED":
            crash_at("after_start")


def build(root, runtime, *, observer=None, database=None, watchers=()):
    from agents.toolloop import delegate_spec
    from contract.approvals import ApprovalsExtension
    from contract.ledger import LedgerExtension
    from features.skills import SkillsExtension

    root = Path(root)
    db = backend_stores(root, database)
    query = object_spec("query_metrics", {"by": {"type": "string"}})
    pause = object_spec(
        "pause_campaign",
        {"campaign": {"type": "string"}},
        risk="irreversible",
        requires_approval=True,
        idempotent=True,
    )
    dq = object_spec("data_quality", {})
    brains = [
        ToolLoopBrain(
            "investigator",
            "Investigate, delegate, summarise.",
            [
                delegate_spec("delegate_analyst", "Analyse"),
                delegate_spec("delegate_fixer", "Fix"),
                dq,
            ],
            delegates={"delegate_analyst": "analyst", "delegate_fixer": "fixer"},
        ),
        ToolLoopBrain("analyst", "Decompose metrics.", [query], skills=["funnel"]),
        ToolLoopBrain("fixer", "Pause campaign.", [pause]),
    ]
    lib = SkillLibrary(
        [
            SkillSource(path=root / "skills" / "trusted", trusted=True),
            SkillSource(path=root / "skills" / "untrusted", trusted=False),
        ]
    )
    extensions = [
        SkillsExtension(lib),
        LedgerExtension(db.ledger),
        ApprovalsExtension(db.approvals),
    ]
    # Permissions are per brain; the kernel also owns its allowlist.
    outbox = Outbox(db.events)
    sink = StartCrashSink(AgUiSink(outbox))
    log = ExecutionLog(root / "executions.log")
    tools = Tools("data fresh", log=log, service=FakeService(root / "service.sqlite"))
    h = host(
        root,
        brains,
        runtime=runtime,
        model=ScriptedModel(script(), log),
        tools=tools,
        human=AutoHuman() if runtime == "plain" else None,
        sink=sink,
        pinner=Pinner(lib, db.pins),
        observers=[observer or FileObserver(root), *watchers],
        extensions=extensions,
        validator=JsonSchemaValidator(),
        attempts=db.attempts,
        database=db.database,
    )
    return h, outbox


def build_observer(root, runtime, database=None):
    """#10 uses only #2–#6/#8: no skills, AG-UI adapter or tool-loop brain."""
    from contract.approvals import ApprovalsExtension
    from kernel.effects import CallLLM, RunAgent
    from tests.support import ScriptBrain, call, spec

    root = Path(root)
    db = backend_stores(root, database)
    parent = ScriptBrain(
        [
            [CallLLM(effect_id="llm:0", messages=[])],
            [
                RunAgent(effect_id="agent:0.0", agent="analyst", task="analyse"),
                RunAgent(effect_id="agent:0.1", agent="fixer", task="approve"),
                call("data_quality", effect_id="tool:0.2"),
            ],
        ],
        name="investigator",
        tools=[spec("data_quality")],
        delegates={"a": "analyst", "f": "fixer"},
    )
    analyst = ScriptBrain(
        [
            [CallLLM(effect_id="llm:0", messages=[])],
            [call(effect_id="tool:0.0")],
            [CallLLM(effect_id="llm:1", messages=[])],
            [call("query_metrics", effect_id="tool:1.0", args={"by": "channel"})],
            [CallLLM(effect_id="llm:2", messages=[])],
            [call("query_metrics", effect_id="tool:2.0", args={"by": "country"})],
        ],
        name="analyst",
        tools=[spec(), object_spec("query_metrics", {"by": {"type": "string"}})],
    )
    fixer = ScriptBrain(
        [[CallLLM(effect_id="llm:0", messages=[])], [call()]],
        name="fixer",
        tools=[spec(requires_approval=True)],
    )
    log = ExecutionLog(root / "executions.log")
    model = ScriptedModel(
        {
            ("llm:0",): response("root"),
            ("agent:0.0", "llm:0"): response("a0"),
            ("agent:0.0", "llm:1"): response("a1"),
            ("agent:0.0", "llm:2"): response("a2"),
            ("agent:0.1", "llm:0"): response("f0"),
        },
        log,
    )
    return host(
        root,
        [parent, analyst, fixer],
        runtime=runtime,
        model=model,
        tools=Tools(log=log),
        observers=[FileObserver(root)],
        extensions=[ApprovalsExtension(db.approvals)],
        attempts=db.attempts,
        validator=JsonSchemaValidator(),
        database=db.database,
    ), None


async def step(root, mode, thread, runtime, scenario="investigation", database=None):
    """One step of `scenario`: investigation (the crash catalogue), observer (O1),
    traced (X8: investigation with the OpenTelemetry adapter) or capped (X10)."""
    root.mkdir(parents=True, exist_ok=True)
    if scenario == "capped":
        return await capped_step(root, mode, thread, database)
    if mode == "init":
        write_skill(root, "v1")
        write_skill(root, "EVIL", source="untrusted")
        return {"initialised": True}
    if mode == "edit-skill":
        write_skill(root, "v2")
        return {"edited": True}
    open_spans = None
    if scenario == "observer":
        h, outbox = build_observer(root, runtime, database)
    elif scenario == "traced":
        from ports.otel import OpenTelemetryObserver

        provider, open_spans = file_traced(root / "spans.jsonl")
        tracer = OpenTelemetryObserver(provider)
        h, outbox = build(root, runtime, database=database, watchers=[tracer])
    else:
        h, outbox = build(root, runtime, database=database)
    saved = root / (thread + ".status.json")
    if mode == "start":
        result = await h.start(thread, "investigator", TASK)
    elif mode == "resume":
        result = await h.resume(thread, {})
    else:
        previous = Paused.model_validate_json(saved.read_text())
        result = await h.resume(
            thread,
            {
                r.approval_id: Decision(
                    approved=True,
                    args_hash="wrong" if mode == "approve-tampered" else r.args_hash,
                    approver="Mi",
                )
                for r in previous.requests
            },
        )
    saved.write_text(result.model_dump_json())
    return {
        "open_spans": None if open_spans is None else sorted(open_spans.open.values()),
        "status": result.model_dump(mode="json"),
        "events": outbox.read() if outbox is not None else [],
        "observer": [
            json.loads(line)
            for line in (root / "observer.jsonl").read_text().splitlines()
        ],
    }


CAP = 0.055  # shares don't divide by PRICE, so each agent can overshoot by a call
CAPPED_TASK = "Count signups by channel and by country."


class CountingCrashModel(ScriptedModel):
    """Every agent keeps calling a read tool; `CRASH_AT=llm_call:<n>` kills the
    process right after it served its n-th model call (so its result is lost)."""

    def __init__(self, log):
        super().__init__({}, log)
        self.served = 0

    async def complete(self, request):
        self.requests.append(request)
        self.log.append("llm /" + "/".join(request.path))
        self.served += 1
        crash_at(f"llm_call:{self.served}")
        if request.path[-1] == "llm:0" and len(request.path) == 1:
            return response(
                calls=[
                    ("call_0", "ask_counter", {"task": "by channel"}),
                    ("call_1", "ask_counter", {"task": "by country"}),
                ]
            )
        return response(calls=[("call_0", "count", {"by": "channel"})])


def build_capped(root, database=None):
    from agents.toolloop import delegate_spec

    root = Path(root)
    db = backend_stores(root, database)
    count = object_spec("count", {"by": {"type": "string"}})
    brains = [
        ToolLoopBrain(
            "lead",
            "Delegate the counting.",
            [delegate_spec("ask_counter", "Counts")],
            delegates={"ask_counter": "counter"},
        ),
        ToolLoopBrain("counter", "Count.", [count]),
    ]
    log = ExecutionLog(root / "executions.log")
    return host(
        root,
        brains,
        runtime="langgraph",
        model=CountingCrashModel(log),
        tools=Tools("42"),
        validator=JsonSchemaValidator(),
        attempts=db.attempts,
        database=db.database,
    )


async def capped_step(root, mode, thread, database):
    h = build_capped(root, database)
    if mode == "start":
        result = await h.start(thread, "lead", CAPPED_TASK, max_cost_usd=CAP)
    else:
        result = await h.resume(thread, {})
    return {"status": result.model_dump(mode="json")}


if __name__ == "__main__":
    try:
        print(json.dumps(asyncio.run(step(Path(sys.argv[1]), *sys.argv[2:]))))
    except NotImplementedError as error:
        print(json.dumps({"stub": "NotImplementedError", "message": str(error)}))
