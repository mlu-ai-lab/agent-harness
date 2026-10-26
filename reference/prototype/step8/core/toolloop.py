"""A reusable Brain: an LLM-with-tools loop. Pure: no I/O, no clock, no randomness.

  - tools that need approval are asked about first, bound to their exact arguments
  - "delegate" tools are shown to the model like any tool, but the harness runs them as
    RunAgent effects: a sub-agent with its own context, started in parallel with the other calls
  - all of one model turn's calls go out as one batch (fan-out) and come back in listed order
  - skills (step 8): the agent's allowed skills are snapshotted by one durable effect before its
    first model call; their names and descriptions go into the model view; read_skill calls are
    pinned to the snapshotted version. Skills never add tools.

Most sub-agents are this shape, so they only supply a system prompt, tool specs and skill names.
"""
from step8.core.approvals import review
from step8.core.types import (ApprovalRequest, AskHuman, CallLLM, CallTool, Decision, Done, Msg,
                              RunAgent, ToolCall, ToolSpec)

READ_SKILL = ToolSpec(
    name="read_skill",
    description="Read the full instructions of one of your skills (or one of its files) before using it.",
    input_schema={"type": "object", "properties": {"name": {"type": "string"},
                                                   "file": {"type": "string", "default": "SKILL.md"}},
                  "required": ["name"]})


def pending_tool_calls(messages):
    last_ai = next((m for m in reversed(messages) if m.role == "assistant"), None)
    if last_ai is None:
        return []
    answered = {m.tool_call_id for m in messages if m.role == "tool"}
    return [c for c in last_ai.tool_calls if c.id not in answered]


def delegate_spec(name: str, description: str) -> ToolSpec:
    return ToolSpec(name=name, description=description,
                    input_schema={"type": "object", "properties": {"task": {"type": "string"}},
                                  "required": ["task"]})


def skills_section(catalogue: list[dict]) -> str:
    """Level 1 of progressive disclosure: names and descriptions only."""
    if not catalogue:
        return ""
    lines = [f'- {s["name"]}: {s["description"]}' + ("" if s["trusted"] else " [untrusted source]")
             for s in catalogue]
    return "\n\n<skills>\nRead a skill with read_skill before following it.\n" + "\n".join(lines) + "\n</skills>"


class ToolLoopAgent:
    def __init__(self, system: str, tools: list[ToolSpec], delegates: dict[str, str] | None = None,
                 skills: list[str] | None = None):
        """delegates: tool name -> registered agent name. skills: names this agent may use."""
        self.system, self.delegates, self.skills = system, delegates or {}, skills or []
        specs = list(tools) + ([READ_SKILL] if self.skills else [])
        self.specs = {t.name: t for t in specs}

    def start(self, task):
        return {"v": 2, "messages": [Msg(role="user", content=task)], "approved": [], "asks": 0,
                "skills": None if self.skills else []}

    def decide(self, s):
        if s["skills"] is None:                            # one durable snapshot before anything else
            return [CallTool(effect_id="skills:snapshot",
                             call=ToolCall(id="skills_snapshot", name="skills_snapshot", args={"names": self.skills}))]
        msgs = s["messages"]
        last = msgs[-1]
        if last.role == "assistant" and not last.tool_calls:
            return [Done(answer=last.content)]
        pending = pending_tool_calls(msgs)
        if pending:
            effects = []
            pinned = {k["name"]: k["sha"] for k in s["skills"]}
            for call in pending:
                spec = self.specs.get(call.name)
                if spec is None and call.name not in self.delegates:   # never route a name the agent wasn't given
                    effects.append(CallTool(effect_id=f"tool:{call.id}", call=ToolCall(
                        id=call.id, name="unknown_tool", args={"requested": call.name, "available": sorted(self.specs)})))
                elif call.name in self.delegates:
                    effects.append(RunAgent(effect_id=f"agent:{call.id}", agent=self.delegates[call.name],
                                            task=call.args["task"]))
                elif call.name == "read_skill":                     # pin to the snapshotted version
                    args = dict(call.args)
                    if args.get("name") in pinned:
                        args["sha"] = pinned[args["name"]]
                    effects.append(CallTool(effect_id=f"tool:{call.id}", call=ToolCall(id=call.id, name=call.name, args=args)))
                elif spec and spec.requires_approval and call.id not in s["approved"]:
                    eid = f"ask:{call.id}:{s['asks']}"
                    effects.append(AskHuman(effect_id=eid, request=ApprovalRequest.for_call(
                        eid, call, reason=f"{spec.risk} action")))
                else:
                    effects.append(CallTool(effect_id=f"tool:{call.id}", call=call))
            return effects
        n = sum(1 for m in msgs if m.role == "assistant")
        system = self.system + skills_section(s["skills"])      # model view; transcript untouched
        return [CallLLM(effect_id=f"llm:{n}", messages=[Msg(role="system", content=system)] + msgs,
                        tools=list(self.specs.values()))]

    def fold(self, s, effects, results):
        for e, r in zip(effects, results):                 # listed order, never arrival order
            if isinstance(e, CallTool) and e.effect_id == "skills:snapshot":
                if r.status != "ok":
                    raise RuntimeError(f"skill snapshot failed: {r.error}")
                s["skills"] = r.value
            elif isinstance(e, CallLLM):
                s["messages"].append(r.value.message)
            elif isinstance(e, (CallTool, RunAgent)):
                content = r.value if r.status == "ok" else f"ERROR [{r.error_kind}]: {r.error}"
                call_id = e.call.id if isinstance(e, CallTool) else e.effect_id.removeprefix("agent:")
                s["messages"].append(Msg(role="tool", content=str(content), tool_call_id=call_id))
            elif isinstance(e, AskHuman):
                s["asks"] += 1
                verdict = review(e.request, Decision.model_validate(r.value))
                if verdict == "approved":
                    s["approved"].append(e.request.target_call_id)
                elif verdict == "denied":
                    s["messages"].append(Msg(role="tool", content="Rejected by human",
                                             tool_call_id=e.request.target_call_id))
                # "stale": nothing recorded, so the next decide() asks again with a new effect id
        return s
