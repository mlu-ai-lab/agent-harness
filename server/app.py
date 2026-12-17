"""The run API (S1, S2, ADR 0082): FastAPI, with LangGraph Agent Server's names.

`create_app(harness, auth=...)` serves one `Harness` (its LangGraph host, its
database) over HTTP. Every route needs a caller `auth` verifies (S3, #176): the
caller's user and tenant fill the run context, another tenant's thread or run is
a 404, and each request writes one audit line. In M2a each run runs in a task of
the server's own process (M2b's workers take over, #53).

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

`server/` sits outside the layer rule: it imports `agents/` and `runtimes/`,
and nothing imports it.

Routes copied from LangGraph Agent Server (names, paths, the `thread_id` and
`run_id` fields, the stream's `Last-Event-ID`): `POST /threads`, `POST` and `GET
/threads/{thread_id}/runs`, `GET .../runs/{run_id}/stream`, `POST .../cancel`.
`POST .../resume` is ours: Agent Server resumes with a `command` on a new run,
and we answer the paused run itself (ADR 0100). `runs.Runs` runs and reads them.
"""

from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, JsonValue

from agents.harness import Harness
from kernel.context import RunContext
from server.auth import Auth, Caller
from server.runs import RunError, Runs


class StartRun(BaseModel):
    agent: str
    task: str
    max_cost_usd: float | None = None
    timeout_s: float | None = None


class Resume(BaseModel):
    answers: dict[str, dict[str, JsonValue]] | None = None  # id -> Decision | Choice
    resume: list[dict[str, JsonValue]] | None = None  # AG-UI ResumeEntry


class Input(BaseModel):
    message: JsonValue
    kind: Literal["steer", "follow_up"]


class Feedback(BaseModel):
    rating: float
    labels: list[str] = []
    comment: str | None = None


class Fork(BaseModel):
    from_step: int  # the root agent's turns to reuse, counted from 1 (S8)


class WebhookSource(BaseModel):
    """A sender `POST /webhooks/{source}` accepts (S5, #181): its Standard Webhooks
    secret, and the run each delivery starts, for whom. The delivery's JSON body is
    the run's task; its `webhook-id` is the start's idempotency key."""

    secret: str  # whsec_...
    agent: str
    user_id: str
    tenant_id: str


def caller(request: Request) -> Caller:
    """The verified caller of this request (S3)."""
    auth: Auth = request.app.state.auth
    return auth.authenticate(request.headers)


# A route's verified caller (S3).
type Who = Annotated[Caller, Depends(caller)]


def runs_of(request: Request) -> Runs:
    return request.app.state.runs


type Served = Annotated[Runs, Depends(runs_of)]


async def known_run(thread_id: str, run_id: str, runs: Served) -> None:
    """A 404 before a stream starts, while the status code can still change."""
    await runs.status(thread_id, run_id)


def create_app(
    harness: Harness,
    *,
    auth: Auth,
    scores: Callable[..., None] | None = None,
    webhooks: Mapping[str, WebhookSource] | None = None,
) -> FastAPI:
    """`webhooks`: the senders `POST /webhooks/{source}` accepts, by source (S5)."""
    runs = Runs(harness)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        yield
        await runs.close()

    app = FastAPI(title="agent-harness", lifespan=lifespan)
    app.state.harness, app.state.auth, app.state.scores = harness, auth, scores
    app.state.webhooks = dict(webhooks or {})
    app.state.runs = runs

    @app.exception_handler(RunError)
    async def run_error(request: Request, error: RunError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=error.status_code)

    @app.post("/threads")
    async def create_thread(who: Who) -> dict[str, str]:
        return {"thread_id": str(uuid4())}

    @app.post("/threads/{thread_id}/runs")
    async def start_run(
        thread_id: str,
        body: StartRun,
        who: Who,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, JsonValue]:
        """-> {run_id, status}; status "running", "paused", "done", "stopped" or "failed".

        An `Idempotency-Key` makes a trigger fired twice start one run (S5, #181):
        a repeat, sequential or concurrent, returns the first run's id; the same
        key with another body is a 422. Keys are scoped by tenant."""
        if idempotency_key is not None:
            raise NotImplementedError(
                "#181: POST /threads/{thread_id}/runs with an Idempotency-Key (S5)"
            )
        return await runs.start(
            thread_id,
            body.agent,
            body.task,
            context=RunContext(user_id=who.user_id, tenant_id=who.tenant_id),
            max_cost_usd=body.max_cost_usd,
            timeout_s=body.timeout_s,
        )

    @app.get("/threads/{thread_id}/runs")
    async def list_runs(thread_id: str, who: Who) -> list[dict[str, JsonValue]]:
        """The thread's runs, oldest first: each {run_id, agent, status, ...}."""
        return await runs.runs(thread_id)

    @app.get(
        "/threads/{thread_id}/runs/{run_id}/stream",
        response_class=EventSourceResponse,
        dependencies=[Depends(known_run)],
    )
    async def stream(
        thread_id: str,
        run_id: str,
        who: Who,
        last_event_id: Annotated[int, Header(ge=0)] = 0,
    ) -> AsyncIterator[ServerSentEvent]:
        async for stored in runs.follow(thread_id, run_id, last_event_id):
            yield ServerSentEvent(
                id=str(stored.seq), event=str(stored.event["type"]), data=stored.event
            )

    @app.post("/threads/{thread_id}/runs/{run_id}/resume")
    async def resume(
        thread_id: str, run_id: str, body: Resume, who: Who
    ) -> dict[str, JsonValue]:
        """-> {run_id, status}, as starting a run returns."""
        return await runs.resume(
            thread_id,
            run_id,
            body.answers or {},
            body.resume or [],
            caller=who.user_id,
        )

    @app.post("/threads/{thread_id}/runs/{run_id}/input")
    async def send_input(
        thread_id: str, run_id: str, body: Input, who: Who
    ) -> dict[str, JsonValue]:
        """Host.send_input; a 409 when the thread has no unfinished run (NoActiveRun)."""
        raise NotImplementedError("#179: POST .../input (K10)")

    @app.post("/threads/{thread_id}/runs/{run_id}/cancel")
    async def cancel(thread_id: str, run_id: str, who: Who) -> dict[str, JsonValue]:
        raise NotImplementedError("#179: POST .../cancel (K10)")

    @app.post("/threads/{thread_id}/runs/{run_id}/feedback")
    async def give_feedback(
        thread_id: str, run_id: str, body: Feedback, who: Who
    ) -> dict[str, JsonValue]:
        raise NotImplementedError("#178: POST .../feedback (E4)")

    @app.get("/threads/{thread_id}/runs/{run_id}/feedback")
    async def list_feedback(
        thread_id: str, run_id: str, who: Who
    ) -> list[dict[str, JsonValue]]:
        """The run's feedback, oldest first: each {rating, labels, comment, user_id, at}."""
        raise NotImplementedError("#178: GET .../feedback (E4)")

    @app.get("/threads/{thread_id}/inspect")
    async def inspect(thread_id: str, who: Who) -> dict[str, JsonValue]:
        """The inspector's JSON, as `just inspect <thread> --json` prints it (S8)."""
        raise NotImplementedError("#51: GET /threads/{thread_id}/inspect (S8)")

    @app.post("/threads/{thread_id}/fork")
    async def fork(thread_id: str, body: Fork, who: Who) -> dict[str, JsonValue]:
        """Host.fork -> {thread_id, run_id, status}; the new thread is the caller's
        tenant's, and the fork's source goes in the audit trail (S8)."""
        raise NotImplementedError("#51: POST /threads/{thread_id}/fork (S8)")

    @app.post("/webhooks/{source}")
    async def webhook(source: str, request: Request) -> dict[str, JsonValue]:
        """A Standard Webhooks delivery from a configured source starts its run,
        once per `webhook-id`: -> {thread_id, run_id, status}. A bad signature or
        a stale timestamp is a 401 and starts nothing; an unknown source a 404."""
        raise NotImplementedError("#181: POST /webhooks/{source} (S5)")

    @app.post("/retention")
    async def retention(who: Who) -> dict[str, JsonValue]:
        """The retention job once, as `just retention` runs it: -> {deleted} (S9)."""
        raise NotImplementedError("#128: POST /retention (S9)")

    return app
