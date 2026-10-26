"""The agent loop and batch executor, written once. Imports no framework.

Guarantees the core gives every runtime:
  1. a batch's calls are started in the order decide() listed them (deterministic replay)
  2. results are joined by effect id and folded in that same order, never arrival order
  3. if one effect pauses, its siblings finish first, so their results are saved
  4. an unknown effect type raises immediately (step 6 silently reused a stale update)
"""
import asyncio
import copy

from step8.core.ports import AgentFn, Brain, Runtime
from step8.core.types import AskHuman, CallLLM, CallTool, Done, EffectResult, RunAgent, ToolFailure


class UnknownEffect(TypeError):
    pass


async def _as_result(effect_id: str, awaitable) -> EffectResult:
    return EffectResult(effect_id=effect_id, value=await awaitable)


async def run_batch(effects: list, rt: Runtime) -> list[EffectResult]:
    if any(isinstance(e, Done) for e in effects):
        raise ValueError("Done must be returned on its own")
    ids = [e.effect_id for e in effects]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate effect ids: {ids}")

    started = {}
    for e in effects:                                          # 1. start in listed order
        if isinstance(e, CallLLM):
            started[e.effect_id] = _as_result(e.effect_id, rt.llm(e))
        elif isinstance(e, CallTool):
            started[e.effect_id] = rt.tool(e)
        elif isinstance(e, RunAgent):
            started[e.effect_id] = rt.agent(e)
        elif isinstance(e, AskHuman):
            continue                                           # asked after the others finish
        else:
            raise UnknownEffect(type(e).__name__)              # 4. fail loudly

    outcomes = await asyncio.gather(*started.values(), return_exceptions=True)
    by_id = dict(zip(started, outcomes))
    pause = None
    for o in outcomes:                                         # 3. siblings are done; now pause or fail
        if isinstance(o, BaseException):
            if rt.is_control_flow(o):
                pause = pause or o
            else:
                raise o
    if pause:
        raise pause

    for e in effects:
        if isinstance(e, AskHuman):
            by_id[e.effect_id] = EffectResult(effect_id=e.effect_id, value=rt.ask(e))
    return [by_id[e.effect_id] for e in effects]                 # 2. listed order


def make_agent(brain: Brain, max_steps: int = 50) -> AgentFn:
    async def agent(task: str, rt: Runtime) -> str:
        state = brain.start(task)
        for _ in range(max_steps):
            effects = brain.decide(state)
            if len(effects) == 1 and isinstance(effects[0], Done):
                return effects[0].answer
            results = await run_batch(effects, rt)
            state = brain.fold(copy.deepcopy(state), effects, results)
        return "STOPPED: step budget exhausted"
    return agent


async def perform_tool(tools, effect: CallTool, idempotency_key: str) -> EffectResult:
    """Shared by runtimes: run a tool and map failures onto the taxonomy."""
    if effect.call.name == "unknown_tool":                    # the model asked for a tool it doesn't have
        a = effect.call.args
        return EffectResult(effect_id=effect.effect_id, status="error", error_kind="invalid_args",
                            error=f"unknown tool {a['requested']!r}; available: {a['available']}")
    try:
        return EffectResult(effect_id=effect.effect_id, value=await tools.run(effect.call, idempotency_key))
    except ToolFailure as f:
        status = "unknown" if f.kind == "unknown_outcome" else "error"
        return EffectResult(effect_id=effect.effect_id, status=status, error_kind=f.kind, error=str(f))
