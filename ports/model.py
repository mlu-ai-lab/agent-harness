"""The model port over Pydantic AI (P1, P2): the one module that imports pydantic_ai,
and the one that imports anthropic (for the Vertex client).

`PydanticAIModel` converts `Msg` (contract/messages.py) to and from Pydantic AI
messages inside; nothing else sees Pydantic AI types (ADR 0021). How it names
models, falls back, maps failures and prices calls is ADR 0036. `tool_schema`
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

Model spans (P4, ADR 0061) come only from Pydantic AI's instrumentation, when
the port is given a tracer provider (`instrument`); this module still imports no
OpenTelemetry. Each call's span carries metadata only, unless the call runs
with its provider in `TRACE_CONTENT`, which the tracing adapter sets for the
calls an `OpenTelemetryObserver(content=True)` on that provider watches (O2).

`workspace`, `workspace_ref` and `workspace_gone` hand ports/harness.py the
Pydantic AI workspace pieces Harness's sandbox backends take (F7, ADR 0096), as
`to_pydantic_ai` hands it messages: that module never imports pydantic_ai.
`file_entry` and `tool_refusal` do the same for Harness `FileSystem` (F2,
ADR 0104).
"""

import inspect
import json
import os
import re
from base64 import b64decode, b64encode
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import replace
from decimal import Decimal
from itertools import groupby
from typing import Any, Literal, cast, get_args

from pydantic import JsonValue
from pydantic_ai import ConcurrencyLimiter, ModelSettings, Tool, ToolDefinition
from pydantic_ai import messages as pai
from pydantic_ai._cache_health import _cache_retention, _compaction_state
from pydantic_ai._instrumentation import include_content_ctx
from pydantic_ai.capabilities import CompactionModelRequest, CompactionRequest
from pydantic_ai.direct import model_request
from pydantic_ai.embeddings import Embedder as AIEmbedder
from pydantic_ai.exceptions import (
    AgentRunError,
    FallbackExceptionGroup,
    ModelConnectionError,
    ModelHTTPError,
    ModelRateLimitError,
    ModelRequestTimeout,
    ModelRetry,
    ModelServerError,
    ModelUnavailableError,
    ToolFailed,
    UserError,
)
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import (
    Model,
    ModelRequestContext,
    ModelRequestParameters,
    infer_model,
)
from pydantic_ai.models.concurrency import ConcurrencyLimitedModel
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.instrumented import InstrumentationSettings
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.workspaces import (
    FileEntry,
    Workspace,
    WorkspaceBackend,
    WorkspaceRef,
    WorkspaceUnavailableError,
)
from pydantic_core import to_jsonable_python

from contract.charges import (
    CallCeiling,
)
from contract.embeddings import Embedder
from contract.extras import MissingExtra, extra_imports
from contract.messages import (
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
from contract.real_data import origin
from contract.settings import HarnessSettings, load_settings
from kernel.effects import ModelFailure
from kernel.ports import (
    ModelPort,
    ModelRequest,
    ModelResult,
    ToolContext,
    Usage,
)
from ports.prices import price, window

# The tracer providers whose spans may carry the content (prompts, responses, tool
# arguments and results) of the model call running in this context; set only by
# the tracing adapter, for the calls an observer with content=True watches (O2).
# An entry may be a stand-in for a provider, naming it as `stands_for`: the
# call's spans then go through the stand-in, which redacts their content (F6).
TRACE_CONTENT: ContextVar[tuple[object, ...]] = ContextVar(
    "harness_trace_content", default=()
)


# Set by the cache observer for the current durable effect. The callback runs
# before the model span closes and sees only metadata and token counts.
CACHE_USAGE: ContextVar[
    Callable[[str, str, Usage, float | None, str | None, object | None], None] | None
] = ContextVar("harness_cache_usage", default=None)


class PydanticAIModel(ModelPort, CallCeiling):
    """`model`, e.g. "anthropic-vertex:claude-sonnet-5-5"; `CallLLM.settings["model"]`,
    when set, picks the model per call. A Pydantic AI `Model` instance stands in for
    a name (tests pass a `FunctionModel`).

    Each call goes through `pydantic_ai.direct` to a `FallbackModel` of the picked
    model and then `fallback`, in order, under one `ConcurrencyLimitedModel` limiter
    shared by every call. The other settings go to the provider as Pydantic AI
    `ModelSettings`. Each candidate gets an output limit unless the request
    supplies one. With `strict`, tools go with strict schemas, except to a model
    named (or whose provider is named) in HARNESS_STRICT_OFF, read when the port is
    built (`strict_off`). Provider errors raise `ModelFailure` after the SDK's own
    retries; this adapter retries nothing (invariant 13).

    `instrument`, a tracer provider, gets one `chat <model>` span per call from
    Pydantic AI's instrumentation, metadata only unless `TRACE_CONTENT` names
    that provider. Without it, no call is instrumented, whatever Pydantic AI's
    global default says.

    `cache` (P8, #222, ADR 0116) sends Pydantic AI's `cache` model setting on
    every request to a provider that supports prompt caching, and nothing to one
    that doesn't; `cache=False` turns it off. Each call's cache usage goes to
    `ports.harness.cache_bust_check`, and a collapse it warns about is logged and
    reported as a `harness.cache_bust` span event: it only watches.
    """

    def __init__(
        self,
        model: str | Model,
        *,
        fallback: Sequence[str | Model] = (),
        max_concurrency: int | None = None,
        strict: bool = True,
        instrument: object
        | None = None,  # a TracerProvider for Pydantic AI's model spans
        cache: bool = True,  # P8: Pydantic AI's `cache` setting where supported
    ):
        settings = load_settings()
        if settings.real_data:
            raise ValueError("Real-data mode requires a deployment model adapter")
        self._configure(
            model, fallback, max_concurrency, strict, instrument, cache, settings
        )

    def _configure(
        self,
        model: str | Model,
        fallback: Sequence[str | Model],
        max_concurrency: int | None,
        strict: bool,
        instrument: object | None,
        cache: bool,
        settings: HarnessSettings,
    ) -> None:
        self.cache = cache
        self.instrument = instrument
        # One settings object per content choice, both on the given provider.
        self._traced = (
            {}
            if instrument is None
            else {
                content: InstrumentationSettings(
                    tracer_provider=cast(Any, instrument),
                    include_content=content,
                    include_binary_content=content,
                )
                for content in (False, True)
            }
        )
        self._stand_ins: dict[int, tuple[object, InstrumentationSettings]] = {}
        self.strict = strict
        self.strict_off = strict_off()
        self._owner_settings = settings
        self._fallback = [
            _Named(f, self.strict_off, cache, self._owner_settings) for f in fallback
        ]
        self._primary = _Named(model, self.strict_off, self.cache, self._owner_settings)
        self._limiter = ConcurrencyLimiter(max_concurrency) if max_concurrency else None
        self._default = self._chain(self._primary)
        self._picked: dict[str, Model] = {}

    async def complete(self, request: ModelRequest) -> ModelResult:
        asked = request.settings.get("max_tokens")
        if asked is not None and (type(asked) is not int or asked < 1):
            raise ModelFailure("permanent", "max_tokens must be a positive integer")
        model = self._pick(request.settings.get("model"))
        messages = to_pydantic_ai([Msg.model_validate(m) for m in request.messages])
        settings = {
            k: v for k, v in request.settings.items() if k not in {"model", "timeout_s"}
        }
        tools = [
            ToolDefinition(
                name=spec.name,
                description=spec.description,
                parameters_json_schema=spec.input_schema,
                strict=self.strict,
            )
            for spec in request.tools
        ]
        try:
            response = await model_request(
                model,
                messages,
                model_settings=cast(ModelSettings, settings),
                model_request_parameters=ModelRequestParameters(function_tools=tools),
                instrument=self._instrumented(),
            )
        except (AgentRunError, FallbackExceptionGroup) as error:
            raise _failure(error) from error
        answered = (response.metadata or {}).get(ANSWERED, response.model_name)
        [message] = from_pydantic_ai([response])
        usage = _usage(response)
        return ModelResult(
            message=message.model_dump(mode="json"),
            finish_reason=response.finish_reason,
            usage=usage.model_copy(update={"cost_usd": price(answered, usage)}),
            response_id=response.provider_response_id,
            model=answered,
        )

    def ceiling(self, request: ModelRequest) -> Decimal | None:
        """The most `request` can cost on whichever model of its chain answers
        (ADR 0078): its input at a token per byte of its messages and tools, plus
        the provider's framing (`FRAMING`), at the dearer of the input and cache
        write prices, and its output at the same `max_tokens` sent to each
        candidate. None when any candidate has no price."""
        picked = request.settings.get("model")
        if picked is not None and not isinstance(picked, str):
            return None
        asked = request.settings.get("max_tokens")
        if asked is not None and (type(asked) is not int or asked < 1):
            return None
        primary = (
            (picked, _output_limit(picked, asked, self._owner_settings))
            if picked is not None
            else (self._primary.name, self._primary.output_limit(asked))
        )
        candidates = [
            primary,
            *((f.name, f.output_limit(asked)) for f in self._fallback),
        ]
        sent = [request.messages, [t.model_dump(mode="json") for t in request.tools]]
        size = len(json.dumps(sent, separators=(",", ":")).encode())
        bounds = [_ceiling(name, size + FRAMING, output) for name, output in candidates]
        known = [b for b in bounds if b is not None]
        return max(known) if len(known) == len(bounds) else None

    def _instrumented(self) -> InstrumentationSettings | bool:
        """This call's instrumentation: none without a provider; with one, content
        only when the tracing adapter asked for it on this provider."""
        if not self._traced:
            return False
        for entry in TRACE_CONTENT.get():
            if entry is self.instrument:
                return self._traced[True]
            if getattr(entry, "stands_for", None) is self.instrument:
                return self._through(entry)
        return self._traced[False]

    def _through(self, stand_in: object) -> InstrumentationSettings:
        """Content on, with the spans going through `stand_in`; one settings
        object per stand-in."""
        known = self._stand_ins.get(id(stand_in))
        if known is None or known[0] is not stand_in:
            settings = InstrumentationSettings(
                tracer_provider=cast(Any, stand_in),
                include_content=True,
                include_binary_content=True,
            )
            known = self._stand_ins[id(stand_in)] = (stand_in, settings)
        return known[1]

    def _pick(self, name: JsonValue) -> Model:
        if name is None:
            return self._default
        if not isinstance(name, str):
            raise ModelFailure("permanent", f"settings model {name!r} isn't a name")
        if name not in self._picked:
            try:
                self._picked[name] = self._chain(
                    _Named(name, self.strict_off, self.cache, self._owner_settings)
                )
            except (UserError, ValueError) as error:
                raise ModelFailure("permanent", f"model {name!r}: {error}") from error
        return self._picked[name]

    def recording_cache(self, settings: dict[str, JsonValue]) -> JsonValue:
        """Cache settings for the candidates of this logical request, in fallback order."""
        try:
            chain = self._pick(settings.get("model"))
        except ModelFailure:
            return None  # the request selected no valid model
        if isinstance(chain, ConcurrencyLimitedModel):
            chain = chain.wrapped
        assert isinstance(chain, FallbackModel)
        return [
            [model.name, model.cache_setting(settings.get("cache", True))]
            for model in chain.models
            if isinstance(model, _Named) and model.supports_caching
        ] or None

    def _chain(self, model: _Named) -> Model:
        chain = FallbackModel(model, *self._fallback)
        if self._limiter is None:
            return chain
        return ConcurrencyLimitedModel(chain, limiter=self._limiter)


class _FixedVertexAdapter(PydanticAIModel):
    def __init__(self, model: Model):
        self._configure(model, (), None, True, None, False, load_settings())

    def _pick(self, name: JsonValue) -> Model:
        if name is not None and name != self._primary.name:
            raise ModelFailure("permanent", "The deployment uses a fixed Vertex model")
        return self._default


class VertexModel:
    """A fixed project, region and Gemini model with no provider fallback."""

    def __init__(self, adapter: _FixedVertexAdapter):
        self._adapter = adapter

    async def complete(self, request: ModelRequest) -> ModelResult:
        try:
            return await self._adapter.complete(request)
        except ModelFailure as error:
            raise ModelFailure(
                error.kind, "The fixed Vertex model refused or failed the request"
            ) from None

    def ceiling(self, request: ModelRequest) -> Decimal | None:
        return self._adapter.ceiling(request)

    def recording_cache(self, settings: dict[str, JsonValue]) -> JsonValue:
        return self._adapter.recording_cache(settings)


def vertex_origin(region: str) -> str:
    if not re.fullmatch(r"[a-z]+-[a-z]+[0-9]+", region):
        raise ValueError("Vertex requires a single Google Cloud region")
    return f"https://{region}-aiplatform.googleapis.com"


@asynccontextmanager
async def vertex_model(
    *, project: str, region: str, model: str
) -> AsyncGenerator[VertexModel]:
    with extra_imports("models"):
        import httpx2
        from pydantic_ai.models.google import GoogleModel
        from pydantic_ai.providers.google_cloud import GoogleCloudProvider

    if not re.fullmatch(r"gemini-[a-zA-Z0-9.-]+", model):
        raise ValueError("Set a Gemini model ID for the fixed Vertex deployment")
    endpoint = vertex_origin(region)

    async def check(request: httpx2.Request) -> None:
        actual = f"{request.url.scheme}://{request.url.netloc.decode('ascii')}"
        if origin(actual) != endpoint:
            raise ModelFailure("permanent", "Vertex request left its configured origin")

    async with httpx2.AsyncClient(
        timeout=1200,
        trust_env=False,
        follow_redirects=False,
        event_hooks={"request": [check]},
    ) as transport:
        provider = GoogleCloudProvider(
            project=project, location=region, base_url=endpoint, http_client=transport
        )
        yield VertexModel(_FixedVertexAdapter(GoogleModel(model, provider=provider)))


class PydanticAIEmbedder(Embedder):
    """Embeddings through `pydantic_ai.embeddings` (P7, #220, ADR 0116).

    `model` is a Pydantic AI embedding model string, e.g.
    "openai:text-embedding-3-small" or "sentence-transformers:all-MiniLM-L6-v2"
    (the small local model tests and CI use, with no key). An unknown model is a
    ValueError naming it.
    """

    def __init__(self, model: str):
        self.model = model
        # Defer provider setup and local model loading until the tool calls embed.
        self._embedder = AIEmbedder(model)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            result = await self._embedder.embed_documents(texts)
        except ImportError as error:
            if self.model.partition(":")[0] in {
                "openai",
                "google",
                "google-gla",
                "google-vertex",
                "ollama",
            }:
                raise MissingExtra("models") from error
            raise
        except (UserError, ValueError) as error:
            raise ValueError(f"embedding model {self.model!r}: {error}") from error
        return [list(vector) for vector in result.embeddings]


def _output_limit(name: str, asked: int | None, settings: HarnessSettings) -> int:
    """Keep reasoning room while bounding ordinary responses to a few pages."""
    model_name = name.rsplit(":", 1)[-1]
    reasoning = model_name.startswith(
        ("gpt-5", "gpt-6", "o1", "o3", "o4", "gemini-2.5", "gemini-3", "gemini-4")
    )
    default = (
        settings.reasoning_max_output_tokens
        if reasoning
        else settings.max_output_tokens
    )
    output = asked if asked is not None else default
    context = window(name)
    return min(output, context) if context else output


def _ceiling(name: str, tokens: int, output: int) -> Decimal | None:
    """Price `tokens` in and the enforced `output` limit on `name`."""
    context = window(name)
    if context:
        tokens = min(tokens, context)
    plain = price(name, Usage(input=tokens, output=output))
    cached = price(name, Usage(input=tokens, cache_write=tokens, output=output))
    if plain is None or cached is None:
        return None
    return max(plain, cached)


VERTEX = "anthropic-vertex:"
# Tokens a provider adds around a request's own content, which a request's bytes
# don't show: role markers and the tool-use system prompt (346 tokens at most on
# Claude). Every token of the content itself is at least a byte (ADR 0078).
FRAMING = 1024
GEMINI = "google-gla:"  # Gemini on Google AI Studio, with an API key
GEMINI_KEY = "GEMINI_API_KEY"
ANSWERED = "harness_model"  # the response metadata key naming the model that answered
STRICT_OFF = "HARNESS_STRICT_OFF"


def strict_off() -> tuple[str, ...]:
    """The providers ("anthropic-vertex") and models ("anthropic-vertex:claude-sonnet-5")
    named in HARNESS_STRICT_OFF, comma-separated: the ones not allowed strict tool
    schemas here, such as Claude on a Vertex project whose organisation policy
    disallows `structured_outputs` (ADR 0042)."""
    return tuple(
        n.strip() for n in os.environ.get(STRICT_OFF, "").split(",") if n.strip()
    )


def _build(model: str | Model) -> Model:
    """A model by name. "anthropic-vertex:<model>" is Claude through the Anthropic
    SDK's Vertex client, which reads Google Application Default Credentials, the
    project from ANTHROPIC_VERTEX_PROJECT_ID (else the credentials' project) and the
    region from CLOUD_ML_REGION. "google-gla:<model>" is Gemini through Pydantic AI's
    Google provider with the key from GEMINI_API_KEY alone (that provider would prefer
    GOOGLE_API_KEY). Any other name is Pydantic AI's: "anthropic:<model>" and
    "openai:<model>" read ANTHROPIC_API_KEY and OPENAI_API_KEY; "ollama:<model>" reads
    the base URL (http://host:11434/v1) from OLLAMA_BASE_URL and sends tools without
    strict schemas, which Ollama doesn't take. A key goes only to its provider's
    client: never into a message, a result, a recording or a span (ADR 0064)."""
    if isinstance(model, str) and model.startswith(VERTEX):
        with extra_imports("models"):
            from anthropic import AsyncAnthropicVertex
            from pydantic_ai.models.anthropic import AnthropicModel
            from pydantic_ai.providers.anthropic import AnthropicProvider

        client = AsyncAnthropicVertex()
        provider = AnthropicProvider(anthropic_client=client)
        return AnthropicModel(model.removeprefix(VERTEX), provider=provider)
    if isinstance(model, str) and model.startswith(GEMINI):
        with extra_imports("models"):
            from pydantic_ai.models.google import GoogleModel
            from pydantic_ai.providers.google import GoogleProvider

        key = os.environ.get(GEMINI_KEY)
        if not key:
            raise UserError(f"set {GEMINI_KEY} to use {model!r}")
        provider = GoogleProvider(api_key=key)
        return GoogleModel(model.removeprefix(GEMINI), provider=provider)
    try:
        return infer_model(model)
    except ImportError as error:
        raise MissingExtra("models") from error


class _Named(WrapperModel):
    """A model that writes its name (as configured) into each response's metadata,
    so `complete` knows which model of a fallback chain answered. With `strict`
    off, its tools go without strict schemas, whatever the port asked."""

    def __init__(
        self,
        model: str | Model,
        strict_off: Sequence[str],
        cache: bool,
        settings: HarnessSettings,
    ):
        super().__init__(_build(model))
        self._owner_settings = settings
        self.cache = cache
        self.name = model if isinstance(model, str) else model.model_name
        self.strict = not any(
            self.name == off or self.name.startswith(f"{off}:") for off in strict_off
        )

    @property
    def supports_caching(self) -> bool:
        # OpenAI and Gemini models can cache implicitly even when their profile
        # has no configurable cache controls. Ollama has neither.
        if self.system in {"openai", "google", "google-cloud"}:
            return True
        with suppress(NotImplementedError):
            return self.wrapped.profile.get("supports_cache", False)
        return False

    def output_limit(self, asked: int | None) -> int:
        configured = (self.wrapped.settings or {}).get("max_tokens")
        return _output_limit(
            self.name, asked if asked is not None else configured, self._owner_settings
        )

    def cache_setting(self, setting: JsonValue = True) -> JsonValue:
        return setting if self.cache else False

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> pai.ModelResponse:
        if not self.strict:
            tools = model_request_parameters.function_tools
            model_request_parameters = replace(
                model_request_parameters,
                function_tools=[replace(t, strict=False) for t in tools],
            )
        settings = (model_settings or {}).copy()
        settings["max_tokens"] = self.output_limit(settings.get("max_tokens"))
        if self.cache and self.supports_caching:
            settings.setdefault("cache", True)
        elif not self.cache and "cache" in (self.wrapped.settings or {}):
            settings["cache"] = False  # override an explicit model default
        else:
            settings.pop("cache", None)
        response = await self.wrapped.request(
            messages, settings or None, model_request_parameters
        )
        observe = CACHE_USAGE.get()
        if observe is not None and self.cache and settings.get("cache"):
            # A diagnostic failure must never affect a provider response.
            with suppress(Exception):
                context = ModelRequestContext(
                    model=self.wrapped,
                    messages=messages,
                    model_settings=settings,
                    model_request_parameters=model_request_parameters,
                )
                retention = _cache_retention(context)
                _, compaction = _compaction_state(context, response)
                policy = include_content_ctx.get()
                observe(
                    response.provider_name or self.system,
                    response.model_name or self.wrapped.model_name,
                    _usage(response),
                    retention.total_seconds() if retention is not None else None,
                    compaction,
                    policy.span if policy is not None else None,
                )
        return replace(
            response, metadata={**(response.metadata or {}), ANSWERED: self.name}
        )


def _usage(response: pai.ModelResponse) -> Usage:
    tokens = response.usage
    return Usage(
        input=tokens.input_tokens,
        output=tokens.output_tokens,
        cache_read=tokens.cache_read_tokens,
        cache_write=tokens.cache_write_tokens,
    )


def _failure(error: Exception) -> ModelFailure:
    """Retryable when any model's failure is one a later call may not hit."""
    errors = error.exceptions if isinstance(error, ExceptionGroup) else (error,)
    kind = "retryable" if any(map(_retryable, errors)) else "permanent"
    return ModelFailure(kind, "; ".join(map(str, errors)))


def _retryable(error: Exception) -> bool:
    """The statuses and failures the Anthropic SDK itself retries."""
    if isinstance(error, ModelHTTPError):
        return error.status_code in (408, 409, 429) or error.status_code >= 500
    return isinstance(error, RETRYABLE)


RETRYABLE = (
    ModelRateLimitError,
    ModelUnavailableError,
    ModelServerError,
    ModelConnectionError,
    ModelRequestTimeout,
)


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
            raw = (
                _kept_ids(metadata[RAW], message) if RAW in metadata else _raw(message)
            )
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


def _kept_ids(raw: JsonValue, message: pai.ModelResponse) -> JsonValue:
    """`raw` without the item id of a part that lost its id after `to_pydantic_ai`:
    a trim that edits a part drops its id (Harness ClampOversizedMessages), since
    a provider that resolves an id to its stored copy ignores the edited text."""
    if not isinstance(raw, dict):
        return raw
    extras = raw.get("parts")
    if not isinstance(extras, list) or len(extras) != len(message.parts):
        return raw
    kept = [
        {k: v for k, v in extra.items() if k != "id"}
        if isinstance(extra, dict)
        and extra.get("kind") == part.part_kind
        and isinstance(extra.get("id"), str)  # one `_response` set on the part
        and getattr(part, "id", "") is None
        else extra
        for extra, part in zip(extras, message.parts, strict=True)
    ]
    return raw if kept == extras else {**raw, "parts": kept}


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
    assert part.url is not None  # exactly one of data and url (contract/messages.py)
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


# ---- Compaction requests, for ports/harness.py's trims (F4, ADR 0107)


def trim_request(messages: Sequence[ModelMessage]) -> CompactionRequest:
    """The request a Harness trim's `compact_history` reads `messages` from.

    Trims read only the messages; no trim calls a model, so the conversation
    request names none. A Harness upgrade that reads it fails H1.
    """
    unused = CompactionModelRequest(
        model=cast(Model, None), settings=None, parameters=ModelRequestParameters()
    )
    return CompactionRequest(
        reason="manual", messages=list(messages), conversation_request=unused
    )


def without_notes(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """`messages` without Harness's `CompactionPart` notes ("3 tool results
    cleared"), and without a request left empty by them: the placeholders say it."""
    kept: list[ModelMessage] = []
    for message in messages:
        if isinstance(message, pai.ModelRequest):
            parts = [p for p in message.parts if not isinstance(p, pai.CompactionPart)]
            if not parts:
                continue
            if len(parts) < len(message.parts):
                message = replace(message, parts=parts)
        kept.append(message)
    return kept


# ---- Workspaces, for ports/harness.py's sandbox backends (F7, ADR 0069, ADR 0096)


def workspace(backend: object) -> Workspace:
    """Pydantic AI's `Workspace` over a Harness workspace backend: its commands,
    and its files through commands when it has no file API (Docker's)."""
    return Workspace(cast(WorkspaceBackend, backend))


def workspace_ref(provider: str, id: str) -> WorkspaceRef:
    """The ref a Harness backend attaches to an existing workspace by."""
    return WorkspaceRef(provider=provider, id=id)


def workspace_gone(error: BaseException) -> bool:
    """Whether a workspace backend raised for a workspace that is gone or unusable."""
    return isinstance(error, WorkspaceUnavailableError)


# ---- Harness FileSystem's pieces, for ports/harness.py's file tools (F2, ADR 0104)


def file_entry(name: str, path: str, *, is_dir: bool, size: int | None) -> FileEntry:
    """A Pydantic AI `FileEntry`, which a workspace backend's `stat` and `list_dir`
    return."""
    return FileEntry(name=name, path=path, is_dir=is_dir, size=size)


def tool_refusal(error: BaseException) -> Literal["invalid_args", "permanent"] | None:
    """How a file tool's refusal reaches the model: `invalid_args` for a call the
    model can fix (`ModelRetry`: a path outside the folder, a denied pattern, an
    edit that doesn't match), `permanent` for one it can't (`ToolFailed`: a
    read-only workspace); None for any other error."""
    if isinstance(error, ModelRetry):
        return "invalid_args"
    if isinstance(error, ToolFailed):
        return "permanent"
    return None
