"""Core v2 contract tests (no crashes; see test_acceptance.py for those). Run: python -m step7.tests.test_core"""
import ast
import asyncio
import os
import pathlib
import tempfile

from step7.adapters.plain import PlainRuntime
from step7.core.approvals import review
from step7.core.loop import UnknownEffect, perform_tool, run_batch
from step7.core.types import (ApprovalRequest, CallTool, Decision, Done, EffectResult, ToolCall,
                              ToolFailure, args_hash)
from step7.impl.ledger import Ledger, LedgeredTools
from step7.impl.world import ALL_SPECS, EMAIL, PAUSE, ScenarioTools, ScriptedModel, World, build_registry

RESULTS = []


def test(fn):
    RESULTS.append(fn)
    return fn


class DelayTools:
    """Tool i sleeps longer the earlier it is listed, so arrival order is the reverse of listed order."""
    async def run(self, call, key):
        await asyncio.sleep(call.args["delay"])
        return call.id


@test
def join_is_by_listed_order_not_arrival():
    effects = [CallTool(effect_id=f"tool:{i}", call=ToolCall(id=str(i), name="x", args={"delay": 0.05 * (3 - i)}))
               for i in range(3)]
    rt = PlainRuntime({}, None, DelayTools(), None)
    results = asyncio.run(run_batch(effects, rt))
    assert [r.effect_id for r in results] == ["tool:0", "tool:1", "tool:2"]
    assert [r.value for r in results] == ["0", "1", "2"]


@test
def unknown_effect_fails_loudly():
    class Teleport:
        effect_id = "x"
    try:
        asyncio.run(run_batch([Teleport()], PlainRuntime({}, None, None, None)))
    except UnknownEffect:
        return
    raise AssertionError("an unknown effect must raise")


@test
def duplicate_effect_ids_rejected():
    e = CallTool(effect_id="tool:1", call=ToolCall(id="1", name="x", args={"delay": 0}))
    try:
        asyncio.run(run_batch([e, e], PlainRuntime({}, None, DelayTools(), None)))
    except ValueError:
        return
    raise AssertionError


@test
def done_cannot_be_batched():
    e = CallTool(effect_id="tool:1", call=ToolCall(id="1", name="x", args={"delay": 0}))
    try:
        asyncio.run(run_batch([e, Done(answer="x")], PlainRuntime({}, None, DelayTools(), None)))
    except ValueError:
        return
    raise AssertionError


@test
def approval_is_bound_to_exact_arguments():
    call = ToolCall(id="p1", name="pause_campaign", args={"campaign": "spring_promo"})
    req = ApprovalRequest.for_call("ask:p1:0", call)
    assert review(req, Decision(approved=True, args_hash=req.args_hash)) == "approved"
    assert review(req, Decision(approved=False, args_hash=req.args_hash)) == "denied"
    edited = args_hash("pause_campaign", {"campaign": "ALL_CAMPAIGNS"})      # approver saw other args
    assert review(req, Decision(approved=True, args_hash=edited)) == "stale"
    assert args_hash("t", {"a": 1, "b": 2}) == args_hash("t", {"b": 2, "a": 1})  # key order irrelevant


def _ledgered(folder):
    w = World(folder)
    return w, LedgeredTools(ScenarioTools(w), ALL_SPECS, Ledger(os.path.join(folder, "ledger.db")), w.log)


@test
def ledger_returns_stored_result_without_rerunning():
    with tempfile.TemporaryDirectory() as d:
        w, tools = _ledgered(d)
        call = ToolCall(id="p1", name="pause_campaign", args={"campaign": "c"})
        first = asyncio.run(tools.run(call, "thread:/tool:p1"))
        again = asyncio.run(tools.run(call, "thread:/tool:p1"))
        assert first == again
        assert w.executions().count("tool pause_campaign") == 1 and "ledger-hit pause_campaign" in w.executions()


@test
def crash_mid_call_on_non_idempotent_tool_is_unknown_outcome():
    with tempfile.TemporaryDirectory() as d:
        w, tools = _ledgered(d)
        tools.ledger.start("thread:/tool:e1", "send_email")        # what a crash mid-call leaves behind
        effect = CallTool(effect_id="tool:e1", call=ToolCall(id="e1", name="send_email", args={"to": "cfo"}))
        r = asyncio.run(perform_tool(tools, effect, "thread:/tool:e1"))
        assert r.status == "unknown" and r.error_kind == "unknown_outcome"
        assert "tool send_email" not in w.executions()             # never blindly retried
        assert EMAIL.idempotent is False and PAUSE.idempotent is True


@test
def tool_failures_map_onto_taxonomy():
    class Failing:
        def __init__(self, kind): self.kind = kind
        async def run(self, call, key): raise ToolFailure(self.kind, "boom")
    effect = CallTool(effect_id="tool:1", call=ToolCall(id="1", name="x", args={}))
    for kind, status in [("invalid_args", "error"), ("retryable", "error"), ("permanent", "error"),
                         ("unknown_outcome", "unknown")]:
        r = asyncio.run(perform_tool(Failing(kind), effect, "k"))
        assert (r.status, r.error_kind) == (status, kind)


@test
def plain_runtime_runs_the_same_scenario():
    """Same agents, no framework: fan-out, sub-agents, approval, irreversible action."""
    with tempfile.TemporaryDirectory() as d:
        w, tools = _ledgered(d)
        approve = lambda req: {"approved": True, "args_hash": req["args_hash"], "approver": "test"}
        reg = build_registry()
        rt = PlainRuntime(reg, ScriptedModel(w), tools, approve, run_id="investigation-1")
        answer = asyncio.run(reg["investigator"]("Signups dropped 18% yesterday. Find out why and fix it.", rt))
        assert answer == BASELINE, answer
        assert len(w.side_effects()) == 1


BASELINE = ("SUMMARY | analyst: paid_search -41%, organic -2%; all countries -18% | "
            "fixer: paused spring_promo receipt=R-8582ab | signups table fresh (lag 12 min), 100% complete")

FRAMEWORKS = ("langgraph", "langchain", "google", "agent_framework", "pydantic_ai", "litellm")


@test
def core_and_impl_import_no_framework():
    root = pathlib.Path(__file__).parents[1]
    for sub in ("core", "impl"):
        for f in (root / sub).glob("*.py"):
            for node in ast.walk(ast.parse(f.read_text())):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                        [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                for n in names:
                    assert n.split(".")[0] not in FRAMEWORKS, f"{f.name} imports {n}"


if __name__ == "__main__":
    failed = 0
    for fn in RESULTS:
        try:
            fn()
            print(f"PASS  {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL  {fn.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(RESULTS) - failed}/{len(RESULTS)} passed")
    raise SystemExit(failed)
