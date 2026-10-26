"""Plain runtime: no framework, no durability. Approvals answered by a callback. For tests."""
import asyncio

from step7.core.loop import perform_tool
from step7.core.types import ModelRequest


class PlainRuntime:
    def __init__(self, registry, model, tools, ask_fn, path=(), run_id="plain"):
        self.registry, self.model, self.tools, self.ask_fn = registry, model, tools, ask_fn
        self.path, self.run_id = tuple(path), run_id

    def _exec_id(self, effect_id):
        return "/".join(["", *self.path, effect_id])

    def llm(self, e):
        return asyncio.ensure_future(self.model.complete(
            ModelRequest(execution_id=self._exec_id(e.effect_id), messages=e.messages, tools=e.tools)))

    def tool(self, e):
        return asyncio.ensure_future(perform_tool(self.tools, e, f"{self.run_id}:{self._exec_id(e.effect_id)}"))

    def agent(self, e):
        child = PlainRuntime(self.registry, self.model, self.tools, self.ask_fn, (*self.path, e.effect_id), self.run_id)

        async def go():
            from step7.core.types import EffectResult
            return EffectResult(effect_id=e.effect_id, value=await self.registry[e.agent](e.task, child))
        return asyncio.ensure_future(go())

    def ask(self, e):
        return self.ask_fn(e.request.model_dump())

    def is_control_flow(self, exc):
        return False
