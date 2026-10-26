"""LangGraph runtime (Functional API). The only step-8 file that imports LangGraph.

Rules learned from testing (step7/probe_*.py):
  - every model call and tool call is its own @task (durable, cached on replay)
  - every sub-agent runs inside its OWN @task: LangGraph matches cached results by call order
    within a parent, so parallel children sharing one parent mix up their results on replay
  - idempotency keys come from the thread id + effect path, so they are identical on replay
  - UI events are emitted inside the tasks, so a replay that reuses a saved result emits nothing
"""
from langgraph.config import get_config
from langgraph.errors import GraphBubbleUp, GraphInterrupt
from langgraph.func import entrypoint, task
from langgraph.types import interrupt

from step8.core.loop import perform_tool
from step8.core.types import CallLLM, CallTool, EffectResult, ModelRequest, ModelResult, RunAgent


class NullSink:
    def __getattr__(self, _):
        return lambda *a, **k: None


async def _parse(cls, fut):
    return cls.model_validate(await fut)


def build_langgraph(root: str, registry: dict, model, tools, checkpointer, events=None):
    events = events or NullSink()

    @task
    async def call_llm(payload: dict) -> dict:
        effect = CallLLM.model_validate(payload["effect"])
        result = await model.complete(ModelRequest.model_validate(payload["request"]))
        events.llm_done(payload["path"], effect, result)
        return result.model_dump()

    @task
    async def call_tool(payload: dict) -> dict:
        effect = CallTool.model_validate(payload["effect"])
        result = await perform_tool(tools, effect, payload["key"])
        events.tool_done(payload["path"], effect, result)
        return result.model_dump()

    @task
    async def run_child(payload: dict) -> dict:              # each child: its own namespace
        effect, path = RunAgent.model_validate(payload["effect"]), payload["path"]
        events.agent_started(path, effect)
        try:
            answer = await registry[effect.agent](effect.task, LangGraphRuntime([*path, effect.effect_id]))
        except GraphInterrupt as gi:
            from step8.edges.ag_ui_events import interrupt_id
            events.agent_suspended(path, effect, [interrupt_id(i.value) for i in gi.args[0]])
            raise
        events.agent_finished(path, effect, answer)
        return EffectResult(effect_id=effect.effect_id, value=answer).model_dump()

    class LangGraphRuntime:
        def __init__(self, path):
            self.path = list(path)

        def _exec_id(self, effect_id):
            return "/".join(["", *self.path, effect_id])

        def llm(self, e):                                     # registers now, returns awaitable
            req = ModelRequest(execution_id=self._exec_id(e.effect_id), messages=e.messages, tools=e.tools)
            return _parse(ModelResult, call_llm({"effect": e.model_dump(), "request": req.model_dump(), "path": self.path}))

        def tool(self, e):
            key = f"{get_config()['configurable']['thread_id']}:{self._exec_id(e.effect_id)}"
            return _parse(EffectResult, call_tool({"effect": e.model_dump(), "key": key, "path": self.path}))

        def agent(self, e):
            return _parse(EffectResult, run_child({"effect": e.model_dump(), "path": self.path}))

        def ask(self, e):
            where = "/" + "/".join(self.path) if self.path else None
            return interrupt({**e.request.model_dump(), "subagent_run_id": where})

        def is_control_flow(self, exc):
            return isinstance(exc, GraphBubbleUp)

    @entrypoint(checkpointer=checkpointer)
    async def run(task_text: str) -> str:
        return await registry[root](task_text, LangGraphRuntime([]))

    return run
