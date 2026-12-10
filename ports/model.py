"""The model port over Pydantic AI (P1, P2): the one module that imports pydantic_ai,
and the one that imports anthropic (for the Vertex client).

`PydanticAIModel` converts `Msg` (agents/messages.py) to and from Pydantic AI
messages inside; nothing else sees Pydantic AI types (ADR 0021). `tool_schema`
is the schema `@tool` uses (ADR 0023), and `tool_args` checks a call against it
(ADR 0034).

One `Msg` is one Pydantic AI message: an assistant `Msg` a `ModelResponse`, any
other a `ModelRequest` (system text as `SystemPromptPart`s, a user message as one
`UserPromptPart`, tool results as `ToolReturnPart`s, whose `tool_name` comes from
the call earlier in the transcript). Every part field goes to a native field.
What has none rides in `provider_raw`: the response's own fields (response id,
finish reason, model and provider names, provider details) and, per part, the
`id`, `provider_name` and `provider_details` the provider may need sent back,
restored only onto a part of the same kind and only with values of the right type. The
whole `provider_raw` travels in the message's `metadata`, which no provider sees,
so the round trip returns it unchanged.
"""

import inspect
from base64 import b64decode, b64encode
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from itertools import groupby
from typing import Any, Literal, cast, get_args

from pydantic import JsonValue
from pydantic_ai import Tool
from pydantic_ai import messages as pai
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from pydantic_core import to_jsonable_python

from agents.messages import (
    Citation,
    DocumentPart,
    ImagePart,
    Msg,
    Part,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
)
from kernel.ports import ModelPort, ModelRequest, ModelResult, ToolContext


class PydanticAIModel(ModelPort):
    """`model`, e.g. "anthropic-vertex:claude-sonnet-5-5"; `CallLLM.settings["model"]`,
    when set, picks the model per call. A Pydantic AI `Model` instance stands in for
    a name (tests pass a `FunctionModel`)."""

    def __init__(
        self,
        model: str | Model,
        *,
        fallback: Sequence[str | Model] = (),
        max_concurrency: int | None = None,
        strict: bool = True,
    ):
        self.model, self.fallback = model, tuple(fallback)
        self.max_concurrency, self.strict = max_concurrency, strict

    async def complete(self, request: ModelRequest) -> ModelResult:
        raise NotImplementedError("#44: PydanticAIModel.complete")


def tool_schema(
    fn: Callable[..., Any], *, name: str, description: str
) -> dict[str, JsonValue]:
    """`pydantic_ai.Tool(fn).tool_def`'s parameters schema; a `ToolContext`
    parameter is left out."""
    schema = _tool(fn, name, description).tool_def.parameters_json_schema
    return cast(dict[str, JsonValue], schema)


def tool_args(
    fn: Callable[..., Any], *, name: str
) -> Callable[[Mapping[str, JsonValue]], dict[str, Any]]:
    """Checks a call's arguments against `tool_schema`'s schema and returns `fn`'s
    keyword arguments, defaults filled and a `ToolContext` parameter left out.
    Raises pydantic's `ValidationError`."""
    return _tool(fn, name, None).function_schema.validator.validate_python


def _tool(fn: Callable[..., Any], name: str, description: str | None) -> Tool:
    """`fn` as a Pydantic AI tool, seen without its `ToolContext` parameter (Pydantic
    AI knows only its own `RunContext`)."""
    signature = inspect.signature(fn, eval_str=True)
    kept = [p for p in signature.parameters.values() if p.annotation is not ToolContext]

    def shown(*args: Any, **kwargs: Any) -> Any:
        return fn(*args, **kwargs)

    shown.__name__ = shown.__qualname__ = getattr(fn, "__name__", name)
    shown.__module__, shown.__doc__ = getattr(fn, "__module__", __name__), fn.__doc__
    shown.__signature__ = signature.replace(parameters=kept)  # ty: ignore[missing-attribute]
    shown.__annotations__ = {p.name: p.annotation for p in kept}
    if signature.return_annotation is not signature.empty:
        shown.__annotations__["return"] = signature.return_annotation
    return Tool(shown, name=name, description=description)


RAW = "provider_raw"  # the metadata key Msg.provider_raw travels under
RESPONSE_FIELDS = (
    "model_name",
    "provider_name",
    "provider_url",
    "provider_response_id",
    "finish_reason",
    "provider_details",
)
PART_FIELDS = ("id", "provider_name", "provider_details")
# A thinking part's provider_name is ThinkingPart.provider.
THINKING_FIELDS = ("id", "provider_details")
FINISH_REASONS = get_args(pai.FinishReason)


def to_pydantic_ai(messages: Sequence[Msg]) -> list[ModelMessage]:
    """Our transcript as Pydantic AI messages (what `complete` sends)."""
    names: dict[str, str] = {}  # call id -> tool name, for tool results
    converted: list[ModelMessage] = []
    for message in messages:
        metadata = {RAW: message.provider_raw}
        if message.role == "assistant":
            converted.append(_response(message, metadata))
            names |= {
                p.id: p.name for p in message.parts if isinstance(p, ToolCallPart)
            }
        else:
            parts = _request_parts(message, names)
            converted.append(pai.ModelRequest(parts=parts, metadata=metadata))
    return converted


def from_pydantic_ai(messages: Sequence[ModelMessage]) -> list[Msg]:
    """Pydantic AI messages as our transcript; the inverse of `to_pydantic_ai`.

    A message `to_pydantic_ai` made gets its own `provider_raw` back; a response
    from a provider gets one built from its fields. A request mixing roles (as
    Pydantic AI builds them) becomes one `Msg` per run of one role.
    """
    transcript: list[Msg] = []
    for message in messages:
        metadata = message.metadata or {}
        if isinstance(message, pai.ModelResponse):
            raw = metadata[RAW] if RAW in metadata else _raw(message)
            parts = [_response_part_back(p) for p in message.parts]
            transcript.append(Msg(role="assistant", parts=parts, provider_raw=raw))
            continue
        raw = metadata.get(RAW)
        roles = groupby(map(_request_part_back, message.parts), key=lambda r: r[0])
        for role, group in roles:
            parts = [part for _, some in group for part in some]
            transcript.append(Msg(role=role, parts=parts, provider_raw=raw))
            raw = None
    return transcript


def _response(message: Msg, metadata: dict[str, Any]) -> pai.ModelResponse:
    raw = message.provider_raw if isinstance(message.provider_raw, dict) else {}
    extras = raw.get("parts")
    if not isinstance(extras, list) or len(extras) != len(message.parts):
        # The parts were changed after the provider sent them: its fields are stale.
        extras = [{}] * len(message.parts)
    parts = []
    for part, extra in zip(message.parts, extras, strict=True):
        native = _response_part(part)
        if isinstance(extra, dict) and extra.get("kind") == native.part_kind:
            native = replace(native, **_fitting(extra, _part_fields(native)))
        parts.append(native)
    response = pai.ModelResponse(parts=parts, metadata=metadata)
    return replace(response, **_fitting(raw, RESPONSE_FIELDS))


def _part_fields(part: pai.ModelResponsePart) -> tuple[str, ...]:
    return THINKING_FIELDS if isinstance(part, pai.ThinkingPart) else PART_FIELDS


def _fitting(raw: dict[str, Any], fields: Sequence[str]) -> dict[str, Any]:
    """The fields of `raw` whose values Pydantic AI takes there; others stay put."""
    return {k: raw[k] for k in fields if k in raw and _fits(k, raw[k])}


def _fits(field: str, value: object) -> bool:
    if field == "provider_details":
        return isinstance(value, dict)
    if field == "finish_reason":
        return value in FINISH_REASONS
    return isinstance(value, str)


def _response_part(part: Part) -> pai.ModelResponsePart:
    match part:
        case TextPart():
            citations = [_citation(c) for c in part.citations]
            return pai.TextPart(part.text, citations=citations or None)
        case ThinkingPart():
            return pai.ThinkingPart(
                part.text, signature=part.signature, provider_name=part.provider
            )
        case ToolCallPart():
            return pai.ToolCallPart(part.name, dict(part.args), tool_call_id=part.id)
    raise ValueError(f"an assistant message can't hold a {part.type} part")


def _citation(citation: Citation) -> pai.Citation:
    quote = [] if citation.quote is None else [citation.quote]
    source: pai.CitationSource
    if citation.source_id.startswith(("https://", "http://")):
        source = pai.WebCitationSource(citation.source_id, excerpts=quote)
    else:
        source = pai.DocumentCitationSource(
            document_id=citation.source_id, excerpts=quote
        )
    anchor = None
    if citation.start is not None and citation.end is not None:
        anchor = pai.ContentCitationAnchor(start=citation.start, end=citation.end)
    return pai.Citation(sources=[source], anchor=anchor)


def _request_parts(message: Msg, names: dict[str, str]) -> list[pai.ModelRequestPart]:
    """A system message's text parts, a user message as one prompt, or tool results."""
    if message.role == "user":
        items = [_item(p) for p in message.parts if not isinstance(p, ToolResultPart)]
        text_only = len(items) == 1 and isinstance(items[0], str)
        return [pai.UserPromptPart(items[0] if text_only else items)]
    return [_request_part(message.role, p, names) for p in message.parts]


def _request_part(role: str, part: Part, names: dict[str, str]) -> pai.ModelRequestPart:
    match part:
        case TextPart() if role == "system":
            return pai.SystemPromptPart(part.text)
        case ToolResultPart():
            if part.call_id not in names:
                raise ValueError(f"tool result {part.call_id!r} has no earlier call")
            items = [_item(p) for p in part.parts]
            text_only = len(items) == 1 and isinstance(items[0], str)
            return pai.ToolReturnPart(
                names[part.call_id],
                items[0] if text_only else items,
                tool_call_id=part.call_id,
                outcome="failed" if part.is_error else "success",
            )
    raise ValueError(f"a {role} message can't hold a {part.type} part")


def _item(part: Part) -> str | pai.BinaryContent | pai.ImageUrl | pai.DocumentUrl:
    match part:
        case TextPart():
            return part.text
        case ImagePart() | DocumentPart():
            return _file(part)
    raise ValueError(f"a prompt can't hold a {part.type} part")


def _file(
    part: ImagePart | DocumentPart,
) -> pai.BinaryContent | pai.ImageUrl | pai.DocumentUrl:
    title = part.title if isinstance(part, DocumentPart) else None
    if part.data is not None:
        data = b64decode(part.data)
        return pai.BinaryContent(data, media_type=part.media_type, identifier=title)
    assert part.url is not None  # exactly one of data and url (agents/messages.py)
    if isinstance(part, ImagePart):
        return pai.ImageUrl(part.url, media_type=part.media_type)
    return pai.DocumentUrl(part.url, media_type=part.media_type, identifier=title)


def _raw(response: pai.ModelResponse) -> JsonValue:
    """What a provider response has that our parts don't, as JSON."""
    raw: dict[str, Any] = {
        k: v for k in RESPONSE_FIELDS if (v := getattr(response, k)) is not None
    }
    extras = []
    for part in response.parts:
        fields = _part_fields(part)
        extra = {k: v for k in fields if (v := getattr(part, k, None)) is not None}
        extras.append({"kind": part.part_kind, **extra} if extra else {})
    if any(extras):
        raw["parts"] = extras
    return to_jsonable_python(raw) if raw else None


def _response_part_back(part: pai.ModelResponsePart) -> Part:
    match part:
        case pai.TextPart():
            citations = [c for pc in part.citations or () for c in _citations_back(pc)]
            return TextPart(text=part.content, citations=citations)
        case pai.ThinkingPart():
            return ThinkingPart(
                text=part.content, signature=part.signature, provider=part.provider_name
            )
        case pai.ToolCallPart():
            args = part.args_as_dict()
            return ToolCallPart(id=part.tool_call_id, name=part.tool_name, args=args)
    raise ValueError(f"Pydantic AI part {part.part_kind!r} has no message part")


def _citations_back(citation: pai.Citation) -> list[Citation]:
    """One citation per source: a web page by its URL, a document by its id or title."""
    anchor = citation.anchor
    span = {"start": anchor.start, "end": anchor.end} if anchor else {}
    found = []
    for source in citation.sources:
        if isinstance(source, pai.WebCitationSource):
            source_id = source.url
        else:
            source_id = source.document_id or source.title or "document"
        quote = source.excerpts[0] if source.excerpts else None
        found.append(Citation(source_id=source_id, quote=quote, **span))
    return found


type _Role = Literal["system", "user", "tool"]


def _request_part_back(part: pai.ModelRequestPart) -> tuple[_Role, list[Part]]:
    match part:
        case pai.SystemPromptPart():
            return "system", [TextPart(text=part.content)]
        case pai.UserPromptPart():
            return "user", [_item_back(i) for i in _items(part.content)]
        case pai.ToolReturnPart():
            parts = [_item_back(i) for i in _items(part.content)]
            is_error = part.outcome in pai.ERROR_OUTCOMES
            result = ToolResultPart(
                call_id=part.tool_call_id, parts=parts, is_error=is_error
            )
            return "tool", [result]
    raise ValueError(f"Pydantic AI part {part.part_kind!r} has no message part")


def _items(content: object) -> list[object]:
    return list(content) if isinstance(content, list | tuple) else [content]


def _item_back(item: object) -> TextPart | ImagePart | DocumentPart:
    match item:
        case str():
            return TextPart(text=item)
        case pai.BinaryContent() if item.is_image:
            return ImagePart(
                media_type=item.media_type, data=b64encode(item.data).decode()
            )
        case pai.BinaryContent():
            data = b64encode(item.data).decode()
            return DocumentPart(
                media_type=item.media_type, data=data, title=item._identifier
            )
        case pai.ImageUrl():
            return ImagePart(media_type=item.media_type, url=item.url)
        case pai.DocumentUrl():
            return DocumentPart(
                media_type=item.media_type, url=item.url, title=item._identifier
            )
    raise ValueError(f"Pydantic AI content {type(item).__name__} has no message part")
