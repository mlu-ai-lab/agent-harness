# 0141 · Feedback as built: a feedback table, the run's saved trace, Langfuse's REST client

Status: proposed for Mi's review in the #178 PR, 2026-12-18

ADR 0082 decided feedback on a run: a POST on the run, stored per tenant, sent to Langfuse as scores when tracing is on, and a failed send never fails the request. This records how #178 builds it.

- A table `feedback` (`seq`, thread, run, `tenant_id`, `user_id`, `rating`, `labels` as JSON, `comment`, `at`), indexed by tenant, thread and run, added as two numbered changes on each backend (ADR 0102). Each feedback is a new row, never an update. Reason: LangSmith keeps feedback the same way, one record per person and time; a second rating is information, not a correction.
- Retention deletes feedback with its run (ADR 0140). Reason: a feedback comment is run content subject to the tenant's retention window.
- The store is `contract.feedback.FeedbackStore` (`add`, `run(thread, run, tenant_id=)`), `Backend.feedback`. The route fills `tenant_id` from the verified caller, not from the thread owner. Reason: the route has already checked the owner, and the reader filters by the caller's tenant, so the row and its reads agree by construction.
- A rating is a finite number, or "up" (1) or "down" (0); labels are non-empty strings, a repeat kept once; the run must exist for the caller (404 otherwise, before anything is stored). Reason: the issue's "a number or thumbs up/down", and a repeated label would send two scores of one name.
- The run's trace id is read back from its LangGraph input checkpoint (`LangGraphHost.trace_id`, through `Harness.trace_id`), the one place ADR 0061 saves it. Reason: no new column or store for a value already saved; it only reads, so feedback changes nothing in the run (invariant 18). A host that saves nothing (PlainHost) has none, and its feedback is only stored.
- The scores go out after the response (FastAPI `BackgroundTasks`), one call per score, each failure logged on its own. Reason: a slow or failing Langfuse never delays or fails the request, and one rejected label doesn't cost the rating.
- `ports.langfuse.send_score` uses the SDK's generated REST client (`LangfuseAPI().scores.create`), not the `Langfuse` client. Reason: the REST call is synchronous, so a refusal (an HTTP error, or a 207 with the score rejected) raises where the caller logs it; the `Langfuse` client queues scores for a background thread and starts its own OpenTelemetry provider, which our traces don't use (ADR 0090).
- Each score request sets `max_retries=0`. Reason: delivery is best effort and the SDK otherwise repeats failed submissions.
- `langfuse` 5.3.0 is an optional extra (`langfuse`), also in the dev group so the adapter's tests run; keys and host come from `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_BASE_URL`, the SDK's own names. Reason: only a server with tracing on needs it, and one set of names means one Doppler config.

Open edges: none.
