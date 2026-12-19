"""Fresh-process driver for LangGraphHost crash tests; kills live in test doubles.

python -m tests.unit.langgraph_driver <folder> <scenario> <start|resume|resume-accept> [answers]

`answers` is JSON keyed by approval id. Prints one JSON line: the run status, or
the error a host call raised. `CRASH_AT=<label>` kills the process (exit 9) where
a double calls `crash_at(label)`.
"""

import asyncio
import json
import os
import sys
from pathlib import Path

from contract.approvals import ApprovalsExtension
from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteApprovalStore, SQLiteAttemptStore, SQLiteLedgerStore
from contract.version import VersionChanged
from kernel.agent import Registry, make_agent
from kernel.brain import Pins
from kernel.context import CredentialsHandle, RunContext
from kernel.effects import CallLLM, Done, ModelFailure, RunAgent
from ports.jsonschema import JsonSchemaValidator
from runtimes.langgraph import LangGraphHost
from tests.support import (
    ExecutionLog,
    FakeCredentials,
    FakeService,
    ScriptBrain,
    ScriptedModel,
    call,
    crash_at,
    response,
    spec,
    stores,
)


class Tools:
    """Logs each step entry; commits writes to the fake service by idempotency key."""

    def __init__(self, folder: Path, log: ExecutionLog, waits=None):
        self.folder, self.log = folder, log
        self.service = FakeService(folder / "service.sqlite")
        self.waits = waits or {}  # step -> log line it waits for, like a slow call

    async def run(self, call, ctx):
        where = "/" + "/".join(ctx.scope.path)
        while self.waits.get(where, "") not in ("", *self.log.counts()):
            await asyncio.sleep(0.02)
        if where in self.waits:
            await asyncio.sleep(0.2)  # the line's step returns and is saved meanwhile
        return await self._run(call, ctx, where)

    async def _run(self, call, ctx, where):
        self.log.append(f"tool {where}")
        crash_at("before_tool:" + where)
        if call.name == "fetch":
            await ctx.secret("token")  # used, never returned
            crash_at("after_secret:" + where)
        if call.name == "block":
            await self._block(where)
        value = call.args.get("value", "")
        if ctx.spec.risk != "read":
            self.service.commit(ctx.idempotency_key, value)
        crash_at("after_tool:" + where)
        return f"{value} via {where}"

    async def _block(self, where):
        """Hold the step open until the test creates `release`."""
        self.log.append(f"enter {where} {os.getpid()}")
        while not (self.folder / "release").exists():
            await asyncio.sleep(0.02)
        self.log.append(f"exit {where} {os.getpid()}")


class Answering(ScriptBrain):
    """Finishes with its last result's value: a tool's text or each child's answer."""

    model: str | None = None  # stamped (K9); a scenario changes it like a deploy

    def __init__(self, batches, **options):
        super().__init__(batches, **options)
        self.last = len(batches[-1])

    def decide(self, state):
        if state.turn < len(self.batches):
            return self.batches[state.turn]
        last = [r["value"] for r in state.results[-self.last :]]
        answers = [
            v["answer"] if isinstance(v, dict) and "answer" in v else v for v in last
        ]
        return [Done(answer=answers)]


class LoggedCredentials(FakeCredentials):
    """FakeCredentials whose lookups survive a kill: one log line each."""

    def __init__(self, log: ExecutionLog):
        super().__init__()
        self.log = log

    async def resolve(self, handle, name):
        self.log.append(f"secret {None if handle is None else handle.ref} {name}")
        return await super().resolve(handle, name)


class CrashAfterRecord:
    """The approval store, killed right after it records its first decision."""

    def __init__(self, store):
        self.store = store

    def get(self, scope):
        return self.store.get(scope)

    def put(self, scope, decision):
        self.store.put(scope, decision)
        crash_at("recorded")


class RunIdPinner:
    """The first step of every run: records the run id it was given, then may be killed."""

    def __init__(self, log: ExecutionLog):
        self.log = log

    def pin(self, scope, skills):
        self.log.append(f"pin {scope.run_id}")
        crash_at("pin")
        return Pins()


def llm(n):
    return [CallLLM(effect_id=f"llm:{n}", messages=[])]


def children(names):
    return [
        RunAgent(effect_id=f"agent:0.{i}", agent=name, task="small")
        for i, name in enumerate(names)
    ]


def build(folder: Path, scenario: str) -> LangGraphHost:
    db = stores(folder).database
    log = ExecutionLog(folder / "executions.log")
    ledger = LedgerExtension(SQLiteLedgerStore(db))
    approvals = ApprovalsExtension(CrashAfterRecord(SQLiteApprovalStore(db)))
    commit = spec("commit", risk="write", idempotent=True)
    gated = spec("commit", risk="write", idempotent=True, requires_approval=True)
    pinner, waits = None, {}
    if scenario in ("steps", "steps_new_model"):
        brains = [
            Answering(
                [
                    llm(0),
                    [call("commit", effect_id="tool:1.0", args={"value": "a"})],
                    llm(2),
                ],
                tools=[commit],
            )
        ]
        if scenario == "steps_new_model":
            brains[0].model = "new"  # a deploy between the kill and the resume
    elif scenario == "secret":
        brains = [
            Answering(
                [llm(0), [call("fetch", effect_id="tool:1.0")], llm(2)],
                tools=[spec("fetch")],
            )
        ]
    elif scenario == "children":
        names = ["left", "right"]
        # Right's second step outlasts all of left's steps.
        waits = {"/agent:0.1/tool:1.0": "tool /agent:0.0/tool:3.0"}
        brains = [
            Answering([children(names)], delegates={n: n for n in names}),
            *(
                Answering(
                    [
                        llm(0),
                        [call(effect_id="tool:1.0", args={"value": name})],
                        llm(2),
                        [call(effect_id="tool:3.0", args={"value": name})],
                    ],
                    name=name,
                    tools=[spec()],
                )
                for name in names
            ),
        ]
    elif scenario == "approvals":
        brains = [
            Answering(
                [
                    [
                        call("commit", effect_id=f"tool:0.{i}", args={"value": v})
                        for i, v in enumerate("ab")
                    ]
                ],
                tools=[gated],
            )
        ]
    elif scenario == "parallel_approvals":
        names = ["left", "right"]
        brains = [
            Answering([children(names)], delegates={n: n for n in names}),
            *(
                Answering(
                    [[call("commit", args={"value": name})]], name=name, tools=[gated]
                )
                for name in names
            ),
        ]
    elif scenario == "model_failure":
        # The tool waits until its sibling model call has failed and been saved.
        waits = {"/tool:0.1": "llm /llm:0"}
        brains = [
            Answering(
                [[*llm(0), call("commit", effect_id="tool:0.1", args={"value": "a"})]],
                tools=[commit],
            )
        ]
    elif scenario in ("late_child", "late_child_new_model"):
        # The child starts only after the approval, so it isn't above the question.
        kid = Answering(
            [[call("commit", args={"value": "kid"})]], name="kid", tools=[commit]
        )
        if scenario == "late_child_new_model":
            kid.model = "new"  # a deploy between the kill and the resume
        brains = [
            Answering(
                [
                    [call("commit", args={"value": "a"})],
                    [RunAgent(effect_id="agent:1.0", agent="kid", task="small")],
                ],
                tools=[gated],
                delegates={"kid": "kid"},
            ),
            kid,
        ]
    elif scenario == "first_step":
        brains = [Answering([llm(0)])]
        pinner = RunIdPinner(log)
    elif scenario == "blocking":
        brains = [Answering([[call("block")]], tools=[spec("block")])]
    else:
        raise ValueError(scenario)
    script = {
        path: response(text="/".join(path))
        for path in [
            ("llm:0",),
            ("llm:2",),
            *((f"agent:0.{i}", f"llm:{n}") for i in range(2) for n in (0, 2)),
        ]
    }
    if scenario == "model_failure":
        script[("llm:0",)] = ModelFailure("permanent", "provider down")
    model = ScriptedModel(script, log)
    agents = [make_agent(b, extensions=[ledger, approvals]) for b in brains]
    return LangGraphHost(
        Registry(agents={a.brain.name: a for a in agents}, run_step_budget=50),
        model=model,
        tools=Tools(folder, log, waits),
        validator=JsonSchemaValidator(),
        attempts=SQLiteAttemptStore(db),
        pinner=pinner,
        database=db,
        credentials=LoggedCredentials(log),
    )


async def main(folder: Path, scenario: str, mode: str, answers: str = "{}"):
    host = build(folder, scenario)
    try:
        if mode == "start":
            context = RunContext(credentials=CredentialsHandle(ref="user:42"))
            status = await host.start("thread", "test", "task", context=context)
        else:
            accept = mode == "resume-accept"
            status = await host.resume(
                "thread", json.loads(answers), accept_new_version=accept
            )
    except (RuntimeError, VersionChanged) as error:
        return {"error": type(error).__name__, "message": str(error)}
    return {"status": status.model_dump(mode="json")}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main(Path(sys.argv[1]), *sys.argv[2:]))))
