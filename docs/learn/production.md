# How do I run Agent Harness in production?

## Which runtime and storage do I need?

Use the durable host for checkpointed runs and human pauses. It supports SQLite and Postgres. Use Postgres when you need shared state for version-tagged workers. Set a release identifier for each deployment and follow the [deploy and drain guide](../deploy-drain.md) when two releases overlap. [PRD §7, public interface (M2)](../../prd.md#public-interface-m2) · [ADR 0046](../adr/0046-postgres-for-stores-and-tests.md) · [ADR 0141](../adr/0141-worker-presence-and-version-drain.md)

## How do clients follow and control a run?

The run API is scoped to the authenticated tenant. Start a run on a thread, then follow its SSE stream. Reconnect with `Last-Event-ID` to read later events from the persisted outbox. The API has run-scoped input, cancel and resume routes. Steer input reaches the agent at the next boundary after current work settles. Follow-up input waits until the run would otherwise finish. Cancellation is also observed at step boundaries. [Run API implementation](../../server/app.py "symbol:create_app") · [ADR 0082](../adr/0082-run-api.md) · [ADR 0143](../adr/0143-durable-input-and-boundary-cancellation.md)

Post an A2UI v0.9 renderer message with its `action` envelope to `POST /threads/{thread_id}/runs/{run_id}/resume` to answer a question or approve or deny a tool call. The renderer supplies the card's `surfaceId` and resolved context. On question cards, entered free text takes precedence over a selected option. The authenticated caller is recorded as the answerer. [ADR 0183](../adr/0183-a2ui-resume-actions.md)

The web app renders the active cards in chat and submits actions through its authenticated proxy. The same tab can reload the run and rebuild its cards from the outbox. [Web app](../../clients/web/README.md) · [ADR 0211](../adr/0211-render-a2ui-in-web.md)

The production web app uses a per-response script nonce and checks the selected sign-in provider on protected pages. Browser connections stay on the web origin, and the server forwards authenticated requests to the harness. [F1 web security checks](../../clients/web/README.md#f1-security-checks)

The [SSE route](../../server/app.py "symbol:create_app.stream") uses the stored event sequence as the event ID.

```python
yield ServerSentEvent(
    id=str(stored.seq), event=str(stored.event["type"]), data=stored.event
)
```

[View on GitHub](../../server/app.py "symbol:create_app.stream")

An app can offer standard AG-UI `tools` when it starts a run. The harness pins the valid offers named in the agent's `client_tools` and pauses the same run for their results. The app answers with AG-UI tool `messages` on the resume route. The starting principal can use another eligible app to answer a read. Only the session granted an act can report its result. The server resumes timed-out waits after `client_tool_timeout_s` (600 seconds by default), even with no app connected. [F22 interface](../../prd.md#public-interface-f1) · [Web client guide](../../clients/web/README.md#client-tools)

The HTTP API caps request bodies at 8 MiB by default. Set `max_request_body_bytes` in [harness.toml](customise.md) or use `HARNESS_MAX_REQUEST_BODY_BYTES`. Configure the gateway limit alongside it. [Deployment guide](../deploy-drain.md#bound-http-request-bodies)

## What recovers work after a worker dies?

A worker renews a lease while running. A worker of the matching code version can take over an expired lease with a higher fencing token. Paused runs release their leases and wait for answers. On versioned Postgres, HTTP and webhook starts return the durable run ID with status `queued` as soon as admission commits. Listing shows the queued run and its SSE stream waits for the first event. HTTP resume queues an answered pause for its original release. SQLite starts inline. [Worker](../../server/worker.py "symbol:Worker") · [ADR 0106](../adr/0106-leases-fencing-takeover.md) · [Deploy and drain guide](../deploy-drain.md)

New durable runs save the model outcome and its charge before emitting UI events, including when the host has no event sink. A resume in that interval reuses the saved outcome. Use the original UI configuration when resuming runs started before this change. [ADR 0161](../adr/0161-model-outcome-layout.md)

If a worker invocation raises before saving a terminal checkpoint, another
worker of the same release can retry it after a short delay. After three
unsuccessful attempts, the run list shows `failed` and an error. If Postgres is
unreachable when scheduling a retry, the lease can still expire for takeover.

A K2 error saved in the run's checkpoint reports as `failed` after a server
restart. HTTP resume accepts answers to a paused run. Workers recover interrupted
runs with leases. For an interrupted run without a lease, open a shell on the
matching release, build the host with the run's original storage and
configuration, and call `await harness.host.resume(thread_id, {})`. Use this
after the original execution has stopped. A saved terminal error ends the run.

## Where do operators configure access and data lifetime?

The server supports OIDC and API-key authentication. The Mac mini profile can select Tailscale for each request. [Mac mini setup and checks](mac-mini.md)

In real-data mode, the profile maps the verified identity to a runner or admin.
Runners can start runs and read their own threads. Admins can read all threads
in their tenant and manage the deployment allowlist. Run mutations require
thread ownership. Automation signs in as the deployment's configured service
identity and gets runner access.

MCP OAuth callbacks can reach any replica using the same database, server configuration and tenant token key. Pending flows expire after ten minutes and are cleared by OAuth requests or the retention job. The [nightly provider key guide](../setup/live-keys.md) and [CI identity guide](../setup/ci-identity.md) document CI credentials. For production run data, the [retention setup](../setup/retention.md) documents scheduling and encryption at rest. [ADR 0105](../adr/0105-auth-and-tenancy-as-built.md) · [ADR 0140](../adr/0140-retention-as-built.md)

The harness discards stdio MCP subprocess stderr because it can contain credentials. When a stdio connection, session or shutdown fails, the harness logs the configured MCP server name and the phase. [ADR 0198](../adr/0198-discard-mcp-stdio-stderr.md)

To grant additional spend after a run reaches a tenant limit, use the run API's resume route with a verified OIDC bearer token for that tenant and the string claim `"role": "tenant_admin"`. The API returns 403 for an allowance from a same-tenant caller without the role. Any caller in the tenant can still stop at the limit or answer a user spend question. [ADR 0185](../adr/0185-tenant-spend-allowances.md)

## How can a caller delete a saved memory?

Send `DELETE /agents/{agent}/memory/{key}` with the caller's OIDC token or API key. The agent must have memory enabled. The route uses the caller's tenant and user and returns 204 when the note has been removed or is already absent from that scope. Send an `Idempotency-Key` to reuse the same operation on retry. [Memory deletion route](../../server/app.py "symbol:create_app.delete_memory") · [ADR 0182](../adr/0182-delete-live-user-memory.md)

Existing pins, run records and replay receipts follow the current retention policy.

## How does an admin erase a reader or preserve a case?

In real-data mode, `POST /erasure` accepts an `identifier` from a deployment
admin. `just erase --url <deployment-origin>` reads that identifier on standard
input and calls the same route. The receipt reports removals per store within
the admin's tenant. Matching session content is erased at thread scope, with
a coded audit trail and the ledger keys needed to prevent repeated effects.
Register a tenant-scoped, retry-safe erase binding for each external storage
add-on. The tracing adapter flushes before calling its deployment's binding.

The receipt lists verified store counts in `removed` and unverified stores in
`pending`. Save its `receipt_id` to correlate the response with the coded audit
events. Schedule `POST /erasure/recheck` with a deployment admin identity for
each tenant. The job processes due receipts and returns their updated results.
`HARNESS_ERASURE_RECHECK_DELAY_S` or `erasure_recheck_delay_s` in the harness
settings controls the first recheck. The default is 86,400 seconds.

The recheck deletes matching data that remains or reappears. If absence cannot
be verified, it returns `alert: true`, emits an `erasure_alert` audit event
and makes the receipt eligible for another recheck after one minute. Once all
stores confirm removal, the job closes the same receipt and records completion.
Repeating an erasure request returns its saved receipt.
[ADR 0267](../adr/0267-keep-erasure-receipts-pending-until-verified.md) ·
[ADR 0268](../adr/0268-journal-erasure-receipts-and-audit.md)

An admin can save a finished real-data run using
`POST /threads/{thread_id}/runs/{run_id}/eval-case` and retrieve its masked case
and record from `GET /eval-cases/{case_id}`. Saved cases remain available for
offline scoring after ordinary retention and participate in reader erasure.
[ADR 0258](../adr/0258-erase-matching-sessions-with-durable-store-counts.md) ·
[ADR 0259](../adr/0259-save-masked-eval-cases-with-their-record.md)

A direct host start on an existing HTTP thread requires a `RunContext` whose tenant ID matches that thread's owner. Starts with a different tenant ID or with no tenant ID are refused before run state is written. [ADR 0199](../adr/0199-require-owned-thread-context-on-direct-start.md)
