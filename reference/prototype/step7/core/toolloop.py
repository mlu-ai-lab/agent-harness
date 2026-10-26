"""A reusable Brain: an LLM-with-tools loop. Pure: no I/O, no clock, no randomness.

  - tools that need approval are asked about first, bound to their exact arguments
  - "delegate" tools are shown to the model like any tool, but the harness runs them as
    RunAgent effects: a sub-agent with its own context, started in parallel with the other calls
  - all of one model turn's calls go out as one batch (fan-out) and come back in listed order

Most sub-agents are this shape, so they only supply a system prompt and tool specs.
"""
from step7.core.approvals import review
from step7.core.types import (ApprovalRequest, AskHuman, CallLLM, CallTool, Decision, Done, Msg,
                              RunAgent, ToolSpec)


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


class ToolLoopAgent:
    def __init__(self, system: str, tools: list[ToolSpec], delegates: dict[str, str] | None = None):
        """delegates: tool name -> registered agent name."""
        self.system, self.specs, self.delegates = system, {t.name: t for t in tools}, delegates or {}

    def start(self, task):
        return {"v": 1, "messages": [Msg(role="user", content=task)], "approved": [], "asks": 0}

    def decide(self, s):
        msgs = s["messages"]
        last = msgs[-1]
        if last.role == "assistant" and not last.tool_calls:
            return [Done(answer=last.content)]
        pending = pending_tool_calls(msgs)
        if pending:
            effects = []
            for call in pending:
                spec = self.specs.get(call.name)
                if call.name in self.delegates:
                    effects.append(RunAgent(effect_id=f"agent:{call.id}", agent=self.delegates[call.name],
                                            task=call.args["task"]))
                elif spec and spec.requires_approval and call.id not in s["approved"]:
                    eid = f"ask:{call.id}:{s['asks']}"
                    effects.append(AskHuman(effect_id=eid, request=ApprovalRequest.for_call(
                        eid, call, reason=f"{spec.risk} action")))
                else:
                    effects.append(CallTool(effect_id=f"tool:{call.id}", call=call))
            return effects
        n = sum(1 for m in msgs if m.role == "assistant")
        return [CallLLM(effect_id=f"llm:{n}", messages=[Msg(role="system", content=self.system)] + msgs,
                        tools=list(self.specs.values()))]

    def fold(self, s, effects, results):
        for e, r in zip(effects, results):                 # listed order, never arrival order
            if isinstance(e, CallLLM):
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
