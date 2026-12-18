"""Build the public E1 record from the finished run and its durable inputs."""

import json
import re
from collections.abc import Iterable, Sequence

from pydantic import JsonValue, ValidationError

from contract.data import Citation, QueryResult
from contract.guardrails import Redactor
from contract.recording import RecordedRun, Recording
from contract.records import SCHEMA_VERSION, EffectRecord, RunRecord, SideEffectRecord
from kernel.effects import AgentResult, SideEffect
from kernel.ids import RunScope, idempotency_key
from kernel.version import VersionStamp

_MARKER = re.compile(r"\[(q:[\w-]+|metric:[\w.-]+)\]")


def build_record(
    run: RecordedRun,
    finished: AgentResult,
    recordings: Sequence[Recording],
    side_effects: Sequence[SideEffect],
    stamps: list[VersionStamp],
    redactors: Sequence[Redactor],
) -> RunRecord:
    effects: dict[tuple[str, ...], EffectRecord] = {}
    for row in recordings:  # stores return attempts in ascending order per path
        if row.effect is not None:
            effects[row.path] = row.effect
    record = RunRecord(
        schema_version=SCHEMA_VERSION,
        thread_id=run.thread_id,
        run_id=run.run_id,
        trace_id=run.trace_id,
        user_id=run.context.user_id,
        tenant_id=run.context.tenant_id,
        input=run.task,
        answer=finished.answer,
        citations=_citations(finished.answer, effects.values()),
        effects=list(effects.values()),
        outcome=[
            SideEffectRecord(
                path="/".join(side.path),
                tool=side.tool,
                status=side.status,
                idempotency_key=idempotency_key(
                    RunScope(thread_id=run.thread_id, run_id=run.run_id, path=side.path)
                ),
            )
            for side in side_effects
        ],
        stamps=stamps,
        usage=finished.usage,
        status=finished.status,
    )
    if redactors:
        return RunRecord.model_validate(
            _redact(record.model_dump(mode="json"), redactors)
        )
    return record


def _citations(answer: JsonValue, effects: Iterable[EffectRecord]) -> list[Citation]:
    queries: dict[str, Citation] = {}
    for effect in effects:
        if effect.kind != "tool:sql":
            continue
        try:
            result = (
                QueryResult.model_validate_json(effect.result)
                if isinstance(effect.result, str)
                else QueryResult.model_validate(effect.result)
            )
        except ValidationError:
            continue
        ref = f"q:{result.query_id}"
        queries[ref] = Citation(ref=ref, tables=result.tables, at=result.at)
    text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
    return [
        queries.get(ref, Citation(ref=ref))
        for ref in dict.fromkeys(_MARKER.findall(text))
    ]


def _redact(value: JsonValue, redactors: Sequence[Redactor]) -> JsonValue:
    def redact_text(text: str) -> str:
        for redactor in redactors:
            text = redactor.redact(text)
        return text

    if isinstance(value, dict):
        return {
            redact_text(key): _redact(item, redactors) for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item, redactors) for item in value]
    if isinstance(value, str):
        # Some tools return structured JSON encoded as a string.
        if value.lstrip().startswith(("{", "[")):
            try:
                decoded = json.loads(value)
            except ValueError:
                pass
            else:
                screened = _redact(decoded, redactors)
                if screened != decoded:
                    return json.dumps(screened, ensure_ascii=False)
        return redact_text(value)
    return value
