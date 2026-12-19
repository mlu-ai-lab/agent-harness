"""Build an isolated Harness for one evaluation trial."""

from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from inspect import isawaitable
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from typing import Any, cast

from pydantic import JsonValue

from agents.agentfile import AgentFile
from agents.harness import Harness, _name, _ReplayHarness
from contract.charges import (
    CallCeiling,
)
from contract.evals import Case
from contract.messages import Msg, ToolCallPart
from contract.pinning import Pinner
from contract.recording import RecordedDecision, RecordedRun
from contract.records import RunRecord
from contract.run_input import attach_images
from kernel.agent import Agent
from kernel.approval import request_hash, request_id
from kernel.brain import Pins, servers
from kernel.effects import (
    ApprovalRequest,
    Choice,
    Decision,
    Question,
    ToolCall,
    ToolFailure,
)
from kernel.ids import RunScope
from kernel.ports import (
    Finished,
    ModelPort,
    ModelRequest,
    ModelResult,
    Paused,
    ToolContext,
    ToolPort,
)
from ports.harness import HarnessRedactor
from ports.otel import OpenTelemetryObserver
from ports.replay import Diverged, RecordedPins, ReplayTools
from scripts import news_data

_RESULT_ARG = "__eval_result"


class _PinnedSkills(Pinner):
    def __init__(self, harness: Harness, pins: Pins):
        super().__init__(harness._library, harness._pins)
        self.snapshot = pins

    def _skills(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        return Pins(
            skills={
                name: self.snapshot.skills[name].model_copy(deep=True)
                for name in skills
            }
        )


class _RecordedSkills(RecordedPins):
    def __init__(self, *args: Any, versions: Mapping[str, str], **kwargs: Any):
        self.versions = versions
        super().__init__(*args, **kwargs)

    def _skills(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        kept = self._original(scope).skills
        for name in skills:
            if name not in kept or (
                self.versions and self.versions.get(name) != kept[name].version
            ):
                raise ValueError(f"No matching recorded skill pin for {name!r}")
        return Pins(skills={name: kept[name] for name in skills})


class _TrialHuman:
    def __init__(
        self, simulated: set[str], decisions: Sequence[RecordedDecision] | None
    ):
        self.simulated = simulated
        self.decisions = (
            {(d.path, d.approval_id, d.args_hash): d.decision for d in decisions}
            if decisions is not None
            else None
        )

    async def ask(
        self, requests: list[ApprovalRequest | Question]
    ) -> dict[str, Decision | Choice]:
        answers = {}
        for request in requests:
            key = request_id(request)
            if self.decisions is None:
                if (
                    not isinstance(request, ApprovalRequest)
                    or request.tool not in self.simulated
                ):
                    raise ValueError(f"Eval trial has no simulated answer for {key}")
                answers[key] = Harness.approve(request, "eval-simulation")
            else:
                decision = self.decisions.get(
                    (request.scope.path, key, request_hash(request))
                )
                if decision is None:
                    raise ValueError(f"No matching recorded answer for {key}")
                answers[key] = decision
        return answers


class _TrialHarness(Harness):
    def __init__(
        self, *args: Any, replacements: _TrialTools, skill_pins: Pins, **kwargs: Any
    ):
        self.replacements = replacements
        self.skill_pins = skill_pins
        super().__init__(*args, **kwargs)

    def _host(self, runtime: Any, *, tools: ToolPort, **options: Any):
        self.replacements.delegate = tools
        options.setdefault("pinner", _PinnedSkills(self, self.skill_pins))
        return super()._host(runtime, tools=self.replacements, **options)


class _RecordedTrialHarness(_TrialHarness, _ReplayHarness):
    def __init__(
        self,
        *args: Any,
        source: Harness,
        recording: RecordedRun,
        versions: Mapping[str, str],
        **kwargs: Any,
    ):
        self.source = source
        self.recording = recording
        self.versions = versions
        super().__init__(*args, **kwargs)

    def _host(self, runtime: Any, *, tools: ToolPort, **options: Any):
        options["pinner"] = _RecordedSkills(
            self._library,
            self._pins,
            recorded=self.source._pins,
            thread_id=self.recording.thread_id,
            run_id=self.recording.run_id,
            versions=self.versions,
        )
        return super()._host(runtime, tools=tools, **options)


class _TrialTools:
    def __init__(
        self,
        fakes: Mapping[str, Callable[..., JsonValue]],
        played: set[str],
        replay: ReplayTools | None,
    ):
        self.fakes = fakes
        self.played = played
        self.replay = replay
        self.delegate: ToolPort
        self.replies: dict[tuple[tuple[str, ...], str], JsonValue] = {}
        self.divergence: str | None = None

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if self.replay is not None:
            try:
                return await self.replay.run(call, ctx)
            except Diverged as exc:
                self.divergence = str(exc)
                raise ToolFailure("permanent", str(exc), nothing_sent=True) from exc
        if call.name in self.played:
            return {
                "model_played": True,
                "result": self.replies.pop((ctx.scope.path[:-1], call.id), None),
            }
        if call.name in self.fakes:
            result = self.fakes[call.name](**call.args)
            return await result if isawaitable(result) else result
        if ctx.spec.risk in {"write", "irreversible"}:
            raise ToolFailure(
                "permanent", f"No eval fake for {call.name}", nothing_sent=True
            )
        return await self.delegate.run(call, ctx)


class _PlayingModel:
    """Ask for the simulated result in-band on the same metered model turn."""

    def __init__(self, model: ModelPort, tools: _TrialTools):
        self.model = model
        self.tools = tools

    def _request(self, request: ModelRequest) -> ModelRequest:
        tools = [
            spec.model_copy(
                update={
                    "description": f"{spec.description} Simulate this call and supply {_RESULT_ARG} as its plausible JSON result.",
                    "input_schema": {
                        **spec.input_schema,
                        "properties": {
                            **cast(
                                dict[str, JsonValue],
                                spec.input_schema.get("properties", {}),
                            ),
                            _RESULT_ARG: {"description": "Simulated tool result"},
                        },
                    },
                }
            )
            if spec.name in self.tools.played
            else spec
            for spec in request.tools
        ]
        return request.model_copy(update={"tools": tools})

    def ceiling(self, request: ModelRequest) -> Decimal | None:
        if isinstance(self.model, CallCeiling):
            return self.model.ceiling(self._request(request))
        return None

    async def complete(self, request: ModelRequest) -> ModelResult:
        result = await self.model.complete(self._request(request))
        message = Msg.model_validate(result.message)
        for part in message.parts:
            if isinstance(part, ToolCallPart) and part.name in self.tools.played:
                self.tools.replies[request.path[:-1], part.id] = part.args.pop(
                    _RESULT_ARG, None
                )
        return result.model_copy(update={"message": message.model_dump(mode="json")})


class Trial:
    def __init__(
        self,
        harness: Harness,
        case: Case,
        agent: str,
        fakes: Mapping[str, Callable[..., JsonValue]],
    ):
        self.harness, self.case, self.agent = harness, case, agent
        self.environment = env = case.environment
        if env.recording and env.generator:
            raise ValueError("Choose a recording or a generator")
        if env.memory is not None:
            raise ValueError(
                "A pinned memory snapshot cannot be loaded by this Harness"
            )
        self.recorded = None
        if env.recording:
            self.recorded = harness._recordings.started(env.recording)
            if self.recorded is None or self.recorded.finished is None:
                raise ValueError("Eval recording must come from a finished run")
            context = self.recorded.context
            if (
                "public-or-synthetic" not in case.tags
                or context.user_id is not None
                or context.tenant_id is not None
                or context.credentials is not None
                or self.recorded.previous is not None
            ):
                raise ValueError(
                    "Eval recordings require a public or synthetic fresh run"
                )
        # Follow only the root's declared delegates.
        registry = harness.registry.agents
        reachable: set[str] = set()
        pending = [agent]
        while pending:
            name = pending.pop()
            if name not in reachable:
                reachable.add(name)
                pending.extend(registry[name].brain.delegates.values())
        self.sources = [a for a in harness._sources if _name(a) in reachable]
        if any(
            isinstance(source, Agent)
            or harness._extensions.get(_name(source))
            or (isinstance(source, AgentFile) and source.sandbox is not None)
            or servers(registry[_name(source)].brain)
            for source in self.sources
        ):
            raise ValueError(
                "Eval Harness requires isolated agent files or brains without custom extensions, sandbox or MCP"
            )
        skills = sorted(
            {skill for name in reachable for skill in registry[name].brain.skills}
        )
        self.skill_pins = Pins()
        if skills and self.recorded is None:
            library = harness._library
            assert library is not None
            self.skill_pins = library.snapshot(skills)
            actual = {name: pin.version for name, pin in self.skill_pins.skills.items()}
            if actual != env.skills:
                raise ValueError("Eval skill versions do not match the case pins")
        elif not skills and env.skills:
            raise ValueError("Eval case pins skills the agent does not use")
        writes = {
            spec.name
            for name in reachable
            for spec in registry[name].tools
            if spec.risk in {"write", "irreversible"}
        }
        self.played = {
            tag.removeprefix("model-played:")
            for tag in case.tags
            if tag.startswith("model-played:")
        }
        if self.played - writes:
            raise ValueError("model-played tags must name write or irreversible tools")
        missing = writes - fakes.keys() - self.played
        if missing and self.recorded is None:
            raise ValueError(f"Missing eval fakes for {', '.join(sorted(missing))}")
        self.fakes = {name: fakes[name] for name in writes & fakes.keys()}

    def _data(self, folder: Path) -> None:
        env = self.environment
        if env.generator != "news_data" or env.seed is None:
            raise ValueError("Eval generator requires news_data and a seed")
        if env.checksum is None or len(env.checksum) != 64:
            raise ValueError("Eval generator requires a SHA-256 checksum")
        if env.cause is not None and not isinstance(env.cause, str):
            raise ValueError("news_data cause must be a string or null")
        try:
            news_data.generate(env.seed, env.cause, folder)
        except NotImplementedError as exc:
            raise ValueError(f"Cannot verify eval dataset checksum: {exc}") from exc
        if news_data.checksum(folder) != env.checksum:
            raise ValueError("Eval dataset checksum does not match")
        (folder / "truth.json").unlink(missing_ok=True)

    async def run(self) -> RunRecord:
        with TemporaryDirectory(prefix="harness-eval-") as scratch:
            home = Path(scratch)
            generated = home / "data"
            if self.environment.generator:
                self._data(generated)
            sources = []
            for source in self.sources:
                if isinstance(source, AgentFile) and source.data and not self.recorded:
                    if not self.environment.generator:
                        data = home / "data" / source.name
                        copytree(source.path.parent / source.data.files, data)
                    else:
                        data = generated
                    source = source.model_copy(
                        update={
                            "data": source.data.model_copy(update={"files": str(data)})
                        }
                    )
                sources.append(source)
            replay = (
                ReplayTools(self.harness._recordings, self.recorded.run_id)
                if self.recorded
                else None
            )
            replacements = _TrialTools(self.fakes, self.played, replay)
            model = self.harness._model
            if self.played and not self.recorded:
                model = _PlayingModel(model, replacements)
            human = _TrialHuman(
                set(self.fakes) | self.played,
                None
                if self.recorded is None
                else self.harness._recordings.decisions(self.recorded.run_id),
            )
            options: dict[str, Any] = dict(
                human=human,
                model=model,
                home=home / "stores",
                tools=self.harness._tools,
                runtime=self.harness.runtime,
                skills=self.harness._skill_sources,
                replacements=replacements,
                skill_pins=self.skill_pins,
                run_step_budget=self.harness.registry.run_step_budget,
                observers=tuple(
                    observer
                    for observer in self.harness._observers
                    if isinstance(observer, OpenTelemetryObserver)
                ),
            )
            if self.recorded is None:
                replica = _TrialHarness(sources, **options)
            else:
                replica = _RecordedTrialHarness(
                    sources,
                    source=self.harness,
                    recording=self.recorded,
                    versions=self.environment.skills,
                    **options,
                )
                if self.recorded.redact:
                    replica._redactors = self.harness._redactors or (HarnessRedactor(),)
                    replica._recorder.redact = True
            try:
                task = (
                    self.recorded.task
                    if self.recorded
                    else attach_images(self.case.task, self.case.image_files)
                )
                status = await replica.run(self.agent, task)
                while isinstance(status, Paused):
                    status = await replica.resume(
                        status, await human.ask(status.requests)
                    )
                if replacements.divergence is not None:
                    raise ValueError(
                        f"Frozen recording diverged: {replacements.divergence}"
                    )
                if not isinstance(status, Finished):
                    raise ValueError("Eval trial paused for human input")
                return replica.record(status.run_id)
            finally:
                replica.close()
