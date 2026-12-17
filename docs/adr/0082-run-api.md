# 0082 · The run API: FastAPI, Agent Server names, SSE from the outbox; just resume and feedback

Status: proposed for Mi's review in the M2 spec PR, 2026-12-17 (M2 grilling)

- The server is FastAPI in `server/`. Its resource names and paths are copied from LangGraph Agent Server (threads, runs, stream, resume, cancel), and it is not a full clone (#175). Reason: familiar names cost nothing, and a full clone would tie us to a platform's roadmap.
- A run's stream is AG-UI events over Server-Sent Events, read straight from the outbox (C5). Each event's SSE id is its outbox sequence number, so `Last-Event-ID` resumes a dropped stream. Reason: the outbox already gives each event once, across kills and segments; the running process never has to be the one streaming.
- In M2a the server runs each run in a task of its own process; M2b's workers take over (#53). Reason: the API doesn't wait for the lease table.
- `just resume <thread>` takes answers as JSON or as flags (`--approve`, `--deny --reason`, `--answer`) and calls `Host.resume`, the call the HTTP resume route makes (#147). An id not open in the pause, a deny without a reason or a choice not offered exits 64 with nothing applied; the approver is recorded as `shell:<user>`. Reason: one resume path means one set of checks (invariant 7), and a typo must never approve the wrong request. The typo rule and the approver's name are the bot's defaults, not grilled.
- Feedback (E4, bot-decided): ratings and labels on a run id, a POST on the run, stored per tenant and sent to Langfuse as scores when tracing is on (#178). A failed send never fails the request. Reason: the stored row is the record, and Langfuse is where the traces already are.

Open edges: which Agent Server routes are copied and which left out is recorded in #175.
