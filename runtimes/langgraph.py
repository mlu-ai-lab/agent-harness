from collections.abc import Mapping, Sequence
from pathlib import Path

from contract.attempts import AttemptStore
from contract.pinning import Pinner
from kernel.agent import Registry
from kernel.effects import Decision
from kernel.observer import Observer
from kernel.ports import (
    ArgsValidator,
    EventSink,
    Host,
    HumanPort,
    ModelPort,
    RunStatus,
    ToolPort,
)


class LangGraphHost(Host):
    def __init__(
        self,
        registry: Registry,
        *,
        model: ModelPort,
        tools: ToolPort,
        human: HumanPort | None = None,
        sink: EventSink | None = None,
        validator: ArgsValidator | None = None,
        pinner: Pinner | None = None,
        attempts: AttemptStore | None = None,
        observers: Sequence[Observer] = (),
        database: Path | None = None,
    ):
        raise NotImplementedError

    async def start(self, thread_id: str, agent: str, task: str) -> RunStatus:
        raise NotImplementedError

    async def resume(
        self, thread_id: str, answers: Mapping[str, Decision]
    ) -> RunStatus:
        raise NotImplementedError
