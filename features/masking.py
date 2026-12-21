"""R1 masking at the result and model boundaries."""

import json
import re
from collections.abc import Callable, Mapping
from hmac import digest
from typing import cast

from pydantic import JsonValue

from contract.audit import AuditEvent, AuditSink
from contract.memory import MemoryHit, MemoryProvider
from kernel.effects import (
    ApprovalRequest,
    Choice,
    Decision,
    ModelFailure,
    Question,
    ToolCall,
    ToolFailure,
)
from kernel.pipeline import Stage
from kernel.ports import (
    HumanPort,
    ModelPort,
    ModelRequest,
    ModelResult,
    ToolContext,
    ToolPort,
)

_CODE = re.compile(r"reader_[0-9a-f]{64}")
_PERSONAL = re.compile(
    r"(?<![\w.+-])[\w.!#$%&'*+/=?^\x60{|}~-]+@[\w-]+(?:\.[\w-]+)+"
    r"|(?<![\w-])(?:\+\d{1,3}[ .-]?)?(?:\(\d{2,4}\)|\d{2,4})"
    r"[ .-]\d{3,4}[ .-]\d{4}(?![\w-])"
    r"|(?<![\w-])(?:\+\d{8,15}|\d{10})(?![\w-])"
)


class StandInCodes:
    """One deployment key, supplied by its secret store."""

    def __init__(self, key: bytes):
        if not key:
            raise ValueError("The deployment masking key is missing")
        self._key = key

    def code_for(self, identifier: str) -> str:
        """Compute the same code used by masking and erase-by-identifier."""
        return "reader_" + digest(self._key, identifier.encode(), "sha256").hex()

    @staticmethod
    def is_code(value: str) -> bool:
        return _CODE.fullmatch(value) is not None


class Masking:
    def __init__(self, codes: StandInCodes, audit: AuditSink):
        self.codes = codes
        self.audit = audit

    def mask[T: JsonValue](self, value: T, *, run_id: str | None = None) -> T:
        """Scan unstructured data at admission and model boundaries."""
        return cast(T, self._scan(value, warn=self.warning(run_id)))

    def declared(
        self,
        value: JsonValue,
        fields: frozenset[str],
        *,
        refer: Callable[[str], None] | None = None,
        warn: Callable[[str], None],
    ) -> JsonValue:
        """Mask named fields at any depth, including arrays under those fields."""
        aliases: dict[str, str] = {}

        def replace(value: JsonValue, personal: bool = False) -> JsonValue:
            if isinstance(value, list):
                return [replace(item, personal) for item in value]
            if isinstance(value, dict):
                return {
                    key: replace(item, personal or key in fields)
                    for key, item in value.items()
                }
            if value is None or not personal:
                return value
            identifier = value if isinstance(value, str) else json.dumps(value)
            code = (
                identifier
                if self.codes.is_code(identifier)
                else self.codes.code_for(identifier)
            )
            if refer is not None:
                refer(code)
            if identifier and identifier != code:
                aliases[identifier] = code
            return code

        coded = replace(value)
        if not aliases:
            return self._scan(coded, warn=warn)
        ordered = sorted(aliases, key=len, reverse=True)
        pattern = re.compile(
            r"(?<!\w)(?:" + "|".join(map(re.escape, ordered)) + r")(?!\w)"
        )
        return self._scan(coded, warn=warn, aliases=(pattern, aliases))

    def warning(
        self, run_id: str | None, *, tool: str | None = None, source: str | None = None
    ) -> Callable[[str], None]:
        return lambda code: self.audit.emit(
            AuditEvent(
                "detector_warning",
                reader_code=code,
                tool=tool,
                source=source,
                run_id=run_id,
            )
        )

    def _scan(
        self,
        value: JsonValue,
        *,
        warn: Callable[[str], None],
        aliases: tuple[re.Pattern[str], dict[str, str]] | None = None,
    ) -> JsonValue:
        def substitute(match: re.Match[str]) -> str:
            code = self.codes.code_for(match[0])
            warn(code)
            return code

        if isinstance(value, str):
            if aliases is not None:
                pattern, values = aliases
                value = pattern.sub(lambda match: values[match[0]], value)
            return _PERSONAL.sub(substitute, value)
        if isinstance(value, list):
            return [self._scan(item, warn=warn, aliases=aliases) for item in value]
        if isinstance(value, dict):
            return {
                _PERSONAL.sub(substitute, key): self._scan(
                    item, warn=warn, aliases=aliases
                )
                for key, item in value.items()
            }
        return value


class MaskToolResults:
    stage = Stage.REDACT
    provides = frozenset()

    def __init__(
        self,
        masking: Masking,
        declarations: Mapping[str, tuple[frozenset[str], str | None]],
    ):
        self.masking = masking
        self.declarations = declarations

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        return _MaskedTools(tools, self.masking, self.declarations)


class _MaskedTools:
    def __init__(
        self,
        tools: ToolPort,
        masking: Masking,
        declarations: Mapping[str, tuple[frozenset[str], str | None]],
    ):
        self.tools = tools
        self.masking = masking
        self.declarations = declarations

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        fields, source = self.declarations.get(call.name, (frozenset(), None))
        run_id = ctx.scope.run_id
        warn = self.masking.warning(run_id, tool=call.name, source=source)
        try:
            result = await self.tools.run(call, ctx)
        except ToolFailure as error:
            message = self.masking.declared(str(error), frozenset(), warn=warn)
            raise ToolFailure(
                error.kind, str(message), nothing_sent=error.nothing_sent
            ) from None
        # Emit each code once per result, with the metadata that says where it came from.
        codes: set[str] = set()
        result = self.masking.declared(result, fields, refer=codes.add, warn=warn)
        for code in sorted(codes):
            self.masking.audit.emit(
                AuditEvent(
                    "source_touched" if source else "tool_touched",
                    reader_code=code,
                    tool=call.name,
                    source=source,
                    run_id=run_id,
                )
            )
        return result


class MaskedModel:
    def __init__(
        self,
        model: ModelPort,
        masking: Masking,
        declarations: Mapping[str, tuple[frozenset[str], str | None]],
    ):
        self.model = model
        self.masking = masking
        self.declarations = declarations

    async def complete(self, request: ModelRequest) -> ModelResult:
        request = request.model_copy(
            update={"messages": self.masking.mask(request.messages)}
        )
        try:
            result = await self.model.complete(request)
        except ModelFailure as error:
            message = self.masking.mask(str(error))
            if message == str(error):
                raise
            # Preserve the provider failure classification and any charge fields.
            error.args = (message,)
            raise error from None
        data = result.message
        if isinstance(data, dict) and isinstance(parts := data.get("parts"), list):
            data = {**data, "parts": [self._part(part) for part in parts]}
        values = result.model_dump(mode="json")
        values["message"] = data
        masked = self.masking.mask(values)
        return result.model_copy(
            update={
                field: masked[field]
                for field in ("message", "finish_reason", "response_id", "model")
            }
        )

    def _part(self, part: JsonValue) -> JsonValue:
        if not isinstance(part, dict) or part.get("type") != "tool_call":
            return part
        tool = part.get("name")
        if not isinstance(tool, str) or tool not in self.declarations:
            return part
        fields, source = self.declarations[tool]
        args = self.masking.declared(
            part.get("args"),
            fields,
            warn=self.masking.warning(None, tool=tool, source=source),
        )
        return {**part, "args": args}


class MaskedMemory:
    """Scan memory reads before the pin can save them and writes before storage."""

    def __init__(self, provider: MemoryProvider, masking: Masking):
        self.provider = provider
        self.masking = masking
        self.pinned = provider.pinned
        self.requires_thread_lock = getattr(provider, "requires_thread_lock", False)

    async def recall(
        self, scope: str, query: str, *, limit: int = 5
    ) -> list[MemoryHit]:
        hits = await self.provider.recall(scope, self.masking.mask(query), limit=limit)
        return [
            hit.model_copy(update={"text": self.masking.mask(hit.text)}) for hit in hits
        ]

    async def remember(self, scope: str, text: str, *, idempotency_key: str) -> str:
        return await self.provider.remember(
            scope, self.masking.mask(text), idempotency_key=idempotency_key
        )

    async def forget(self, scope: str, key: str, *, idempotency_key: str) -> None:
        await self.provider.forget(scope, key, idempotency_key=idempotency_key)


def mask_answers(
    masking: Masking,
    answers: Mapping[str, Decision | Choice],
    *,
    run_id: str | None = None,
) -> dict[str, Decision | Choice]:
    result = {}
    for key, answer in answers.items():
        fields = ("message",) if isinstance(answer, Decision) else ("text", "note")
        result[key] = answer.model_copy(
            update={
                field: masking.mask(getattr(answer, field), run_id=run_id)
                for field in fields
            }
        )
    return result


class MaskedHuman:
    def __init__(self, human: HumanPort, masking: Masking):
        self.human = human
        self.masking = masking

    async def ask(
        self, requests: list[ApprovalRequest | Question]
    ) -> dict[str, Decision | Choice]:
        return mask_answers(self.masking, await self.human.ask(requests))
