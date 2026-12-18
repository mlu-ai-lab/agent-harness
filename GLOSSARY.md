# Agent Harness

The words used for running AI agents with crash safety: what a brain asks for, how a run is identified, and what a run returns.

## Effects and identity

**Effect**:
A request from a brain for something to happen (model call, tool call, human question, sub-agent, finish). Data, not action.
_Avoid_: action, step (when you mean the request)

**Effect id**:
An effect's name within one turn of one agent, given by position (turn and call index), never by the model's own call id.
_Avoid_: call id (that is the model's id for a tool call)

**Effect path**:
The effect ids of the parent sub-agents plus the effect's own id. The same on every replay and every run of the same scenario.
_Avoid_: execution id

**Thread**:
A conversation that holds one or more runs. A run continues the thread's carried state when its root agent is the agent that left it, acting for the same tenant and user (ADR 0095).

**Carried state**:
The root agent's name, who its run acted for, and its brain's final state, kept for a thread when a run on it ends done. The thread's next run of the same agent for the same actor starts from it, through its brain's `continue_thread`. A run that ends any other way (stopped, failed, raised) leaves none. On LangGraph it is part of the entrypoint's output; PlainHost keeps it in memory.
_Avoid_: memory (that is the memory building block, F3), history

**Run**:
One execution of an agent on a thread, from start to finished, stopped or failed. May pause and resume many times.

**Run id**:
The run's identity, created once when the run starts and kept across every pause, crash and resume.

**Segment**:
One stretch of a run between pauses, counted from 0. What a UI sees as one AG-UI run.
_Avoid_: AG-UI run (when you mean our run), leg

**Pin**:
The skill versions and MCP tool lists a run fixed when it started. Every read in that run uses them. A new run pins again.
_Avoid_: snapshot (the act of taking a pin)

**Run scope**:
Thread, run id and effect path together: the identity of one effect in one run. Idempotency keys and approvals are bound to it.
_Avoid_: idempotency key (the key is derived from the run scope)

## Durability

**Durable step**:
Work whose result the runtime saves before the run goes on. On resume or replay the saved result is reused, not redone. Every model call, tool call, sub-agent, question and pin is one, and all I/O happens inside one.
_Avoid_: task (LangGraph's word for how a step is built), node, activity

**Attempt**:
One physical execution of a durable step, counted from 1 for each run scope. A step bumps its counter as its first action, so a step that runs again after a crash or a retry gets the next number. Recordings and trace spans are keyed by it.
_Avoid_: retry (only attempts after the first are retries), try

**Ledger**:
The record of every side-effecting tool call, keyed by an idempotency key derived from the run scope. It marks a call started before the tool runs and done with its result after, so a replayed call returns the stored result and a half-finished one becomes an unknown outcome or a retry with the same key. Checked inside the tool's durable step.
_Avoid_: journal, log, cache

**Outbox**:
The store of AG-UI events a UI tails, each written once under a key of thread, run id and the event's own key, and numbered 1, 2, 3, ... in commit order. A step that runs again writes the same keys, which changes nothing.
_Avoid_: event log, stream (the stream is what a UI reads from it)

**UI fact**:
What the kernel tells the event sink about one thing that happened, in its own terms: one fact per AG-UI event, named by the event's type, carrying run data (effect paths, tool calls, results, approval requests, segments). `ports/agui.py` turns each fact into the AG-UI event the outbox stores.
_Avoid_: event (the AG-UI event made from a fact), message

**Backend**:
The database every store and the checkpointer of one harness use: SQLite (a file, for unit tests and local runs) or Postgres (a `postgresql://` URL). One harness never mixes them.
_Avoid_: driver, engine (that is the runtime)

**Migration**:
One numbered plain-SQL change to a backend's schema. `harness_migrations` records each version applied; opening any store applies the ones above it, each once, in its own transaction (ADR 0085, ADR 0102). LangGraph's checkpoint tables have their own (`checkpoint_migrations`).
_Avoid_: schema version (the number, not the change), upgrade (that is K9's state upgrade)

**Shared pool**:
The one `psycopg_pool` connection pool a server or a Postgres `Harness` opens at startup and closes at shutdown (ADR 0085). Every Postgres store, the thread lock and LangGraph's saver take their connections from it; a store given only a URL connects per operation instead.
_Avoid_: connection cache

**Thread lock**:
What keeps a thread to one live execution at a time: a `flock` on SQLite, a session advisory lock on Postgres. Taking it gives a fence.
_Avoid_: lease (that is S7's timed claim on a run, M2), mutex

**Fence**:
The thread id and fencing token an execution got when it took the thread's lock. The token grows by one on every acquire, and every write the execution makes checks it in the same transaction.
_Avoid_: epoch (the same idea; use one name), lock

**Stale fence**:
A fence whose token is older than the thread's current one, because its holder lost the lock and another execution took it. A write under it raises `StaleFence` and changes nothing.

**Fence in force**:
The fence the code running now writes under: `LangGraphHost` puts its execution's fence in force (`fenced`) for the whole of `start` or `resume`, and every store write, and the ledger read that decides a send, checks it. With none in force, as in PlainHost, nothing is checked.

## Pipeline

**Extension**:
A unit of the tool and model pipeline an agent is built with. It may wrap a port (a port wrapper, which does I/O), add a pure hook (`model_view`, `check`), and declare the capabilities it provides, such as `"ledger"` or `"approvals"`.
_Avoid_: plugin, middleware, hook (a hook is one kind of member)

**Stage**:
An extension's fixed place in the pipeline: allowlist, validate, guardrails, approval, ledger, tool, redact, events, in that order. Port wrappers and `model_view` run in stage order.
_Avoid_: phase, step (a step is durable work)

**Gate**:
The kernel's part of an agent's loop that screens every tool call and `RunAgent` a brain emits before the host runs it. For each tool call it runs the pure stages (allowlist, validate, guardrails, checks), issues the question for a gated call, and settles rejections and denials itself. It turns each accepted `RunAgent` into a delegation. It runs inside the agent's own durable step.
_Avoid_: guard, middleware, pipeline (the gate runs only its pure stages)

**Delegation**:
A `RunAgent` the gate accepted, carrying the child's share of the run's step budget. A host runs a sub-agent only for a delegation, so a brain can start only the sub-agents its agent declared.
_Avoid_: handoff, RunAgent (the brain's request before the gate accepts it), sub-agent (the agent that runs)

## Agents

**Brain**:
One agent's pure decision logic and its prompts, tools and skills.

**State**:
A brain's own versioned record of where it is. Holds the transcript but never interprets the kernel's records.

**Transcript**:
The messages of one agent's conversation as they happened. Never rewritten.
_Avoid_: history, model view (the model view is built from it)

**Agent result**:
What an agent returns when its run ends: done, stopped (step or cost budget spent) or failed (a model failure, a model with no price under a cost cap, or the brain gave up: an answer retry or text nudge limit spent), with its answer or partial answer, the steps taken, the usage, and the side effects that ran or have an unknown outcome.

## Approvals

**Approval request**:
A question to a human about one exact tool call in one run scope, bound to a hash of its arguments.

**Approval id**:
The id of one approval request, and the key `Host.resume` reads answers by. For a gated tool call it is `<tool effect path>/ask:<n>`, with n starting at 0. A stale answer is asked again under n + 1. Unique in the run, across parallel sub-agents too.
_Avoid_: interrupt id (an interrupt is the AG-UI event that carries a request, and its `id` is the approval id)

**Decision**:
A human's answer to one approval request: approved or denied, the arguments hash it saw, and who answered. A cancelled answer is a denial.
_Avoid_: resume value, verdict

**Review outcome**:
What checking a decision against its request gives: approved, denied, or stale (the decision saw other arguments). Only an approved call runs. A denial reaches the model as a tool error. A stale decision means the human is asked again.
_Avoid_: verdict (the pipeline's `Allow`, `Block` or `NeedsApproval` for a call)

**Stale decision**:
A decision whose arguments hash doesn't match the request, or that arrived after the request expired. Never executes; the human is asked again.

**Pause**:
A run stopped waiting for humans. One pause carries every open approval request of the run at once.
_Avoid_: interrupt (that is the AG-UI event that announces a pause)

**Approval desk**:
The host's half of approvals, run inside the host's ask step. It stamps a request's expiry when the request is first asked. It settles each answer in this order: a recorded decision wins, an expired request or an answer for other arguments is stale, and an untyped answer leaves the question open under the same approval id. A valid decision is recorded before the run goes on.
_Avoid_: approval store (the desk reads and writes one), approvals extension (that gates the call)

## Tool outcomes

**Unknown outcome**:
A side effect that may or may not have happened. Never retried blindly; reconciled instead.
_Avoid_: timeout (a timeout after sending is one cause of it)

## Models and messages

**Message part**:
One typed piece of a message: text with citations, tool call, tool result, thinking with signature, image or document. The stored transcript is a list of messages made of parts.
_Avoid_: content block (the provider's word), chunk

**Output type**:
The Pydantic model an agent's final answer must match. Without one, the answer is a string.
_Avoid_: response format, schema (when you mean the type)

**Answer retry**:
Another model turn after a final answer failed validation, with the validation error sent back.

**Text nudge**:
A message sent after a reply with text and no tool call, asking the model to call `final_answer`.
_Avoid_: retry (an answer retry follows an invalid answer, a nudge follows no answer)

**Usage**:
The tokens one model call used (input, output, cache read, cache write) and what it cost in US dollars.

**Strict schema mode**:
A provider enforcing a tool's input schema on the model's arguments. `PydanticAIModel(strict=True)` asks for it by default, except for providers or models named in `HARNESS_STRICT_OFF`, where a provider's policy rejects it (ADR 0042). The brain validates answers either way.
_Avoid_: structured outputs (the provider's name for it)

## Versions and replay

**Version stamp**:
What one agent in a run ran on, recorded at run start: agent, prompt hash, model, tool schema hashes, skill versions, state version, each tool's policy and the answer schema hash.
_Avoid_: version (alone), pin (a pin fixes skill reads; a stamp records everything)

**Version change**:
A difference between a run's recorded stamp and the current code when the run continues. A model, tool schema, tool policy or answer schema change stops the run unless the caller accepts it; a prompt change doesn't, because the run keeps its prompt.

**Tool policy**:
What a tool's spec says about running it, beyond its schema: its risk and whether it needs approval. Recorded per tool in the version stamp.
_Avoid_: tool terms, tool config

**Version step**:
The durable step at `<agent path>/version`, right after the pin step, that saves an agent's version stamp and the state its brain started with. Every replay goes on from that saved state.
_Avoid_: start step

**Accepted version change**:
A resume with `accept_new_version=True` that goes on with a changed model or tool schema. The host records the new stamp next to the old one; a state version with no upgrade path is never accepted.

**Recording**:
One model or tool result of a run, stored by thread, run, effect path and attempt, with a hash of its request.
_Avoid_: trace (traces are for watching, recordings are for replay), cassette

**Replay**:
Running a recorded run again from its recordings, with no live model or tool calls.

**First divergence**:
The effect path where a replay with one change first asks for something the recording doesn't hold. The replay stops there.

**Request hash**:
The sha256 of what an effect asked for, in compact, key-sorted UTF-8 JSON: a model call's messages, tools and settings, or a tool call's name and arguments. A replay compares it with the recording's to find the first divergence.
_Avoid_: args hash (that one binds an approval to one call's arguments)

**Run input**:
What a run was started with: its task and cost cap. Hosts hand it to observers that implement `RunInputs`, right after `run_started`; the Recorder keeps it, with the run context, so the run can be replayed.

**Recorded ask**:
How one ask settled in a recorded run, by run scope and approval id: its decision, or the stale error its brain saw. A replay's ask step (`RecordedDesk`) settles the same ask with the same result and asks no human (ADR 0080).

**Live call**:
A call that reaches one of the harness's real model or tool ports. A replay counts them as `live_calls`; a correct replay makes none.

**Live check**:
A test that makes real model calls to a provider: L1 (Claude on Vertex) and L2 (Ollama), marker `live`, run by `just live`. Not part of `just check` or PR CI; it runs on Mi's machine and nightly in CI (ADR 0041, ADR 0058).
_Avoid_: live call (one call to a real port; a live check makes many)

## Run context and credentials

**Run context**:
Who a run acts for and with what: user id, tenant id, budget, credentials handle, permissions (empty until M2) and memory scope (from the building blocks). Saved at run start with the run id; a resume reads it back and never changes it; sub-agents inherit it.
_Avoid_: request context, session (a run context belongs to one run)

**Credentials handle**:
A reference in the run context to a user's or tenant's credentials. Saved with the run; never the secret itself.
_Avoid_: token, key (those are secrets)

**Credential resolver**:
What looks a secret up by credentials handle and name at the moment a tool or MCP connection needs it, inside its durable step. The secret is never stored, recorded, traced or shown to the model.
_Avoid_: vault, broker (S4, M2, is one resolver)

## MCP

**MCP server**:
A server a tool call reaches over the Model Context Protocol (stdio or streamable HTTP), configured by name in `MCPServer` or `mcp.yaml`. An agent names the servers it uses.

**Tool config**:
The agent author's per-tool settings for an MCP tool: risk (`read`, `write`, `irreversible`), `idempotent` and `approval`. A tool without one is a non-idempotent write.
_Avoid_: annotation (that is what the server says about its tool)

**Annotation**:
What an MCP server says about its own tool (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`). `explain()` shows public annotations, and those of servers an inspection context lists. Annotations carry no authority.

**Inspection context**:
A run context an author gives `Harness(inspection=...)` so the build can list the MCP servers that need credentials, for `explain()` and the name checks. Its secrets are resolved like a run's and never kept (ADR 0080).
_Avoid_: run context (no run acts for it)

**Pinned tool list**:
An MCP server's tools and schemas as the run's pin step fetched them at run start. The run sees only these; a tool added mid-run reaches the next run.

## Tracing

**Trace**:
Every span of one run, across its segments, kills and workers. Its id is generated when the run starts and saved with the run, never in brain state.
_Avoid_: trace per segment

**Agent span**:
The `invoke_agent` span of one agent or sub-agent. Its id and start time are saved in the agent's version step; its effects name it as their parent, and it is emitted once, when the agent finishes.
_Avoid_: open span (no span stays open across a pause)

**Raised run**:
A run that ended by raising instead of finishing or pausing (K2): a brain bug, or an error no step turned into a result. Hosts tell observers through `RunErrors.run_raised`; LangGraph only once its saved state holds the error, so a segment that can still be resumed isn't one.
_Avoid_: failed run (a run whose agent ended `failed` finished)

**Effect scope**:
The context an observer sets around one model or tool call (`EffectScopes.effect_scope`). The step enters it after `effect_started` and leaves it however the call ends; every observer's scope nests inside the one before.

**Trace content**:
Prompts, model responses, tool arguments and tool results on a span. Off by default, so spans carry metadata only; on only with `OpenTelemetryObserver(content=True)`, and redacted before export once the observer has a redactor (F6).
_Avoid_: payload, body

## Budgets

**Step budget**:
The most steps a run and its sub-agents may take together.

**Cost cap**:
The most a run and its sub-agents may spend on model calls together, in US dollars (`max_cost_usd`). Checked before each model call.
_Avoid_: spend limit (that is F8's per-period budgets); budget (that is the run context's cap)

**Spend**:
What a run and its sub-agents have paid for model calls so far, summed from their saved results, the charges for lost calls included. A resumed or replayed run counts the same.

**Lost call**:
A model call a kill cut off before its step's result was saved. The provider may have billed it, and the step runs again on resume.
_Avoid_: retry (the kernel never retries a model call; the step re-runs)

**Call mark**:
A durable count per capped model step, bumped just before each of its calls starts. On a re-run, every mark before this one is a lost call, unless the step kept an answer before the kill: it folds that answer, with the charge kept beside it, and calls no more (ADR 0103).

**Lost-call charge**:
What a step's lost calls are charged before it calls again: each at its request's ceiling, else at the basis, or everything left when there is neither. Saved with the step's result.

**Ceiling**:
The most one model request can cost, whatever the model answers: its size and `max_tokens` (or the context window) at the model's prices. A lost call is the same request again, so its ceiling bounds it. The model port gives it when it can.
_Avoid_: estimate (the basis is the estimate; a ceiling is a bound)

**Basis**:
The most one saved model call of an agent has cost, its parent's included when it was delegated: the estimate for one lost call when the model port gives no ceiling.

**Budget**:
The run context's cap for one run, in US dollars (`budget_usd`), set by the caller for the run's user and tenant. The kernel applies it as one more cost cap; the tightest cap wins.

**Cost share**:
What one sub-agent may spend: what its parent had left when the batch started, split evenly among the batch's delegations. Unused share returns to the parent.

## Building blocks

**Building block**:
A feature extension an agent author turns on in an agent file, with no code: sandbox, workspace, compaction, large outputs, memory, guardrails or ask-the-user. Done only when two reference agents use it unchanged (ADR 0068).
_Avoid_: plugin, capability (a capability is Pydantic AI's word for its own extensions)

**Reference agent**:
One of the three agents in `examples/` (coding, recommender, chat) that prove the building blocks. Only markdown agent files, `@tool` functions and data.
_Avoid_: demo, sample agent

**Contained**:
A tool risk level: the tool acts only inside the run's sandbox. It needs no approval, goes through the ledger like a write, and can be replayed into a fresh sandbox.
_Avoid_: sandboxed write, safe (a contained tool still changes the sandbox)

**Run sandbox**:
The one sandbox a run's contained tools use, named from its thread and run ids, deleted when the run finishes or after its time-to-live.
_Avoid_: container (that is Docker's word; E2B's sandboxes aren't containers)

**Sandbox log**:
A run's finished contained commands and the files written into its sandbox (the workspace copy and the file tools' writes), in the order they finished. A resume that finds the run sandbox gone replays them into a fresh one.

**Sandbox rebuild**:
Creating a fresh run sandbox and replaying the sandbox log into it, with no model call repeated.
_Avoid_: replay (that is E2's re-run of a recorded run)

**Reattach stage**:
The sandbox's stage just before the ledger: it attaches to, or rebuilds, the run sandbox for every contained call, so a resume finds the sandbox even when the ledger answers the killed call itself (ADR 0096).

**Sandbox index**:
The harness's record of the run sandboxes it created: each one's name, the backend that holds it, when it expires and whether it is still being built. No backend lists its sandboxes, so the sweep reads this.

**Sandbox sweep**:
Deleting the run sandboxes idle past their time-to-live, from the sandbox index. A Harness sweeps when it starts a run; M2's retention job can too.
_Avoid_: garbage collection, cleanup (a finished run's sandbox is deleted when it finishes, not swept)

**Workspace copy**:
The copy of an agent's workspace folder inside its run sandbox. The agent's file tools change only the copy.

**Apply**:
The one approved step that writes the workspace copy's changes, as a patch, to the real files, through the ledger.
_Avoid_: sync, commit (apply writes once and never pulls changes back)

**Baseline**:
What the workspace copy started as, read from the sandbox log's copy entry and moved by each apply. The patch runs from the baseline to the copy, and an apply fails when a real file no longer holds it (ADR 0104).

**Shown argument**:
An argument an approval request carries that the call itself doesn't, read in the host's ask step, such as `apply_changes`'s patch. The request's hash covers it, so a change before the answer asks again (ADR 0104).

**Trim**:
A pure change to the model view that drops or shortens old content (tool results, repeated file reads, oversized messages). The transcript keeps everything.

**Summary step**:
A saved model call that summarises the run so far for the model view. A replay serves it from the recording, and a resume reuses it.
_Avoid_: compaction (the whole feature: trims and summaries)

**Run file**:
A tool's full output, saved with its run when it is over the agent's limit, keyed by thread, run and effect path. The model sees its head, tail and path.
_Avoid_: artifact (a later shared folder, F2)

**Shortened output**:
What the model sees of a tool output over the limit: its head, a note naming its run file and where the part not shown starts, and its tail. The model reads the rest with `read_output`.
_Avoid_: truncated output (nothing is lost)

**Memory provider**:
What stores and finds an agent's memories behind the `MemoryProvider` port. The built-in one uses Harness's stores, and its reads are pinned per run. An external one (mem0) has its reads recorded instead.

**Memory scope**:
Whose memory a run reads and writes: `user`, `tenant` or `agent`, from the run context. Tenants never mix.

**Redactor**:
A pure function that replaces secrets and personal data in a text with placeholders. It runs on tool results and on trace content.

**Injection check**:
A pure check that flags a tool result that looks like a prompt injection. It warns the model or replaces the result. Untrusted input still can't grant a tool, whatever it says.

**Policy**:
An agent author's function that returns `Allow`, `Block` or `NeedsApproval` for a tool call, in the guardrails stage, before approval.

**Question**:
What a run pauses for: a typed question to a human, answered through `Host.resume` by id. An approval is the yes/no question about one exact call; `ask_user` asks the others.
_Avoid_: interrupt (that is how AG-UI carries a question)

**Decision question**:
A question with two or more options, each with what it gets and gives up, exactly one recommended, and optional high, medium or low scores on named qualities.

**Choice**:
The answer to a question asked with `ask_user`: an option id with an optional note, or free text. Advice for the model, never control.
_Avoid_: decision (that is an approval's answer)

**A2UI**:
An open format for agent-built UI cards. Questions and approvals are also written to the outbox in A2UI form, so any A2UI client can show them.

## Server and operations (M2)

**Run status**:
What the run API lists for a run: `running`, `paused`, `done`, `stopped` or `failed`. Read from the run's last event in the outbox (a pause's interrupts, or the result's status), and `running` while the server's task runs it.
_Avoid_: state (that is LangGraph's saved state), outcome (that is AG-UI's `RUN_FINISHED` field)

**Steer**:
New input sent to a running run that joins after its current step: the batch in flight finishes, then the model sees the message on its next call.
_Avoid_: interrupt (a steer never stops a step half-way)

**Follow-up**:
New input sent to a running run that waits until its current work finishes: when the root agent would end, it gets the follow-up instead and carries on.
_Avoid_: queued message, next run (a follow-up belongs to the same run)

**Inbox**:
The durable table that holds a run's steers and follow-ups until the run reads them at a step boundary. Anyone may write to it; only the execution holding the thread's fence may mark an entry read.

**Lease**:
A worker's short claim on a run in the lease table, renewed every few seconds. A worker that takes over an expired lease gets a higher fencing number (the thread's fence token), so every write the old holder tries fails.
_Avoid_: lock (that is the thread lock, C6), job

**Code version**:
The version string of the code a worker runs, from its deployment's config. A run is stamped with the code version that started it.
_Avoid_: version stamp (that is what one agent ran on, K9)

**Version-tagged worker**:
A worker that claims only runs stamped with its own code version. On deploy, old workers drain their runs, then stop; new runs go to new workers.

**Fork**:
A new run on a new thread that reuses another run's first k steps (the root agent's turns up to k) and runs the rest live, on the current code. The original thread is unchanged.
_Avoid_: branch (that is F13's user-facing word), replay (a replay calls nothing live)

**Retention window**:
How long a tenant's run contents are kept after the run ends; 30 days by default.

**Retention stub**:
What the retention job keeps of a run past its window: its ledger keys, its cost total and its audit lines. The ledger keys keep a retried side effect from running again.

**Audit line**:
One record per server request: who, tenant, route, thread and run, and the outcome. Approvals, forks and secret lookups each write one.

**API key**:
A per-user secret for scripts and CI that acts as its user, in that user's tenant. Only its hash is stored.

**Thread owner**:
The tenant a thread belongs to: the tenant of the caller who created it, or first started a run on it. Set once. Every row a run on the thread writes carries that tenant, and any other tenant gets a 404 for the thread.
_Avoid_: thread user (the owner is a tenant; any user in it may use the thread)

**Secret store**:
What a secret manager is to the credentials broker (S4): something that reads a secret by path. The broker turns a credentials handle and a secret name into the path with its template (`{kind}`, `{id}`, `{name}` from a ref like `user:42`).
_Avoid_: vault, credential store (the run never holds one)

**Tenant token key**:
The secret, resolved for the handle `tenant:<id>`, that encrypts that tenant's MCP OAuth tokens at rest, so one tenant's key can't open another's.

**Idempotency key (start)**:
A key a client sends with "start a run"; a repeat with the same key starts nothing and returns the first run. Not the ledger's idempotency key.

## Data agent and evals (M3)

**Spend limit**:
The most a user or a tenant may spend on model calls in one UTC day or month, across all their runs (F8, ADR 0113). Reaching it pauses the run at its next model call with a question; it never fails the run by itself.
_Avoid_: cost cap (that is per run), budget (that is the run context's per-run cap)

**Spend window**:
One counter a spend limit reads: a scope (user or tenant), its id and a period (this UTC day or month). Each model call's cost is added to every window it falls in, once.

**Allowance**:
Extra spend a person allowed in a window by answering a spend question "allow". Recorded once per question; the next pause comes when it is spent.

**Hard ceiling**:
The spend a window never passes, whatever was allowed: by default twice its limit. Reaching it stops the run with no question.
_Avoid_: ceiling (that is the most one model request can cost)

**Synthetic news site**:
The fictional news site whose daily traffic, clicks, sections, devices, regions and marketing sources `scripts/news_data.py` generates from a seed, for evals and examples (ADR 0111). No company data.

**Planted cause**:
The one known reason for a drop a synthetic dataset was generated with: its kind, the slice it hit, its start date and size. An eval case's right answer.

**GA4 sample slice**:
A small, frozen slice of Google's public GA4 sample (the obfuscated merchandise-store dataset): the data agent's real-data demo.

**Data block**:
The feature that gives an agent the read tools `sql` and `search_metrics` over a folder of data files and metric definitions (agent-file key `data:`, A4).

**Query id**:
A short hash of a `sql` query's normalised text and its data files' content. The same query on the same data has the same id, so a replay cites the same thing.

**Metric definition**:
One metric in the dbt Semantic Layer (MetricFlow) YAML format: its measures, the table they read and how they combine. `search_metrics` returns it with an id (`metric:<name>`) the agent can cite.

**Citation**:
Where a number in an answer came from: `[q:<query_id>]` after the number, for the query's id, the tables it read and when it ran; or `[metric:<name>]` for a definition (F10, ADR 0115).
_Avoid_: source (too loose), provider citation (a model's own citation part, P6)

**Citation check**:
The pure check run on a data agent's final answer: every number must be cited and held by its query's result at the precision shown. Problems go back to the agent; two failed tries fail the run.

**Run record**:
One run's input, answer, citations, every effect with its result, the side effects the ledger committed, the version stamps and usage, redacted (E1). A public contract with a pinned JSON Schema; what scorers and record sinks read.

**Record sink**:
Something that receives each finished run's record and only watches, such as the Braintrust exporter. A failing sink changes nothing.

**Eval case**:
A task, its expected outcome and labels, its tags and its frozen environment, kept as YAML in `evals/<agent>/cases/`.

**Frozen environment**:
What an eval case runs against, the same in every trial: a generator seed and planted cause (checked against a checksum), or a recorded run's tool results, plus pinned skills and memory.

**Held-out case**:
An eval case never used while tuning; about a quarter of an agent's cases, run nightly only.

**Trial**:
One isolated run of one eval case: a fresh thread, stores and data, side-effect tools swapped for fakes. pass@k and pass^k count trials.

**Scorer**:
A grader that reads a run record and the case's expected outcome and returns a score (0–1, pass, reason, grader and judge versions). Code graders, the citation grader and the rubric judge are scorers; Pydantic Evals runs them as its evaluators.

**Cache bust**:
A collapse in a call's prompt-cache reads that its provider's retention window or compaction doesn't explain: the cached prefix changed. Logged and reported to observers; it never changes a run (P8).

## Process

**Spec PR**:
The one pull request per grilling that changes the spec, the test plan and the ADRs. Mi merges it; it is never auto-merged.

**Coordinator**:
The Claude Code bot that starts a worker per unblocked ticket and merges code PRs when every check is green.

**Worker**:
A Claude Code session in poteto mode that implements one ticket in its own Orca workspace.

**Arena**:
Two candidate implementations of one difficult ticket, by Claude Opus and GPT-6.2-Sol, judged by Gemini 4 Neon.
_Avoid_: bake-off (a one-off comparison of libraries)

**Layer rule**:
The order our packages may import each other in: `kernel` ← `contract` ← {`features`, `ports`} ← `runtimes` ← `agents`, each importing only those to its left, with `features` and `ports` never importing each other. `lint-imports` checks it in `just check` (D1).
_Avoid_: invariant 1 (that one is about which third-party libraries a package may import)

**Exit status**:
The exit code `just run` ends with, one per run status: 0 done, 1 failed, 2 paused, 3 stopped, whichever budget ran out; `--json`'s `reason` says which. A usage error exits 64, outside the run statuses (D2, ADR 0067).
