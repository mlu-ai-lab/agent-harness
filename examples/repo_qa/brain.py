"""A tool-loop brain that accepts only claims with evidence from this run."""

from collections.abc import Mapping
from dataclasses import replace
from typing import Annotated, Any, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
)

from agents.toolloop import Planned, ToolLoopBrain, ToolLoopState
from contract.events import Shown
from kernel.brain import Pins
from kernel.effects import CallTool, Done, Effect, EffectResult


class SourceCitation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    path: str = Field(min_length=1)
    start: int = Field(ge=1)
    end: int = Field(ge=1)

    def covers(self, citation: SourceCitation) -> bool:
        return (
            self.commit == citation.commit
            and self.path == citation.path
            and self.start <= citation.start <= citation.end <= self.end
        )


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    citations: list[SourceCitation] = Field(min_length=1)


class RepoAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    claims: list[Claim]


class SourceRead(SourceCitation):
    lines: list[str]


class RepoQAState(ToolLoopState):
    source_reads: list[SourceCitation] = Field(default_factory=list)


class RepoQABrain(ToolLoopBrain):
    State = RepoQAState

    def start(self, task: str, pins: Pins) -> RepoQAState:
        return RepoQAState.model_validate(super().start(task, pins).model_dump())

    def _settled(
        self,
        state: ToolLoopState,
        plan: list[Planned],
        results: Mapping[str, EffectResult],
    ) -> ToolLoopState:
        for index, planned in enumerate(plan):
            if planned.answer is None:
                continue
            # Check against earlier turns before folding this batch's reads.
            error = self._citation_error(state, planned.answer)
            if error is not None:
                rejected = replace(
                    planned,
                    answer=None,
                    answer_error=error,
                    failed=True,
                    reply=f"{error}. Use one completed read per citation and call final_answer again.",
                )
                plan = [*plan[:index], rejected, *plan[index + 1 :]]
            break
        return super()._settled(state, plan, results)

    def fold(
        self, state: ToolLoopState, effects: list[Effect], results: list[EffectResult]
    ) -> RepoQAState:
        settled = cast(RepoQAState, super().fold(state, effects, results))
        if settled.answer is not None:
            # A read in the same batch as final_answer was not seen by the model.
            return settled
        reads = list(settled.source_reads)
        for effect, result in zip(effects, results, strict=True):
            if not (
                isinstance(effect, CallTool)
                and effect.call.name == "read_source"
                and result.status == "ok"
            ):
                continue
            try:
                read = SourceRead.model_validate(result.value)
            except ValidationError:
                continue  # guardrails may have withheld the result
            if 0 < len(read.lines) == read.end - read.start + 1:
                reads.append(SourceCitation(**read.model_dump(exclude={"lines"})))
        return settled.model_copy(update={"source_reads": reads})

    def stop(self, state: ToolLoopState) -> Done | None:
        done = super().stop(state)
        if done is None or done.answer is None:
            return done
        error = self._citation_error(state, done.answer)
        return done if error is None else Done(answer=None, error=error)

    @staticmethod
    def _citation_error(state: ToolLoopState, answer: JsonValue) -> str | None:
        reads = cast(RepoQAState, state).source_reads
        unsupported = [
            f"{citation.path}:{citation.start}-{citation.end} at {citation.commit}"
            for claim in RepoAnswer.model_validate(answer).claims
            for citation in claim.citations
            if not any(read.covers(citation) for read in reads)
        ]
        if unsupported:
            return "A citation does not match source lines read for this question: " + (
                "; ".join(unsupported)
            )
        return None

    def show(self, effect_id: str, message: JsonValue) -> Shown:
        # Model steps are observable before the final answer passes the check.
        return super().show(effect_id, message).model_copy(update={"text": ""})


def build_brain(**options: Any) -> RepoQABrain:
    # Bound each request under the harness cap, including its reserved output.
    settings = {**options.pop("settings"), "max_tokens": 4096}
    return RepoQABrain(**options, settings=settings)
