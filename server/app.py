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
"""

from collections.abc import Callable, Mapping
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, Request
from pydantic import BaseModel, JsonValue

from agents.harness import Harness
from server.auth import Auth, Caller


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


def create_app(
    harness: Harness,
    *,
    auth: Auth,
    scores: Callable[..., None] | None = None,
    webhooks: Mapping[str, WebhookSource] | None = None,
) -> FastAPI:
    """`webhooks`: the senders `POST /webhooks/{source}` accepts, by source (S5)."""
    app = FastAPI(title="agent-harness")
    app.state.harness, app.state.auth, app.state.scores = harness, auth, scores
    app.state.webhooks = dict(webhooks or {})

    @app.post("/threads")
    async def create_thread(who: Who) -> dict[str, str]:
        raise NotImplementedError("#175: POST /threads (S1)")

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
        raise NotImplementedError("#175: POST /threads/{thread_id}/runs (S1)")

    @app.get("/threads/{thread_id}/runs")
    async def list_runs(thread_id: str, who: Who) -> list[dict[str, JsonValue]]:
        """The thread's runs, oldest first: each {run_id, agent, status, ...}."""
        raise NotImplementedError("#175: GET /threads/{thread_id}/runs (S1)")

    @app.get("/threads/{thread_id}/runs/{run_id}/stream")
    async def stream(thread_id: str, run_id: str, request: Request, who: Who) -> None:
        raise NotImplementedError("#175: GET .../stream (S1)")

    @app.post("/threads/{thread_id}/runs/{run_id}/resume")
    async def resume(
        thread_id: str, run_id: str, body: Resume, who: Who
    ) -> dict[str, JsonValue]:
        """-> {run_id, status}, as starting a run returns."""
        raise NotImplementedError("#175: POST .../resume (S2)")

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
