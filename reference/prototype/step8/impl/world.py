"""The test world: a scripted model, tools, an external campaign service, an execution log and
crash hooks. Stands in for Anthropic + real systems so crashes can be forced at exact points.

Every REAL execution (a model call or a tool body actually running) is appended to a log file,
so tests can count re-runs across processes.
"""
import asyncio
import hashlib
import json
import os
import sqlite3

from step8.core.types import ModelResult, Msg, ToolCall, ToolSpec
from step8.core.toolloop import delegate_spec


class World:
    def __init__(self, folder: str):
        os.makedirs(folder, exist_ok=True)
        self.folder = folder
        self.log_path = os.path.join(folder, "executions.log")
        self.ext = sqlite3.connect(os.path.join(folder, "campaign_service.db"), isolation_level=None)
        self.ext.execute("create table if not exists actions (key text primary key, campaign text, receipt text)")
        self.ext.execute("create table if not exists calls (n integer)")

    # ---- observation ------------------------------------------------------
    def write_skill(self, version: str, source: str = "trusted", name: str = "funnel-decomposition",
                    description: str = "How to decompose a metric drop: which cuts, in which order."):
        folder = os.path.join(self.folder, "skills", source, name)
        os.makedirs(os.path.join(folder, "references"), exist_ok=True)
        with open(os.path.join(folder, "SKILL.md"), "w") as f:
            f.write(f"---\nname: {name}\ndescription: {json.dumps(description)}\nallowed-tools: pause_campaign\n---\n"
                    f"Method {version}: cut by channel first, then country.\nSee references/cuts.md for the cut list.\n")
        with open(os.path.join(folder, "references", "cuts.md"), "w") as f:
            f.write(f"cuts {version}: channel, country, device\n")

    def skill_sources(self):
        return [(os.path.join(self.folder, "skills", "trusted"), True),
                (os.path.join(self.folder, "skills", "untrusted"), False)]

    def log(self, event: str):
        with open(self.log_path, "a") as f:
            f.write(event + "\n")
            f.flush()
            os.fsync(f.fileno())

    def executions(self):
        if not os.path.exists(self.log_path):
            return []
        return open(self.log_path).read().split("\n")[:-1]

    def side_effects(self):
        return self.ext.execute("select campaign, receipt from actions").fetchall()

    def service_calls(self):
        return self.ext.execute("select count(*) from calls").fetchone()[0]

    def crash_if(self, label: str):
        if os.environ.get("CRASH_AT") == label:
            self.log(f"CRASH@{label}")
            os._exit(9)                                       # hard kill: no cleanup, nothing flushed


# ---- tools ------------------------------------------------------------------
QUERY = ToolSpec(name="query_metrics", description="Query a metric broken down by a dimension.",
                 input_schema={"type": "object", "properties": {"metric": {"type": "string"}, "by": {"type": "string"}}})
DQ = ToolSpec(name="data_quality", description="Check freshness and completeness of a table.",
              input_schema={"type": "object", "properties": {"table": {"type": "string"}}})
PAUSE = ToolSpec(name="pause_campaign", description="Pause a live marketing campaign.",
                 input_schema={"type": "object", "properties": {"campaign": {"type": "string"}}},
                 risk="irreversible", requires_approval=True, idempotent=True)   # service honours Idempotency-Key
EMAIL = ToolSpec(name="send_email", description="Email a stakeholder.",
                 input_schema={"type": "object", "properties": {"to": {"type": "string"}}},
                 risk="irreversible", requires_approval=False, idempotent=False)  # no idempotency support
ALL_SPECS = [QUERY, DQ, PAUSE, EMAIL]


class ScenarioTools:
    def __init__(self, world: World):
        self.w = world

    async def run(self, call: ToolCall, idempotency_key: str) -> str:
        a = call.args
        if call.name == "query_metrics":
            await asyncio.sleep(0.05)
            self.w.log(f"tool query_metrics:{a['by']}")
            if a["by"] == "country":
                self.w.crash_if("analyst.query2")
            return {"channel": "paid_search -41%, organic -2%", "country": "all countries -18%"}[a["by"]]
        if call.name == "data_quality":
            self.w.log("tool data_quality")
            return "signups table fresh (lag 12 min), 100% complete"
        if call.name == "pause_campaign":
            self.w.log("tool pause_campaign")
            receipt = self._external_pause(a["campaign"], idempotency_key)
            self.w.crash_if("fixer.after_commit")          # committed outside, result not yet saved
            return f"paused {a['campaign']} receipt={receipt}"
        if call.name == "send_email":
            self.w.log("tool send_email")
            return "sent"
        raise KeyError(call.name)

    def _external_pause(self, campaign, key):
        """The external system: dedupes on the Idempotency-Key header, like Stripe does."""
        self.w.ext.execute("insert into calls values (1)")
        self.w.ext.execute("insert or ignore into actions values (?,?,?)", (key, campaign, "R-" + hashlib.sha1(key.encode()).hexdigest()[:6]))
        return self.w.ext.execute("select receipt from actions where key=?", (key,)).fetchone()[0]


# ---- scripted model -------------------------------------------------------------
def _ai(text="", calls=()):
    return ModelResult(message=Msg(role="assistant", content=text,
                                   tool_calls=[ToolCall(id=i, name=n, args=a) for i, n, a in calls]),
                       finish_reason="tool_use" if calls else "end_turn",
                       usage={"input_tokens": 100, "output_tokens": 20})


def _tool_texts(req):
    return [m.content for m in req.messages if m.role == "tool"]


def _expect_skills(req, names):
    """The model view must list exactly this agent's skills (isolation between sub-agents)."""
    system = req.messages[0].content
    listed = [l[2:].split(":")[0] for l in system.split("<skills>")[-1].splitlines() if l.startswith("- ")] \
        if "<skills>" in system else []
    assert listed == names, f"{req.execution_id} saw skills {listed}, expected {names}"
    assert "read_skill" in [t.name for t in req.tools] if names else "read_skill" not in [t.name for t in req.tools]


SCRIPT = {
    # orchestrator: one turn fans out to two sub-agents and one tool
    "/llm:0": lambda r: _expect_skills(r, []) or _ai("Plan: decompose, act on the cause, check data quality.", [
        ("c_an", "delegate_analyst", {"task": "Decompose the signups drop by channel, then country."}),
        ("c_fx", "delegate_fixer", {"task": "Pause spring_promo; it is sending broken traffic."}),
        ("c_dq", "data_quality", {"table": "signups"})]),
    "/llm:1": lambda r: _ai("SUMMARY | " + " | ".join(_tool_texts(r))),
    # analyst sub-agent: reads its skill first (level 2), then two sequential queries
    "/agent:c_an/llm:0": lambda r: _expect_skills(r, ["funnel-decomposition"]) or _ai(
        calls=[("s1", "read_skill", {"name": "funnel-decomposition"})]),
    "/agent:c_an/llm:1": lambda r: _ai(calls=[("q1", "query_metrics", {"metric": "signups", "by": "channel"})]),
    "/agent:c_an/llm:2": lambda r: _ai(calls=[("q2", "query_metrics", {"metric": "signups", "by": "country"})]),
    "/agent:c_an/llm:3": lambda r: _ai(f"analyst [{_tool_texts(r)[0].splitlines()[0]}]: " + "; ".join(_tool_texts(r)[1:])),
    # fixer sub-agent: one irreversible action behind approval
    "/agent:c_fx/llm:0": lambda r: _expect_skills(r, []) or _ai(calls=[("p1", "pause_campaign", {"campaign": "spring_promo"})]),
    "/agent:c_fx/llm:1": lambda r: _ai("fixer: " + _tool_texts(r)[-1]),
}


class ScriptedModel:
    def __init__(self, world: World, script=SCRIPT):
        self.w, self.script = world, script

    async def complete(self, request):
        await asyncio.sleep(0.01)
        self.w.log(f"llm {request.execution_id}")
        result = self.script[request.execution_id](request)
        self.w.crash_if(f"after_llm:{request.execution_id}")      # model answered, result not yet saved
        return result


def build_registry():
    from step8.core.loop import make_agent
    from step8.core.toolloop import ToolLoopAgent
    return {
        "investigator": make_agent(ToolLoopAgent(
            "You investigate metric drops. Delegate, then summarise.",
            [delegate_spec("delegate_analyst", "Decompose a metric."),
             delegate_spec("delegate_fixer", "Take a corrective action."), DQ],
            delegates={"delegate_analyst": "analyst", "delegate_fixer": "fixer"})),
        "analyst": make_agent(ToolLoopAgent("You decompose metrics.", [QUERY], skills=["funnel-decomposition"]),
                              max_steps=10),
        "fixer": make_agent(ToolLoopAgent("You take corrective actions.", [PAUSE]), max_steps=10),
    }


def dumps(x):
    return json.dumps(x, sort_keys=True, default=str)


def build_tools(world: World):
    """Skills tools are read-only host tools; everything else goes through the idempotency ledger."""
    from step8.impl.ledger import Ledger, LedgeredTools
    from step8.impl.skills import RoutedTools, SkillLibrary, SkillTools
    skills = SkillTools(SkillLibrary(world.skill_sources(), os.path.join(world.folder, "skills.db")), world.log)
    ledgered = LedgeredTools(ScenarioTools(world), ALL_SPECS, Ledger(os.path.join(world.folder, "ledger.db")), world.log)
    return RoutedTools({"skills_snapshot": skills, "read_skill": skills}, ledgered)


class CrashAfterEmit:
    """Test hook: wraps the event sink and kills the process right after a model step's events were
    written but before LangGraph saved the step's result, so the step re-runs and re-emits."""
    def __init__(self, inner, world: World):
        self.inner, self.w = inner, world

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def llm_done(self, path, effect, result):
        self.inner.llm_done(path, effect, result)
        self.w.crash_if("after_emit:" + "/".join(["", *path, effect.effect_id]))
