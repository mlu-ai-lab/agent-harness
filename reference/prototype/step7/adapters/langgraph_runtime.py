"""LangGraph runtime (Functional API). The only step-7 file that imports LangGraph.

Rules learned from testing (step7/probe_*.py):
  - every model call and tool call is its own @task (durable, cached on replay)
  - every sub-agent runs inside its OWN @task: LangGraph matches cached results by call order
    within a parent, so parallel children sharing one parent mix up their results on replay
  - idempotency keys come from the thread id + effect path, so they are identical on replay
"""
from langgraph.config import get_config
from langgraph.errors import GraphBubbleUp
from langgraph.func import entrypoint, task
from langgraph.types import interrupt

from step7.core.loop import perform_tool
from step7.core.types import CallTool, EffectResult, ModelRequest, ModelResult, ToolCall


async def _parse(cls, fut):
    return cls.model_validate(await fut)


def build_langgraph(root: str, registry: dict, model, tools, checkpointer):

    @task
    async def call_llm(request: dict) -> dict:
        return (await model.complete(ModelRequest.model_validate(request))).model_dump()

    @task
    async def call_tool(payload: dict) -> dict:
        effect = CallTool(effect_id=payload["effect_id"], call=ToolCall(**payload["call"]))
        return (await perform_tool(tools, effect, payload["key"])).model_dump()

    @task
    async def run_child(payload: dict) -> dict:              # each child: its own namespace
        answer = await registry[payload["agent"]](payload["task"], LangGraphRuntime(payload["path"]))
        return EffectResult(effect_id=payload["effect_id"], value=answer).model_dump()

    class LangGraphRuntime:
        def __init__(self, path):
            self.path = list(path)

        def _exec_id(self, effect_id):
            return "/".join(["", *self.path, effect_id])

        def llm(self, e):                                     # registers now, returns awaitable
            fut = call_llm(ModelRequest(execution_id=self._exec_id(e.effect_id), messages=e.messages,
                                        tools=e.tools).model_dump())
            return _parse(ModelResult, fut)

        def tool(self, e):
            key = f"{get_config()['configurable']['thread_id']}:{self._exec_id(e.effect_id)}"
            return _parse(EffectResult, call_tool({"effect_id": e.effect_id, "call": e.call.model_dump(), "key": key}))

        def agent(self, e):
            return _parse(EffectResult, run_child({"effect_id": e.effect_id, "agent": e.agent, "task": e.task,
                                                   "path": [*self.path, e.effect_id]}))

        def ask(self, e):
            return interrupt(e.request.model_dump())

        def is_control_flow(self, exc):
            return isinstance(exc, GraphBubbleUp)

    @entrypoint(checkpointer=checkpointer)
    async def run(task_text: str) -> str:
        return await registry[root](task_text, LangGraphRuntime([]))

    return run
