"""Plain runtime: no framework, no durability. Approvals answered by a callback. For tests."""
import asyncio

from step8.core.loop import perform_tool
from step8.core.types import EffectResult, ModelRequest


class _Null:
    def __getattr__(self, _):
        return lambda *a, **k: None


class PlainRuntime:
    def __init__(self, registry, model, tools, ask_fn, path=(), run_id="plain", events=None):
        self.registry, self.model, self.tools, self.ask_fn = registry, model, tools, ask_fn
        self.path, self.run_id, self.events = list(path), run_id, events or _Null()

    def _exec_id(self, effect_id):
        return "/".join(["", *self.path, effect_id])

    def llm(self, e):
        async def go():
            r = await self.model.complete(ModelRequest(execution_id=self._exec_id(e.effect_id), messages=e.messages, tools=e.tools))
            self.events.llm_done(self.path, e, r)
            return r
        return asyncio.ensure_future(go())

    def tool(self, e):
        async def go():
            r = await perform_tool(self.tools, e, f"{self.run_id}:{self._exec_id(e.effect_id)}")
            self.events.tool_done(self.path, e, r)
            return r
        return asyncio.ensure_future(go())

    def agent(self, e):
        child = PlainRuntime(self.registry, self.model, self.tools, self.ask_fn, [*self.path, e.effect_id],
                             self.run_id, self.events)

        async def go():
            self.events.agent_started(self.path, e)
            answer = await self.registry[e.agent](e.task, child)
            self.events.agent_finished(self.path, e, answer)
            return EffectResult(effect_id=e.effect_id, value=answer)
        return asyncio.ensure_future(go())

    def ask(self, e):
        where = "/" + "/".join(self.path) if self.path else None
        return self.ask_fn({**e.request.model_dump(), "subagent_run_id": where})

    def is_control_flow(self, exc):
        return False
