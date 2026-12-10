"""Record and replay (E2, ADR 0026).

`Recorder` writes a `Recording` from `effect_finished`, inside the effect's
durable step (invariant 18). `ReplayModel` and `ReplayTools` serve one run's
recordings, the last attempt of each path, and never call out.
"""

from pydantic import BaseModel, JsonValue

from contract.recording import RecordingStore
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    Decision,
    Effect,
    EffectResult,
    ToolCall,
    Usage,
)
from kernel.observer import EffectContext, Observer, RunInfo
from kernel.ports import (
    ModelPort,
    ModelRequest,
    ModelResult,
    RunStatus,
    ToolContext,
    ToolPort,
)


class Recorder(Observer):
    """Writes every model and tool result to `store`; the other callbacks are unused."""

    def __init__(self, store: RecordingStore):
        self.store = store

    def run_started(self, run: RunInfo) -> None:
        pass

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        pass

    def effect_finished(
        self, ctx: EffectContext, effect: Effect, result: EffectResult, usage: Usage
    ) -> None:
        raise NotImplementedError("#48: Recorder.effect_finished")

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        pass

    def human_requested(self, ctx: EffectContext, request: ApprovalRequest) -> None:
        pass

    def human_resolved(
        self, ctx: EffectContext, request: ApprovalRequest, decision: Decision
    ) -> None:
        pass


class ReplayModel(ModelPort):
    """Serves `run_id`'s model recordings by effect path; never calls out."""

    def __init__(self, store: RecordingStore, run_id: str):
        self.store, self.run_id = store, run_id

    async def complete(self, request: ModelRequest) -> ModelResult:
        raise NotImplementedError("#48: ReplayModel.complete")


class ReplayTools(ToolPort):
    """Serves `run_id`'s tool recordings by effect path; never calls out."""

    def __init__(self, store: RecordingStore, run_id: str):
        self.store, self.run_id = store, run_id

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        raise NotImplementedError("#48: ReplayTools.run")


class ReplayReport(BaseModel):
    result: AgentResult | None  # None when the replay stopped at a divergence
    first_divergence: tuple[str, ...] | None
    live_calls: int
