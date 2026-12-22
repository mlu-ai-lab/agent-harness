"""The run API (S1, S2, ADR 0082): FastAPI, with LangGraph Agent Server's names.

`create_app(harness, auth=...)` serves one `Harness` (its LangGraph host, its
database) over HTTP. Every route needs a caller `auth` verifies (S3, #176): the
caller's user and tenant fill the run context, another tenant's thread or run is
a 404, and each request writes one audit line. Versioned Postgres queues starts
and pause answers for workers. SQLite and unversioned Postgres run inline.
At shutdown the app stops its tasks and closes the harness and its pool (#197).

Tenancy (ADR 0105): a thread belongs to the tenant of the caller who created it
(`POST /threads`) or first started a run on it (`Backend.owners`). Every route
on a thread checks that owner first, so another tenant's thread, or one nobody
owns, is a 404 before the route does anything; the same answer as a thread that
doesn't exist, so a 404 tells nothing. Every row a run writes carries that
tenant, and the run reads filter by it.

Audit: `Audited` writes one line per request, as its response starts (or a
500 if none started): the caller and tenant (None when auth refused it), the
route's template, the path's thread and run ids, and the status code. A resume
also names the questions it answered. A line that fails to write is logged; the
response still goes out, since what it did is already done.

A run's stream is its AG-UI events as Server-Sent Events, read from the outbox
(C5): each event's `id` is its outbox sequence number, its `event` the AG-UI
type and its `data` the event's JSON. The stream sends every event of the run
after `Last-Event-ID`, then ends once the run is paused or over; a client
reconnects with the last id it saw. A pause comes out as the segment's
`RUN_FINISHED` with its `Interrupt`s.

Resume takes `{answers: {id: Decision | Choice}}` or AG-UI's `{resume:
[ResumeEntry]}`, and calls `Host.resume` as `just resume` does (D3); the approver
or answerer recorded is the caller's user id, whatever the body says. An answer
that doesn't validate, or names an id that isn't open in the pause, is a 422 and
applies nothing.

`scores`, when tracing is on, is `ports.langfuse.send_score` (E4, #178): a
feedback's rating and labels reach the run's trace; a failed send is logged and
never fails the request.

Triggers (S5, `server.triggers`, ADR 0120): a start with an `Idempotency-Key`
starts one run per key and tenant; `POST /webhooks/{source}` checks a Standard
Webhooks signature (`ports.webhooks`), the one route authenticated by signature
rather than by caller, and starts its source's run on a new thread, once per
`webhook-id`. Schedules call the start route from outside (docs/triggers.md).

`server/` sits outside the layer rule: it imports `agents/` and `runtimes/`,
and nothing imports it.

Routes copied from LangGraph Agent Server (names, paths, the `thread_id` and
`run_id` fields, the stream's `Last-Event-ID`): `POST /threads`, `POST` and `GET
/threads/{thread_id}/runs`, `GET .../runs/{run_id}/stream`, `POST .../cancel`.
`POST .../resume` is ours: Agent Server resumes with a `command` on a new run,
and we answer the paused run itself (ADR 0100). `runs.Runs` runs and reads them.
"""

import asyncio
import json
import logging
import math
import time
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Mapping,
    Sequence,
)
from contextlib import asynccontextmanager
from hashlib import sha256
from typing import Annotated, Any, Literal, Self
from uuid import uuid4

from pydantic import BaseModel, Field, JsonValue, SecretStr, StrictBool, model_validator

from agents.harness import Harness, NoMemoryBlock
from agents.inspector import inspect_thread
from contract.audit import AuditLine, AuditLog
from contract.erasure import ErasureReceipt, ErasureUnavailable, TraceErasureUnwired
from contract.evals import SavedEvalCase
from contract.extras import extra_imports
from contract.fence import ThreadBusy
from contract.real_data import DestinationKind, DestinationRefused
from contract.retention import retain
from contract.run_input import UserMessage
from contract.settings import request_body_limit, retention_windows
from contract.spend import SpendLimit
from contract.start_keys import StartKey, StartKeys
from contract.tenancy import ThreadOwners
from kernel.context import CredentialMissing, CredentialsHandle, RunContext
from ports.a2ui import A2uiClientActionMessage, resume_fields
from ports.mcp import AuthorizationFailed, UnknownAuthorization
from ports.secrets import TENANT_USER_KIND
from ports.webhooks import WebhookRejected, verify_webhook
from runtimes.langgraph import LangGraphStores
from runtimes.wiring import Backend
from server.auth import Auth, Caller, RequestAuth, Unauthorized
from server.client_tools import ClientTools
from server.feedback import GiveFeedback, send_scores, shown
from server.notifications import (
    NotificationDelivery,
    NotificationSender,
    install_notification_routes,
)
from server.runs import Conflict, Forbidden, Invalid, NotFound, RunError, Runs
from server.triggers import Started, idempotent_start, request_hash
from server.worker import Worker

with extra_imports("server"):
    from fastapi import (
        BackgroundTasks,
        Depends,
        FastAPI,
        Header,
        HTTPException,
        Request,
    )
    from fastapi.encoders import jsonable_encoder
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse, Response
    from fastapi.sse import EventSourceResponse, ServerSentEvent

logger = logging.getLogger(__name__)

_BODY_TOO_LARGE = "Request body exceeds the server limit"


class BoundedBody:
    """Limit the bytes delivered to any HTTP request body reader."""

    def __init__(self, app: Any, max_bytes: int):
        self.app, self.max_bytes = app, max_bytes
        self.max_length = str(max_bytes).encode("ascii")

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for name, value in scope["headers"]:
            if name.lower() == b"content-length" and value.strip().isdigit():
                # Compare decimal digits without converting untrusted input to int.
                length = value.strip().lstrip(b"0")
                if (len(length), length) > (len(self.max_length), self.max_length):
                    response = JSONResponse(
                        {"detail": _BODY_TOO_LARGE}, status_code=413
                    )
                    await response(scope, receive, send)
                    return

        total = 0

        async def read() -> Any:
            nonlocal total
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > self.max_bytes:
                    raise HTTPException(status_code=413, detail=_BODY_TOO_LARGE)
            return message

        await self.app(scope, read, send)


def _json_float(value: float) -> float | str:
    return value if math.isfinite(value) else str(value)


class StartRun(BaseModel):
    agent: str
    task: str | UserMessage
    max_cost_usd: float | None = None
    timeout_s: float | None = None
    fresh: StrictBool = False
    tools: list[dict[str, JsonValue]] | None = None


class Resume(BaseModel):
    answers: dict[str, dict[str, JsonValue]] | None = None  # id -> Decision | Choice
    resume: list[dict[str, JsonValue]] | None = None  # AG-UI ResumeEntry
    messages: list[dict[str, JsonValue]] | None = None
    action: None = None  # a renderer action must validate as A2uiClientActionMessage


class Input(BaseModel):
    message: JsonValue
    kind: Literal["steer", "follow_up"]


class Fork(BaseModel):
    from_step: int  # the root agent's turns to reuse, counted from 1 (S8)


class Connect(BaseModel):
    """What the authorization server sent the user back to the redirect URI with."""

    code: str
    state: str
    iss: str | None = None


class Upstream(RunError):
    """An MCP server or its authorization server refused or failed."""

    status_code = 502


def context_of(who: Caller) -> RunContext:
    """The verified caller's run context and tenant-scoped credentials handle."""
    identity = json.dumps([who.tenant_id, who.user_id]).encode()
    return RunContext(
        user_id=who.user_id,
        tenant_id=who.tenant_id,
        credentials=CredentialsHandle(
            ref=f"{TENANT_USER_KIND}:{sha256(identity).hexdigest()}"
        ),
    )


class WebhookSource(BaseModel):
    """A sender `POST /webhooks/{source}` accepts (S5, #181): its Standard Webhooks
    secret, and the run each delivery starts, for whom. The delivery's JSON body is
    the run's task; its `webhook-id` is the start's idempotency key.

    The secret is `secret` itself, or `secret_name` looked up through the
    harness's credentials resolver (K6, S4) for the handle `tenant:<tenant_id>`
    on each delivery, so a rotated secret needs no restart."""

    secret: str | None = None  # whsec_...
    secret_name: str | None = None
    agent: str
    user_id: str
    tenant_id: str

    @model_validator(mode="after")
    def _one_secret(self) -> Self:
        if (self.secret is None) == (self.secret_name is None):
            raise ValueError("A webhook source needs secret or secret_name, not both")
        return self


class BadSignature(RunError):
    """A webhook delivery whose signature or timestamp doesn't verify (S5)."""

    status_code = 401


def caller(request: Request) -> Caller:
    """The verified caller of this request (S3), kept for its audit line."""
    auth: Auth | RequestAuth = request.app.state.auth
    if isinstance(auth, RequestAuth):
        who = auth.authenticate_request(request)
    else:
        who = auth.authenticate(request.headers)
    request.state.caller = who
    if request.app.state.real_data and (
        who.deployment_role is None or who.via in {"api_key", "webhook"}
    ):
        raise Forbidden("A deployment role is required")
    return who


# A route's verified caller (S3).
type Who = Annotated[Caller, Depends(caller)]


def require_admin(who: Who) -> None:
    if who.deployment_role != "admin":
        raise Forbidden("The admin role is required")


class DestinationSettings(BaseModel, extra="forbid"):
    destination_allowlist: dict[DestinationKind, tuple[str, ...]]


class RealDataSettings(DestinationSettings):
    real_data: bool = True
    retention_days: float


class EraseReader(BaseModel, extra="forbid"):
    identifier: SecretStr = Field(min_length=1, max_length=4096)


def runs_of(request: Request) -> Runs:
    return request.app.state.runs


type Served = Annotated[Runs, Depends(runs_of)]


async def owned(thread_id: str, who: Who, request: Request) -> None:
    """Apply tenant isolation and real-data thread ownership."""
    owners: ThreadOwners = request.app.state.owners
    if request.app.state.real_data and not (
        who.deployment_role == "admin" and request.method == "GET"
    ):
        user = await asyncio.to_thread(
            owners.user_owner, thread_id, tenant_id=who.tenant_id
        )
        allowed = user == who.user_id
    else:
        allowed = await asyncio.to_thread(owners.owner, thread_id) == who.tenant_id
    if not allowed:
        raise NotFound(f"no thread {thread_id!r}")


async def known_run(thread_id: str, run_id: str, who: Who, runs: Served) -> None:
    """A 404 before a stream starts, while the status code can still change."""
    await runs.status(thread_id, run_id, tenant_id=who.tenant_id)


# Every route on a thread: its owner checked before anything else.
OWNED = [Depends(owned)]


class Audited:
    """ASGI middleware: one audit line per HTTP request (S3)."""

    def __init__(self, app: Any, audit: AuditLog, real_data: bool = False):
        self.app, self.audit = app, audit
        self.real_data = real_data

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        written = False

        async def write(status: int) -> None:
            nonlocal written
            written = True
            line = audit_line(scope, status, real_data=self.real_data)
            try:
                await asyncio.to_thread(self.audit.write, line)
            except Exception:
                logger.exception("audit line not written: %s", line)

        async def sending(message: Any) -> None:
            if message["type"] == "http.response.start" and not written:
                await write(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, sending)
        finally:
            if not written:
                await write(500)


def audit_line(scope: Any, status: int, *, real_data: bool = False) -> AuditLine:
    state = scope.get("state") or {}
    who: Caller | None = state.get("caller")
    route = scope.get("route")
    template = getattr(route, "path", None)
    if real_data:
        # Keep the HTTP outcome and matched route without recording user claims,
        # path parameters or request data. R1 events have a separate sink.
        return AuditLine(
            at=time.time(),
            who=None,
            tenant_id=None,
            action=f"{scope['method']} {template or '<unmatched>'}",
            outcome=str(status),
        )
    template = template or scope["path"]
    params = scope.get("path_params") or {}
    return AuditLine(
        at=time.time(),
        who=None if who is None else who.user_id,
        tenant_id=None if who is None else who.tenant_id,
        action=f"{scope['method']} {template}",
        thread_id=params.get("thread_id"),
        run_id=params.get("run_id"),
        outcome=str(status),
        detail=state.get("audit_detail") or {},
    )


def create_app(
    harness: Harness,
    *,
    auth: Auth | RequestAuth,
    scores: Callable[..., None] | None = None,
    webhooks: Mapping[str, WebhookSource] | None = None,
    spend: Sequence[SpendLimit] | None = None,
    run_worker: bool = False,
    retention_operators: Sequence[tuple[str, str]] = (),
    client_tool_clock: Callable[[], float] = time.time,
    retention_clock: Callable[[], float] = time.time,
    erasure_clock: Callable[[], float] = time.time,
    notification_sender: NotificationSender | None = None,
    notification_types: Mapping[str, bool] | None = None,
) -> FastAPI:
    """Serve the harness, with optional webhook senders and a colocated Postgres worker.

    `retention_operators` lists the verified (tenant ID, user ID) identities
    that may see the retention job's service-wide deletion count.
    """
    policy = harness.real_data_policy
    if policy is not None and webhooks:
        raise ValueError("Real-data automation requires a deployment service identity")
    body_limit = request_body_limit()
    if spend is not None:
        harness.configure_spend(spend)
    runs = Runs(harness)
    client_tools = ClientTools(runs, client_tool_clock)
    stores = Backend(harness.database, pool=harness.pool)
    retained = LangGraphStores(harness.database, pool=harness.pool)
    retention_operator_ids = frozenset(retention_operators)
    owners: ThreadOwners = stores.owners
    start_keys: StartKeys = stores.start_keys
    delivery = (
        NotificationDelivery(
            harness.database,
            sender=notification_sender,
            enabled=notification_types or {},
            pool=harness.pool,
        )
        if notification_sender is not None
        else None
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        worker = None
        if run_worker:
            if runs.routing is None:
                raise ValueError("An HTTP worker requires versioned Postgres")
            leases, version = runs.routing
            worker = asyncio.create_task(
                Worker(harness.host, leases, code_version=version).serve()
            )
        expiry = asyncio.create_task(client_tools.watch())
        stop_notifications = asyncio.Event()
        notifications = (
            asyncio.create_task(delivery.watch(stop_notifications))
            if delivery is not None
            else None
        )
        try:
            yield
        finally:
            stop_notifications.set()
            expiry.cancel()
            await asyncio.gather(expiry, return_exceptions=True)
            if worker is not None:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            if notifications is not None:
                await notifications
            await runs.close()
            harness.close()

    harness.require_mcp_write_approval()
    app = FastAPI(title="agent-harness", lifespan=lifespan)
    app.state.harness, app.state.auth, app.state.scores = harness, auth, scores
    app.state.real_data = policy is not None
    app.state.webhooks = dict(webhooks or {})
    app.state.runs, app.state.owners = runs, owners
    app.add_middleware(BoundedBody, max_bytes=body_limit)
    app.add_middleware(
        Audited, audit=stores.audit, real_data=harness.real_data_policy is not None
    )
    if delivery is not None:
        install_notification_routes(app, delivery=delivery)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(
        request: Request, error: RequestValidationError
    ) -> JSONResponse:
        if request.url.path == "/erasure":
            return JSONResponse(
                {"detail": "A valid reader identifier is required"}, status_code=422
            )
        errors = error.errors()
        if request.url.path.endswith("/runs"):
            # A rejected input may contain a large or private image.
            errors = [
                {key: value for key, value in item.items() if key != "input"}
                for item in errors
            ]
        detail = jsonable_encoder(errors, custom_encoder={float: _json_float})
        return JSONResponse({"detail": detail}, status_code=422)

    @app.exception_handler(RunError)
    async def run_error(request: Request, error: RunError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=error.status_code)

    @app.exception_handler(Unauthorized)
    async def unauthorized(request: Request, error: Unauthorized) -> JSONResponse:
        logger.info("401 on %s %s: %s", request.method, request.url.path, error)
        return JSONResponse(
            {"detail": "Not authenticated"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )

    async def claim(thread_id: str, who: Caller) -> None:
        """Make the thread the caller's tenant's unless another tenant owns it."""
        owner = await asyncio.to_thread(
            owners.claim, thread_id, tenant_id=who.tenant_id, user_id=who.user_id
        )
        if owner != who.tenant_id or (
            policy is not None
            and await asyncio.to_thread(
                owners.user_owner, thread_id, tenant_id=who.tenant_id
            )
            != who.user_id
        ):
            raise NotFound(f"no thread {thread_id!r}")

    async def once(
        tenant_id: str,
        key: str,
        request: Mapping[str, JsonValue],
        thread_id: str,
        start: Callable[[str, StartKey | None], Awaitable[Started]],
    ) -> tuple[str, Started]:
        """One run per start key (S5): the first request's, whoever repeats it."""

        async def status(thread: str, run_id: str) -> str:
            return await runs.status(thread, run_id, tenant_id=tenant_id)

        async def started(thread: str, after: int) -> str | None:
            return await runs.started_after(thread, after, tenant_id=tenant_id)

        async def after(thread: str) -> int:
            return await runs.last_seq(thread, tenant_id=tenant_id)

        return await idempotent_start(
            start_keys,
            tenant_id=tenant_id,
            key=key,
            request=request_hash(request),
            thread_id=thread_id,
            start=lambda thread: start(thread, None),
            start_claimed=start if runs.routing else None,
            status=status,
            started=started,
            after=after,
        )

    @app.get("/auth/session", status_code=204)
    async def auth_session(who: Who) -> Response:
        """Confirm the proxy's per-request credentials without returning identity data."""
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    if policy is not None:
        active_policy = policy

        @app.get("/settings", dependencies=[Depends(require_admin)])
        def get_settings(who: Who) -> RealDataSettings:
            return RealDataSettings(
                destination_allowlist=active_policy.allowlist(),
                retention_days=retention_windows().get(
                    who.tenant_id, harness.real_data_retention_days
                ),
            )

        @app.patch("/settings", dependencies=[Depends(require_admin)])
        def update_settings(body: DestinationSettings, who: Who) -> RealDataSettings:
            try:
                active_policy.replace_allowlist(body.destination_allowlist)
            except DestinationRefused, ValueError:
                raise Invalid(
                    "Invalid allowlist or missing active destination"
                ) from None
            return get_settings(who)

        @app.post("/erasure", dependencies=[Depends(require_admin)])
        async def erase(body: EraseReader, who: Who) -> ErasureReceipt:
            try:
                return await asyncio.to_thread(
                    harness.erase_reader,
                    who.tenant_id,
                    body.identifier.get_secret_value(),
                    now=erasure_clock(),
                )
            except ValueError:
                raise Invalid("A valid real identifier is required") from None
            except ThreadBusy:
                raise Conflict("A matching session is busy. Retry erasure.") from None
            except TraceErasureUnwired:
                raise Conflict(
                    "Trace erasure is not wired for this deployment"
                ) from None
            except ErasureUnavailable:
                raise Conflict(
                    "Erasure cannot complete for every registered store"
                ) from None

        @app.post("/erasure/recheck", dependencies=[Depends(require_admin)])
        async def recheck_erasures(who: Who) -> list[ErasureReceipt]:
            return await asyncio.to_thread(
                harness.recheck_erasures, who.tenant_id, now=erasure_clock()
            )

        @app.post(
            "/threads/{thread_id}/runs/{run_id}/eval-case",
            dependencies=[Depends(require_admin)],
        )
        async def save_eval(thread_id: str, run_id: str, who: Who) -> dict[str, str]:
            try:
                case_id = await asyncio.to_thread(
                    harness.save_eval_case, who.tenant_id, thread_id, run_id
                )
            except ValueError:
                raise NotFound("No eligible run") from None
            except ThreadBusy:
                raise Conflict("The session is busy. Retry saving the case.") from None
            return {"case_id": case_id}

        @app.get("/eval-cases/{case_id}", dependencies=[Depends(require_admin)])
        async def read_eval(case_id: str, who: Who) -> SavedEvalCase:
            case = await asyncio.to_thread(
                harness.saved_eval_case, who.tenant_id, case_id
            )
            if case is None:
                raise NotFound("No such eval case")
            return case

    @app.post("/threads")
    async def create_thread(who: Who) -> dict[str, str]:
        thread_id = str(uuid4())
        await claim(thread_id, who)
        return {"thread_id": thread_id}

    @app.post("/threads/{thread_id}/runs")
    async def start_run(
        thread_id: str,
        body: StartRun,
        who: Who,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
        x_client_session: Annotated[
            str | None, Header(min_length=1, max_length=128)
        ] = None,
    ) -> dict[str, JsonValue]:
        """-> {run_id, status}; versioned Postgres acknowledges with "queued".

        An `Idempotency-Key` makes a trigger fired twice start one run (S5, #181):
        a repeat, sequential or concurrent, returns the first run's id; the same
        key with another body is a 422. Keys are scoped by tenant."""
        # A thread nobody owns yet becomes the caller's tenant's, as LangGraph
        # Agent Server's `if_not_exists="create"` makes it.
        await claim(thread_id, who)
        context = context_of(who)
        task = (
            body.task
            if isinstance(body.task, str)
            else body.task.model_dump(mode="json")
        )
        if body.tools is not None:
            task = client_tools.admit(body.agent, task, body.tools, x_client_session)

        async def start(thread: str, key: StartKey | None = None) -> Started:
            return await runs.start(
                thread,
                body.agent,
                task,
                context=context,
                max_cost_usd=body.max_cost_usd,
                timeout_s=body.timeout_s,
                fresh=body.fresh,
                start_key=key,
            )

        if idempotency_key is None:
            return await start(thread_id)
        # Preserve hashes made before fresh was available for ordinary starts.
        request = {"route": "start", "thread_id": thread_id} | body.model_dump(
            exclude=({"fresh"} if not body.fresh else set())
            | ({"tools"} if body.tools is None else set())
        )
        key = f"start:{idempotency_key}"
        if policy is not None:
            principal = sha256(who.user_id.encode()).hexdigest()
            key = f"start:user:{principal}:{idempotency_key}"
        _, started = await once(who.tenant_id, key, request, thread_id, start)
        return started

    @app.get("/threads/{thread_id}/runs", dependencies=OWNED)
    async def list_runs(thread_id: str, who: Who) -> list[dict[str, JsonValue]]:
        """The thread's runs, oldest first: each {run_id, agent, status, ...}."""
        return await runs.runs(thread_id, tenant_id=who.tenant_id)

    @app.get(
        "/threads/{thread_id}/runs/{run_id}/stream",
        response_class=EventSourceResponse,
        dependencies=[*OWNED, Depends(known_run)],
    )
    async def stream(
        thread_id: str,
        run_id: str,
        who: Who,
        last_event_id: Annotated[int, Header(ge=0)] = 0,
        x_client_session: Annotated[
            str | None, Header(min_length=1, max_length=128)
        ] = None,
        x_client_session_id: Annotated[
            str | None, Header(min_length=1, max_length=128)
        ] = None,
        x_client_tools: Annotated[str | None, Header()] = None,
    ) -> AsyncIterator[ServerSentEvent]:
        compatible = client_tools.compatible(x_client_tools)
        cursor = last_event_id
        async for stored in runs.follow(
            thread_id, run_id, cursor, tenant_id=who.tenant_id
        ):
            cursor = stored.seq
            yield ServerSentEvent(
                id=str(stored.seq), event=str(stored.event["type"]), data=stored.event
            )
        if x_client_session:
            if (
                policy is not None
                and await asyncio.to_thread(
                    owners.user_owner, thread_id, tenant_id=who.tenant_id
                )
                != who.user_id
            ):
                return
            await client_tools.reserve(
                who,
                thread_id,
                run_id,
                x_client_session,
                x_client_session_id,
                compatible,
            )
            for stored in await runs.events(thread_id, cursor, tenant_id=who.tenant_id):
                if stored.run_id == run_id:
                    yield ServerSentEvent(
                        id=str(stored.seq),
                        event=str(stored.event["type"]),
                        data=stored.event,
                    )

    @app.post("/threads/{thread_id}/runs/{run_id}/resume", dependencies=OWNED)
    async def resume(
        thread_id: str,
        run_id: str,
        body: Resume | A2uiClientActionMessage,
        who: Who,
        request: Request,
    ) -> dict[str, JsonValue]:
        """-> {run_id, status}, as starting a run returns. Its audit line names
        the questions answered, whatever the outcome."""
        if isinstance(body, A2uiClientActionMessage):
            try:
                key, fields = resume_fields(body, run_id)
            except ValueError as error:
                raise Invalid(str(error)) from error
            answers, entries = {key: fields}, []
        else:
            if body.messages is not None:
                if body.answers is not None or body.resume is not None:
                    raise Invalid("Send frontend results separately from human answers")
                return await client_tools.resume(
                    who,
                    thread_id,
                    run_id,
                    body.messages,
                    request.headers.get("X-Client-Session"),
                    request.headers.get("X-Client-Tools"),
                )
            answers, entries = body.answers or {}, body.resume or []
        named = [*answers, *(e.get("interruptId") for e in entries)]
        request.state.audit_detail = {"answers": [str(n) for n in named]}
        return await runs.resume(
            thread_id,
            run_id,
            answers,
            entries,
            caller=who,
        )

    @app.post("/threads/{thread_id}/runs/{run_id}/input", dependencies=OWNED)
    async def send_input(
        thread_id: str, run_id: str, body: Input, who: Who
    ) -> dict[str, JsonValue]:
        """Queue a steer or follow-up for the named unfinished run (K10)."""
        return await runs.send_input(
            thread_id, run_id, body.message, kind=body.kind, tenant_id=who.tenant_id
        )

    @app.post("/threads/{thread_id}/runs/{run_id}/cancel", dependencies=OWNED)
    async def cancel(thread_id: str, run_id: str, who: Who) -> dict[str, JsonValue]:
        """Request cancellation at the next step boundary (K10)."""
        return await runs.cancel(thread_id, run_id, tenant_id=who.tenant_id)

    @app.post(
        "/threads/{thread_id}/runs/{run_id}/feedback",
        dependencies=[*OWNED, Depends(known_run)],
    )
    async def give_feedback(
        thread_id: str,
        run_id: str,
        body: GiveFeedback,
        who: Who,
        background: BackgroundTasks,
    ) -> dict[str, JsonValue]:
        """Store one feedback -> it, as listed; with `scores`, send it to the
        run's trace after the response (server/feedback.py)."""
        given = body.given(
            thread_id, run_id, user_id=who.user_id, tenant_id=who.tenant_id
        )
        await asyncio.to_thread(stores.feedback.add, given)
        if scores is not None:
            background.add_task(send_scores, scores, harness, given)
        return shown(given)

    @app.get(
        "/threads/{thread_id}/runs/{run_id}/feedback",
        dependencies=[*OWNED, Depends(known_run)],
    )
    async def list_feedback(
        thread_id: str, run_id: str, who: Who
    ) -> list[dict[str, JsonValue]]:
        """The run's feedback, oldest first: each {rating, labels, comment, user_id, at}."""
        listed = await asyncio.to_thread(
            stores.feedback.run, thread_id, run_id, tenant_id=who.tenant_id
        )
        return [shown(feedback) for feedback in listed]

    @app.get("/threads/{thread_id}/inspect", dependencies=OWNED)
    async def inspect(thread_id: str, who: Who) -> dict[str, JsonValue]:
        """The inspector's JSON, as `just inspect <thread> --json` prints it (S8);
        only the caller's tenant's rows are read."""
        return await asyncio.to_thread(
            inspect_thread, stores, thread_id, tenant_id=who.tenant_id
        )

    @app.post("/threads/{thread_id}/fork", dependencies=OWNED)
    async def fork(
        thread_id: str, body: Fork, who: Who, request: Request
    ) -> dict[str, JsonValue]:
        """Host.fork -> {thread_id, run_id, status}; the new thread is the caller's
        tenant's, and the fork's source goes in the audit trail (S8)."""
        # The host claims the new thread for the source's tenant (the caller's,
        # by OWNED) only once the fork is valid, so a refused fork leaves no row.
        into = str(uuid4())
        request.state.audit_detail = {
            "fork": {"thread_id": into, "from_step": body.from_step}
        }
        forked = await runs.fork(thread_id, body.from_step, into=into, caller=who)
        request.state.audit_detail["fork"] |= {"run_id": forked["run_id"]}
        return forked

    @app.delete(
        "/agents/{agent}/memory/{key}", status_code=204, response_class=Response
    )
    async def delete_memory(
        agent: str,
        key: str,
        who: Who,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> None:
        """Forget a live note in the authenticated caller's user scope."""
        context = context_of(who).model_copy(update={"memory_scope": "user"})
        try:
            await harness.forget(
                agent,
                key,
                context=context,
                idempotency_key=idempotency_key or uuid4().hex,
            )
        except NoMemoryBlock as error:
            raise NotFound(str(error)) from None

    @app.post("/mcp/{server}/authorize")
    async def authorize_mcp(
        server: str, who: Who, request: Request
    ) -> dict[str, JsonValue]:
        """Start connecting an MCP server with OAuth for the caller (S4):
        -> {authorization_url}, null when their stored tokens already work. The
        client sends the user there; the authorization server sends them back
        to the harness's redirect URI, whose page posts the code and state to
        `POST /mcp/oauth/callback`. A server that isn't an OAuth server here is
        a 404; a tenant with no token key a 409."""
        request.state.audit_detail = {"server": server}
        try:
            url = await harness.mcp.authorize(server, context_of(who))
        except UnknownAuthorization:
            raise NotFound(f"no MCP server {server!r} to connect") from None
        except CredentialMissing as missing:
            raise Conflict(str(missing)) from None
        except AuthorizationFailed as failed:
            raise Upstream(str(failed)) from None
        return {"authorization_url": url}

    @app.post("/mcp/oauth/callback")
    async def connect_mcp(
        body: Connect, who: Who, request: Request
    ) -> dict[str, JsonValue]:
        """Finish connecting: the SDK exchanges the code and the tokens are
        stored sealed for the caller's user and tenant -> {server, status:
        "connected"}. Only the caller who started it can finish it: anyone else,
        or an unknown or expired state, is a 404."""
        try:
            server = await harness.mcp.complete(
                body.state, body.code, context_of(who), iss=body.iss
            )
        except UnknownAuthorization:
            raise NotFound("no such authorization in progress") from None
        except AuthorizationFailed as failed:
            raise Upstream(str(failed)) from None
        request.state.audit_detail = {"server": server}
        return {"server": server, "status": "connected"}

    @app.post("/webhooks/{source}")
    async def webhook(source: str, request: Request) -> dict[str, JsonValue]:
        """A Standard Webhooks delivery from a configured source starts its run,
        once per `webhook-id`: -> {thread_id, run_id, status}. A bad signature or
        a stale timestamp is a 401 and starts nothing; an unknown source a 404."""
        sender: WebhookSource | None = app.state.webhooks.get(source)
        if sender is None:
            raise NotFound(f"no webhook source {source!r}")
        body = await request.body()
        try:
            payload = verify_webhook(
                await webhook_secret(sender), request.headers, body
            )
        except WebhookRejected as error:
            logger.info("401 on webhook %r: %s", source, error)
            raise BadSignature("Bad webhook signature") from error
        except ValueError as error:  # signed, but not JSON
            raise Invalid(f"webhook body is not JSON: {error}") from error
        who = Caller(user_id=sender.user_id, tenant_id=sender.tenant_id, via="webhook")
        request.state.caller = who
        delivery = request.headers["webhook-id"]
        request.state.audit_detail = {"source": source, "webhook_id": delivery}
        task = json.dumps(payload, ensure_ascii=False)
        context = context_of(who)

        async def start(thread: str, key: StartKey | None = None) -> Started:
            await claim(thread, who)
            return await runs.start(
                thread, sender.agent, task, context=context, start_key=key
            )

        thread_id, started = await once(
            who.tenant_id,
            f"webhook:{source}:{delivery}",
            {"route": "webhook", "source": source, "agent": sender.agent, "task": task},
            str(uuid4()),  # each delivery gets a new thread
            start,
        )
        return {"thread_id": thread_id} | started

    async def webhook_secret(sender: WebhookSource) -> str:
        if sender.secret is not None:
            return sender.secret
        assert sender.secret_name is not None
        handle = CredentialsHandle(ref=f"tenant:{sender.tenant_id}")
        secret = await harness.credentials.resolve(handle, sender.secret_name)
        return secret.get_secret_value()

    @app.post("/retention")
    async def retention(who: Who) -> dict[str, JsonValue]:
        """Run the retention job once and show the count to configured operators.

        Any verified caller may run it, for every tenant: it deletes only what
        each tenant's window already says (HARNESS_RETENTION_DAYS), as the
        nightly schedule would, so calling it early deletes nothing more."""
        if policy is not None:
            require_admin(who)
        windows = retention_windows()
        deleted = await asyncio.to_thread(
            retain,
            retained,
            now=retention_clock(),
            windows=windows,
            real_data_days=harness.real_data_retention_days
            if policy is not None
            else None,
        )
        if policy is not None or (who.tenant_id, who.user_id) in retention_operator_ids:
            return {"status": "ok", "deleted": deleted}
        return {"status": "ok"}

    return app
