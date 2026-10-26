"""Step 8 contract tests (no crashes; see test_acceptance.py). Run: python -m step8.tests.test_core"""
import ast
import asyncio
import os
import pathlib
import tempfile

from step8.adapters.plain import PlainRuntime
from step8.core.approvals import review
from step8.core.loop import UnknownEffect, perform_tool, run_batch
from step8.core.types import (ApprovalRequest, CallTool, Decision, Done, EffectResult, ToolCall,
                              ToolFailure, args_hash)
from step8.impl.ledger import Ledger, LedgeredTools
from step8.core.toolloop import ToolLoopAgent, skills_section
from step8.core.types import Msg
from step8.edges.ag_ui_events import AgUiOutbox, decision_from_resume, to_interrupt
from step8.impl.skills import SkillError, SkillLibrary, SkillTools
from step8.impl.world import (ALL_SPECS, EMAIL, PAUSE, QUERY, ScenarioTools, ScriptedModel, World, build_registry,
                              build_tools)
from step8.tests.stream_checks import check_stream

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
    """Same agents, no framework: fan-out, sub-agents, a skill, approval, irreversible action, AG-UI events."""
    with tempfile.TemporaryDirectory() as d:
        w = World(d)
        w.write_skill("v1")
        events = AgUiOutbox(os.path.join(d, "events.db"), "investigation-1", "plain-run")
        approve = lambda req: {"approved": True, "args_hash": req["args_hash"], "approver": "test"}
        reg = build_registry()
        rt = PlainRuntime(reg, ScriptedModel(w), build_tools(w), approve, run_id="investigation-1", events=events)
        events.run_started()
        answer = asyncio.run(reg["investigator"]("Signups dropped 18% yesterday. Find out why and fix it.", rt))
        events.run_finished(result=answer)
        assert answer == BASELINE, answer
        assert len(w.side_effects()) == 1
        check_stream(events.events(), expect_runs_finished=1)


BASELINE = ("SUMMARY | analyst [Method v1: cut by channel first, then country.]: paid_search -41%, organic -2%; "
            "all countries -18% | fixer: paused spring_promo receipt=R-8582ab | signups table fresh (lag 12 min), "
            "100% complete")


# ---- skills ---------------------------------------------------------------------------------
def _lib(d, sources=None):
    w = World(d)
    return w, SkillLibrary(sources or w.skill_sources(), os.path.join(d, "skills.db"))


@test
def skill_format_is_validated():
    with tempfile.TemporaryDirectory() as d:
        w, lib = _lib(d)
        for bad_name in ["Funnel", "a--b", "-a", "a" * 65]:
            w.write_skill("v1", name=bad_name)
            try:
                lib.snapshot([bad_name])
            except SkillError:
                continue
            raise AssertionError(f"accepted bad name {bad_name!r}")
        w.write_skill("v1", description="")
        try:
            lib.snapshot(["funnel-decomposition"])
            raise AssertionError("accepted empty description")
        except SkillError:
            pass
        folder = os.path.join(d, "skills", "trusted", "mismatch")
        os.makedirs(folder)
        open(os.path.join(folder, "SKILL.md"), "w").write("---\nname: other\ndescription: x\n---\nbody\n")
        try:
            lib.snapshot(["mismatch"])
            raise AssertionError("accepted name/folder mismatch")
        except SkillError:
            pass
        open(os.path.join(folder, "SKILL.md"), "w").write("---\nname: mismatch\ndescription: a: b: c\n---\n")
        try:
            lib.snapshot(["mismatch"])
            raise AssertionError("accepted invalid YAML")
        except SkillError:
            pass


@test
def later_source_wins_but_untrusted_cannot_shadow_trusted():
    with tempfile.TemporaryDirectory() as d:
        w = World(d)
        w.write_skill("v1", source="trusted")
        w.write_skill("v2", source="team")
        w.write_skill("EVIL", source="untrusted")
        w.write_skill("v1", source="untrusted", name="web-tricks", description="Scraping tricks.")
        lib = SkillLibrary([(os.path.join(d, "skills", s), t) for s, t in
                            [("trusted", True), ("team", True), ("untrusted", False)]], os.path.join(d, "s.db"))
        cat = {c["name"]: c for c in lib.snapshot(["funnel-decomposition", "web-tricks"])}
        assert lib.read(cat["funnel-decomposition"]["sha"]).startswith("Method v2")   # later trusted wins
        assert not cat["web-tricks"]["trusted"]
        assert "web-tricks: Scraping tricks. [untrusted source]" in skills_section(list(cat.values()))


@test
def a_run_keeps_the_skill_version_it_started_with():
    with tempfile.TemporaryDirectory() as d:
        w, lib = _lib(d)
        w.write_skill("v1")
        sha1 = lib.snapshot(["funnel-decomposition"])[0]["sha"]
        w.write_skill("v2")                                     # edited after the run started
        assert lib.read(sha1).startswith("Method v1")
        sha2 = lib.snapshot(["funnel-decomposition"])[0]["sha"]
        assert sha2 != sha1 and lib.read(sha2).startswith("Method v2")


@test
def level_three_files_are_read_on_demand():
    with tempfile.TemporaryDirectory() as d:
        w, lib = _lib(d)
        w.write_skill("v1")
        tools = SkillTools(lib)
        sha = lib.snapshot(["funnel-decomposition"])[0]["sha"]
        ref = asyncio.run(tools.run(ToolCall(id="1", name="read_skill", args={
            "name": "funnel-decomposition", "sha": sha, "file": "references/cuts.md"}), "k"))
        assert ref == "cuts v1: channel, country, device\n"
        try:
            asyncio.run(tools.run(ToolCall(id="2", name="read_skill", args={
                "name": "funnel-decomposition", "sha": sha, "file": "nope.md"}), "k"))
            raise AssertionError
        except ToolFailure as f:
            assert f.kind == "invalid_args" and "references/cuts.md" in str(f)


@test
def skills_never_grant_tools_and_stay_with_their_agent():
    with tempfile.TemporaryDirectory() as d:
        w, lib = _lib(d)
        w.write_skill("v1")                                     # frontmatter says allowed-tools: pause_campaign
        cat = lib.snapshot(["funnel-decomposition"])
        assert cat[0]["declared_tools"] == ["pause_campaign"]    # recorded...
        analyst = ToolLoopAgent("x", [QUERY], skills=["funnel-decomposition"])
        s = analyst.fold(analyst.start("t"), analyst.decide(analyst.start("t")),
                         [EffectResult(effect_id="skills:snapshot", value=cat)])
        call = analyst.decide(s)[0]
        assert sorted(t.name for t in call.tools) == ["query_metrics", "read_skill"]   # ...never obeyed
        # a model asking for a skill this agent doesn't have gets an error, not the skill
        fixer = ToolLoopAgent("y", [PAUSE])
        fs = fixer.start("t")
        fs["messages"].append(Msg(role="assistant", tool_calls=[ToolCall(id="r1", name="read_skill",
                                                                         args={"name": "funnel-decomposition"})]))
        eff = fixer.decide(fs)[0]
        r = asyncio.run(perform_tool(SkillTools(lib), eff, "k"))
        assert r.status == "error" and r.error_kind == "invalid_args" and "unknown tool 'read_skill'" in r.error
        # nor can a model trigger the host's snapshot tool to load skills of its choosing
        fs["messages"][-1] = Msg(role="assistant", tool_calls=[ToolCall(id="skills_snapshot", name="skills_snapshot",
                                                                        args={"names": ["funnel-decomposition"]})])
        eff = fixer.decide(fs)[0]
        r = asyncio.run(perform_tool(SkillTools(lib), eff, "k"))
        assert eff.call.name == "unknown_tool" and r.error_kind == "invalid_args"


# ---- AG-UI ----------------------------------------------------------------------------------
@test
def approval_round_trips_through_ag_ui_interrupt_and_resume():
    call = ToolCall(id="p1", name="pause_campaign", args={"campaign": "spring_promo"})
    req = {**ApprovalRequest.for_call("ask:p1:0", call).model_dump(), "subagent_run_id": "/agent:c_fx"}
    it = to_interrupt(req)
    assert it.id == "/agent:c_fx/ask:p1:0" and it.tool_call_id == "agent:c_fx/p1"
    assert it.metadata["args_hash"] == req["args_hash"]
    ok = decision_from_resume({"interruptId": it.id, "status": "resolved",
                               "payload": {"approved": True, "args_hash": req["args_hash"]}}, req, "mi")
    assert ok["approved"] and ok["args_hash"] == req["args_hash"]
    cancelled = decision_from_resume({"interruptId": it.id, "status": "cancelled"}, req, "mi")
    assert cancelled["approved"] is False


FRAMEWORKS = ("langgraph", "langchain", "google", "agent_framework", "pydantic_ai", "litellm", "ag_ui")


def _imports(f):
    for node in ast.walk(ast.parse(f.read_text())):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) else []
        yield from (n.split(".")[0] for n in names)


@test
def core_and_impl_import_no_framework():
    root = pathlib.Path(__file__).parents[1]
    for sub in ("core", "impl"):
        for f in (root / sub).glob("*.py"):
            bad = set(_imports(f)) & set(FRAMEWORKS)
            assert not bad, f"{sub}/{f.name} imports {bad}"
    users = {f"{f.parent.name}/{f.name}": set(_imports(f)) for f in root.rglob("*.py") if "tests" not in f.parts}
    assert [k for k, v in users.items() if "ag_ui" in v] == ["edges/ag_ui_events.py"]
    assert [k for k, v in users.items() if "langgraph" in v and k != "step8/acceptance.py"] == ["adapters/langgraph_runtime.py"]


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
