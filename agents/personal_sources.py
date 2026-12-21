"""Bind each tool to its declared source at deployment composition."""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from agents.tools import FunctionTool
from features.masking import StandInCodes
from kernel.effects import ToolCall, ToolFailure
from kernel.ports import ToolContext

type CodeLookup = Callable[
    [str, Callable[[str], str], ToolContext], Awaitable[str | None]
]


class MissingDeclaration(ValueError):
    """A tool or source did not declare its personal fields."""


@dataclass(frozen=True)
class PersonalSource:
    name: str
    personal_fields: tuple[str, ...] | None
    lookup: CodeLookup | None = None


class PersonalSources:
    def __init__(self, sources: Iterable[PersonalSource], codes: StandInCodes):
        self.codes = codes
        self._sources: dict[str, PersonalSource] = {}
        for source in sources:
            if source.personal_fields is None:
                raise MissingDeclaration(
                    f"Missing personal fields for source {source.name!r}"
                )
            if source.name in self._sources:
                raise ValueError(f"Duplicate source {source.name!r}")
            self._sources[source.name] = source

    def declaration(self, tool: FunctionTool) -> tuple[frozenset[str], str | None]:
        fields = tool.personal_fields
        if fields is None:
            raise MissingDeclaration(f"Missing personal fields for tool {tool.name!r}")
        if tool.source is not None:
            source = self._sources.get(tool.source)
            if source is None:
                raise MissingDeclaration(
                    f"Missing declaration for source {tool.source!r}"
                )
            fields = fields.union(source.personal_fields or ())
        return fields, tool.source

    async def resolve(
        self, tool: FunctionTool, call: ToolCall, ctx: ToolContext
    ) -> ToolCall:
        if tool.source is None:
            return call
        source = self._sources[tool.source]
        args = dict(call.args)
        for name in args.keys() & (tool.personal_fields or frozenset()):
            code = args[name]
            if code is None:
                continue
            if not isinstance(code, str) or not self.codes.is_code(code):
                raise ToolFailure(
                    "invalid_args", "A reader code is required", nothing_sent=True
                )
            try:
                identifier = (
                    None
                    if source.lookup is None
                    else await source.lookup(code, self.codes.code_for, ctx)
                )
            except Exception:
                raise ToolFailure(
                    "retryable", "Source code lookup failed", nothing_sent=True
                ) from None
            if identifier is None or self.codes.code_for(identifier) != code:
                raise ToolFailure(
                    "invalid_args",
                    "Reader code is unknown to this source",
                    nothing_sent=True,
                )
            args[name] = identifier
        return call.model_copy(update={"args": args})
