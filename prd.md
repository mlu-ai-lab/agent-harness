# PRD: Agent Harness

**Status:** ready to build · **Date:** 26 Oct 2026, M1a and M1b updates 10 Dec 2026, developer tools 16–17 Dec 2026, building blocks update 17 Dec 2026, M2 update 17 Dec 2026, M3 update 17 Dec 2026 · **Owner:** Mi

**Kernel budget decision (19 Dec 2026).** Mi approved a target of about 2,500 physical Python lines for the kernel after the move-out.

**Security decisions (20 Dec 2026).**

- Production MCP writes require approval unless the deployment explicitly lists the tool as safe (#387).
- A direct host start on an HTTP-owned thread must supply the owning tenant's context or fail before writing (#391).
- The recorder strips known secret patterns and supports offline replay of the stripped copy. Trace content stays disabled until the deployment approves a sensitive-input policy (#386).
- Operators can see retention status and counts. Tenant callers see only a generic success (#390).

**F1 decisions (20 Dec 2026).**

- Build the browser plumbing before M4 and run the harness locally and in CI. (ADR 0202)
- Use standard AG-UI frontend tool declarations and allow each agent to name its client tools. (ADR 0203)
- Pause the existing durable run while the app handles a client tool. (ADR 0204)
- Let any eligible connected app answer and commit the first valid answer. (ADR 0205)
- Continue the run after a configurable client-tool wait, ten minutes by default. (ADR 0206)
- Let UI acts proceed by default with approval available per agent. (ADR 0207)
- Keep the Next.js app in `clients/web` and sign in and forward requests through its thin server layer. (ADR 0208)
- Default to Google sign-in with a configurable provider and a local development API key. (ADR 0209)
- Stream web chat over the existing AG-UI SSE route. (ADR 0210)
- Render A2UI question and approval cards in the browser. (ADR 0211)
- Give the agent snapshot, act and query for supported UI SDK components. (ADR 0212)
- Show run history using the existing authenticated run list. (ADR 0213)
- Check the browser journey in Playwright with a scripted model in PRs and a real model nightly. (ADR 0214)
- Apply Vercel CSP and auth checks to the web app. (ADR 0215)

**M4 decisions (20 Dec 2026).**

- Pause a run while its training job runs. ([ADR 0217](docs/adr/0217-pause-for-training-jobs.md))
- Put training behind a job-runner add-on. ([ADR 0218](docs/adr/0218-job-runner-add-on.md))
- Give training jobs their own campaign budget. ([ADR 0219](docs/adr/0219-separate-job-budget.md))
- Record experiments in a queryable journal. ([ADR 0220](docs/adr/0220-experiment-journal.md))
- Seal the test split inside the dataset add-on. ([ADR 0221](docs/adr/0221-dataset-add-on-and-sealed-test-split.md))
- Approve the planner’s plan before starting the executor. ([ADR 0222](docs/adr/0222-approve-a-plan-before-execution.md))
- Limit experiments to config changes. ([ADR 0223](docs/adr/0223-config-only-experiments.md))
- Handle routine failures from a runbook. ([ADR 0224](docs/adr/0224-executor-runbook.md))
- Give the planner prior results and dataset research notes. ([ADR 0225](docs/adr/0225-planner-inputs.md))
- Run validation, combination and exploitation in order. ([ADR 0226](docs/adr/0226-campaign-phases.md))
- Prove the dataset swap with public data. ([ADR 0227](docs/adr/0227-public-datasets-and-swap.md))
- Put the three experiment settings in Customise. ([ADR 0228](docs/adr/0228-experiment-agent-settings.md))
- Gate PRs with scripted campaigns and add-on contracts. ([ADR 0229](docs/adr/0229-experiment-agent-test-seams.md))
- Give each use case its own milestone and apply the rule of two. ([ADR 0230](docs/adr/0230-one-milestone-per-use-case.md))

**F2 decisions (20 Dec 2026).**

- Open the live web app in a native window on each device. ([ADR 0231](docs/adr/0231-open-the-hosted-web-app-in-native-shells.md))
- Host privately on the owner's Mac mini now and keep deployment pieces swappable for GCP later. ([ADR 0232](docs/adr/0232-keep-deployment-pieces-swappable.md))
- Trust Tailscale sign-in only through Tailscale Serve on loopback and keep Google selectable. ([ADR 0233](docs/adr/0233-select-tailscale-sign-in-at-the-server.md))
- Share one SwiftUI project for the Mac and iPhone targets. ([ADR 0234](docs/adr/0234-share-one-swiftui-project.md))
- Send run notifications through an add-on that keeps a durable send record. ([ADR 0235](docs/adr/0235-send-run-notifications-through-an-add-on.md))
- Sign under the owner's paid Apple developer account and distribute the iPhone app through TestFlight. ([ADR 0236](docs/adr/0236-sign-with-the-owner-account-and-use-testflight.md))
- Keep the Apple clients beside the web app in this repo. ([ADR 0237](docs/adr/0237-keep-apple-clients-in-the-harness-repo.md))

**R1 decisions (20 Dec 2026).**

- Turn on all real-data protections with one setting and reject unapproved destinations. ([ADR 0242](docs/adr/0242-enable-real-data-protections-together.md), [ADR 0243](docs/adr/0243-allow-only-approved-destinations.md))
- Replace personal identifiers with stable codes before the model or a store receives them. ([ADR 0244](docs/adr/0244-mask-personal-data-at-the-edges.md))
- Require every tool and data source to declare its personal fields. ([ADR 0245](docs/adr/0245-require-personal-field-declarations.md))
- Mask undeclared matches and warn in the audit trail. ([ADR 0246](docs/adr/0246-mask-undeclared-personal-data.md))
- Keep full run records for 30 days by default and allow selected masked runs to become eval cases. ([ADR 0247](docs/adr/0247-default-real-data-retention-to-30-days.md))
- Use the deployment's sign-in to assign runner and admin roles. ([ADR 0248](docs/adr/0248-map-runner-and-admin-roles-from-sign-in.md))
- Send coded audit events to a sink the deployment can swap. ([ADR 0249](docs/adr/0249-send-audit-events-through-a-swappable-sink.md))
- Erase one person through every registered store and return a receipt. ([ADR 0250](docs/adr/0250-require-erase-by-code-on-storage-add-ons.md), [ADR 0251](docs/adr/0251-erase-one-person-and-return-a-receipt.md))
- Ship a generic GCP profile while keeping the harness vendor-neutral. ([ADR 0252](docs/adr/0252-ship-a-generic-gcp-profile.md))

**R1 erasure decision (21 Dec 2026).**

- Keep the receipt open when a store accepts deletion but still needs to confirm it. Recheck after 24 hours by default, delete any matching data that remains or reappears, and mark the receipt complete once every store has confirmed. Alert if the recheck cannot verify removal. ([ADR 0267](docs/adr/0267-keep-erasure-receipts-pending-until-verified.md))

**OS-level sandbox decisions (21 Dec 2026).**

- Let each agent opt into the OS-level backend. Run contained commands in a private folder and reattach to it or rebuild it from the sandbox log after a crash. Docker stays the default. ([ADR 0262](docs/adr/0262-add-an-os-level-sandbox-backend.md))
- Start with network access off. Let each agent list the domains it needs and audit blocked connections when auditing is enabled. ([ADR 0263](docs/adr/0263-deny-sandbox-network-access-by-default.md))
- Stop the run with a clear error if the selected sandbox cannot start. Never fall back to another backend. ([ADR 0264](docs/adr/0264-stop-if-the-os-level-sandbox-cannot-start.md))

## 0. How to use this document

- Sections 1–5 explain what we're building and the rules. **Section 4 (invariants) is binding.** If a task seems to need breaking an invariant, stop and ask.
- Section 6 is the component register: every component, how we get it (write / adapt / vendor / depend), its source and its milestone.
- Section 7 gives requirements per component, by register ID. Components marked Later get a short note only; specify them when their milestone is scheduled.
- Section 8 points to the test plan. Section 9 is the build order. Section 11 records decisions already made; don't reopen them without a new ADR.

## 1. Summary

A small, framework-independent Python harness for running AI agents in production. We own the agent loop and the guarantees that matter when things fail; everything else is borrowed behind small interfaces we own (ports).

- **Why:** when something goes wrong, the bug should be in code we wrote and can replay, not inside a fast-moving framework.
- **First agent:** a data/growth investigation agent. It fans a checklist out to sub-agents (decompose a metric, look up experiments, check data quality), joins the results deterministically, and may take approved actions.
- **Later agents:** video agents, a software factory. Same kernel; different brains and extensions.

## 2. Goals and non-goals

**Goals**
1. Keep the framework-independent kernel to about 2,500 lines of readable Python, including its ports and the enforcement of the loop, durable steps, approvals, budgets and control. The owner can write and review the kernel alone. Contracts and optional features plug in through those ports, and the shipped compositions earn trust through conformance, crash-recovery and formal checks.
2. Crash safety: no finished step repeats, no irreversible action happens twice, approvals can't be misused, resumed runs see the same world, and a dead worker's runs are resumed without a human.
3. Portability: the kernel imports no agent framework; engines plug in through adapters.
4. Borrow by default: write only what no one else has.
5. Agents differ in their brains and in which extensions they load, never in the kernel.
6. Every run can be inspected, replayed and evaluated.

**Non-goals:** an eval platform, eval runner or metric library (we build the eval building blocks; Pydantic Evals runs and scores them in CI and a sample goes to Braintrust, ADR 0112; metrics are borrowed), a tracing backend (any OTLP backend), realtime voice, Google ADK and MS Agent Framework adapters (proven in the prototype, parked), a visual graph builder.

## 3. Terms

| Term | Meaning |
|---|---|
| **Effect** | A request from a brain: `CallLLM`, `CallTool`, `AskHuman`, `RunAgent`, `Done`. Data, not action |
| **Effect path** | The ids of the parent effects plus the effect's own id. Ids are positional (`llm:<n>`, `tool:<n>.<i>`, `agent:<n>.<i>`), never the model's call id; the path carries no run id. Identical on every replay and every run of the same scenario |
| **Run id** | Created once, persisted at admission for queued runs ([#234](https://github.com/mlu-ai-lab/agent-harness/issues/234)) or with the first checkpoint for direct starts, read back on resume, never regenerated |
| **Run scope** | Thread id + run id + effect path: the identity of one effect in one run. Idempotency keys and approvals are bound to it |
| **Segment** | One stretch of a run between pauses, counted from 0; one AG-UI run |
| **Pin** | The skill versions, MCP tool lists (M1b) and built-in memory index (building blocks) a run fixed at its start; a new run pins again |
| **Brain** | One agent's pure decision logic: `start`, `decide`, `fold`, plus its prompts, tools and skills |
| **Kernel** | Ring 0. Effects, identity, brain and context types, the loop and batch runner, durable step ordering, approvals, budgets, control and ports. Used by every agent |
| **Contract extension** | Ring 1. A pluggable implementation of a guarantee such as ledger, approval storage, pinning, version policy, model-call accounting or outbox. The host requires each contract that its run needs |
| **Feature extension** | Ring 2. Optional capability per agent (skills, memory, sandbox, guardrails…) |
| **Port** | An interface we own (`ModelPort`, `ToolPort`, `HumanPort`, `Runtime`, `MemoryProvider`, `Observer`, event sink) |
| **Adapter** | Our port implemented over someone else's library or engine |
| **Durable step** | Work whose result the runtime saves; on resume it is reused, not redone. All I/O happens here |
| **Port wrapper** | An extension that does I/O by wrapping a port; runs inside durable steps |
| **Pure hook** | An extension that only decides (policy, reminders, model view); deterministic, no I/O |
| **Model view** | What the model is sent for one call. Built from the transcript, never written back to it |
| **Observer** | A read-only listener the kernel notifies about runs and effects (tracing, eval export). Returns nothing; can't change behaviour |
| **Run record** | One run's input, answer, every effect with its result, the side effects committed, and the version stamp (E1) |
| **Message part** | One typed piece of a `Msg`: text with citations, tool call, tool result, thinking with signature, image or document. Our transcript format (P6) |
| **Version stamp** | What one agent ran on, recorded at run start: agent, prompt hash, model, tool schema hashes, tool policies, answer schema hash, skill versions, state version (K9) |
| **Recording** | Every model and tool result of a run, keyed by thread, run, effect path and attempt, written inside its durable step (E2) |
| **Cost cap** | `max_cost_usd`: the most a run may spend on model calls, shared with its sub-agents like the step budget (K11) |
| **Run context** | Who a run acts for and with what: user, tenant, budget, credentials handle (later permissions and memory scope). Saved at run start, never changed by a resume (K6) |
| **Credentials handle** | A reference to a user's or tenant's credentials, saved in the run context. Never the secret itself; a credential resolver looks the secret up at use (K6) |
| **Fence** | The thread id and fencing token an execution got when it took the thread's lock. Every write checks the token; a stale one raises `StaleFence` (C6) |
| **Contained** | A tool risk level: the tool acts only inside the run's sandbox. Needs no approval, goes through the ledger like a write, and can be replayed into a fresh sandbox (F7) |
| **Question** | What a run pauses for: a typed question to a human. An approval is the yes/no question about one exact tool call; `ask_user` asks the others (F9) |
| **Client tool** | A tool executed by an app. The harness pauses for its result and resumes the same run (F22) |
| **Frontend tool** | The AG-UI declaration of a tool an app offers to execute (F22) |
| **Thin server layer** | The web server that signs users in and forwards requests to the harness with server-held credentials (W1) |
| **Reference agent** | One of the three agents in `examples/` (coding, recommender, chat) that prove the building blocks: markdown agent files and `@tool` functions only (B1–B3) |
| **Steer** | New input that joins a running run after its current step: the batch in flight finishes, then the model sees it (K10) |
| **Follow-up** | New input that waits until a run's current work finishes: the agent gets it instead of ending (K10) |
| **Inbox** | The fenced, durable table that holds a run's steers and follow-ups until the run reads them at a step boundary (K10) |
| **Lease** | A worker's short, renewed claim on a run in the lease table; a worker that takes over an expired lease gets a higher fencing number, so the old holder's writes fail (S7) |
| **Version-tagged worker** | A worker that claims only runs stamped with its own code version; on deploy, old workers drain their runs, then stop (S7) |
| **Fork** | A new run on a new thread that reuses another run's first k steps and runs the rest live, on the current code (S8) |
| **Retention stub** | What the retention job keeps of a run past its window: its ledger keys, cost total and audit lines (S9) |
| **Spend limit** | The most a user or a tenant may spend on model calls in a UTC day or month, across runs. Reaching it pauses the run to ask; the hard ceiling stops it (F8) |
| **Hard ceiling** | The spend a window never passes, whatever was allowed: by default twice its limit (F8) |
| **Planted cause** | The one known reason for a drop that a synthetic eval case's data was generated with; the case's right answer (ADR 0111) |
| **Citation** | Where a number in the data agent's answer came from: a query id, the table it read and when it ran, or a metric id (F10) |
| **Query id** | A short hash of a `sql` query's normalised text and its data files' content: the same query on the same data has the same id (A4) |
| **Held-out case** | An eval case never used while tuning, run nightly only; about a quarter of an agent's cases (E3) |

Full definitions live in `docs/glossary/`, one file per term. `GLOSSARY.md` is the index and contribution guide (#257). We write extensions for our kernel and adapters to other tools. We never write plugins into someone else's framework.

## 4. Invariants (must always hold)

1. `kernel/` and `contract/` import no agent framework (pydantic and the standard library only). Outside `tests/` and `server/`, every other third-party library is imported in exactly one module: its adapter.
2. `decide()` and `fold()` are pure: no I/O, no clock, no randomness.
3. All I/O runs inside durable steps through a port. This includes model calls (also summarising compaction), tools, memory, sandboxes and stores. Pure hooks never do I/O.
4. A batch starts effects in listed order, runs them concurrently, and joins results by effect id in listed order. Siblings finish before a pause. Unknown effects, duplicate ids and a `Done` mixed into a batch raise.
5. Each sub-agent runs in its own durable namespace (with LangGraph: its own `@task`).
6. Every side-effecting tool call goes through the ledger. Idempotency key = sha256 of (thread id, run id, effect path), stable across retries and crash replays. The ledger check runs inside the same durable step as the tool call, never in a hook outside it.
7. An approval authorises one exact call. It is bound to the arguments' hash, scoped to thread + run id + effect path, and recorded before resuming. A mismatched hash is stale, so ask again.
8. The extension pipeline order is fixed by the kernel: allowlist → validate arguments → guardrails → approval → ledger → tool → redact result → events. A human is never asked to approve a call whose arguments are invalid. Port wrappers and `model_view` hooks also run in a fixed, documented stage order, whatever order extensions are registered in.
9. Required guarantees fail closed: an agent with a write or irreversible tool won't start without the ledger; one with an approval-gated tool won't start without approvals.
10. Skill reads and built-in memory reads are pinned to what the run started with. An external memory provider's reads can't be pinned; each is a saved step, recorded for replay (ADR 0074).
11. A tool name the agent wasn't given never reaches the tool layer; it returns `invalid_args`.
12. Tool results, memory, skills from untrusted sources, and MCP annotations are untrusted input. Nothing they say can grant a tool.
13. Retries happen in exactly one layer.
14. UI events are emitted inside durable steps through the outbox, each with a unique key.
15. Message formats stay out of the kernel; only brains and their helpers read messages. The kernel carries messages as opaque JSON.
16. Borrowed code sits behind a port and has a conformance test. Upgrading it never changes the kernel.
17. Kernel changes are deliberate: a new ADR plus a passing crash suite.
18. Observers only watch. They receive typed callbacks with an `EffectContext` (thread id, run id, effect path, attempt number), return nothing, and their failures are swallowed. Nothing eval-related changes what an agent does, except the in-run judge (F12): a feature whose verdict the agent acts on.

## 5. Architecture

```
agents/        brains: prompt files, tools, skills, chosen extensions     (agent layer)
features/      ring 2 · per agent: skills, workspace, memory, compaction,
               guardrails, sandbox, budgets, ask-user, reminders
contract/      ring 1 · ledger, approvals, agent preparation, pinning, permissions, version policy,
               model-call accounting, spend windows, observations, events and messages
kernel/        ring 0 · effects, ids, brain, context, loop, approvals, budget allocation and admission,
               batch runner, durable steps, control, pipeline and ports (about 2,500 lines)
ports/         adapters over borrowed libraries: models, tools, mcp, observers, events, postgres, eval export
runtimes/      plain (core, in-process), langgraph (optional, durable); other engines only via adapters that pass the crash suite
server/        threads/runs API, auth, workers, inspector, triggers, feedback, retention (M2)
clients/web/   browser app and authenticated server layer (F1)
evals/         per agent: eval cases (with frozen environments) and scorers (from M3)
optimize/      offline text optimization (E10, later); never imported by agents
tests/         unit, conformance, crash acceptance, separation
scripts/       helper scripts
vendor.toml    every vendored or adapted file: source repo, upstream path, commit, version, mode
reference/     read-only prototype and spikes; never imported
docs/          test-plan.md, prompts/ (per role), workflow.html (Orca guide), architecture.html (D4), background/, adr/, agents/
docs/glossary/ one file per glossary term, grouped by section (#257)
GLOSSARY.md    glossary index and contribution guide
```

**Layer rule (D1, #145).** A package imports only packages to its left:

```
kernel  <-  contract  <-  {features, ports}  <-  runtimes  <-  agents
```

`features` and `ports` are siblings and never import each other. The rule covers `kernel/`, `contract/`, `features/`, `ports/`, `runtimes/` and `agents/`; `tests/`, `examples/`, `scripts/` and `reference/` are outside it. `lint-imports` (import-linter, its contract in `pyproject.toml`) checks it in `just check` (the `just layers` recipe), so CI fails on any import against the order. It adds to invariant 1, which says which *libraries* a package may import; the layer rule says which of *our* packages. The one edge that broke it, `ports/model.py` and `ports/mcp.py` importing the message types from `agents/messages.py`, went in the same PR that added the check (#145): the types now live in `contract/messages.py`, and `agents/messages.py` re-exports them (ADR 0065, ADR 0066).

**Ways we get code**
- **Write:** our own design and code.
- **Adapt:** copy the logic, rewire it to our ports.
- **Vendor:** copy nearly as-is, with the licence notice and a header naming source and version.
- **Depend:** install the library, pin the version, call it through a port.

**Staying current:** depend for anything that talks to an external service, API or format (model providers, MCP, AG-UI, A2A, Braintrust, metric libraries, OpenTelemetry exporters), so upstream fixes arrive with a version bump. Vendor or adapt only stable logic (validation rules, redaction patterns, metric formulas, compaction strategies), and list every copied file in `vendor.toml`. T5 keeps both current (after M2, ADR 0051); until then the T3 conformance tests gate every bump and GitHub's security alerts report vulnerable dependencies.

**Sources.** Code comes mainly from Pydantic AI and the Pydantic AI Harness. The building blocks borrow Harness pieces only inside thin extensions of ours, never inside Pydantic AI's agent loop (ADR 0069). Designs (not code) come from Deep Agents, LangGraph, Anthropic, OpenAI and Pi.

## 6. Component register

| ID | Component | Layer | How | Source | Milestone |
|---|---|---|---|---|---|
| K1 | Effects with ids and paths | Kernel | Write | — | M0, building blocks (`Question` beside `ApprovalRequest`, #132) |
| K2 | Brain protocol and loop | Kernel | Write | 12-Factor Agents | M0 |
| K3 | Batch runner (fan-out, ordered join) | Kernel | Write | — | M0 |
| K4 | Sub-agents (`RunAgent`) | Kernel | Write | Deep Agents, ADK (design) | M0 |
| K5 | Error kinds and retry layering | Kernel | Write | 12-Factor Agents | M0 |
| K6 | Run context and credential resolver | Kernel | Adapt | Pydantic AI `RunContext` | M1b |
| K7 | Extension pipeline and fail-closed checks | Kernel | Write | Pi, Pydantic AI capabilities (design) | M0, building blocks (the `contained` risk level, #160) |
| K8 | Agent state (versioned, separate from transcript) | Kernel | Write | — | M0 |
| K9 | Version stamp per run | Contract policy, kernel state validation | Write | LangGraph assistants, Temporal versioning (design) | M1a, M2b (old and new code side by side, #56) |
| K10 | Cancellation, timeouts, mid-run input (steer, follow-up) | Kernel | Write | Pi's steer and follow-up queues, LangGraph Agent Server (design) | M2a (#177) |
| K11 | Cost cap per run, shared across sub-agents | Kernel allocation and admission, contract call accounting | Write | step budget (K4); prices from P5 | M1a, M1b (no re-billing after a kill, #83), developer tools (spend on a paused run, #146) |
| C1 | Idempotency ledger | Contract | Write | Stripe-style keys; Harness `StepPersistence` tool-effect ledger (design) | M0 |
| C2 | Approvals and approval store | Contract | Write | Pydantic AI deferred tools (shape) | M0, building blocks (questions in the same pause and store, #132) |
| C3 | Version pinning | Contract | Write | — | M0 |
| C4 | Tool permissions | Contract | Write | Deep Agents permissions (design) | M0, building blocks (`contained`, #160) |
| C5 | Event outbox (AG-UI 1.0) | Contract | Write + depend `ag-ui-protocol` | AG-UI; Pydantic AI AG-UI interrupt mapping (adapt) | M0 |
| C6 | Thread lock and fencing token | Contract | Write | ADR 0012 `flock`; fencing tokens (design) | M0 (`flock`), M1b (Postgres advisory lock and token), M2b (the lease's fencing number, #53) |
| P1 | Model port (fallback, concurrency limits) | Port | Depend | `pydantic_ai.direct`, `FallbackModel`, `ConcurrencyLimitedModel` | M1a (Claude via Vertex), M1b (Ollama; Gemini, Claude and GPT on API keys) |
| P2 | Tool schemas from Python functions | Port | Depend | `pydantic_ai.Tool` | M1a |
| P3 | MCP client | Port | Depend | `mcp` SDK | M1b |
| P4 | Observers and tracing | Kernel callback boundary, contract dispatch, port adapter | Write protocol + depend OpenTelemetry | OpenTelemetry GenAI spans over OTLP/HTTP (Langfuse Cloud in development; self-hosted Langfuse once real user data flows, ADR 0090); model spans from Pydantic AI instrumentation | M0 (protocol, test observer), M1b (OpenTelemetry), building blocks (content redacted, #165) |
| P5 | Prices | Port | Depend | `genai-prices` | M1a |
| P6 | Message types (typed parts) | Agent layer | Write; Pydantic AI messages only inside P1's adapter | Pydantic AI message parts (shape) | M1a |
| P7 | Embeddings | Port | Depend | Pydantic AI embeddings (a local sentence-transformers model in tests) | M3 (#220) |
| P8 | Prompt caching and cache stability | Port | Depend settings, adapt checks | Pydantic AI `cache` setting; Harness `warn_on_cache_busts` | M3 (#222) |
| P9 | Model choice per step, per-model profiles, thinking settings | Port | Adapt | Pydantic AI `SelectModel`, `ResolveModelId`, `Thinking` | Later |
| R1 | LangGraph runtime adapter | Runtime | Write over depend | `langgraph` functional API + Postgres checkpointer | M0 (SQLite), M1b (Postgres) |
| R2 | Plain runtime | Runtime | Write | — | M0 |
| R3 | LangSmith Deployment | Runtime | Configure R1 | LangSmith platform | Later |
| A1 | Tool-loop brain helper | Agent layer | Write | prototype `toolloop.py` | M0 |
| A2 | Prompts as versioned files | Agent layer | Write | 12-Factor Agents | M0 (format), per agent |
| A3 | Structured output (final-answer tool) | Agent layer | Write | 12-Factor Agents | M1a |
| A4 | Data tools: a read-only `sql` tool and metric-definition search | Feature (the data block) | Write + depend DuckDB | DuckDB; dbt Semantic Layer (MetricFlow) YAML format | M3 (#219, #221) |
| A5 | Connectors (PostHog, Slack, Notion, GitHub, web search) | Agent layer | Depend, per agent | MCP servers or Harness connectors | Later |
| A6 | Remote sub-agents over A2A (client) | Agent layer | Write adapter + depend `a2a-sdk` | A2A protocol | Later |
| B1 | Coding reference agent (`examples/coding/`) | Agent layer | Write | — | Building blocks (#157) |
| B2 | Recommender and data reference agent on synthetic data (`examples/recommender/`) | Agent layer | Write | — | Building blocks (#158) |
| B3 | Chat assistant reference agent (`examples/chat/`) | Agent layer | Write | — | Building blocks (#159) |
| B4 | Data agent v1 on synthetic news-site data and the GA4 sample (`examples/data_agent/`) | Agent layer | Write | prototype investigator (design) | M3 (#228) |
| F1 | Skills | Feature | Adapt + vendor validation rules | Agent Skills format; Deep Agents loader | M0 |
| F2 | Workspace (a copy in the sandbox, applied as an approved patch) | Feature | Depend | Harness `FileSystem` and its path patterns | Building blocks (#161) |
| F3 | Memory | Feature | Write port + depend stores and mem0 | Harness `SqliteMemoryStore`, `PostgresMemoryStore`; `mem0ai` | Building blocks (#164) |
| F4 | Compaction and model view | Feature | Depend trims, vendor summary prompt | Harness `ClearToolResults`, `DeduplicateFileReads`, `ClampOversizedMessages`, `CompactOnRequest`; Pi (MIT) and Codex (Apache-2.0) summary prompts | Building blocks (#162) |
| F5 | Large tool outputs to files | Feature | Depend | Harness `ToolOutputLimits` | Building blocks (#163) |
| F6 | Guardrails and redaction | Feature | Depend detectors, adapt policy | Harness `guardrails.detectors`, `PromptInjectionDefender` | Building blocks (#165) |
| F7 | Code sandbox | Feature | Depend | Harness `DockerContainerBackend`, `E2BSandboxBackend`, Anthropic sandbox-runtime | Building blocks (#160), OS-level sandbox (#469–#471) |
| F8 | Spend limits | Feature policy, contract admission and accounting through the durable question mechanism | Depend stores, write policy | Harness `spend_limits` stores, `genai-prices` | M1b (the run context's budget, enforced by K11), M3 (per user and tenant, per day and month, #223) |
| F9 | Ask the user | Feature | Adapt + depend `a2ui-agent-sdk` | Harness `ask_user` types; A2UI | Building blocks (#132) |
| F10 | Citations, checked strictly | Feature | Write | Pydantic AI citation parts (shape) | M3 (#224) |
| F11 | System reminders | Feature | Adapt | Harness SystemReminders | Later |
| F12 | Trajectory judge and advisor (in-run) | Feature | Adapt | Harness | Later |
| F13 | Session branching for users | Feature | Adapt (on S8 fork) | Harness `StepPersistence` (`continue_run`, `fork_run`) | Later |
| F14 | Tool search | Feature | Adapt | Harness / provider tool search | Later |
| F15 | Result caching | Feature | Write | LangGraph node cache (design) | Later |
| F16 | Planning (task list) | Feature | Adapt | Harness `Planning`; Deep Agents to-dos (design) | Later |
| F17 | Approval reviewer (model approves low-risk calls) | Feature | Adapt | Harness `ApprovalReviewer` | Later |
| F18 | Repair malformed tool arguments | Feature | Vendor | Harness `repair_tool_arguments` | Later |
| F19 | File understanding (describe files a model can't read) | Feature | Adapt | Pydantic AI `FileUnderstanding` | Later |
| F20 | Background tools | Feature | Adapt (needs a durable design) | Harness `BackgroundTools` | Later |
| F21 | Tool name prefixes for MCP servers | Feature | Adapt | Pydantic AI `PrefixTools` | Later |
| F22 | Client tools | Feature and server | Write + depend | AG-UI frontend tools through the existing adapter | F1 ([#412](https://github.com/mlu-ai-lab/agent-harness/issues/412)) |
| S1 | Threads and runs API, SSE events from the outbox | Server | Adapt + depend FastAPI | Pydantic AI FastAPI example; LangGraph Agent Server resource names (design) | M2a (#175) |
| S2 | Interrupt and resume | Server | Write + depend | AG-UI `Interrupt`, `ResumeEntry`; Pydantic AI AG-UI adapter (adapt) | M2a (#175) |
| S3 | Auth (company OIDC, per-user API keys), tenancy, run history, audit | Server | Write + depend | Authlib or PyJWT (token verification) | M2a (#176) |
| S4 | Credentials broker | Server | Write + depend | Google Secret Manager, AWS Secrets Manager, Doppler; `mcp` SDK OAuth | M2a (#103) |
| S5 | Triggers (an idempotent start route, webhooks; schedules from outside) | Server | Depend | `standardwebhooks`; Cloud Scheduler, CronJob or GitHub Actions call the route | M2b (#181) |
| S6 | A2A server (expose our agents) | Server | Write adapter + depend `a2a-sdk` | A2A protocol | Later |
| S7 | Run workers and automatic recovery: a lease table with fencing takeover, version-tagged workers | Server | Write | Postgres `FOR UPDATE SKIP LOCKED`; Temporal worker versioning (design) | M2b (#53, #56) |
| S8 | Run inspector and fork from step k (operator time travel) | Server | Write | LangGraph time travel (wrapped); E2 replay | M2b (#51) |
| S9 | Data retention (a stub per run) and encryption at rest | Server | Write | database encryption at rest | M2b (#128) |
| T0 | Acceptance tests first, per milestone (strict-xfail) | Tests | Write (by Codex) | `docs/test-plan.md`; prototype tests | first in every milestone |
| T1 | Test kit (scripted and function models, fakes) | Tests | Write + depend | Pydantic AI `FunctionModel`; prototype `ScriptedModel` | M0 |
| T2 | Crash acceptance suite | Tests | Write | prototype scenarios | M0 |
| T3 | Conformance tests | Tests | Write | — | M1a (model port, tool schemas, messages), M1b (stores on both backends, MCP client, OpenTelemetry exporter) |
| T4 | Separation tests | Tests | Write | prototype | M0 |
| T5 | Upstream tracking | Tests | Write + depend | Renovate | After M2 (ADR 0051) |
| D1 | Layer rule: the import order between our packages, checked in CI | Developer tools | Depend | `import-linter`; Pi's separate packages (design) | Developer tools (#145) |
| D2 | Run an agent from the shell (`just run`, JSON output) | Developer tools | Write | Pi's print and JSON modes (design) | Developer tools (#146) |
| D3 | Resume a paused run from the shell (`just resume`) | Developer tools | Write | — | M2a (#147) |
| D4 | Architecture page: layer diagram and reading order | Developer tools | Write | Pi's architecture and learning-path page (design); archify skill | Developer tools (#148) |
| E1 | Run record, exported through an observer | Evals | Write + adapter | Braintrust (export target, sampled) | M3 (#225) |
| E2 | Record and replay | Evals | Write (extends T1) | prototype `ScriptedModel` | M1a (record, replay, one change), M2b (from step k, as S8's fork, #51), M3 (promote a recorded public or synthetic run to a case, in E3, #227) |
| E3 | Trial runner and case format | Evals | Depend runner + write case format | Pydantic Evals; Anthropic eval guidance (design) | M3 (#227) |
| E4 | Feedback capture | Server | Write + depend | Langfuse scores (one adapter) | M2a (#178) |
| E5 | `Scorer` port, code graders, rubric judge | Evals | Write | Pydantic Evals evaluator shape; DeepEval, `autoevals` metric definitions (design) | M3 (#226) |
| E6 | Metric adapters | Evals | Depend (optional extras) | `autoevals` first; Ragas, DeepEval, DeepTeam when needed | Later |
| E7 | Simulated humans (users and approvers) | Evals | Write over `HumanPort` | DeepEval conversation simulator (design) | Later |
| E8 | Online sampling of production runs | Evals | Write (observer) | — | Later |
| E9 | Version routing for A/B in production | Server | Write | — | Later |
| E10 | Text optimization (prompts, tool descriptions, skills, rubrics) | Evals | Depend (optional extra) | standalone `gepa` | Later |
| W1 | Web app and authenticated thin server layer | Client | Write + depend | Next.js, Google OpenID Connect | F1 ([#410](https://github.com/mlu-ai-lab/agent-harness/issues/410)) |
| W2 | Streaming web chat | Client | Write + depend | AG-UI over existing SSE | F1 ([#410](https://github.com/mlu-ai-lab/agent-harness/issues/410)) |
| W3 | Question and approval cards | Client | Write + depend | A2UI renderer | F1 ([#411](https://github.com/mlu-ai-lab/agent-harness/issues/411)) |
| W4 | Snapshot, act and query | Client | Write + depend | Vercel UI SDK | F1 ([#412](https://github.com/mlu-ai-lab/agent-harness/issues/412)) |
| W5 | Run history view | Client | Write | S1 run list and S3 tenancy | F1 ([#413](https://github.com/mlu-ai-lab/agent-harness/issues/413)) |
| W6 | Web app CSP and auth checks | Client | Write | Vercel client-side-security and auth checks | F1 ([#414](https://github.com/mlu-ai-lab/agent-harness/issues/414)) |
| W7 | Browser journey in PR CI and nightly | Tests | Write + depend | Playwright | F1 ([#414](https://github.com/mlu-ai-lab/agent-harness/issues/414)) |
| — | Realtime voice, ADK/MAF adapters, DBOS/Temporal/Restate/AWS Lambda durable-functions adapters, external memory adapters other than mem0, code mode, dynamic workflow, conversation search, ACP | — | Park | — | — |

## 7. Requirements

### Kernel move-out interface and compatibility

The milestone interfaces below record the interfaces introduced at those milestones. This section governs their transition as #315–#322 land. Section 4 and the existing behavioral requirements apply throughout.

| Surface | Placement and contract | Issue |
|---|---|---|
| Effect observation | Keep typed effect callbacks and `EffectContext` in the kernel. Move rich observer callbacks, isolated fan-out and metadata to `contract/observer.py`, wired by the hosts. | #316 |
| UI facts and saved model outcomes | Move C5 projection and keys to `contract/events.py`. Emit at the existing durable boundaries. Give model outcome persistence its own host capability, so fresh durable runs save and reuse the answer and charges even without a sink. Preserve the old task layout for existing runs. | #317 |
| Per-run cost cap | The kernel allocates each child's budget, checks admission before dispatch and settles usage in order. A capped durable live run requires the physical model accounting contract, including fenced attempt marks and lost charges. | #318 |
| Spend windows | `contract/spend.py` owns the F8 durable workflow and shared types. `features/spend.py` supplies the configured policy. Keep the same typed pause, saved allowance and fail-closed live resume. | #319 |
| Version policy | Move stamp schemas, saved start envelopes and resume comparison to `contract/version.py`. Hosts save the stamp and validated start state after pinning and check in-flight compatibility before dispatch. Kernel state validation and upgrades still apply. | #320 |
| Agent preparation and batching | Move preparation and catalogue/registry assembly out to the contract and host. The kernel retains core entry points, fail-closed tool and delegate admission and its fixed runner, including listed-order registration and join and the sibling barrier before an ask. Hosts implement engine-specific task registration. | #321 |

Standard Harness keeps recording and version policy enabled and uses the outbox with its existing UI configuration. The server stream requires the outbox. Tracing, external record sinks and spend windows stay opt-in. An embedded host may omit optional observers and UI output. Raw ephemeral execution can omit recording and version records. Live resume requires the configured durability, version, and accounting capabilities, including the spend guard for a run started with one.

Keep saved task order, paths, payloads and replay interpretable across the transition. Route incompatible in-flight layouts to workers that can read them. Capture pre-change compatibility fixtures in #315 and verify shipped profiles and the final budget in #322.

Mi approves mechanical import-path updates in protected tests for symbols relocated by this series. Assertions, scenarios, markers and test coverage stay identical. Preserve kernel-owned observer types and core entry points. See [the protected test rule](docs/test-plan.md#1-principles).

### Public interface (M0)
Fixed in the M0 grilling; T0 stubs exactly this. Changing a module path or signature is a spec change.

```
kernel/            pydantic + stdlib only
  effects.py   JsonValue · ToolSpec · ToolCall · CallLLM · CallTool · AskHuman · RunAgent · Done · Effect
               EffectResult · ErrorKind · ToolFailure · ModelFailure · AgentResult · SideEffect · ApprovalRequest · Decision
  ids.py       RunScope · llm_id · tool_id · agent_id · ask_id · child_path
  ports.py     ModelRequest · ModelResult · ModelPort · ToolContext · ToolPort · HumanPort · ArgsValidator · EventSink
               Runtime · Host · RunStatus (Finished | Paused)
  brain.py     Brain[S] · Pins · SkillPin
  pipeline.py  Extension · Stage · CheckContext · Allow · Block · NeedsApproval · compose()
  batch.py     run_batch · BrainError · UnknownEffect · DuplicateEffectId · DoneInBatch · StateNotSerialisable
  agent.py     make_agent · Agent · Registry · build_registry · FailClosed · DelegationError
  observer.py  Observer · EffectContext · RunInfo
contract/          pydantic + stdlib only (sqlite3 is stdlib)
  approvals.py args_hash · review · ApprovalStore · ApprovalsExtension
  ledger.py    LedgerStore · LedgerEntry · LedgerExtension
  pinning.py   Pinner · PinStore
  permissions.py PermissionsExtension
  outbox.py    Outbox (keys, sequence, dedupe; stores serialised AG-UI JSON, never imports ag_ui) · OutboxStore
  attempts.py  AttemptStore
  sqlite.py    SQLite implementations of every store above (WAL mode, busy timeout)
features/skills.py    parse_skill_md · validate · SkillError · SkillSource · SkillLibrary · SkillsExtension   (the one yaml module)
ports/agui.py         AgUiSink(EventSink) · to_interrupt · decision_from_resume                                (the one ag_ui module)
ports/jsonschema.py   JsonSchemaValidator(ArgsValidator)                                                       (the one jsonschema module)
ports/recording_observer.py  RecordingObserver
runtimes/plain.py     PlainHost(Host)
runtimes/langgraph.py LangGraphHost(Host)                                                                       (the one langgraph module)
agents/toolloop.py    Msg · ToolLoopBrain · delegate_spec · FINAL_ANSWER
agents/prompts.py     Prompts · load_prompts
```

```python
# kernel/effects.py
class ToolSpec(BaseModel):
    name: str; description: str; input_schema: dict[str, JsonValue]
    risk: Literal["read", "write", "irreversible"] = "read"
    requires_approval: bool = False; idempotent: bool = False      # safe default: not idempotent
    timeout_s: float | None = None; max_attempts: int = 1; approval_ttl_s: int = 3600
class CallTool(BaseModel):  kind: Literal["tool"]; effect_id: str; call: ToolCall   # ToolCall(id = model's id, kept as data; name; args)
class Done(BaseModel):      kind: Literal["done"]; answer: JsonValue
class AgentResult(BaseModel):
    status: Literal["done", "stopped", "failed"]; answer: JsonValue; steps: int
    error: str | None; side_effects: list[SideEffect]              # SideEffect(path, tool, status: "done" | "unknown_outcome")

# kernel/brain.py
class Brain(Protocol[S]):
    name: str; State: type[S]; tools: Sequence[ToolSpec]; skills: Sequence[str]; delegates: Mapping[str, str]
    upgrades: Mapping[int, Callable[[dict], dict]]                 # v -> v+1, applied in order
    def start(self, task: str, pins: Pins) -> S: ...
    def decide(self, state: S) -> list[Effect]: ...
    def fold(self, state: S, effects: list[Effect], results: list[EffectResult]) -> S: ...

# kernel/pipeline.py
class Extension(Protocol):                                         # every member optional
    stage: Stage; provides: frozenset[str]                         # e.g. {"ledger"}, {"approvals"}
    def wrap_tools(self, tools: ToolPort) -> ToolPort: ...
    def wrap_model(self, model: ModelPort) -> ModelPort: ...
    def model_view(self, messages: list[JsonValue]) -> list[JsonValue]: ...
    def check(self, call: CallTool, ctx: CheckContext) -> Allow | Block | NeedsApproval: ...
    # CheckContext: tool spec, agent name, effect path, per-tool call counts this run; never brain state

# kernel/agent.py
def make_agent(brain: Brain, *, max_steps: int = 50, extensions: Sequence[Extension] = ()) -> Agent   # raises FailClosed
def build_registry(agents: Sequence[Agent], *, run_step_budget: int = 500) -> Registry                 # raises DelegationError
async def run_batch(effects: Sequence[Effect], rt: Runtime) -> list[EffectResult]                     # kernel/batch.py

# kernel/ports.py
class ModelPort(Protocol):  async def complete(self, request: ModelRequest) -> ModelResult: ...      # raises ModelFailure
class ToolPort(Protocol):   async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue: ...  # ctx: scope, idempotency_key, attempt, spec
class HumanPort(Protocol):  async def ask(self, requests: list[ApprovalRequest]) -> dict[str, Decision]: ...
class ArgsValidator(Protocol): def validate(self, schema: dict[str, JsonValue], args: dict[str, JsonValue]) -> list[str]: ...  # pure; errors
class Host(Protocol):
    async def start(self, thread_id: str, agent: str, task: str) -> RunStatus: ...                # raises if the thread has a paused run
    async def resume(self, thread_id: str, answers: Mapping[str, Decision]) -> RunStatus: ...      # keyed by approval id
RunStatus = Finished(run_id, result: AgentResult) | Paused(run_id, segment, requests: list[ApprovalRequest])
# Developer tools (#146, ADR 0065): Paused gains usage: Usage, what the run spent up to the pause (D2)

# kernel/observer.py   all return None; errors swallowed by the kernel
class Observer(Protocol):
    def run_started(self, run: RunInfo) -> None: ...
    def effect_started(self, ctx: EffectContext, effect: Effect) -> None: ...
    def effect_finished(self, ctx: EffectContext, effect: Effect, result: EffectResult, usage: Mapping[str, int]) -> None: ...
    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None: ...
    def human_requested(self, ctx: EffectContext, request: ApprovalRequest) -> None: ...
    def human_resolved(self, ctx: EffectContext, request: ApprovalRequest, decision: Decision) -> None: ...
```

- **Stores.** Each store (ledger, approvals, pins, outbox, attempts) is a protocol in `contract/`. M0 implementations are in `contract/sqlite.py`: one SQLite file shared by all stores, every connection opened with WAL mode and a busy timeout. M1b Postgres implementations go in `ports/postgres.py`, in the same database as the checkpoints (ADR 0046).
- **Host.** `start` raises if the thread already has a paused run (resume it, or cancel it with `Host.cancel`, K10, M2a). `resume` applies answers by approval id; unanswered requests are asked again in the next pause.


### Public interface (M1a)
Fixed in the M1a grilling (10 Dec 2026); T0 stubs exactly this, on top of the M0 interface. Changing a module path or signature is a spec change. Everything not listed keeps its M0 signature.

```
contract/messages.py  Msg · Part · TextPart · Citation · ToolCallPart · ToolResultPart · ThinkingPart · ImagePart · DocumentPart
                      (their home since #145, ADR 0066: below ports/, so the adapters can import them; code in our packages imports this)
agents/messages.py    the public import path: re-exports exactly those names (__all__); tests, examples and users import from here
ports/model.py        PydanticAIModel(ModelPort) · tool_schema · tool_args        (the one pydantic_ai module and the one anthropic module)
ports/prices.py       price                                                       (the one genai_prices module)
agents/tools.py       @tool, unchanged; its schema comes from ports.model.tool_schema and its argument check from ports.model.tool_args
agents/toolloop.py    ToolLoopBrain gains output, answer_retries, text_nudges
agents/agentfile.py   Frontmatter gains output, answer_retries, text_nudges, max_cost_usd
kernel/ports.py       Usage · ModelResult.usage: Usage · ModelResult.model · Host.start(max_cost_usd) · Host.resume(accept_new_version)
kernel/effects.py     Done.error · AgentResult.usage
kernel/version.py     VersionStamp · ToolPolicy · VersionChanged · stamp · compare
kernel/agent.py       make_agent(max_cost_usd)
kernel/observer.py    effect_finished(..., usage: Usage) · RunInputs
contract/recording.py Recording · RecordingStore                                   (SQLite implementation in contract/sqlite.py)
ports/replay.py       Recorder(Observer) · ReplayModel(ModelPort) · ReplayTools(ToolPort) · ReplayReport
agents/harness.py     Harness.run(max_cost_usd) · Harness.resume(accept_new_version) · Harness.replay
tests/live/           L1, marker live
```

```python
# 1. contract/messages.py, re-exported by agents/messages.py: our transcript (P6). Every part has a `type` literal; Part is the union discriminated on it.
class Citation(BaseModel):     source_id: str; quote: str | None = None; start: int | None = None; end: int | None = None
class TextPart(BaseModel):     type: Literal["text"]; text: str; citations: list[Citation] = []
class ToolCallPart(BaseModel): type: Literal["tool_call"]; id: str; name: str; args: dict[str, JsonValue]
class ToolResultPart(BaseModel):
    type: Literal["tool_result"]; call_id: str; parts: list[TextPart | ImagePart | DocumentPart]; is_error: bool = False
class ThinkingPart(BaseModel): type: Literal["thinking"]; text: str; signature: str | None = None; provider: str | None = None
class ImagePart(BaseModel):    type: Literal["image"]; media_type: str; data: str | None = None; url: str | None = None      # data: base64; exactly one of data, url
class DocumentPart(BaseModel): type: Literal["document"]; media_type: str; data: str | None = None; url: str | None = None; title: str | None = None
class Msg(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]; parts: list[Part]; provider_raw: JsonValue = None
# ToolLoopState goes to v2: messages in parts, plus `prompt` (K9). Its upgrade turns a v1 Msg (content, tool_calls, tool_call_id) into parts.

# 2. ports/model.py: the one module that imports pydantic_ai (and anthropic, for the Vertex client)
class PydanticAIModel(ModelPort):
    def __init__(self, model: str | Model, *, fallback: Sequence[str | Model] = (), max_concurrency: int | None = None, strict: bool = True): ...
    # model e.g. "anthropic-vertex:claude-sonnet-5-5"; CallLLM.settings["model"], when set, picks the model per call.
    # A Pydantic AI Model instance stands in for a name (tests use a FunctionModel) and is named by its model_name (ADR 0036).
    # Converts Msg <-> Pydantic AI messages inside; nothing else sees Pydantic AI types.
def tool_schema(fn: Callable[..., Any], *, name: str, description: str) -> dict[str, JsonValue]   # pydantic_ai.Tool(fn).tool_def's parameters schema
def tool_args(fn: Callable[..., Any], *, name: str) -> Callable[[Mapping[str, JsonValue]], dict[str, Any]]   # checks a call's arguments against that schema; @tool's check (ADR 0034)

# kernel/ports.py
class Usage(BaseModel):
    input: int = 0; output: int = 0; cache_read: int = 0; cache_write: int = 0
    cost_usd: Decimal | None = None                                # None: no price for this model
    def __add__(self, other: Usage) -> Usage: ...
class ModelResult(BaseModel):                                      # M0 fields kept; these two change or are new
    usage: Usage = Usage(); model: str | None = None               # model: the one that answered (may be a fallback)

# 3. ports/prices.py
def price(model: str, usage: Usage) -> Decimal | None              # over genai-prices; None for an unknown model

# 4. agents/tools.py: @tool keeps its ADR 0018 signature; FunctionTool.input_schema = tool_schema(fn, ...); FunctionTool.invoke checks arguments with tool_args(fn, name=...)

# 5. agents/toolloop.py: structured answers (A3)
class ToolLoopBrain(Brain[ToolLoopState]):
    def __init__(self, name, prompt, tools, *, skills=(), delegates=None, settings=None, description="",
                 output: type[BaseModel] | None = None, answer_retries: int = 2, text_nudges: int = 1): ...
# output None: final_answer takes {answer: string}, as in M0. Markdown keys: `output: module:Class`, `answer_retries`, `text_nudges`.

# kernel/effects.py
class Done(BaseModel):        kind: Literal["done"]; answer: JsonValue; error: str | None = None   # error set: the run ends failed
class AgentResult(BaseModel): ...; usage: Usage = Usage()           # this run's model usage, sub-agents included

# 6. kernel/version.py (K9)
class VersionStamp(BaseModel):
    agent: str; prompt_hash: str; model: str | None
    tool_schemas: dict[str, str]                                   # tool name -> sha256 of its canonical input schema
    skills: dict[str, str]                                         # skill name -> pinned version (C3)
    state_version: int
    tool_policies: dict[str, ToolPolicy] | None = None             # tool name -> its policy; None in a stamp saved before ADR 0043
    answer_schema: str | None = None                               # sha256 of final_answer's input schema; "" without one; None before ADR 0043
class ToolPolicy(BaseModel):  risk: Literal["read", "write", "irreversible"]; requires_approval: bool
class VersionChanged(Exception):  diff: dict[str, tuple[JsonValue, JsonValue]]   # field -> (recorded, current)
def stamp(agent: Agent, pins: Pins) -> VersionStamp                # prompt_hash, model and answer_schema from the brain's optional attributes of those names ("", None and "" without them)
# ToolLoopBrain gains all three: prompt_hash is the A2 hash its loader passes (sha256 of the prompt text otherwise); model is settings["model"]; answer_schema hashes its final_answer spec.
def compare(recorded: VersionStamp, current: VersionStamp) -> dict[str, tuple[JsonValue, JsonValue]]
# kernel/ports.py
class Host(Protocol):
    async def start(self, thread_id: str, agent: str, task: str, *, max_cost_usd: float | None = None) -> RunStatus: ...
    async def resume(self, thread_id: str, answers: Mapping[str, Decision], *, accept_new_version: bool = False) -> RunStatus: ...

# 7. contract/recording.py and ports/replay.py (E2)
class Recording(BaseModel):
    thread_id: str; run_id: str; path: tuple[str, ...]; attempt: int
    kind: Literal["model", "tool"]; request_hash: str; result: JsonValue
class RecordingStore(Protocol):
    def put(self, recording: Recording) -> None: ...               # idempotent per (thread, run, path, attempt)
    def run(self, run_id: str) -> list[Recording]: ...
class Recorder(Observer): ...                                      # writes a Recording from effect_finished, inside the durable step
class ReplayModel(ModelPort): ...                                  # serves a run's model recordings; never calls out
class ReplayTools(ToolPort): ...                                   # serves a run's tool recordings; never calls out
# kernel/observer.py: optional beside Observer (ADR 0044)
class RunInputs(Protocol):
    def run_input(self, run: RunInfo, task: str, max_cost_usd: float | None) -> None: ...   # hosts call it right after run_started, on every segment
class ReplayReport(BaseModel):
    result: AgentResult | None                                     # None when the replay stopped at a divergence
    first_divergence: tuple[str, ...] | None; live_calls: int

# agents/harness.py
async def run(self, agent: str, task: str, *, thread: str | None = None, max_cost_usd: float | None = None) -> RunStatus
async def resume(self, run: Paused | str, answers: Mapping[str, Decision], *, accept_new_version: bool = False) -> RunStatus
async def replay(self, run_id: str, *, change: Sequence[AgentSource] = ()) -> ReplayReport
# change: agents that replace the recorded ones by name (a changed prompt file, model or skill list), as in from_dir(agents=...)
# A by-name extension with a port wrapper (wrap_tools, wrap_model) replays with only its check and model_view; its wrappers and provides are dropped (ADR 0044).
# Harness records every run by default: a Recorder over the RecordingStore in <home>/harness.sqlite.

# 8. kernel/agent.py (K11)
def make_agent(brain: Brain, *, max_steps: int = 50, max_cost_usd: float | None = None, extensions: Sequence[Extension] = ()) -> Agent
# Markdown key `max_cost_usd`. The tighter of the agent's cap and the run's cap applies. A capped agent makes one model call per batch (ADR 0045).

# 9. tests/live/: marker live; L1 runs Claude via Vertex: text, a tool call, usage with cost, a thinking round trip.
```

- **Why `tool_schema` sits in `ports/model.py`.** Invariant 1 and G2 allow `pydantic_ai` in exactly one module. `@tool` in `agents/tools.py` gets its schema from `pydantic_ai.Tool` through that module, so `agents/tools.py` imports no framework (ADR 0023).
- **Why `max_cost_usd` is on `make_agent`, not on `ToolLoopBrain`.** The kernel enforces the cap, as it does `max_steps`, so any brain gets it (ADR 0027).

### Public interface (M1b)
Fixed in the M1b grilling (10 Dec 2026), then brought in line with what the M1b tickets built (16 Dec 2026, ADRs 0055–0062); T0 stubs the grilling's names, on top of the M0 and M1a interfaces. Changing a module path or signature is a spec change. Everything not listed keeps its M1a signature.

```
ports/postgres.py     PostgresLedgerStore · PostgresApprovalStore · PostgresPinStore · PostgresAttemptStore · PostgresOutboxStore
                      PostgresRecordingStore · PostgresStampLog · PostgresSegmentStore · PostgresAnswerStore · PostgresCallMarks
                      PostgresThreadLock · fenced_transaction · one_at_a_time                (the one psycopg module)
contract/fence.py     Fence · ThreadLock · ThreadBusy (moves from runtimes/langgraph.py) · StaleFence · fenced · in_force
contract/runs.py      StampLog (moves from runtimes/wiring.py) · SegmentStore · AnswerStore · Answer · typed · CallMarks
                                                                                  (the LangGraph host's own tables)
contract/sqlite.py    gains SQLiteThreadLock, SQLiteStampLog, SQLiteSegmentStore, SQLiteAnswerStore (moved out of runtimes/langgraph.py),
                      SQLiteCallMarks, fenced_transaction
contract/pinning.py   MCPToolCatalogue · Pinner(mcp) · Pinner.capture
contract/permissions.py PermissionsExtension(servers)
runtimes/langgraph.py LangGraphHost(database: Path | str, credentials), no SQL of its own
runtimes/plain.py     PlainHost(credentials)
kernel/context.py     RunContext · CredentialsHandle · CredentialResolver · CredentialMissing
ports/credentials.py  EnvCredentials(CredentialResolver)
kernel/ports.py       ToolContext.run_context · ToolContext.secret · ToolContext(credentials) · ToolContext.mcp_server · Host.start(context)
kernel/pipeline.py    CheckContext.mcp_server
kernel/agent.py       Agent.pins · Agent.tools · Agent.mcp_servers · Agent.with_pins
kernel/charges.py     MeteredCall · ChargedResult · ChargedFailure · step_cost · lost_charge · model_result · model_failure
kernel/observer.py    RunInfo.context · AgentSpan · AgentSpans (optional, beside Observer and RunInputs) · RunErrors · HumanWaits · EffectScopes (ADR 0079)
kernel/brain.py       Pins.mcp · Brain.mcp (optional, like prompt_hash)
ports/otel.py         OpenTelemetryObserver(Observer, RunInputs, AgentSpans, RunErrors, HumanWaits, EffectScopes) · HarnessSpanProcessor · otlp_tracer_provider
                                                                                  (the one opentelemetry module)
ports/model.py        PydanticAIModel(instrument) · TRACE_CONTENT · "ollama:<model>" names
ports/mcp.py          MCPServer · MCPToolConfig · MCPTools(ToolPort) · MCPTools.pin           (the one mcp module)
ports/replay.py       RecordedPins(Pinner)
agents/toolloop.py    ToolLoopBrain gains mcp
agents/agentfile.py   Frontmatter gains mcp
agents/harness.py     Harness(database, credentials, mcp) · Harness.run(context) · from_dir reads <folder>/mcp.yaml
justfile              postgres · langfuse · ollama
docker/langfuse/      compose.yaml: Langfuse and its services, every image pinned
.github/workflows/    nightly.yml: just live once per provider whose API key is a repository secret (just ollama and L2 in Gemini's job); Vertex optional, through Workload Identity Federation
tests/live/           L2 (Ollama)
```

```python
# 1. ports/postgres.py: every store on Postgres (ADR 0046). Each class implements the contract/ protocol its SQLite twin does.
class PostgresLedgerStore(LedgerStore, LedgerIndex):
    def __init__(self, url: str): ...                              # every Postgres store takes the same URL
# The URL names the database; its search_path option names the schema (tests: a fresh schema each). Tables are created if missing.
# A URL whose search_path names no existing schema is refused with a ValueError (ADR 0057).
# The outbox assigns sequence numbers in commit order: a reader reading after N never misses a later commit with a lower number.
@contextmanager
def one_at_a_time(url: str, name: str) -> Generator[None]: ...     # no other process runs a block of this name in the URL's schema
# A schema-wide session advisory lock, polled with pg_try_advisory_lock; the host runs PostgresSaver.setup() inside it once (ADR 0057).
# agents/harness.py
Harness(..., database: str | None = None)                          # None: <home>/harness.sqlite; "postgresql://...": Postgres for every store and the checkpointer
# runtimes/langgraph.py
LangGraphHost(registry, *, ..., database: Path | str, credentials: CredentialResolver | None = None)
# a str starting "postgresql://": LangGraph's PostgresSaver on that database; any other Path or str: a SQLite file.
# explain() and the replay's error show a Postgres URL without its password.

# 2. contract/fence.py: one execution per thread (C6, ADR 0050, ADR 0060)
class Fence(BaseModel):     thread_id: str; token: int            # the token grows by one on every acquire of the thread
class ThreadLock(Protocol):
    def acquire(self, thread_id: str) -> Fence: ...                # raises ThreadBusy while another execution holds the thread
    def release(self, fence: Fence) -> None: ...
class ThreadBusy(RuntimeError): ...
class StaleFence(RuntimeError): ...                                # a write under a token older than the thread's current one
@contextmanager
def fenced(fence: Fence) -> Generator[None]: ...                   # every write in the block, and in tasks it starts, checks this fence
def in_force() -> Fence | None: ...                                # the fence the current execution runs under; None: nothing to check
# The fence travels in a ContextVar, so store protocols keep their signatures: LangGraphHost._execution acquires the thread's
# fence and runs the execution inside fenced(fence). Each store write, each checkpoint save and each call mark is one
# transaction that reads the thread's token first (fenced_transaction: BEGIN IMMEDIATE on SQLite, SELECT ... FOR SHARE on
# Postgres); any other token raises StaleFence and rolls back. LedgerStore.get is fenced the same way while a fence is in force.
# With no fence in force (PlainHost, a store used directly) nothing is checked.
# Tokens live in a thread_fences(thread_id, token) table in the stores' database; acquire takes the lock, then bumps the token.
# PostgresThreadLock: a session advisory lock on a connection held for the execution, plus the token; release never raises
# for a connection the server already dropped. SQLiteThreadLock: the ADR 0012 flock, plus the token.

# 3. kernel/context.py: the run context (K6, ADR 0049)
class CredentialsHandle(BaseModel):  ref: str                     # whose credentials, e.g. "user:42"; never a secret
class RunContext(BaseModel):
    user_id: str | None = None; tenant_id: str | None = None
    budget_usd: float | None = None                                # this run's budget for its user and tenant; K11 applies the tightest cap
    credentials: CredentialsHandle | None = None
    permissions: tuple[str, ...] = ()                              # empty until M2 (S3)
    memory_scope: str | None = None                                # empty until M3 (F3)
class CredentialResolver(Protocol):
    async def resolve(self, handle: CredentialsHandle | None, name: str) -> SecretStr: ...   # raises CredentialMissing
class CredentialMissing(Exception): ...
# ports/credentials.py
class EnvCredentials(CredentialResolver): ...                      # the environment variable `name`, which `doppler run --` fills; ignores the handle; empty is missing
# kernel/ports.py
class ToolContext(BaseModel):                                      # M0 fields kept
    run_context: RunContext = RunContext()
    mcp_server: str | None = None                                  # the MCP server the run pinned this tool from (P3); pin data, never brain state
    def __init__(self, *, credentials: CredentialResolver | None = None, **data): ...   # the host's resolver, kept private: never dumped or saved
    async def secret(self, name: str) -> SecretStr: ...            # the host's resolver for run_context.credentials, at the moment of use
class Host(Protocol):
    async def start(self, thread_id: str, agent: str, task: str, *, max_cost_usd: float | None = None,
                    context: RunContext | None = None) -> RunStatus: ...   # None: RunContext(); saved with the run id
# A budget_usd that isn't a finite number above 0 raises ValueError before anything is saved (ADR 0055).
# PlainHost and LangGraphHost take credentials: CredentialResolver | None = None; with None every secret() raises CredentialMissing.
# kernel/observer.py
class RunInfo(BaseModel): ...; context: RunContext = RunContext()
# agents/harness.py
Harness(..., credentials: CredentialResolver = EnvCredentials(), inspection: RunContext | None = None)
# inspection (ADR 0080): the build also lists the MCP servers that need credentials, for that context, through the harness's resolver;
# explain()["mcp"] then shows their tools with annotations and a clash fails the build; a missing credential fails it (CredentialMissing),
# an unreachable server is skipped; the context and its secrets aren't kept. None: today's behaviour (P3, ADR 0059).
async def run(self, agent: str, task: str, *, thread: str | None = None, max_cost_usd: float | None = None,
              context: RunContext | None = None) -> RunStatus

# 4. ports/otel.py: tracing (P4, ADR 0047, ADR 0061), the one module that imports OpenTelemetry
class OpenTelemetryObserver(Observer, RunInputs, AgentSpans, RunErrors, HumanWaits, EffectScopes):
    def __init__(self, tracer_provider: TracerProvider, *, content: bool = False): ...
    # metadata only by default; content=True adds prompts, responses, tool arguments and tool results
class HarnessSpanProcessor(SpanProcessor): ...                     # adds harness.* attributes to Pydantic AI's model spans in on_start
def otlp_tracer_provider() -> TracerProvider: ...                  # OTLP/HTTP batch export per OTEL_EXPORTER_OTLP_*, sampling per OTEL_TRACES_SAMPLER
                                                                   # (every trace by default), with HarnessSpanProcessor added
# kernel/observer.py: optional beside Observer, like RunInputs (ADR 0061)
class AgentSpan(BaseModel):
    trace_id: str                                                  # 32 lowercase hex digits, not all zero; generated at Host.start, saved with the run
    span_id: str                                                   # 16 lowercase hex digits, not all zero; allocated in the agent's version step
    started_at: int                                                # nanoseconds since the epoch, saved with span_id
class AgentSpans(Protocol):
    def agent_span(self, scope: RunScope, span: AgentSpan, stamp: VersionStamp) -> None: ...
    # hosts call it right after each agent's version step, every time the agent runs in a process
# kernel/observer.py: three more optional protocols beside Observer (ADR 0079)
class RunErrors(Protocol):
    def run_raised(self, run: RunInfo, error_type: str, message: str) -> None: ...
    # once, when a run ends by raising after run_started, before the exception reaches the caller; run_finished isn't called.
    # Not for a kill, a lost fence or a cancellation: those segments may still be resumed.
class HumanWaits(Protocol):
    def human_asked(self, ctx: EffectContext, request: ApprovalRequest, at: float) -> None: ...      # once per question, at the time the host stamped it
    def human_answered(self, ctx: EffectContext, request: ApprovalRequest, decision: Decision, at: float) -> None: ...
    # right after human_resolved, at the answer's saved arrival time; seconds since the epoch
class EffectScopes(Protocol):
    def effect_scope(self, ctx: EffectContext, effect: Effect) -> AbstractContextManager[object]: ...
    # ModelStep and ToolStep enter it right after effect_started, around the port call, and leave it however the call ends;
    # Observers nests every observer's scope
# ports/model.py
PydanticAIModel(..., instrument: object | None = None)            # a TracerProvider for Pydantic AI's model spans; typed loosely, so no OpenTelemetry import
TRACE_CONTENT: ContextVar[tuple[object, ...]]                      # providers whose model spans carry content; OpenTelemetryObserver(content=True) sets it
# Without instrument, no call is instrumented, whatever Pydantic AI's global default.
# `just langfuse` runs docker/langfuse/compose.yaml (Langfuse 4.96.0, every image pinned, ports on 127.0.0.1) for development;
# tests use the in-memory exporter.

# 5. ports/mcp.py: MCP (P3, ADR 0048), the one module that imports mcp
class MCPToolConfig(BaseModel):
    risk: Literal["read", "write", "irreversible"] = "write"; idempotent: bool = False; approval: bool = False
class MCPServer(BaseModel):
    name: str; transport: Literal["stdio", "streamable_http"]
    command: list[str] = []; url: str | None = None                # command for stdio, url for streamable_http
    credentials: dict[str, str] = {}                               # HTTP header or stdio environment variable -> secret name, resolved per run
    safe_tools: frozenset[str] = frozenset()                       # reviewed exceptions to default MCP write approval (#387)
    tools: dict[str, MCPToolConfig] = {}                           # an unlisted tool gets MCPToolConfig()'s defaults
class MCPTools(ToolPort):                                          # calls the servers' tools; routes each call by ToolContext.mcp_server
    def __init__(self, servers: Sequence[MCPServer], credentials: CredentialResolver): ...   # ValueError: a name twice, stdio without command, HTTP without url
    async def pin(self, server: str, context: RunContext) -> list[ToolSpec]: ...   # the server's tools now, config applied: what Pins.mcp holds
# contract/pinning.py (ADR 0059)
class MCPToolCatalogue(Protocol):
    async def pin(self, server: str, context: RunContext) -> list[ToolSpec]: ...   # MCPTools implements it
Pinner(library, store, *, mcp: MCPToolCatalogue | None = None)
async def capture(self, scope: RunScope, skills: Sequence[str], servers: Sequence[str], context: RunContext) -> Pins
# the pin step: skills plus each named server's tool list, listed with the run's credentials; a resumed step reads the stored pin.
# An agent with no MCP servers, under a Pinner with no skill library, still gets no pin step.
# kernel/agent.py
class Agent: ...; pins: Pins = Pins()                              # this run's pin; Agent.tools is the brain's tools, then the pinned ones
def with_pins(self, pins: Pins) -> Agent: ...                      # a run-local copy; raises FailClosed on a pinned name that clashes, or a guarantee no extension provides
# Agent.mcp_servers maps each pinned tool to its server. kernel/pipeline.py: CheckContext.mcp_server, as on ToolContext.
# contract/permissions.py: PermissionsExtension(..., servers: Sequence[str] = ()) allowlists the tools a run pinned from those servers.
# ports/replay.py: RecordedPins(Pinner) serves a recorded run's pins; a replay never lists a server.
# kernel/brain.py
class Pins(BaseModel): skills: dict[str, SkillPin] = {}; mcp: dict[str, list[ToolSpec]] = {}   # server -> its tools at run start, config applied
# Brain gains optional `mcp: Sequence[str]` (server names, like `skills`); ToolLoopBrain(mcp=...); markdown key `mcp: [name]`.
# agents/harness.py: Harness(..., mcp: Sequence[MCPServer] = ()); from_dir also reads <folder>/mcp.yaml (servers by name, fields as MCPServer);
# servers passed as mcp= replace its entries of the same name.
# explain() lists each server's tools with the configured risk and the server's annotations side by side.

# 6. Ollama (P1, #54, ADR 0056): PydanticAIModel("ollama:<model>") goes to Pydantic AI's own Ollama provider; no Ollama code outside ports/model.py.
# OLLAMA_BASE_URL is the OpenAI-compatible root (http://<host>:11434/v1), with no default: unset is a permanent ModelFailure naming it.
# The justfile pins L2's image and model once (ollama_image, ollama_model); `just ollama` starts it; `just live` passes HARNESS_OLLAMA_MODEL.
# 7. T3: P3 (MCP client) and P4 (OpenTelemetry exporter) join P1, P2, P5 and P6; every store runs DB1–DB8 on both backends.
# 8. .github/workflows/nightly.yml: `just live` (L1) every night, one job per provider whose API key is a repository secret, the rest skipped; Gemini's job also runs `just ollama` and L2.
# Vertex is an optional path: its job runs once its Workload Identity Federation variables exist, with no key file (#55, ADR 0064).

# 9. Lost calls charged before the step calls again (K11, #83, ADR 0062)
# contract/runs.py
class CallMarks(Protocol):
    def mark(self, scope: RunScope) -> int: ...                    # one autocommit upsert before a capped call starts; the marks at scope so far, this one included
# SQLiteCallMarks (contract/sqlite.py) and PostgresCallMarks (ports/postgres.py) keep them in model_call_marks; LangGraphHost always builds them.
# kernel/charges.py
class MeteredCall(CallLLM):  left: Decimal; basis: Decimal | None = None   # only the gate builds it, for a capped agent's call
class ChargedResult(ModelResult):  lost: Usage                     # usage: the call that answered; lost: the charge for the calls kills lost
class ChargedFailure(ModelFailure):                                # a step that ended without an answer but still cost
    def __init__(self, kind: Literal["retryable", "permanent"], message: str, lost: Usage, *, spent: bool = False): ...
def lost_charge(effect: MeteredCall, lost: int) -> tuple[Usage, bool]   # lost × basis, and whether it spends `left`; no basis: everything left, spent
def step_cost(result: ModelResult) -> Usage                        # usage + lost; what the gate counts and observers receive
def model_result(value: JsonValue) -> ModelResult                  # a saved or recorded answer, charged or not
def model_failure(kind, message: str, saved: JsonValue) -> ModelFailure   # a saved or recorded failure, charged or not
```

- **Why the Postgres stores sit in `ports/postgres.py`, not `contract/`.** Invariant 1 keeps `contract/` on pydantic and the standard library, and G2 allows one `psycopg` module. The protocols stay in `contract/`; the M0 interface already named `ports/postgres.py` (ADR 0046).
- **Why the fence is a context variable, not a store parameter.** The stores are built once per `Harness` and shared by every thread, and their protocols keep the signatures fixed above. A `ContextVar` set by `fenced` reaches every write, and asyncio copies it into every task LangGraph starts, so each concurrent execution sees its own fence (ADR 0060).
- **Why `AgentSpans` is a separate protocol.** `RunInfo` and `EffectContext` keep the fields fixed above, as `RunInputs` did in M1a, so the kernel change is additive and an observer that doesn't trace ignores it (ADR 0061).
- **Interim names gone.** `PostgresThreadHold` and `SQLiteThreadHold` (ADR 0057) held the thread until fencing landed; `PostgresThreadLock` and `SQLiteThreadLock` replaced both (ADR 0060).

### Public interface (building blocks)
Fixed in the building-blocks grilling (17 Dec 2026, ADRs 0068–0076); T0 (#155) stubs exactly this, on top of the M0, M1a and M1b interfaces and the developer tools changes. Changing a module path or signature is a spec change. Everything not listed keeps its earlier signature. Each block's protocol lives in `contract/`, so `features/` and `ports/` can both import it (layer rule, ADR 0069).

```
kernel/effects.py     ToolSpec.risk gains "contained" · Option · Question · Choice · AskHuman.request: ApprovalRequest | Question
kernel/version.py     ToolPolicy.risk gains "contained"
kernel/ports.py       HumanPort.ask, Host.resume and Paused.requests take Question and Choice beside ApprovalRequest and Decision
kernel/context.py     RunContext.memory_scope: Literal["user", "tenant", "agent"] | None
kernel/agent.py       make_agent fails closed on a contained tool without "ledger" and "sandbox"
contract/sandbox.py   CommandResult · Sandbox · SandboxBackend · SandboxGone · SandboxLog · sandbox_name
contract/files.py     RunFile · RunFiles
contract/memory.py    MemoryHit · MemoryProvider · scope_key
contract/guardrails.py Redactor · InjectionCheck
contract/sqlite.py    gains SQLiteSandboxLog, SQLiteRunFiles
ports/postgres.py     gains PostgresSandboxLog, PostgresRunFiles
features/sandbox.py   SandboxExtension                    (provides "sandbox"; the contained tool run_command)
features/workspace.py WorkspaceExtension(folder, *, sandbox, files, approvals)   (contained file tools on the copy; apply_changes, irreversible, needs approval; #161, ADR 0104)
features/compaction.py CompactionExtension · SUMMARY_PROMPT (vendored: Pi, MIT; Codex, Apache-2.0)
features/outputs.py   LargeOutputsExtension(..., cut=None) · READ_OUTPUT   (the read tool read_output; the Harness passes cut=harness_limits; #163, ADR 0097)
features/memory.py    MemoryExtension                     (the tools remember and recall)
features/guardrails.py GuardrailsExtension · Policy
features/ask.py       ask_user_spec · validate_question · render_text
contract/approvals.py ShowsArgs                           (an approval request shows an argument the call doesn't carry, read in the ask step; #161, ADR 0104)
ports/harness.py      DockerSandbox · E2BSandbox · harness_trims · harness_limits · HarnessMemory · HarnessRedactor · HarnessInjectionCheck · HarnessFileSystem (#161, ADR 0104)
                                                          (the one pydantic_ai_harness module)
ports/mem0.py         Mem0Memory(MemoryProvider)          (the one mem0 module)
ports/a2ui.py         to_a2ui                             (the one a2ui module)
ports/model.py        to_pydantic_ai · from_pydantic_ai   (Msg conversion for ports/harness.py, which never imports pydantic_ai)
ports/otel.py         OpenTelemetryObserver(redactor)
ports/agui.py         to_interrupt takes a Question too
agents/toolloop.py    ToolLoopBrain gains compaction and ask_user; ToolLoopState v4 (compaction threshold migration, #251)
agents/agentfile.py   Frontmatter gains sandbox, workspace, compaction, outputs, memory, guardrails, ask_user
agents/harness.py     Harness(sandbox, memory)
examples/             coding/ (B1) · recommender/ (B2) · chat/ (B3)
tests/live/           L3–L5
```

```python
# 1. kernel/effects.py: the contained risk level (F7, ADR 0070) and questions (F9, ADR 0076)
class ToolSpec(BaseModel): ...; risk: Literal["read", "contained", "write", "irreversible"] = "read"
# contained: acts only inside the run's sandbox. Never needs approval. Goes through the ledger like a write (invariant 6),
# so a command killed mid-run is unknown_outcome. Replayed into a fresh sandbox when the run's sandbox is gone.
class Option(BaseModel):    id: str; label: str; gets: str; gives_up: str; current: bool = False
class Question(BaseModel):
    question_id: str; scope: RunScope; text: str
    options: list[Option] = []; recommended: str | None = None     # no options: a free-text question
    qualities: list[str] = []                                      # at most 5, most decisive first
    scores: dict[str, dict[str, Literal["high", "medium", "low"]]] = {}   # option id -> quality -> level
    expires_at: float | None = None                                # stamped by the host; default 7 days
class Choice(BaseModel):    option_id: str | None = None; text: str | None = None; note: str | None = None; answerer: str
class AskHuman(BaseModel):  kind: Literal["human"] = "human"; effect_id: str; request: ApprovalRequest | Question
# An approval is the yes/no question about one exact call: ApprovalRequest and Decision keep their M0 fields and stored form.
# kernel/ports.py
class HumanPort(Protocol):
    async def ask(self, requests: list[ApprovalRequest | Question]) -> dict[str, Decision | Choice]: ...
Host.resume(thread_id, answers: Mapping[str, Decision | Choice], *, accept_new_version=False)   # keyed by approval id or question id
Paused(run_id, segment, requests: list[ApprovalRequest | Question], usage: Usage)   # usage as in developer tools (#146)

# 2. contract/sandbox.py (F7)
class CommandResult(BaseModel): exit_code: int; stdout: str; stderr: str
class Sandbox(Protocol):
    name: str
    async def run(self, command: str, *, timeout_s: float | None = None) -> CommandResult: ...
    async def write(self, path: str, data: bytes) -> None: ...
    async def read(self, path: str) -> bytes: ...
class SandboxBackend(Protocol):
    async def attach(self, name: str) -> Sandbox: ...              # raises SandboxGone when no sandbox has this name
    async def create(self, name: str, *, network: bool = False) -> Sandbox: ...
    async def delete(self, name: str) -> None: ...                 # no error when it is already gone
class SandboxLog(Protocol):                                        # a run's finished contained commands, in finish order
    def append(self, scope: RunScope, command: JsonValue) -> None: ...   # idempotent per scope
    def commands(self, thread_id: str, run_id: str) -> list[JsonValue]: ...
def sandbox_name(thread_id: str, run_id: str) -> str               # stable for the run, valid as a Docker name

# 3. contract/files.py (F5)
class RunFile(BaseModel): path: str; size: int
class RunFiles(Protocol):
    def put(self, scope: RunScope, data: bytes) -> RunFile: ...    # idempotent per scope; the path names the effect path
    def read(self, thread_id: str, run_id: str, path: str, *, offset: int = 0, limit: int | None = None) -> bytes: ...

# 4. contract/memory.py (F3)
class MemoryHit(BaseModel): key: str; text: str; score: float | None = None
class MemoryProvider(Protocol):
    pinned: bool                                                   # True: reads pinned per run (built-in); False: reads recorded (external)
    async def recall(self, scope: str, query: str, *, limit: int = 5) -> list[MemoryHit]: ...
    async def remember(self, scope: str, text: str, *, idempotency_key: str) -> str: ...      # returns the key
    async def forget(self, scope: str, key: str, *, idempotency_key: str) -> None: ...
def scope_key(context: RunContext, agent: str) -> str              # raises FailClosed when the scope's ids are missing

# 5. contract/guardrails.py (F6)
class Redactor(Protocol):       def redact(self, text: str) -> str: ...         # pure: secrets and personal data replaced
class InjectionCheck(Protocol): def check(self, text: str) -> str | None: ...   # pure: a reason when it looks like an injection
# features/guardrails.py
Policy = Callable[[CallTool, CheckContext], Allow | Block | NeedsApproval]
GuardrailsExtension(*, redactor: Redactor | None = None, injection: InjectionCheck | None = None,
                    on_injection: Literal["warn", "replace"] = "warn", policies: Sequence[Policy] = ())

# 6. agents/agentfile.py: every block is turned on per agent in its file, off by default
# sandbox:    {backend: docker | e2b, image: str, network: false, ttl_s: 86400}  (#206, network: true makes run_command a write tool that needs approval)
# The optional OS-level backend is also selectable per agent (F7, ADRs 0262–0264, #470 and #471).
# workspace:  <folder>                       (needs sandbox)
# compaction: {trims: [clear_tool_results, deduplicate_file_reads, clamp_oversized_messages], threshold_tokens: int, compact_tool: false, keep_tokens: 20000}
# outputs:    {limit_chars: int, head_chars: int, tail_chars: int}
# memory:     {scope: user | tenant | agent}  (the provider is the Harness's)
# guardrails: {redact: true, injection: warn | replace | off}
# ask_user:   true | {ttl_s: 604800}
# agents/harness.py
Harness(..., sandbox: SandboxBackend | None = None, memory: MemoryProvider | None = None)
# None: DockerSandbox(), or E2BSandbox() for an agent whose file says backend: e2b; built-in memory on the Harness's database.
```

- **Why the protocols sit in `contract/`.** The layer rule keeps `features/` and `ports/` independent, and both need the protocol. M1b set the precedent with `MCPToolCatalogue` in `contract/pinning.py` (ADR 0069).
- **Why one `ports/harness.py`.** G2 counts one module per library, so every Harness adapter is in one file. Each block adds its own section to it (ADR 0069).

### Public interface (M2)
Fixed in the M2 grilling (17 Dec 2026, ADRs 0081–0090); M2a's T0 (#174) stubs the M2a half and M2b's T0 (#180) the rest, on top of every earlier interface. Changing a module path or signature is a spec change. Everything not listed keeps its earlier signature. `server/` sits outside the layer rule (it imports `agents/` and `runtimes/`; nothing imports it), and invariant 1 lets it import FastAPI directly.

```
kernel/ports.py       Host.send_input · Host.cancel · Host.fork · Host.start(timeout_s, fresh)             (K10 #177, S8 #51, #200)
kernel/agent.py       a cancelled or timed-out run ends stopped, error "cancelled" or "timeout"            (K10 #177)
contract/inbox.py     InboxEntry · InboxStore                                                              (K10 #177)
contract/leases.py    Lease · LeaseStore                                                                   (S7 #53, #56)
contract/migrations.py Migration · migrate                                                                 (#92)
contract/retention.py RetentionStub · retain                                                               (S9 #128)
contract/sqlite.py    gains SQLiteInboxStore and the SQLite migrations
ports/postgres.py     gains PostgresInboxStore, PostgresLeaseStore, the Postgres migrations; every store takes a pool (#110)
ports/secrets.py      GoogleSecretManagerCredentials · AWSSecretsManagerCredentials · DopplerCredentials  (S4 #103)
ports/mcp.py          MCP OAuth through the mcp SDK; tokens encrypted per user and tenant                  (S4 #103)
agents/harness.py    Harness.mcp · Harness(mcp_redirect_uri=...)                                          (S4 #103, #239)
kernel/context.py    RunLookups (optional)                                                                 (S4 #103, #239)
ports/langfuse.py     send_score                                                                           (E4 #178; the one langfuse module)
ports/webhooks.py     verify_webhook                                                                       (S5 #181; the one standardwebhooks module)
agents/cli.py         just resume · just inspect · just fork · just retention                              (D3 #147, S8 #51, S9 #128)
kernel/brain.py       Brain.continue_thread(previous, task, pins) -> State (optional, pure)                (thread continuation #184, ADR 0095)
kernel/observer.py    ContinuedRuns.run_continues(run, previous) (optional) · contract/runs.py Carried · contract/recording.py RecordedRun.previous  (#184)
agents/toolloop.py    ToolLoopBrain.continue_thread · agents/cli.py just run --thread <id>                 (#184, ADR 0095)
server/app.py         the routes below · server/auth.py OIDC and API keys (S3 #176) · server/worker.py Worker (S7 #53)
```

```python
# 1. server/app.py: names and paths from LangGraph Agent Server. Every route needs an OIDC bearer token or an API key (S3, #176);
#    another tenant's thread or run is a 404; each request writes an audit line.
POST /threads                                     -> {thread_id}
POST /threads/{thread_id}/runs                    {agent, task, max_cost_usd?, timeout_s?, fresh?}; header Idempotency-Key (S5, #181) -> {run_id, status}
GET  /threads/{thread_id}/runs                    -> the thread's runs
GET  /threads/{thread_id}/runs/{run_id}/stream    SSE of AG-UI events from the outbox; id = outbox sequence number; honours Last-Event-ID (#175)
POST /threads/{thread_id}/runs/{run_id}/resume    {answers: {id: Decision | Choice}}, AG-UI resume entries, or A2UI answer/approve/deny events -> Host.resume (#175, #256)
POST /threads/{thread_id}/runs/{run_id}/input     {message, kind: "steer" | "follow_up"} -> Host.send_input (#179)
POST /threads/{thread_id}/runs/{run_id}/cancel    -> Host.cancel (#179)
POST /threads/{thread_id}/runs/{run_id}/feedback  {rating, labels?, comment?}; GET lists the run's feedback (E4, #178)
GET  /threads/{thread_id}/inspect                 the inspector's JSON (S8, #51)
POST /threads/{thread_id}/fork                    {from_step} -> {thread_id, run_id} (S8, #51)
POST /mcp/{server}/authorize                     -> {authorization_url} (null when already connected) (#239)
POST /mcp/oauth/callback                          {code, state, iss?} -> {server, status: "connected"} (#239)
POST /webhooks/{source}                           Standard Webhooks signature; webhook-id is the idempotency key (S5, #181)
POST /retention                                   -> {status: "ok"}; configured operators also receive deleted (S9, #128, #390)

# 2. kernel/ports.py: Host gains
async def send_input(self, thread_id: str, message: JsonValue, *, kind: Literal["steer", "follow_up"]) -> None
    # saved in the inbox; raises NoActiveRun when the thread has no unfinished run
async def cancel(self, thread_id: str) -> None   # the run stops at its next step boundary; a paused run ends now, its questions denied
async def fork(self, thread_id: str, *, from_step: int) -> RunStatus
    # a new thread and run id, the same run context; the root agent's turns up to from_step reused, the rest live on the current code
Host.start(..., timeout_s: float | None = None, fresh: bool = False)  # keyword-only additions
    # markdown key timeout_s too; the tighter applies

# 3. contract/inbox.py (K10)
class InboxEntry(BaseModel): seq: int; kind: Literal["steer", "follow_up"]; message: JsonValue
class InboxStore(Protocol):
    def put(self, thread_id: str, run_id: str, kind: str, message: JsonValue) -> int: ...      # any sender; returns seq
    def take(self, scope: RunScope, kinds: frozenset[str]) -> list[InboxEntry]: ...           # fenced; marks them read; same answer again for the same scope
    def cancel(self, thread_id: str, run_id: str) -> None: ...
    def cancelled(self, thread_id: str, run_id: str) -> bool: ...

# 4. contract/leases.py (S7) and server/worker.py
class Lease(BaseModel): thread_id: str; run_id: str; worker: str; token: int; expires_at: float
class LeaseStore(Protocol):                                        # Postgres only; SQLite runs in one process
    def enqueue(self, thread_id: str, run_id: str, *, code_version: str) -> None: ...
    def claim(self, worker: str, *, code_version: str, ttl_s: float) -> Lease | None: ...
        # FOR UPDATE SKIP LOCKED over queued runs and expired leases of that code version; token = the thread's next fence token (C6)
    def renew(self, lease: Lease, *, ttl_s: float) -> Lease: ...   # raises StaleFence once another worker took over
    def release(self, lease: Lease) -> None: ...
class Worker:
    def __init__(self, host: Host, leases: LeaseStore, *, code_version: str, ttl_s: float = 15, renew_s: float = 5): ...
    async def serve(self, *, drain: bool = False) -> None: ...     # drain: claim nothing new of other versions, stop when none of its version is left

# 5. contract/migrations.py (#92); pools (#110)
class Migration(BaseModel): v: int; sql: str
def migrate(connection: object, migrations: Sequence[Migration]) -> int
    # applies every change above harness_migrations' highest v, one transaction each, under the schema lock; returns the version
# Every Postgres store, PostgresThreadLock and the LangGraph host's PostgresSaver take pool: psycopg_pool.ConnectionPool | None = None;
# with None, a URL as before. Harness and the server open one pool and close it.

# 6. contract/retention.py (S9)
class RetentionStub(BaseModel): thread_id: str; run_id: str; tenant_id: str | None; ledger_keys: list[str]; cost_usd: float | None; ended_at: float
    # the run's audit lines stay in the audit table
def retain(stores: object, *, now: float, windows: Mapping[str, float], default_days: float = 30) -> int   # runs deleted; idempotent

# 7. agents/cli.py
# just resume <thread> [--approve <id>]... [--deny <id> --reason <text>]... [--answer <id> <choice>]... [--answers <json> | --answers-file <path>] [--json]
# just inspect <thread> [--json]
# just fork <thread> --from <k> [--json]
# just retention [--dry-run]
```

- **MCP OAuth connect (S4, ADR 0119).** Both routes require authentication. Only the user and tenant who started the flow can complete it. The shared database holds pending flow state and PKCE verifiers across server processes and cleans up abandoned flows. [#239](https://github.com/mlu-ai-lab/agent-harness/issues/239)
- **Thread continuation (as built, #184, ADR 0095).** A run that ends `done` leaves its thread a carried state (`Carried`: the root agent's name, the tenant and user it acted for, the root brain's final state). `Host.start` on that thread, with the same agent for the same tenant and user, starts the root through `brain.continue_thread` from the carried state, lifted through `upgrades`; anything else starts fresh, and sub-agents always do. LangGraphHost keeps it in the entrypoint's output and saves it in the new run's input; PlainHost keeps it in memory. A replay gets it from `RecordedRun.previous`. `just run --thread <id>` continues on that thread, on the langgraph runtime by default; `--runtime plain --thread` is a usage error (64).
- **Why steers and cancels wait for a step boundary.** Between steps the kernel holds no open effect, so changing course there keeps invariants 3, 4 and 6 without new rules for half-done calls (ADR 0084).
- **Why the lease's number is the fence token.** Every store write, checkpoint save and call mark already checks the thread's token (ADR 0060), so a takeover needs no second check (ADR 0086).
- **Fresh run (#200).** Run creation with `fresh: true` passes `fresh=True` to `Host.start` and skips carried state. The thread ID and prior run records are retained. A successful fresh run supplies the carried state for the next continuation.

### Public interface (M3)
Fixed in the M3 grilling (17 Dec 2026, ADRs 0111–0116); T0 (#216) stubs exactly this, on top of every earlier interface. Changing a module path or signature is a spec change. Everything not listed keeps its earlier signature. The spend hook is a kernel change: its shape below is the starting point, and #223 (arena) confirms it in its ADR; any change comes back as a spec change.

```
kernel/ports.py       SpendGuard · SpendCheck (optional, beside ModelPort); Host.start takes nothing new     (F8 #223)
kernel/agent.py       a durable spend check before each model call when a guard is set; at a limit the kernel issues an
                      AskHuman(Question) (id <model effect id>/spend:<n>); at the ceiling the agent ends stopped, "spend limit reached"
contract/spend.py     SpendLimit · SpendStore (Harness's protocol, mirrored)                                 (F8 #223)
contract/data.py      QueryEngine · QueryResult · MetricDefinition · Citation                                (A4 #219, #221; F10 #224)
contract/embeddings.py Embedder                                                                              (P7 #220)
contract/records.py   RunRecord · EffectRecord · SideEffectRecord · RecordSink · records.schema.json          (E1 #225)
contract/evals.py     Case · Environment · Score · Preference · Scorer · Comparer · pass_at_k · pass_hat_k   (E3 #227, E5 #226)
contract/sqlite.py    gains SQLiteSpendStore
features/data.py      DataExtension (the read tools sql and search_metrics) · load_metrics                   (A4)
features/citations.py check_citations · CitationProblem · CitationGrader                                    (F10 #224)
features/spend.py     SpendLimits(SpendGuard)                                                                (F8 #223)
features/graders.py   the code graders                                                                       (E5 #226)
ports/duckdb.py       DuckDBEngine(QueryEngine)                                  (the one duckdb module)
ports/model.py        PydanticAIEmbedder(Embedder) · PydanticAIModel(..., cache=True)                         (P7, P8)
ports/harness.py      harness_spend_store (PostgresSpendStore, InMemorySpendStore) · cache_bust_check         (F8, P8)
ports/evals.py        run_dataset                                                (the one pydantic_evals module)
ports/braintrust.py   BraintrustExporter(RecordSink)                             (the one braintrust module, optional extra)
agents/toolloop.py    ToolLoopBrain(citations: bool = False, citation_retries: int = 2)                       (F10)
agents/agentfile.py   Frontmatter gains data, citations
agents/evals.py       run_trials · TrialReport · RubricJudge                                                 (E3, E5)
agents/harness.py     Harness(spend, record_sinks) · Harness.record(run_id)
agents/cli.py         just evals; just run's reason gains "spend"
examples/data_agent/  the data agent (B4 #228) · evals/data_agent/ cases and scorers (#229) · scripts/news_data.py (#217), ga4_slice.py (#218)
```

```python
# 1. kernel/ports.py: the spend hook (F8, ADR 0113)
class SpendCheck(BaseModel):
    verdict: Literal["ok", "ask", "stop"]; spent_usd: Decimal | None = None; limit_usd: Decimal | None = None
    allow_usd: Decimal | None = None; window: str | None = None          # "user:day", "tenant:month", ...
class SpendGuard(Protocol):
    async def check(self, scope: RunScope, context: RunContext) -> SpendCheck: ...   # in a durable step before the call
    async def charge(self, scope: RunScope, context: RunContext, cost: Usage, *, attempt: int) -> None: ...
        # inside the model step; idempotent per (scope, attempt); cost is step_cost (usage plus lost-call charge)
    async def allow(self, question_id: str, context: RunContext, window: str, usd: Decimal) -> None: ...   # idempotent per question id
# contract/spend.py
class SpendLimit(BaseModel):
    scope: Literal["user", "tenant"]; window: Literal["day", "month"]; usd: Decimal
    ceiling: Decimal | None = None                                       # None: 2 x usd
    allow_usd: Decimal | None = None                                     # None: usd / 2
    overrides: dict[str, Decimal] = {}                                   # user or tenant id -> its own usd
# features/spend.py
SpendLimits(limits: Sequence[SpendLimit], store: SpendStore)             # Harness(spend=[SpendLimit, ...]) builds it on the stores' database

# 2. contract/data.py and features/data.py (A4, ADR 0114)
class QueryResult(BaseModel):
    query_id: str; tables: list[str]; at: str                            # ISO 8601 UTC
    columns: list[str]; rows: list[list[JsonValue]]; row_count: int; truncated: bool
class QueryEngine(Protocol):
    def query(self, sql: str, *, max_rows: int, timeout_s: float) -> QueryResult: ...   # raises ValueError for anything but one SELECT
    def tables(self) -> list[str]: ...
class MetricDefinition(BaseModel):
    metric_id: str; name: str; label: str; description: str
    type: Literal["simple", "ratio", "derived", "cumulative"]; measures: list[str]; expression: str; table: str; source: str
class Citation(BaseModel): ref: str; tables: list[str] = []; at: str | None = None   # ref "q:<query_id>" or "metric:<name>"
DataExtension(engine: QueryEngine, metrics: Sequence[MetricDefinition] = (), *, embedder: Embedder | None = None,
              max_rows: int = 200, timeout_s: float = 30)
def load_metrics(folder: Path) -> list[MetricDefinition]                 # MetricFlow YAML; raises ValueError naming file and field
# ports/duckdb.py
DuckDBEngine(folder: Path)                                               # one read-only view per Parquet or CSV file in folder

# 3. contract/embeddings.py (P7, ADR 0116)
class Embedder(Protocol):
    model: str
    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...

# 4. features/citations.py (F10, ADR 0115)
class CitationProblem(BaseModel): number: str; position: int; reason: Literal["uncited", "unknown_query", "no_match"]; ref: str | None = None
def check_citations(answer: str, queries: Mapping[str, QueryResult], *, task: str,
                    metrics: Collection[str] = ()) -> list[CitationProblem]     # pure
CitationGrader()                                                          # a Scorer over a RunRecord's answer and citations

# 5. contract/records.py (E1, ADR 0116)
class EffectRecord(BaseModel): path: str; kind: str; arguments: JsonValue; result: JsonValue; attempts: int; cost_usd: Decimal | None
class SideEffectRecord(BaseModel): path: str; tool: str; status: Literal["done", "unknown_outcome"]; idempotency_key: str
class RunRecord(BaseModel):
    schema_version: int; thread_id: str; run_id: str; trace_id: str | None; user_id: str | None; tenant_id: str | None
    input: JsonValue; answer: JsonValue; citations: list[Citation]; effects: list[EffectRecord]
    outcome: list[SideEffectRecord]; stamps: list[VersionStamp]; usage: Usage; status: Literal["done", "stopped", "failed"]
class RecordSink(Protocol):
    def export(self, record: RunRecord, scores: Sequence[Score] = ()) -> None: ...   # errors are logged and swallowed
Harness.record(run_id: str) -> RunRecord                                  # redacted when the Harness has a redactor
Harness(..., spend: Sequence[SpendLimit] = (), record_sinks: Sequence[RecordSink] = ())
BraintrustExporter(project: str, *, sample: int | str = 1)               # 1 in N, or the name of the one run to send

# 6. contract/evals.py, agents/evals.py, ports/evals.py (E3, E5, ADR 0112)
class Environment(BaseModel):
    generator: str | None = None; seed: int | None = None; cause: JsonValue = None; checksum: str | None = None
    recording: str | None = None                                          # a recorded run id whose tool results are served
    skills: dict[str, str] = {}; memory: str | None = None
class Case(BaseModel):
    case_id: str; task: str; expected: JsonValue; tags: list[str] = []; environment: Environment
    @classmethod
    def from_recording(cls, run_id: str, expected: JsonValue) -> "Case": ...
class Score(BaseModel): value: float; passed: bool; reason: str; grader: str; grader_version: str; judge_model: str | None = None
class Preference(BaseModel): winner: Literal["a", "b", "tie"]; reason: str; grader: str
class Scorer(Protocol):
    name: str; version: str
    async def score(self, record: RunRecord, expected: JsonValue) -> Score: ...
class Comparer(Protocol):
    async def compare(self, a: RunRecord, b: RunRecord) -> Preference: ...
def pass_at_k(passes: Sequence[bool], k: int) -> float
def pass_hat_k(passes: Sequence[bool], k: int) -> float
async def run_trials(harness: Harness, cases: Sequence[Case], scorers: Sequence[Scorer], *, agent: str,
                     trials: int = 1, split: Literal["dev", "held-out", "all"] = "dev",
                     sinks: Sequence[RecordSink] = ()) -> TrialReport
RubricJudge(model: ModelPort, rubric: str)                                # a Scorer and Comparer; runs as an agent through Harness

# 7. agents/agentfile.py
# data:      {files: <folder>, metrics: <folder>, max_rows: 200, timeout_s: 30}
# citations: strict                               (needs data)
# agents/cli.py
# just evals [--agent <name>] [--split dev|held-out|all] [--trials N] [--braintrust]
```

- **Why the spend check is in the kernel.** Only the kernel sees every model call before it starts, in every agent and sub-agent, as K11's cap does; a port wrapper runs inside the step and can't pause (ADR 0113).
- **Why the citation check is in the brain.** It reads the transcript (the `sql` results), which only brains read (invariant 15), and it is a check on the final answer, like A3's validation (ADR 0115).

### Public interface (F1)

F1 is the browser plumbing milestone before M4. The register's M0 component `F1` still means skills. The harness for this milestone runs locally and in CI. Screens and UX polish, the Mac and iOS shells, and native SwiftUI are scheduled after M4.

**F22 · Client tools** ([#412](https://github.com/mlu-ai-lab/agent-harness/issues/412), ADRs 0203–0207)

- Admit standard AG-UI frontend tool definitions (`RunAgentInput.tools`, with name, description and parameter schema) as the optional `tools` field on `POST /threads/{thread_id}/runs`. The agent file's `client_tools: [snapshot, act, query]` lists allowed names. With no line the agent has no client tools. Validate and pin the intersection of the offered and allowed definitions at admission. Reject invalid definitions and ambiguous or server-tool names. A later app can offer a compatible pinned tool without widening that run's allowlist.
- Use ordinary tool calls and the existing durable pause/resume path. The AG-UI adapter exposes an unanswered frontend call using standard tool-call events and segment completion. The segment ends successfully with its pending frontend call IDs. Send standard AG-UI tool messages keyed by `toolCallId` in `messages` on `POST /threads/{thread_id}/runs/{run_id}/resume`. Map it back to the paused call and continue the same harness run. The durable binding includes the authenticated principal, thread, run and exact call. Frontend calls have no server-produced AG-UI result event.
- Any connected app authorised for the run that offers the pinned tool can respond. The first valid answer (including a client-reported failure) commits once. Other clients see the settled call. Stale, malformed, duplicate and foreign answers cannot change it. Before dispatching a mutating call, reserve the right to execute it durably for one eligible app using the existing ledger guarantee. Reconnect and recovery can report that call's outcome but must never authorise a second execution of an act whose result is uncertain.
- Set `client_tool_timeout_s` per agent (a positive finite number of seconds, default `600`). Persist the deadline when the call starts waiting for the app. If it expires first, resume the model with app unavailable, even with no browser connected. When an act may already have executed, report the uncertainty to the model and do not redispatch the call. Timeout and reply contend for the same outcome. Replaying a settled call uses its recorded result.
- `client_tool_approval` is a per-agent boolean, default `false`. When enabled, an `act` waits for the existing exact-call approval before it can be dispatched. A rejection returns through the existing denial path. Explicit approval and the ledger reservation enforce separate guarantees. F22 adds no kernel effect or kernel change.

**W1 · Web app and sign-in** ([#410](https://github.com/mlu-ai-lab/agent-harness/issues/410), ADRs 0202, 0208–0209). The app lives at `clients/web`. An authenticated, same-origin Next.js server layer forwards to the configured harness using that caller's accepted S3 identity. Google OpenID Connect is the default with a configurable provider. Local development may use a server-configured API key. The browser carries an app session and receives no harness keys, provider tokens or model credentials. The harness continues to own run behaviour and tenant checks.

**W2 · Streaming chat** ([#410](https://github.com/mlu-ai-lab/agent-harness/issues/410), ADR 0210). Chat starts a run via the authenticated layer and displays its AG-UI SSE text as it arrives. Forward outbox sequence IDs and `Last-Event-ID` unchanged so reconnecting can continue the stream across segments.

**W3 · Cards** ([#411](https://github.com/mlu-ai-lab/agent-harness/issues/411), ADR 0211). Render existing A2UI questions and approvals from the stream. Send answer, approve and deny actions through the existing authenticated resume route (S2).

**W4 · UI SDK driving** ([#412](https://github.com/mlu-ai-lab/agent-harness/issues/412), ADR 0212). Offer `snapshot`, `act` and `query` as frontend tools. `snapshot` describes the supported component state and available targets, `act` clicks, types or chooses on a supported target, and `query` reads its state. Return structured failure for an invalid or stale target. The UI SDK adapter works with registered application components and uses the F22 protocol.

**W5 · Run history** ([#413](https://github.com/mlu-ai-lab/agent-harness/issues/413), ADR 0213). List a selected thread's runs and state from the existing authenticated run list.

**W6 · Web security** ([#414](https://github.com/mlu-ai-lab/agent-harness/issues/414), ADR 0215). Apply Vercel's client-side-security (CSP) and auth checks to the shared web boundary. Verify the emitted policy, the intended sign-in and browser flows, fail-closed route and mutation checks, and server-only credentials.

**W7 · Browser verification** ([#414](https://github.com/mlu-ai-lab/agent-harness/issues/414), ADR 0214). Playwright runs against a local harness in PR CI with a scripted model, and nightly with one real model. The journey covers login, incremental chat, card approval, driving a UI SDK component, closing the tab mid-action and finding the continued run in history. F1 completion requires a passing deterministic run and a passing nightly live run.

### Kernel (ring 0)
- **K1 Effects.** Five effect types, each with a stable, positional `effect_id` and an effect path (section 3). The model's tool call id is kept only as data (transcript, AG-UI mapping), because providers may repeat ids such as `call_0` across turns. `Done.answer` is JSON. Effect results are JSON-serialisable. Effect paths are compatibility data for runs in flight: a change to the paths a brain produces needs a K9 migration: a higher state version with an `upgrades` step from the old one, so a run in flight is migrated explicitly (K8, K9) and never silently matches old checkpoints to new paths (pinned by golden test U22).
- **K2 Loop.** `make_agent(brain, max_steps)`: `start` → repeat (`decide` → batch → `fold`) until a lone `Done`, or until max steps. Returns an `AgentResult`: `done`, `stopped` (step or cost budget spent) or `failed` (a model failure, or a `Done` with `error` set, which a brain emits when it gives up, A3). Brain bugs (unknown effect, duplicate ids, `Done` in a batch, state that isn't JSON-serialisable) are not failures: they raise and fail the whole run, because replaying won't fix them.
- **K3 Batch runner.** The kernel implements invariant 4 with one fixed runner. Hosts provide engine-specific step registration. `AskHuman` effects run after their siblings finish.
- **K4 Sub-agents.** A `RunAgent` effect carries an agent name and a small task, not the parent's transcript. The child gets its own context, step budget and durable namespace. Delegate tools let a model request a sub-agent; the harness runs it. The parent's `RunAgent` result is the child's `AgentResult`: `done` reaches the parent as `ok`; `stopped` and `failed` reach it as `permanent`, with the partial answer and the side effects that ran or are `unknown_outcome` (from the ledger, under the child's path), so the parent's model doesn't blindly re-delegate an irreversible action. The registry is checked at build time: every delegate target exists and the delegation graph has no cycles, otherwise it fails closed. A run-wide step budget across all agents caps an acyclic tree too. (Later: an optional forked mode where the child gets a filtered copy of the parent's model view.)
- **K5 Errors.** Four tool failure kinds: `invalid_args` (the model sees it and may correct the call; the kernel counts strikes per tool per agent, and the third strike returns `permanent`), `retryable` (only when the tool's port guarantees nothing happened, e.g. connection refused or a 429 before sending; retried inside the tool's durable step with the same idempotency key up to `ToolSpec.max_attempts`, then the model sees it), `permanent` (the model sees the failure and adapts; never retried), and `unknown_outcome` (never retried blindly; reconcile instead). A timeout after sending is `unknown_outcome` for `write` and `irreversible` tools and `retryable` for `read` tools. `max_attempts` defaults to 1; raise it only for tools whose own client doesn't retry, so harness and SDK retries never stack (invariant 13). A tool result that isn't JSON becomes `permanent` ("non-JSON result"). Model calls raise `ModelFailure(retryable | permanent)` after the provider SDK's own retries; the kernel never retries it, and the agent ends `failed`. Provider SDK retries are the only API-level retries.
- **K6 Run context.** `RunContext`: user id, tenant id, budget, credentials handle, and `permissions` and `memory_scope` as typed fields: `permissions` stays empty until M2 (S3); `memory_scope` (`user`, `tenant` or `agent`) picks the memory scope from the building blocks (F3). Given to `Host.start` or `Harness.run` (default `RunContext()`: no user, tenant, budget or credentials), saved with the run id before any effect, read back on every resume and never re-supplied, and inherited unchanged by every sub-agent. Tools see it as `ToolContext.run_context`, observers as `RunInfo.context`; its budget is one more cost cap (K11, F8) (ADR 0049). The context travels as a value with the run's steps: the host hands it to each agent's runtime, which puts it in every `ToolContext` and passes it to sub-agents; `LangGraphHost` saves it in the entrypoint's input, and a run saved before K6 acts for `RunContext()`. A `budget_usd` that isn't a finite number above 0 is a `ValueError` raised before anything is saved (ADR 0055). A replay (E2) acts for the recorded run context (ADR 0080). From M2 the server fills `user_id` and `tenant_id` from the caller's verified token or API key (S3), never from the request body.
  - **Credentials:** a `CredentialResolver` looks a secret up by handle and name at the moment of use, inside the durable step that needs it (`ToolContext.secret(name)`, the MCP adapter's connection). `EnvCredentials` reads environment variables, filled by `doppler run --`, and treats an empty one as missing; the M2 broker (S4) implements the same protocol. A host takes the resolver as `credentials` (`Harness` passes `EnvCredentials()` by default); a host built without one raises `CredentialMissing` from every `secret` call. `ToolContext` keeps the resolver in a private attribute, never dumped or saved. Only the handle is saved: a secret never enters run state, checkpoints, stores, recordings, traces, events or the model view. A missing secret raises `CredentialMissing`, which the tool step returns as `permanent` whatever the tool's risk, naming the handle and the name but never a value; the resolver's own message and cause are dropped (ADR 0055).
- **K7 Pipeline.** The extension interface: port wrappers (`wrap_tools`, `wrap_model`); pure hooks (`model_view`, `check(call, CheckContext) → Allow | Block | NeedsApproval`); `provides` (capabilities the extension supplies). `CheckContext` holds the tool spec, agent name, effect path and per-tool call counts for this run, never brain state. When several extensions check one call, the most restrictive result wins (`Block` > `NeedsApproval` > `Allow`). Port wrappers and `model_view` run in a fixed stage order. Arguments are validated through the pure `ArgsValidator` port, using the schema's `$schema` if present, else JSON Schema Draft 2020-12. The redact stage exists in M0 and stays empty until F6 fills it in the building blocks (#165). Implements invariants 8–9; fail-closed is checked by `make_agent`: a `write` or `irreversible` tool needs an extension that provides `"ledger"`, a `contained` tool extensions that provide `"ledger"` and `"sandbox"` (F7), a `requires_approval` tool one that provides `"approvals"`. The kernel runs the whole pipeline for every `CallTool`, whatever brain emitted it: the pure checks (allowlist, validate, guardrails, `check`) in the loop; on `NeedsApproval` the kernel itself issues the `AskHuman` (id `<tool effect id>/ask:<n>`); the I/O part (ledger → tool → redact → events) runs inside the tool's durable step. Brains never emit `AskHuman` for tool approval.
- **K8 State.** Each brain declares `State`, a pydantic model with a `v` field, and upgrade functions that run step by step (v1→v2→v3). The transcript is a field of the state that the kernel never reads. JSON-serialisable. Large data is held by reference, never inline in checkpoints.
- **K9 Version stamp.** The host uses the version contract to prepare and recover each agent's state. At run start each agent records a `VersionStamp` (agent, prompt hash, model, tool schema hashes, tool policies, answer schema hash, skill versions, state version) in a durable step at `<agent path>/version`, right after its pin step (C3). A tool policy is the tool's `risk` and `requires_approval`. A paused or crashed run never silently switches version (ADR 0025). A stamp saved before tool policies and the answer schema existed loads with both `None`, so its resume raises `VersionChanged` unless accepted. A run with no stamp record at all (started before the version step) is refused on resume, even with `accept_new_version`; finish it on the code that started it (ADR 0043).
  - **Prompt:** the brain keeps the prompt text in its state at start (`ToolLoopState.prompt`), so a prompt-only change lets the run finish on the old prompt. The stamp keeps the old hash.
  - **Model or tools:** when a run continues, the host stamps the current code and compares. A changed model, tool schema, tool policy or answer schema raises `VersionChanged` with the diff, unless the caller passes `accept_new_version=True`; then the run continues on the new version and the host records the new stamp next to the old one.
  - **State:** a changed state version needs an `upgrades` path (K8) from the recorded version. Without one, `VersionChanged` is raised, and `accept_new_version` doesn't bypass it.
  - **Skills** are pinned (C3), so a skill change never affects a run in flight.
  - Running old and new code side by side is M2b: version-tagged workers (S7, #56, ADR 0086). M2 adds no state-upgrade functions for it (K8's `upgrades` stay as they are); a long-paused run moves to new code by a fork from its last step (S8).
- **K10 Cancel, timeouts, new input (M2a, #177, ADR 0084).** A kernel change: the ticket writes its own ADR and passes the crash suite (invariant 17).
  - **Steer and follow-up** (Pi's two kinds of input; they replace the old enqueue, reject, interrupt and rollback strategies). `Host.send_input(thread_id, message, kind=...)`. A steer joins after the current step: the batch in flight finishes (invariant 4), then the model sees it on its next call. A follow-up waits until the current work finishes: when the root agent would end with a lone `Done`, it gets the follow-up instead and carries on. Input goes to the root agent only.
  - **The inbox.** Input is saved in a durable inbox and read at the next step boundary, inside a durable step that marks what it read under the execution's fence (C6), so a stale executor can't consume it and a kill never loses or repeats it. The read is recorded (E2), so a replay serves the same input. The kernel carries each message as opaque JSON (invariant 15); the brain folds it into its transcript. Input to a paused run waits for the resume; input to a thread with no unfinished run is refused.
  - **Cancel.** `Host.cancel(thread_id)` stops the run at its next step boundary. Model calls in flight are dropped and charged as lost calls by #83's rule (at the request's ceiling, ADR 0078). Tool calls in flight finish and are ledgered (invariant 6), so a cancel never leaves an irreversible call's outcome unknown. The run ends `stopped` with error `cancelled`. Cancelling a paused run ends it and denies its open questions as cancelled (C2).
  - **Timeouts** per run (`timeout_s`) and per model call behave as a cancel, with error `timeout`. A tool's own timeout stays K5's rule.
  - Before the next model call, every tool call left open by a crash gets a synthesised result (`unknown_outcome`), so the transcript stays valid for every provider; a cancel or timeout leaves none open.
- **K11 Cost cap.** Every model call reports `Usage` (input, output, cache read and cache write tokens, and `cost_usd` from P5). `AgentResult.usage` sums a run's calls, sub-agents included. `max_cost_usd` is optional on `make_agent` (markdown key `max_cost_usd`) and on `Host.start` or `Harness.run`; the tighter cap applies. Before each model call the kernel checks the spend so far, and it shares the cap across sub-agents the way it shares the step budget (K4): a child gets what is left when it starts. Calls already in flight can overshoot the cap by at most one model call per running agent. To keep that bound, a capped agent makes one model call per batch: a batch with more than one model call fails that agent before any of it starts (ADR 0045). A spent cap returns `stopped` with error `cost budget spent`, the partial answer, the steps and the side effects that ran or are `unknown_outcome`. With a cap set, a model that has no price fails the run, because the cap can't be enforced. The spend is summed from durable results, so a resumed run counts the same. Replay is free: it makes no live calls, and serves the recorded usage, so a cap stops a replay where it stopped the run. A kernel change (invariant 17, ADR 0027). From M1b the run context's `budget_usd` is a third cap, and the tightest of the three applies (K6, F8).
  - **No re-billing after a kill (M1b, #83):** a kill loses the usage of the model calls in flight, and the resumed run calls again. Across any number of kills the provider bills at most one model call per running agent past the cap: the formal `cost-cap` check passes `BilledWithinBound` with no expected break, and crash scenario X10 counts served calls (ADR 0052).
  - **Call marks (ADR 0062):** the gate hands a capped agent's model call to the host as a `MeteredCall` carrying `left` (what the agent has left under its cap, less its batch's cost shares) and `basis`. Inside the durable step, before the call starts, `ModelStep` saves a durable mark (`CallMarks.mark`, a fenced write); on a re-run every earlier mark at that step is a lost call. Uncapped calls are never marked, and PlainHost passes no marks.
  - **The charge (ADR 0078):** a step that lost `k` calls charges each at its request's ceiling before it calls the model: `CallCeiling.ceiling(request) -> Decimal | None`, an optional protocol beside `ModelPort` in `kernel/ports.py` (`lost_charge(effect, lost, ceiling)`). `PydanticAIModel.ceiling` prices the input at one token per UTF-8 byte of the request's messages and tool specs plus 1,024 tokens of framing, at the dearer of the input and cache-write prices, and the output at the effective `settings["max_tokens"]`, both capped at the window when known. The adapter sends a per-model default when the agent leaves `max_tokens` unset and uses the same limit for the ceiling ([#172](https://github.com/mlu-ai-lab/agent-harness/issues/172)). A model with no price has no ceiling. Without a ceiling a lost call is charged at the basis, and with neither, everything left. If the charge is at least `left`, the step doesn't call: it raises `ChargedFailure(spent=True)` and the agent ends `stopped` with `cost budget spent`, the charge counted. Otherwise it calls again and saves a `ChargedResult` (`usage` the call that answered, `lost` the charge); the gate and observers count `usage + lost` (`step_cost`). A provider failure after lost calls keeps the charge (`ChargedFailure`, not spent). A replay serves a recorded charge without calling.
  - **The basis:** the most one saved model call of the agent has cost, never a charge; a child starts from its parent's. A call that cost nothing is no basis. It is used only when the port gives no ceiling; then it is an assumption, not an upper bound, and a lost call that cost more overshoots by the difference. With a ceiling `BilledWithinBound` holds without that assumption, and a kill during the root's first call no longer stops a run with budget left (#125, #126).
  - **A kept answer is folded without a call (ADR 0103):** the charge, stop and call run within the durable model outcome save. Fresh durable runs use that save independently of C5, and in-flight runs retain their original task layout. A step re-run after a kill that came after its answer was kept gets that answer back and neither charges nor calls, whatever budget it has left; the kept answer is saved with its charge (`ChargedResult.lost`, the calls lost before the one that answered). `just formal`'s `CostCap.tla` checks `KeptAnswerFolded`, `KeptAnswerCalledOnce` and `StopsOnlyWhenBoundSpent`.

### Contract extensions (ring 1)
- **C1 Ledger.** Key = sha256 of (thread id, run id, effect path) (invariant 6), computed over the UTF-8 bytes of compact JSON `[thread_id, run_id, [effect ids…]]` (separators `(",", ":")`, `ensure_ascii=False`); this encoding is fixed, because every stored key depends on it (ADR 0004). Done → return the stored result without calling the tool. Started but unfinished → retry with the same key if `ToolSpec.idempotent` (the external service dedupes), otherwise `unknown_outcome`. Failures: `invalid_args` and `permanent` are stored as done with their error, so a replay returns the same error; a non-JSON result after the side effect ran is stored as done with an error and never cleared; `retryable` clears the key only when the port guarantees nothing was sent; `unknown_outcome` stays started. Lives in the same Postgres as the checkpoints, inside the tool's durable step (invariant 6: a check in a hook outside the step replays its first recorded answer and never sees a half-finished call).
  - Every irreversible tool receives the ledger's idempotency key through `ToolContext` so the external service can deduplicate the call. Without service-side support, a lost lock can still result in one duplicate. [#123](https://github.com/mlu-ai-lab/agent-harness/issues/123)
- **C2 Approvals.**
  - **Request:** run scope, target call id, tool, args, args hash, reason, `expires_at`. **Decision:** approved, args hash, approver, message.
  - **Hash:** full sha256 over canonical JSON of `[tool, args]` (sorted keys, separators `(",", ":")`, `ensure_ascii=False`), encoded as UTF-8. NaN and infinity are `invalid_args`.
  - **Rules:** stale hash → ask again; edited arguments → new approval. The host stamps `expires_at` when it emits the interrupt (`ToolSpec.approval_ttl_s`, default 1 hour) and checks it when the answer arrives; an expired answer is stale. Once a valid decision is recorded the call runs, even after expiry. A denial, or an AG-UI `cancelled` resume, reaches the model as a `permanent` tool error with the approver's message; it never cancels the run (K10).
  - **One pause:** every `AskHuman` pending in a batch, including those of parallel sub-agents, comes out as one pause with all its interrupts. Answers apply by approval id; unanswered ones are asked again in the next pause.
  - **Store:** the host records every decision before resuming, scoped to thread + run id + effect path; when an identical request reappears after a crash, the store answers it.
  - **AG-UI:** a request maps to an `Interrupt`; a `ResumeEntry` maps to our `Decision`.
- **C3 Pinning.** At run start, before `brain.start`, the runtime runs one durable pin step per agent (path `<agent path>/pin`): it snapshots the agent's allowed skills by content hash, its MCP servers' tool lists (M1b, P3) and the built-in memory index (building blocks, F3), and stores the pin under the run scope; `start(task, pins)` receives the catalogue. Reads use the pin even if files change. A new run, on the same or another thread, pins again. The pin step is not a tool, so no model can call it.
- **C4 Permissions.** Each agent has an allowlist of tools and skills. Risk levels: read, contained (acts only inside the run's sandbox, F7; never needs approval), write, irreversible. Optional per-tool call limits per run. Provider-native tools (run by the provider, e.g. built-in web search) bypass the pipeline, so they are off by default; read-only ones only by explicit allowlist, never anything with side effects. Implements invariant 11.
- **C5 Outbox.** AG-UI 1.0 events with unique keys, written inside durable steps. `contract/outbox.py` owns keys, sequence numbers and exactly-once storage of serialised events; `ports/agui.py` is the only module that imports `ag_ui` and does the mapping.
  - **Segments:** the AG-UI `runId` is `<run_id>.<segment>`. `RUN_STARTED`, `RUN_FINISHED` and `SUBAGENT_STARTED` / `SUBAGENT_FINISHED` (suspended) are emitted once per segment; text, tool-call, `TOOL_CALL_RESULT` and `SUBAGENT_FINISHED` (success) once per run. Every key includes the thread and run id.
  - **Mapping:** model text → `TEXT_MESSAGE_*`; tool calls → `TOOL_CALL_*`; sub-agents → `SUBAGENT_STARTED` / `SUBAGENT_FINISHED` (success or suspended); approvals → `RUN_FINISHED` with an interrupt outcome; state shown live (a plan, progress) → `STATE_SNAPSHOT` / `STATE_DELTA`; skill pin → `CUSTOM`.
  - Token streaming is sent live only and not stored; the stored message is authoritative.
- **C6 Thread lock and fencing.** One live execution per thread. `ThreadLock.acquire(thread_id)` returns a `Fence(thread_id, token)`, or raises `ThreadBusy` while another execution holds the thread; the token grows by one on every acquire. Every write an execution makes, to any store or to the LangGraph checkpointer, checks its token against the thread's current one in the same transaction; a stale token raises `StaleFence` and writes nothing. The host runs each execution inside `fenced(fence)`, and each write reads the fence in force (`in_force()`) in its own transaction, so store protocols are unchanged; a write with no fence in force checks nothing. While a fence is in force, `LedgerStore.get` is fenced too: a stale holder that read the new holder's claim could otherwise send an idempotent tool again (formal check `ledger-lock-lost`) (ADR 0060). On Postgres the lock is a session advisory lock on a connection held for the execution, which Postgres drops with the connection even while its holder runs, so the token is what keeps a stale holder out. SQLite keeps ADR 0012's `flock` behind the same interface; the OS never drops it while its holder runs, so a SQLite token never goes stale. Formal property `StaleFenceNeverWrites` (formal-verify `Fence` model, with the token): the `lock-released-while-running` mutant fails without it. M2's leased workers (S7) reuse the token (ADR 0050).

### Ports
- **`ToolSpec`** (kernel type, M0): name, description, input schema, `risk`, `requires_approval`, `idempotent` (default `False`), `timeout_s`, `max_attempts` (default 1), `approval_ttl_s` (default 3600). See the public interface above.
- **P1 Model port.** `PydanticAIModel` in `ports/model.py`: async `complete(ModelRequest) -> ModelResult` over `pydantic_ai.direct`. `ModelRequest`: effect path, messages (opaque JSON to the kernel; `Msg` to the adapter), tools, settings. `ModelResult`: message (a `Msg` as JSON), finish reason, `Usage`, response id, and the model that answered. Raw provider blocks (thinking signatures) are kept losslessly in `ThinkingPart.signature` and `Msg.provider_raw`. `CallLLM.settings["model"]` picks the model per call; otherwise the adapter's default. Fallback (`FallbackModel`) and concurrency limits (`ConcurrencyLimitedModel`) come from Pydantic AI's model wrappers. `strict=True` uses the provider's strict schema mode for tools and the final answer where the provider has one and allows it: models or providers named in `HARNESS_STRICT_OFF` get non-strict schemas, set as configuration and never by retrying a rejected request (ADR 0042). Provider errors map to `ModelFailure(retryable | permanent)` after the SDK's own retries (K5). Not LiteLLM.
  - **Providers:** Claude on Vertex AI first, through Pydantic AI's Anthropic provider with the Anthropic SDK's Vertex client. Credentials are Google Application Default Credentials: no key file, nothing in the repo. Project and region come from environment variables. Ollama (local, with tool calling) is the second provider, added in M1b by config: `PydanticAIModel("ollama:<model>")` goes to Pydantic AI's own Ollama provider, with the base URL from `OLLAMA_BASE_URL` (the OpenAI-compatible root, `http://<host>:11434/v1`; no default, so an unset variable is a `permanent` `ModelFailure` naming it), and no Ollama-specific code outside `ports/model.py` (ADR 0022, ADR 0052, ADR 0056). Providers on an API key (M1b, #55, ADR 0064), each by config through Pydantic AI's own provider: `"google-gla:<model>"` is Gemini on Google AI Studio with the key from `GEMINI_API_KEY` alone; `"anthropic:<model>"` is Claude on Anthropic's API with `ANTHROPIC_API_KEY`; `"openai:<model>"` is GPT on OpenAI's Responses API with `OPENAI_API_KEY`. A missing key is a `permanent` `ModelFailure` naming its variable. A key goes only to its provider's client: never into a message, result, recording, checkpoint or span. Prices come from genai-prices; strict schemas follow ADR 0042 (Gemini's strict mode is `VALIDATED` function calling). A local model has no price, so a run on it can't take a cost cap (K11 fails closed).
  - **Secrets:** a provider that needs an API key gets it from Doppler as an environment variable (`doppler run --`), never from a file in the repo.
- **P2 Tool schemas.** The `@tool` API stays as ADR 0018 defines it. Its schema is `pydantic_ai.Tool(fn).tool_def`'s parameters schema, built by `ports.model.tool_schema` (the one `pydantic_ai` module, invariant 1) and called by `@tool` in `agents/tools.py`. A conformance test pins the schemas of sample tools, so a Pydantic AI upgrade that changes a schema fails the test, and K9 sees the change as a tool version change (ADR 0023).
- **P3 MCP.** Official `mcp` SDK behind the tool port, in `ports/mcp.py` (the one `mcp` module); stdio and streamable HTTP transports. Servers are `MCPServer` objects or entries in `<folder>/mcp.yaml`, read by `Harness.from_dir` through the one `yaml` module (`features/skills.py`); an agent names its servers (`mcp: [name]`) (ADR 0048).
  - **Risk:** every MCP tool is a non-idempotent `write` by default, so the ledger covers it and a crash mid-call gives `unknown_outcome`. Per-tool config marks a tool `read`, `write` or `irreversible`, `idempotent`, or `approval`. Production MCP writes and irreversible tools require approval unless the tool appears in the server's configured `safe_tools`. Explicit per-tool approval still applies. The HTTP server always uses this policy. Postgres also enables it by default for standalone runs, and a standalone SQLite deployment can enable it with `mcp_require_write_approval=True` (#387). An agent that names a server needs the ledger, and pinned approval-gated tools require approvals (invariant 9).
  - **Annotations** (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) are untrusted (invariant 12): `explain()` shows them next to the configured risk, and they never change a `ToolSpec` or any behaviour.
  - **Pinning:** each server's tool list is fetched in the agent's pin step (C3, `Pinner.capture` through `MCPTools.pin`) and stored in `Pins.mcp`, config applied. The host binds the pin to a run-local copy of the agent (`Agent.with_pins`), whose `tools` feed the model, the allowlist (C4), the tool steps, the approval desk and the stamp, so none of them can disagree. Tools added mid-run (`tools/list_changed`) apply to the next run only, and the pinned schemas enter the version stamp (K9); a change to the servers an agent names raises `VersionChanged` on resume. A replay serves the recorded pin (`RecordedPins`) and lists nothing (ADR 0059).
  - **Name clashes:** a name that clashes across servers or with a `@tool` fails at build time (prefixes are F21). At build, `Harness` lists the servers that need no credentials; a credentialed server shows only its configured tools in `explain()`, and an unreachable one doesn't fail the build. With `Harness(..., inspection=RunContext(...))` the build lists the credentialed servers too, for that context: `explain()` shows their tools with annotations, a clash fails the build, a missing credential fails it with `CredentialMissing`, and the context isn't kept (#116, ADR 0080). The pin step checks again, so `with_pins` fails closed on a clash, or on a pinned tool whose guarantee no extension provides.
  - **Routing:** `ToolContext.mcp_server` and `CheckContext.mcp_server` carry the server the run pinned a tool from. `MCPTools.run` routes by it, and `PermissionsExtension(servers=...)` allowlists the tools pinned from those servers, so a resumed or concurrent run stays on the server it pinned.
  - **Credentials:** `MCPTools` resolves a server's credentials for the run's handle right before it opens a connection (K6), inside the durable step. Every list and call opens its own connection and closes it; nothing is shared across runs or shown to the model. A tool listing that contains a resolved secret is `permanent`.
  - **Results:** text, image and resource content map to the tool result parts a `@tool` returns (P6); a resource link stays inert text; an `isError` result is `permanent`. A call is `retryable` with nothing sent until the session is initialised and the request built; after that a `read` tool's failure is `retryable` and any other `unknown_outcome` (K5). Connect and request have timeouts (10 s and 30 s).
- **P4 Observers and tracing.** One `Observer` protocol and one OpenTelemetry adapter module, `ports/otel.py` (`OpenTelemetryObserver`); nothing else imports OpenTelemetry. Export over OTLP/HTTP, no collector, 100% sampling (configurable). Backend-neutral: OpenTelemetry's GenAI conventions, so any OTLP backend works. Backends: Langfuse Cloud for development (self-hosted Langfuse in Docker, `just langfuse`, a pinned version, stays for local work); OpenTelemetry's in-memory exporter for tests (X8); self-hosted Langfuse once real user data flows, set up as a deployment job, not harness code (ADR 0047, ADR 0090).
  - **Protocol:** `run_started(run)`, `effect_started(ctx, effect)`, `effect_finished(ctx, effect, result, usage)`, `run_finished(run, outcome)`, `human_requested(ctx, request)`, `human_resolved(ctx, request, decision)`, where `ctx` is an `EffectContext(thread_id, run_id, path, attempt)`. Every durable step increments a durable attempt counter (keyed by run scope) as its first action; this lands in M0. Callbacks return nothing; their errors are caught and dropped; failed exports never change a result, retry or checkpoint (invariant 18).
  - **Replay:** effect callbacks fire inside the effect's durable step, so a replayed completed step fires nothing. Each physical attempt (including a retry after a crash) gets its own span with `harness.attempt`; attempts of one effect share `harness.effect_path`.
  - **Trace continuity across pauses and workers:** at run start (`Host.start`) the host generates a random 128-bit trace id and saves it with the run: in LangGraph's entrypoint input, next to the run context; PlainHost keeps it in memory. Each agent's span id (64-bit) and start time are allocated in the body of its version step and saved in that step's result, so no new task shifts a paused run's task positions. Hosts hand each agent's `AgentSpan` and stamp to observers through the optional `AgentSpans.agent_span`, right after the version step, every time the agent runs in a process. The span id is the parent of every child span in whichever process runs it; the agent span itself is emitted once, when the agent finishes, with that id and start time. A run saved before this change gets a trace id derived from its run id, and its agents span ids derived from the trace id and their paths. No span stays open across a suspension. Telemetry ids live in runtime metadata, never in brain state (ADR 0061).
  - **Spans:** `invoke_agent` per agent and sub-agent, `execute_tool` per physical tool attempt (current while the tool runs; a killed attempt is never exported), and two point spans per human wait (`approval.requested`, `approval.resolved`, sharing the approval id), emitted only from the optional `HumanWaits` callbacks, at the durable times: when the host stamped the question and when its answer arrived (ADR 0079). A failed tool span gets `error.type` and an error status; the message only with `content=True`. Model `chat` spans come only from Pydantic AI's instrumentation in P1 (`PydanticAIModel(instrument=tracer_provider)`); while a model step runs the observer makes its agent's span current, only inside the optional `EffectScopes.effect_scope` around the call (likewise the tool's span while a tool runs), and `HarnessSpanProcessor` copies our attributes onto spans started under it in `on_start`. A run that raised reaches observers through the optional `RunErrors.run_raised`; the observer then emits every agent span of the run still open in its process, children first, with `error.type` and an error status, the message only with `content=True` (ADR 0079).
  - **Attributes:** standard GenAI names where they exist (`gen_ai.operation.name`, `gen_ai.agent.name`, `gen_ai.tool.name`, `gen_ai.tool.call.id`, model and token usage); ours under `harness.*`: `effect_path`, `attempt`, `thread_id`, version stamp, prompt hash.
  - **Content:** metadata by default (names, ids, effect paths, attempts, models, token usage, cost, status). Prompts, responses, tool arguments and tool results only by explicit opt-in (`OpenTelemetryObserver(content=True)`), after redaction once F6 lands (building blocks, #165): the observer runs its `redactor` over each piece of content before export. Keep trace content disabled until the deployment approves a sensitive-input policy (#386). With it, the observer adds each agent's task and answer (`gen_ai.input.messages`, `gen_ai.output.messages`), each tool call's arguments and result (`gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`) and an approval's arguments; model spans carry content only while `TRACE_CONTENT` names their provider, which that observer sets for the steps it watches.
  - **Export:** `otlp_tracer_provider()` exports over OTLP/HTTP in batches to the endpoint `OTEL_EXPORTER_OTLP_*` names, samples as `OTEL_TRACES_SAMPLER` says (every trace by default) and adds `HarnessSpanProcessor`.
  - **Langfuse** needs no mapping: it shows spans with GenAI model attributes as generations. Any later mapping lives in the adapter, never in the kernel. Engine callback handlers (e.g. Langfuse's LangGraph handler) only for local debugging.
  - **Implementations:** a recording test observer (M0); the E2 `Recorder` (M1a); the OpenTelemetry adapter (M1b). From M1a, `effect_finished` receives `usage` as a `Usage` (K11).
- **P5 Prices.** `ports/prices.py`: `price(model, usage) -> Decimal | None` over `genai-prices`, the one module that imports it. The model adapter sets `Usage.cost_usd` with it for every call; an unknown model gives `None`.
- **P6 Messages.** Our own `Msg` is the stored transcript. Its types live in `contract/messages.py`, and `agents/messages.py` re-exports them as the public import path (ADR 0066); Pydantic AI messages exist only inside the P1 adapter (ADR 0021). `Msg.parts` holds typed parts: text with citations, tool call, tool result, thinking with signature, image and document. Each part type round-trips losslessly through JSON storage and through the provider format and back (test P6), which is the first M1a ticket. `ToolLoopState` v1 runs are upgraded to v2 (K8).
- **P7 Embeddings (M3, #220, ADR 0116).** Pydantic AI embeddings behind our `Embedder` protocol (`contract/embeddings.py`); the adapter, `PydanticAIEmbedder`, is in `ports/model.py`, the one `pydantic_ai` module. Tests and CI use a small local sentence-transformers model, pinned by name and revision, so they need no key. Embedding calls are I/O and run only inside durable steps (invariant 3). `search_metrics` (A4) is the first user; memory search (F3) may use it later.
- **P8 Prompt caching (M3, #222, ADR 0116).** On by default for providers that support it: `PydanticAIModel(..., cache=True)` sends Pydantic AI's `cache` model setting, and `cache=False` turns it off. The cached prefix (tools, system prompt, skills catalogue) stays byte-identical across a run's turns: injected context goes at the end of the model view (F4). Harness `warn_on_cache_busts`'s detection runs from `ports/harness.py` on each call's cache usage; a collapse it can't explain (TTL, compaction) is logged and reported to observers as a `harness.cache_bust` span event. The warning only watches.

### Runtime
- **R1 LangGraph.** Functional API with a checkpointer: SQLite (`SqliteSaver`, M0) or Postgres (`PostgresSaver` from `langgraph-checkpoint-postgres`, M1b) in the same database as the stores, picked by `LangGraphHost(database=...)`: a string starting `postgresql://` is a Postgres URL, any other path or string a SQLite file. `PostgresSaver.setup()` runs once per host inside `one_at_a_time`. The host keeps no SQL of its own; its run, stamp, segment, answer and call-mark tables are stores (`contract/runs.py`, #80), and one execution per thread holds the thread's fence (C6). Each checkpoint save is one transaction that checks the fence, committed before `put` returns (ADR 0057, ADR 0060). Answers are read strictly (`contract.runs.Answer`, `typed`): the host asks with `Answer` as the response schema and both answer stores save only what `typed` accepts. Every model call, tool call and sub-agent is its own `@task`. Each step's result is saved before the next starts: the adapter always passes `durability="sync"` (LangGraph 1.2.17 defaults to `"async"`) and doesn't expose the setting. No LangGraph retry policy on tasks (invariant 13). Idempotency key from thread id + run id + effect path (invariant 6). `ask` → `interrupt()` carrying the request and the sub-agent path, with our `Decision` model as the interrupt's response schema so an invalid answer is rejected and asked again. Control-flow exceptions (pauses) pass through the batch runner.
- **R2 Plain.** In-process, no durability, never pauses: `AskHuman` is answered inline by an injected `HumanPort`. Used by unit tests; excluded from the crash suite.
- **Any new runtime adapter** gives each step a stable identity, saves step results, supports pause and resume, and passes the R1–R2 contract suites and the full crash suite (including parallel sub-agents) before use. Runs in flight finish on the engine they started on. Pydantic AI's engine integrations are the design reference. A DBOS adapter gives each sub-agent its own child workflow (the equivalent of one task per sub-agent).

### Agent layer
- **A1 Tool-loop helper.** A reusable brain: model → pending tool calls → batch; delegate tools become `RunAgent`; every other tool call is emitted as `CallTool` (approval and unknown tool names are the kernel's job, K7); skills: the catalogue from `start(task, pins)` goes into the model view, and `read_skill` (a tool provided by F1) resolves the run's pin itself. The final answer is a `final_answer` tool (`{answer: string}` by default; A3 gives it the agent's output type). From M1a a text-only reply no longer ends the run; A3 nudges the model instead. When the model returns `final_answer` together with other tool calls, the helper runs the other calls first, then emits `Done` with the already-validated answer, without another model call (invariant 4 holds). If any of those calls ends non-ok (denied, an error, `unknown_outcome`), the answer is discarded and the model is called again with the results.
- **A2 Prompts.** Prompt files versioned in `agents/<agent>/prompts/`, or one markdown agent file `<agent>.md` (frontmatter included) hashed the same way, with its file name as the path, loaded by the brain and hashed into the version stamp (K9): sha256 over the sorted (POSIX-style relative path, raw file bytes) pairs; a file there may also override a tool's description (otherwise P2 takes it from the docstring). No hidden framework prompts. A tuned prompt (E10) is swapped in by changing the file, not code.
- **A3 Structured output.** An agent may declare an output type: a Pydantic model (`ToolLoopBrain(output=...)`, markdown `output: module:Class`); without one the answer is a string, as in M0. `final_answer` takes the output type's JSON schema, sent in the provider's strict schema mode when it has one (P1). An answer that fails validation gets the validation error back and up to `answer_retries` retries (default 2). A text-only reply gets up to `text_nudges` nudges asking for `final_answer` (default 1). When either limit is spent, the brain emits `Done(error=...)` and the run ends `failed` with a clear error naming the limit and the last validation error. A valid answer reaches `Done.answer` as JSON (`model_dump(mode="json")`). Both limits are set per agent (ADR 0024).
- **A4 Data tools (M3, #219, #221, ADR 0114).** The data block (`features/data.py` `DataExtension`, agent-file key `data:`) gives an agent two `read` tools whose results carry ids it can cite (F10).
  - **`sql(query)`** over DuckDB (`ports/duckdb.py`, the one `duckdb` module): one view per data file in the agent's `files:` folder (the synthetic news site's files, the GA4 slice). Only a single `SELECT` runs; anything else is `invalid_args`, and DuckDB's own settings (no external access, no extension installs, locked configuration) refuse the same. A result is `{query_id, tables, at, columns, rows, row_count, truncated}`: `query_id` is a short sha256 of the normalised SQL and the data files' content hash; rows past `max_rows` are cut; a query past `timeout_s` is `permanent`.
  - **`search_metrics(text, limit)`** over metric definitions in the dbt Semantic Layer (MetricFlow) YAML format (semantic models with entities, dimensions and measures; simple, ratio, derived and cumulative metrics) in the agent's `metrics:` folder, loaded into our pydantic models through the one `yaml` module. A hit is the metric id (`metric:<name>`), its definition and the SQL its measures resolve to. Ranked by embedding similarity (P7), by keyword without an embedder. A malformed file fails the build, naming file and field.
- **B4 Data agent (M3, #228, ADR 0111).** `examples/data_agent/`: agent files, metric YAML and data only (G6). A lead agent measures the drop, fans out sub-agents per dimension (devices, regions, sections, marketing sources) and a data-quality check, joins their findings and answers with the most likely cause, its size and start date, and what it ruled out. It loads `data:`, `citations: strict`, `guardrails: {redact: true}`, `outputs:`, prompt caching and a cost cap; spend limits come from the Harness. It runs on the synthetic news site (#217) and the GA4 slice (#218).

### Feature extensions (ring 2)
- **F1 Skills.** `SKILL.md` format.
  - **Validation:** name 1–64 characters, lowercase and single hyphens, matching its folder; description 1–1,024 characters; frontmatter errors are reported as invalid skills.
  - **Disclosure:** level 1, names and descriptions in the model view; level 2, `read_skill` (reads the run's pin); level 3, files on demand.
  - **Precedence:** a later source wins, but an untrusted source can never shadow a trusted skill. `allowed-tools` is recorded, never obeyed.
- **F2 Workspace (building blocks, #161, ADR 0071).** The agent file's `workspace:` folder is copied into the run's sandbox at run start. The agent's file tools (read, write, edit, list, grep, glob) are `contained` tools on that copy, borrowed from Harness `FileSystem` with its `allowed_patterns`, `denied_patterns` and `read_only_patterns`; a path outside the copy is refused. Changes reach the real files only through `apply_changes`, an `irreversible` tool that needs approval: it shows the patch between the copy and the real folder in the approval request and applies it once, through the ledger. A patch that changed after approval is a new approval (invariant 7). A real file that changed since the copy fails the apply as `permanent`, naming the file. As built (#161, ADR 0104): `HarnessFileSystem` in `ports/harness.py` runs Harness's `FileSystemToolset` on backends of ours that show the folder at `/workspace` (a local folder, or the copy in the run's sandbox); the copy and each file tool's writes are logged in the `SandboxLog`, so a rebuilt sandbox gets them back; `WorkspaceExtension(folder, *, sandbox, files, approvals)` takes the agent's `SandboxExtension`, the file-tools opener and the approvals store by keyword (layer rule); the approval request shows the patch through `ShowsArgs` (`contract/approvals.py`), read inside the host's ask step, so the hash covers the patch and a changed patch is asked again. Later: shared `/artifacts` across sub-agents, `/skills` and `/memories` mounts.
- **F3 Memory (building blocks, #164, ADR 0074).** A pluggable `MemoryProvider` port (`recall`, `remember`, `forget`); the model uses the `remember` and `recall` tools the memory extension adds.
  - **Built-in provider:** Harness `SqliteMemoryStore` locally and `PostgresMemoryStore` in production, on the stores' database. Its reads are pinned per run (invariant 10): a run reads what its memory held at its start, through the pin step (C3).
  - **External providers:** mem0 first (`ports/mem0.py`, Apache-2.0). At most one is active beside the built-in one. An external provider's reads are saved steps, recorded, so a resume reuses them and a replay serves them with no live call. Honcho's server is AGPL-3.0: only ever a separate service, never vendored.
  - **Rules:** every write goes through the ledger with its idempotency key (invariant 6); `RunContext.memory_scope` (`user`, `tenant` or `agent`) picks the scope through `scope_key`, tenants never mix, and a scope whose ids the run context lacks fails closed; memory text is untrusted (invariant 12); procedural knowledge changes only through skill proposals a human approves. Conformance test M1 runs on the built-in provider and on mem0.
  - **Redaction (#261).** Always redact `remember` text before it reaches any provider, including one supplied through `Harness(memory=...)`. This applies even when agent guardrails are off.
- **F4 Compaction (building blocks, #162, ADR 0072).** The transcript is never rewritten; only the model view changes.
  - **Trims:** Harness `ClearToolResults`, `DeduplicateFileReads` and `ClampOversizedMessages` run as a pure `model_view` step, so a replay builds the same view. `ports/harness.py` runs them on Pydantic AI messages converted by `ports/model.py`, never inside Pydantic AI's agent loop.
  - **Summaries:** a summary is a saved model step. The tool-loop brain emits it as a `CallLLM`, keeps it in its state (`ToolLoopState` v4, upgraded step by step), and builds the model view from the summary plus the recent turns. A replay serves the summary from the recording; a resume reuses the saved one. If summarising fails, the brain falls back to clearing old tool results and keeps running.
  - **Triggers:** a token threshold, and a model-callable `compact` tool (Harness `CompactOnRequest`). Both are off by default and set per agent. The v3-to-v4 migration preserves the threshold decisions of in-flight v3 runs. New runs estimate the trimmed model view and include tool schemas (#251, K1). One compaction layer only, never stacked with provider-native compaction.
  - **Strategy:** from Pi (MIT), a structured summary, the last ~20k tokens kept verbatim, each summary built on the previous one, and cumulative file tracking; from Codex (Apache-2.0), the user's own instructions kept verbatim. The prompt is vendored with attribution (`vendor.toml`, `THIRD_PARTY_NOTICES`). The ticket's first step is a replay bake-off of the Pi-based and Codex prompts on recorded long runs (E2, one change).
  - Injected context (reminders, plans, state) goes at the end of the model view, never into the system prompt, so the cached prefix stays stable.
- **F5 Large outputs (building blocks, #163, ADR 0073).** A tool output over the agent's limit is saved in full in the `RunFiles` store, inside the tool's durable step, keyed by thread, run and effect path. The model receives the head, the tail and the file's path, and reads more with the `read` tool `read_output`, which reads only its own run's files. A replay and a resume see the same file. Harness `ToolOutputLimits` gives the truncation; `RunFiles` takes the place of its `OverflowStore`, so the file lives with the run's stores on either backend. As built (#163, ADR 0097): `LargeOutputsExtension` takes the keyword `cut`, and the Harness passes `harness_limits` (without it, the extension slices by the same sizes); `head_chars + tail_chars` must be under `limit_chars`; a file's path is `outputs/` plus the effect path; `read_output(path, offset, limit)` counts characters; an agent file with `outputs:` gets the tool after its own, and a Brain instance named by `brain:` lists `READ_OUTPUT` itself.
- **F6 Guardrails (building blocks, #165, ADR 0075).** Three borrowed pieces.
  - **Redaction:** Harness `guardrails.detectors` (`secret_data`, `personal_data`) plus Australian patterns (mobiles, TFN-like numbers), behind `Redactor`, fill the redact-result stage: a tool result is redacted before it reaches the model, events or recordings. The same redactor runs on trace content before export (P4); content stays opt-in.
  - **Prompt-injection defence:** Harness `PromptInjectionDefender` checks tool results in the redact-result stage; the agent file says whether a detection warns the model or replaces the result. Structural containment stays the guarantee: untrusted input can't grant tools (invariant 12), and irreversible actions need approval.
  - **Policy hook:** `GuardrailsExtension(policies=...)` runs each `Policy` in the guardrails stage, before approval: `Allow`, `Block` or `NeedsApproval`, the most restrictive winning (K7).
- **F7 Sandbox (building blocks, #160, ADR 0070).** One sandbox per run, behind `SandboxBackend`: Docker by default (Harness `DockerContainerBackend`), E2B by config (Harness `E2BSandboxBackend`, `E2B_API_KEY` from Doppler).
  - **OS-level backend:** Each agent can select a third backend that uses the optional Anthropic sandbox-runtime tool. It uses the same `SandboxBackend` interface and runs contained commands in a private scratch folder per run. Resume reattaches to the folder or rebuilds it from the sandbox log, using ADR 0096's exit-code mismatch handling. If the sandbox cannot start, the run stops with a clear error and never falls back. Network access is off by default, and each agent can allow specific domains. Refusals go to the audit trail when enabled. The kernel needs no change. See [#469 for acceptance tests](https://github.com/mlu-ai-lab/agent-harness/issues/469), [#470 for execution and recovery](https://github.com/mlu-ai-lab/agent-harness/issues/470) and [#471 for network policy and setup docs](https://github.com/mlu-ai-lab/agent-harness/issues/471).
  - **Contained risk:** sandbox commands are `contained` tools: no approval, through the ledger like a write, replayable. A kernel change (invariant 17); the ticket writes its ADR.
  - **Crash safety (option D):** the sandbox's name comes from the run (`sandbox_name`). A resume reattaches to it. Only when it is gone (a reboot, another machine) does the run get a fresh sandbox, into which the run's finished contained commands are replayed from the `SandboxLog` in the order they finished; no model call is repeated.
  - **Boundaries:** no network by default. Anything that leaves the sandbox (network access, copying a file out) is a `write` or `irreversible` tool, through the ledger and approvals; with `network: true`, `run_command` is a `write` tool that needs approval. No secrets enter the sandbox (no environment variables or files with credentials); tools that need credentials run outside it (K6, S4).
  - **Clean up:** the sandbox is deleted when the run finishes, or when it has been idle for `ttl_s` (default 86,400 seconds, #206).
- **F8 Spend.** M1b: the run context's `budget_usd`, set by the caller for the run's user and tenant, enforced as a cost cap (K11).
  - **M3 (#223, arena, ADR 0113): limits per user and per tenant, per UTC day and month**, across runs: `SpendLimit(scope, window, usd, ceiling=None, overrides={})` on the Harness and the server. The ids come from the run context (K6); a limit whose scope id the context lacks fails closed at start.
  - **Counting:** Harness's `spend_limits` stores (`PostgresSpendStore`, `InMemorySpendStore`, and a SQLite twin of its `SpendStore` protocol), adapted in `ports/harness.py`. Each model call's `step_cost` (usage plus any lost-call charge) is added to every matching window inside the model's durable step, once per step and attempt; a replay adds nothing.
  - **At the limit:** before each model call a durable spend check reads the windows. A window at its limit (plus what was allowed) pauses the run at that call with one F9 question in the same pause and store as approvals: "Spend limit reached for <scope> this <window>: $spent of $limit. Allow $X more?" (options allow and stop; `$X` half the limit by default). Allow records the allowance once, by question id; stop ends the run `stopped`, error `spend limit reached` (`just run`'s reason `spend`). A sub-agent's question joins the run's one pause. A tenant-scope spend allowance may be answered only by a tenant admin, as identified by the S3 token role (#230).
  - **Hard ceiling:** by default 2x the limit; reaching it stops the run with no question. Calls in flight overshoot by at most one model call per running agent, as with K11. A kernel change (invariant 17): #223 writes its ADR, passes the crash suite and adds a `just formal` property.
- **F9 Ask user (building blocks, #132, ADR 0076).** One pause mechanism with approvals: a question and an approval are both questions in the same pause, saved in the approval store and answered the same way through `Host.resume`, keyed by id. An approval is the yes/no question about one exact call.
  - **Asking:** the model calls `ask_user`, which the tool-loop brain handles itself, like `final_answer`. A question with no options is a free-text clarifying question. A question with options is a decision question: at least two options, each with what it gets and gives up, exactly one recommended, and optional high, medium or low scores on up to 5 named qualities, most decisive first. A malformed question goes back to the model as `invalid_args`, naming the field and rule.
  - **Answers:** a `Choice`: an option id with an optional note, or free text. It reaches the model as the `ask_user` result: advice, never control. A question expires after 7 days by default; a late answer is stale and asked again.
  - **Sub-agents:** a sub-agent's question joins the run's one pause, with its path, as its approvals do.
  - **Events:** a question leaves through the outbox as an AG-UI interrupt and as an A2UI message (`ports/a2ui.py`, over `a2ui-agent-sdk`), so any A2UI client renders it as a card. Approvals are emitted in A2UI form too. The repo ships one plain text renderer (`render_text`).
- **F10 Citations (M3, #224, arena, ADR 0115).** Strict. Every number in the answer carries a marker, `[q:<query_id>]` for a `sql` result or `[metric:<name>]` for a definition; the citation list gives each query's id, tables and time. Before the final answer is accepted, `check_citations` (`features/citations.py`, pure, over the run's own `sql` results) finds every number and reports one with no citation, one citing a query the run didn't run, and one its query's result doesn't hold at the precision shown; dates, times and numbers copied from the task are exempt. The tool-loop brain sends the problems back to the model as A3 does; after `citation_retries` (default 2) failed tries the run ends `failed`, error `citations failed`. Agent-file key `citations: strict`. `CitationGrader` scores citation correctness in evals with the same checker.

### Server
- **S1 API (M2a, #175, ADR 0082).** FastAPI in `server/`. Resource names and paths are copied from LangGraph Agent Server (threads, runs, stream, resume, cancel); it is not a full clone. Create a thread, start a run, list runs, stream AG-UI events over SSE straight from the outbox (C5), answer an interrupt (S2), send new input and cancel (K10, #179). Each SSE event's id is its outbox sequence number; a client that reconnects with `Last-Event-ID` gets every later event exactly once. In M2a the server runs each run in a task of its own process; from M2b workers run them (S7). The run routes are listed in "Public interface (M2)".
  - **Queued runs.** Start returns the durable run ID when admission commits, saving the start idempotency key in the same transaction. Listing and streaming recognise the queued run before its first outbox event. [#234](https://github.com/mlu-ai-lab/agent-harness/issues/234)
  - **Failed and interrupted runs.** The API reports saved K2 errors as failed across restarts. HTTP resume only answers pauses. S7 recovers leased work and operators use `Host.resume` from the shell for unleased recovery. [#194](https://github.com/mlu-ai-lab/agent-harness/issues/194)
  - **Live memory deletion (#262).** An authenticated host route exposes `Harness.forget` for the caller's tenant and user. Pins, run records and replay receipts follow the existing retention policy.
- **S2 Interrupts (M2a, #175).** `Interrupt` out, `ResumeEntry` in, through C2 and `Host.resume`: the same call `just resume` makes (D3), so an answer from the shell is checked exactly like one over HTTP. The same resume route accepts A2UI `answer`, `approve` and `deny` events and applies the same paused-run, caller and `Host.resume` checks (#256).
- **S3 Auth and tenancy (M2a, #176, ADR 0083).** The server verifies company OIDC tokens (issuer, audience and JWKS from config, so the provider is configurable) with a maintained library (Authlib or PyJWT), and per-user API keys for scripts and CI (stored hashed, revocable). The user and tenant come from the token or key and fill the run context (K6); a request never names them. Every store row carries its tenant and every query filters by it: another tenant's thread or run is a 404. A direct host start on an HTTP-owned thread must supply its owning tenant's context or fail before writing (#391). Each request writes an audit line (who, tenant, route, thread and run, outcome), so the audit trail records who approved what and which run wrote what.
- **S4 Credentials (M2a, #103, ADR 0083).** Per-user tokens are injected into tool calls from the run context, never into the model context. The broker is a `CredentialResolver` (K6), so tools and the MCP adapter don't change when it replaces `EnvCredentials`. It reads per-user and per-tenant secrets from an existing secret manager chosen by config (Google Secret Manager, AWS Secrets Manager or Doppler), each behind its own adapter module. MCP OAuth runs through the official `mcp` SDK; its tokens are stored encrypted per user and tenant. Secrets stay out of run state, recordings and traces (ADR 0049).
- **S5 Triggers (M2b, #181, ADR 0087).** No scheduler inside the harness. One idempotent start route: an `Idempotency-Key` header makes a trigger fired twice start one run. Schedules come from outside tools (Cloud Scheduler, a Kubernetes CronJob, GitHub Actions) calling that route with an API key. Webhooks are checked with the Standard Webhooks library, and the `webhook-id` is the idempotency key.
- **S7 Workers and recovery (M2b, #53, #56, ADR 0086).** Our own small Postgres lease table; no job-queue library and no workflow engine, so the loop stays ours. A worker claims a run with `FOR UPDATE SKIP LOCKED` and holds a short lease, renewed every few seconds. A worker that takes over an expired lease gets a higher fencing number, which is the thread's fence token (C6), so every write under the old lease raises `StaleFence` (ADR 0060); a tool call the old holder already sent can still reach its service (#123). At most one worker holds a thread at a time. Paused runs hold no lease; an answer, new input or a start queues the run again. On takeover the sandbox follows option D: reattach by name, else rebuild by replaying the saved commands (ADR 0070). Crash test X7: a worker killed mid-run, the run finished by a second worker.
  - **Worker retry.** If the host raises without saving a terminal error, the worker persists a retry with backoff before releasing its lease. A matching worker can reclaim the run when due. At the attempt cap the run fails with an error visible to the user. [#235](https://github.com/mlu-ai-lab/agent-harness/issues/235)
  - **Old and new code side by side (#56).** Workers are version-tagged: each claims only runs stamped with its code version. On deploy, old workers drain their runs, then stop (Temporal's worker-versioning idea). A long-paused run moves to new code by `just fork <thread> --from <last step>` (S8). No state-upgrade functions are added.
- **S8 Run inspector (M2b, #51, ADR 0088).** A JSON API and `just inspect <thread>`: a timeline of a thread's steps, tool calls, costs, approvals, version stamps and trace id, listing every `unknown_outcome` side effect for reconciliation; inspecting changes nothing. `just fork <thread> --from <k>` (and `Host.fork`) starts a new run on a new thread from the first k steps (k is the root agent's turn): positional effect paths reuse the saved results, so nothing repeats; the rest runs live on the current code, with its own run scope and version stamp; the original thread is unchanged, and the fork records its source in the audit trail. `LangGraphHost` wraps LangGraph time travel (the checkpoint after turn k, copied into the new thread). `PlainHost` saves no steps, so it forks from the run's recording: E2's replay from step k, moved here from M3. No UI of our own; Langfuse shows the visuals. Editing a paused run's state in place is not in M2 (open question 6).
- **S9 Retention and encryption (M2b, #128, ADR 0089).** A retention window per tenant (default 30 days). A nightly job (`just retention`, or its route, scheduled from outside as S5's are) deletes the contents of every run that ended more than its window ago from every store, call marks (`model_call_marks`) included, and keeps a retention stub per run: its ledger keys (so a retried key still never runs its side effect again), its cost total and its audit lines. The authenticated retention route returns generic success, and operators configured by verified tenant and user IDs also receive the deletion count (#390). Encryption at rest comes from the database. E2 strips known secret patterns from the recorded copy (#386). Per-tenant keys (crypto-shredding) come later, only if needed. Deleting a tenant or a thread on request, and derived memory, are open question 7.

### Upstream tracking
- **T5 (after M2, ADR 0051).** Until then the T3 conformance tests gate every manual bump, and GitHub's security alerts report vulnerable dependencies. Renovate opens dependency PRs, batched weekly; each must pass the T3 conformance tests, the crash suite and the nightly live checks. A weekly job reads `vendor.toml`, checks each upstream path since its recorded commit, and opens an issue with the diff; an agent applies it and opens a PR gated by the same tests. An upgrade touches only the adapter module that imports the library.

### Developer tools (ADR 0065)
Three ideas from the Pi agent's architecture (pi v1.8.0), decided with Mi on 16 Dec 2026. They change no guarantee; none needs an arena. D3 was grilled with M2 and is built in M2a.
- **D1 Layer rule (#145).** The order in section 5, checked by `lint-imports` in `just check` and failing on any violation. `import-linter` is a dev dependency, so invariant 1's one-module rule doesn't apply to it. The ticket moved the message types (P6) to `contract/messages.py`, the lowest layer that may hold them, since invariant 15 keeps message formats out of `kernel/`; `agents/messages.py` re-exports them, so existing imports keep working (ADR 0066). It added the `layers` contract in `pyproject.toml` and the `just layers` recipe, which `just check` runs, in the same PR. Done when `just check` passes and fails on a new upward import (G5).
- **D2 Run from the shell (#146).** `just run <agent> '<ask>' [--json] [--tools pkg.module] [--runtime plain|langgraph] [--model <id>] [--thread <id>]` runs one agent once (with `--thread`, continuing that thread's last done run of the same agent, ADR 0095), for smoke tests, nightly checks and, later, evals, without writing Python.
  - **Agents and tools.** The agent comes from the agent files in `./agents/` of the folder the command runs in (`Harness.from_dir`), and the stores are in `./.harness/`. `--tools pkg.module`, given once per module, imports the module and collects every `@tool` function in it. An agent that names a tool no `--tools` module provides fails closed: exit 1 with the tool's name, before any model call.
  - **Defaults.** The plain runtime (R2); the model the agent file names (the root agent's file must name one without `--model`); `--model` replaces every agent file's model; secrets as for `just live`: API keys through Doppler (`doppler run -- just run ...`), Claude on Vertex through Google ADC, and the same `HARNESS_STRICT_OFF` default. On the plain runtime a run never pauses (R2), so a paused run needs `--runtime langgraph`.
  - The installed `agent-harness` command exposes the same run interface as `just run`. A model named `python:module:factory` loads a local, no-argument factory that returns a `ModelPort`; this works with the bare install. Built-in live providers require the `models` extra.
  - **Output.** Without `--json`, stdout holds the answer only (nothing when there is none); anything else goes to stderr, including why a run isn't done. With `--json`, stdout holds one object, whose extra fields `type` and `is_error` and plain-number `cost` follow Claude Code's `-p --output-format json` result (ADR 0067):
    - `type`: always `result`.
    - `answer`: the answer or partial answer; `null` when there is none, as for a paused run.
    - `status`: `done`, `paused`, `failed` or `stopped`.
    - `is_error`: `true` for `failed` and `stopped`, `false` for `done` and `paused`.
    - `reason`: why a `stopped` run stopped, `cost` (the cost cap, K11: `AgentResult.error` is `cost budget spent`) or `steps` (`max_steps reached` or `run step budget spent`, K2); `null` for every other status.
    - `cost`: what the run has spent on model calls, in US dollars, sub-agents and lost-call charges included: `AgentResult.usage.cost_usd` for a finished run, `Paused.usage.cost_usd` for a paused one; `0` when the run called no model. `null` only when a model the run called has no price.
    - `run_id`, `thread_id`.
    - `requests`, when paused: each pending approval request with its approval id, tool name, arguments and arguments hash.
  - **Exit codes.** 0 `done`, 1 `failed`, 2 `paused`, 3 `stopped`, whichever budget ran out (`reason` says which). A setup failure (a missing tool, agent or model, or a `--tools` module that won't import) exits 1 with one line on stderr and nothing on stdout. A usage error exits 64 (`EX_USAGE`), so a typo never reads as `paused` (ADR 0067).
  - **Spend on a paused run (a kernel change inside #146).** `Paused` gains `usage: Usage`: everything the run has spent up to the pause, so a paused run reports its cost now rather than after it finishes.
    - **Where it comes from.** Each agent's gate already records the cost of every result it receives (`_Gate.usages`): a model step's `step_cost` (its `usage` plus its `lost` charge, ADR 0062), a charged failure's `lost`, and a finished sub-agent's `AgentResult.usage`. Each agent also adds each of those, as it is recorded, to one spend tally for the run's execution (`Tally` in `kernel/subagents.py`), which the host hands to the root agent and the kernel passes down to every sub-agent. The tally keys each cost by its effect path: a finished sub-agent's `AgentResult.usage` replaces what its own gate added below its path, so the child counts once and re-adding a result changes nothing (ADR 0067). A sub-agent that pauses adds nothing as a child result: its own gate has already added its calls. When `LangGraphHost` builds `Paused` (from `start` or `resume`), `usage` is that tally.
    - **Matches the finished run.** The tally sums exactly what `AgentResult.usage` sums, from the same saved results, and no call is in flight at a pause (invariant 4: siblings finish first). So for the same calls, `Paused.usage` equals the finished run's usage minus the calls made after the pause. `cost_usd` follows `Usage`'s own rule: `None` once a call with tokens has no price.
    - **On resume.** The tally is per execution and never stored. A resume replays the run from its start, so the tally re-counts every saved result once from zero (a finished sub-agent's task returns its saved `AgentResult`, a paused one re-runs and its gate counts its saved steps). `Paused.usage` at a later pause is the whole run so far, never added to an earlier pause's figure. The finished run's `AgentResult.usage` counts each call once, as it does today.
    - **Bounds.** It changes no cap, charge or check: the tally only reads the results K11 already counts, it does no I/O, and it isn't saved in state or checkpoints. It is a kernel change, so it needs an ADR (0065) and a passing crash suite (invariant 17), and #146 runs `just formal`'s `cost-cap` check. Tests: U47, X11.
  - **Where it lives.** `agents/cli.py`, `main(argv, *, model=None) -> int`, at the top of the layer rule (it imports `agents/` and `runtimes/`). The recipe calls it with no model, so it builds `PydanticAIModel`; a test hands it a scripted `ModelPort`, as it would hand one to `Harness` (ADR 0067). Cyclopts parses the options and is imported only there (invariant 1). The recipe is in the `justfile`. The README documents it. Tests: U45, U46 (U47 and X11 for the paused spend).
- **D3 Resume from the shell (M2a, #147, ADR 0082).** Grilled with Mi in the M2 grilling (17 Dec 2026). `just resume <thread>` with answers as JSON (`--answers`, `--answers-file`) or flags (`--approve <id>`, `--deny <id> --reason <text>`, `--answer <id> <choice>`), calling `Host.resume`: the same call the HTTP API's resume route makes, so a decision from the shell is bound, scoped and recorded like any other (invariant 7). An id that isn't open in the pause, a deny without a reason or a choice the question doesn't offer is a usage error (exit 64), with nothing applied. The approver is the local OS user, recorded as `shell:<user>`. It runs the LangGraph host on `./.harness/`, like `just run`; the plain host can't resume. Exit codes follow `just run`'s (ADR 0067). In `agents/cli.py`, beside `just run`.
- **D4 Architecture page (#148, blocked by #145).** A Mermaid layer diagram in `README.md` with a reading order: the model port (`ports/model.py`), then `kernel/`, then `agents/`, then `contract/` and `runtimes/`, showing where `features/` and the other `ports/` fit. A fuller standalone HTML page, `docs/architecture.html`, made with the archify skill from `docs/architecture.archify.json` and linked from the README's doc table; it shows both entry points (`Harness` from Python, `just run` from the shell) and the reading order as guided views. Blocked by #145 so both show the message types in `contract/`. The ticket also runs archify's Code Analysis once as a cross-check of the layer rule (not in CI) and files what it finds as issues, or reports none (#154 found no layer violations and filed none).

### Eval building blocks
We build what needs knowledge of the run; Pydantic Evals runs and scores every case in CI, a sample of results goes to Braintrust, and Langfuse keeps the traces (ADR 0112); metrics are borrowed. Cases and scorers live in `evals/<agent>/`, never only in a platform UI. All blocks sit outside the pipeline (invariant 18).
- **E1 Run record (M3, #225, ADR 0116).** `RunRecord` (`contract/records.py`): schema version, thread, run and trace id, the run context's user and tenant ids, input, final answer, citations, every effect (arguments, result, attempts, cost), the outcome (side effects the ledger committed or left `unknown_outcome`), the version stamps, usage and status. A public contract: its JSON Schema is pinned (`contract/records.schema.json`) and RR1 checks it. `Harness.record(run_id)` builds it from what the run saved (recordings, ledger, stamps). Redacted by the guardrails block (F6) before any sink sees it. Exported through an observer: `Harness(..., record_sinks=[...])` hands each finished run's record to every `RecordSink`; a failing sink changes nothing (invariant 18). Braintrust is the first sink (`ports/braintrust.py`, an optional extra): a record with its scores is one experiment row with a link to its Langfuse trace, sampled (every row of the nightly run, or 1 in N) to stay inside the free tier.
- **E2 Record and replay (M1a).** The `Recorder` observer writes every model and tool result as a `Recording`, keyed by (thread, run, path, attempt), from `effect_finished`, so inside the effect's durable step (P4); a replayed completed step records nothing twice. Before saving the recorded copy, the recorder applies the existing secret detector to inputs, model outcomes and effect arguments (#386). Each recording keeps a request hash (model messages, tools and settings, or tool name and arguments), using stripped content for new recordings. `Harness.replay(run_id)` re-runs the agent on a fresh thread with `ReplayModel` and `ReplayTools`, which serve the last attempt of each path and never call out: the recorded outcome with `live_calls == 0` when the stripped data makes the same decisions. A replacement that changes a decision or invalidates a tool call can cause divergence. `replay(run_id, change=[...])` swaps in changed agents (a prompt, model or skill list) and stops at the first effect whose request hash differs, reporting its path as `first_divergence`. Hosts hand each run's task and cost cap to observers that implement `RunInputs`, right after `run_started`, so a run started through `harness.host` replays too. A replay keeps an extension you passed by agent name, but if it has a port wrapper (`wrap_tools` or `wrap_model`) only its `check` and `model_view` run: its wrappers and what it provides are dropped, because the recordings already hold results after them (ADR 0044). `RecordedRun` keeps the run's whole `RunContext` (the handle only, never a secret) and its own `max_cost_usd`, and a replay passes both to `Host.start`, so it acts for the recorded context and the tighter of cap and budget applies again, as in the run; a run recorded before this replays with the tighter of the two as its cap and `RunContext()` (ADR 0055, ADR 0080); a replay serves a recorded pin (`RecordedPins`) and a recorded lost-call charge (K11). `Harness` records every run by default; recordings live in `.harness/harness.sqlite` (git-ignored) with the other stores (ADR 0026). Replay from step k moved to M2b as S8's fork (#51, ADR 0088): on `PlainHost` the recorded paths up to turn k are served and the rest is called live. Promoting a recorded run to an eval case is M3's E3 (#227), for public or synthetic runs only (ADR 0111).
- **E3 Trial runner (M3, #227, ADR 0112).** On Pydantic Evals (`ports/evals.py`, the one `pydantic_evals` module): our cases become its `Dataset`, each trial its task, our scorers its evaluators. `agents/evals.py` `run_trials(harness, cases, scorers, *, trials=1, split="dev")`; `just evals [--agent <name>] [--split dev|held-out|all] [--trials N] [--braintrust]`.
  - **Case:** task, expected outcome or labels, tags (including `held-out`, never used while tuning), and a **frozen environment**: a generator seed and planted cause, regenerated byte-identically per trial and checked against its checksum, or a recorded run whose tool results are served (`Case.from_recording`, public or synthetic runs only); fake services; pinned skill and memory versions. Cases live as YAML in `evals/<agent>/cases/`.
  - **Trials:** N per case, each isolated (fresh thread, stores and data); side-effect tools swapped for fakes through the tool port, and a tool with no fake fails the case at build. Where no fake exists yet, a case may let a model play the tool, marked in the record.
  - **Results:** pass@k and pass^k; paired comparison of two versions with confidence intervals; cost and steps. Capability and regression suites are tagged cases.
  - **Split and CI (CI2, #229):** at least 20 cases per agent, 20% to 30% `held-out`. The development split runs on PRs that change the data agent, `evals/` or the data, citation or eval code (one trial, reporting); every case runs nightly with three trials and goes to Braintrust.
- **E4 Feedback (M2a, #178, ADR 0082).** Ratings and labels on a run id through the server API (a POST on the run), stored per tenant, and sent to Langfuse as scores on the run's trace when tracing is on. A failed send is logged and never fails the request; feedback never changes a run (invariant 18).
- **E5 Scorers (M3, #226).** `Scorer.score(record, expected) -> Score` and `Comparer.compare(record_a, record_b) -> Preference` (`contract/evals.py`), over E1's `RunRecord`. `Score` carries value (0–1), pass/fail, reason, and the grader and judge-model versions. Ours: code graders in `features/graders.py` (exact and numeric tolerance, schema, required and forbidden tools, argument correctness, step and cost budgets, outcome against the ledger), the citation grader (F10), and a rubric judge (`agents/evals.py` `RubricJudge`) that runs as an agent on our model port, so its calls are effects of its own run. A grader that raises gives a failed `Score`; scorers never change a run (invariant 18).

### Later (specify when scheduled)
- **P9** model choice is part of the effect, so replay stays deterministic.
- **F11–F21** each follows the invariants: reminders are pure hooks; the judge (F12) and reviewer (F17) run as ordinary effects; F13 exposes S8's fork to users; F16's plan streams as C5 state events; F20 needs a durable design first.
- **R3 LangSmith Deployment.** Deploys R1's graph; the platform manages checkpoints, our tables stay in our Postgres, and the host logic that re-answers approvals from the store moves into the graph or our server stays in front (open question 4). Passes the crash suite against a real deployment first.
- **A6 and S6 (A2A).** For crossing process or organisation boundaries only; in-process sub-agents stay `RunAgent`. A6: a remote task's id is stored in the ledger under our effect path, so a crash resumes the same task; a remote agent is treated as irreversible unless its card says read-only. S6: each agent publishes an Agent Card; an A2A task maps to one of our runs; `input-required` maps to our interrupts (C2); status updates come from the outbox (C5).
- **E6** each library's metrics wrapped as our `Scorer`, an optional extra imported in one module. **E7** scripted or model-played users and approvers behind `HumanPort`. **E8** an observer sends a sample of production run records for scoring. **E9** the server sends a share of traffic to version B; the stamp records which version ran.
- **E10 Text optimization.** Offline, in `optimize/`: a GEPA adapter whose `evaluate` runs E3 trials or E2 replays with candidate text (prompts, tool descriptions, skill bodies, judge rubrics) and scores them with E5, and whose reflective dataset comes from run records and scorer reasons. Its model calls go through our model port. Output is new versioned files, adopted only by PR after beating the current version on held-out cases; skill changes still need human approval (F3).

## 8. Acceptance

`docs/test-plan.md` is the single source for tests: IDs, layers, markers, fixtures and rules.

- **Written first, by a different agent.** Each milestone starts with T0: Codex writes that milestone's tests against stub interfaces, all strict-xfail. Each ticket turns its named test IDs green.
- **Protected.** `tests/spec/`, `tests/crash/`, `tests/contract/`, `tests/arch/` are owned by Mi (CODEOWNERS); agents only remove `xfail` markers.
- **Done for a milestone:** every test scheduled for it passes on CI with no `xfail` markers left; the crash suite also passes on Mi's machine.

- **Before real users.** Complete the security review after the other pre-deploy changes merge. Record findings and fix high and critical findings before rollout. [#374](https://github.com/mlu-ai-lab/agent-harness/issues/374)

## 9. Milestones

| | Scope | Done when |
|---|---|---|
| **M0** | T0, then: K1–K5, K7, K8, C1–C5, `ToolSpec`, P4 (protocol and test observer), R1 (SQLite), R2, A1, A2 (format), F1, T1, T2, T4 | M0 tests in the test plan pass against the new code |
| **M1a** real models | T0, then: P6 (message parts), P1 (Claude via Vertex), P5, P2, A3, K9, E2 (record, replay, one change), K11 (cost cap); T3 for P1, P2 and P6; L1 | An agent answers through a real Claude model (L1), and that run replays from its recording with zero live calls |
| **M1b** storage and visibility | T0, then: Postgres for every store and R1's checkpointer, with the Postgres stamp log (#80); C6 (fencing); K6 (run context, credential resolver); P4 (OpenTelemetry observer; Langfuse in Docker for development); P3 (MCP); T3 for the stores, P3 and P4; F8 as the run context's budget; K11 with no re-billing after a kill (#83); P1 on Ollama (#54); nightly `just live` in CI on provider API keys, with Workload Identity Federation for Vertex as an optional path (#55) | The crash suite passes on Postgres; traces stay correct across replays, retries and kills (X8, in-memory exporter) |
| **Developer tools** (after M1b; no T0) | D1 (#145) and D2 (#146) in parallel, then D4 (#148, blocked by #145); D3 (#147) moved to M2a | `just check` fails on an upward import (G5); `just run` runs `examples/counter` to done, paused and the missing-tool failure, and a paused run reports what it has spent (U45–U47, X11); the README shows the layer diagram |
| **Building blocks** | T0 (#155), then: the Pydantic AI and Harness bump (#156); reference agents B1–B3 (#157–#159); F7 sandbox with the `contained` risk level (#160), F2 workspace (#161), F4 compaction (#162), F5 large outputs (#163), F3 memory with mem0 (#164), F6 guardrails (#165), F9 ask the user (#132). K10 stays in M2 | Each block is used unchanged by at least two reference agents, through their agent files alone; every building-blocks test passes; L3–L5 pass on a real model and J1–J3 in `just verify` (ADR 0068) |
| **M2a** a run as a service | T0 (#174), then: S1 and S2 (#175), S3 (#176), K10 (#177, arena), S4 (#103), E4 (#178), D3 (#147), one shared Postgres pool (#110), migrations (#92), the HTTP journey (#179) | A run is started, approved, cancelled, given new input and resumed over HTTP (A2, J4) |
| **M2b** operations | T0 (#180), then: S7 leases with fencing takeover (#53, arena), version-tagged workers (#56, arena), S5 (#181), S8 with fork and E2's replay from step k (#51, arena), S9 (#128) | A killed worker's run is finished by another (X7); a run is started on a schedule; an operator can inspect, fork and fix a run; retention jobs run |
| **M3** data agent v1 | T0 (#216), then: synthetic news-site data (#217) and the GA4 sample slice (#218); A4's `sql` (#219) and `search_metrics` (#221); P7 (#220); P8 (#222); F8 per user and tenant, per day and month (#223, arena); F10 strict citations (#224, arena); E1 (#225), E5 (#226), E3 on Pydantic Evals (#227); the data agent B4 (#228); its eval suite, journey and demo (#229). Not split (ADR 0111) | Investigates a metric drop end to end on the synthetic news site's planted cases, and on the GA4 sample slice as the real-data demo, with every number cited and checked and results redacted (A3, J6, L6); ships with at least 20 eval cases in `evals/data_agent/` (frozen environments, a quarter held out) run by Pydantic Evals in CI, the nightly run sent to Braintrust (CI2, G7) |
| **F1** front-end plumbing (before M4) | T0 ([#400](https://github.com/mlu-ai-lab/agent-harness/issues/400)), then W1 and W2 ([#410](https://github.com/mlu-ai-lab/agent-harness/issues/410)), W3 ([#411](https://github.com/mlu-ai-lab/agent-harness/issues/411)), F22 and W4 ([#412](https://github.com/mlu-ai-lab/agent-harness/issues/412)), W5 ([#413](https://github.com/mlu-ai-lab/agent-harness/issues/413)), W6 and W7 ([#414](https://github.com/mlu-ai-lab/agent-harness/issues/414)) | A user signs in, sees streaming chat, approves a card, watches the agent drive a UI SDK component, closes the tab during an action and finds the continued run in history. J7 and one nightly L7 run pass. |
| **M4** experiment agent | See [M4 scope and tickets](#m4-experiment-agent). | An approved campaign can wait through a server restart, stay within its job budget and report one sealed test score. The same agent runs on MovieLens and MIND-small. |
| **F2** Mac and iPhone shells | See [F2 scope and tickets](#f2-mac-and-iphone-shells). | The [F2 acceptance cases](docs/test-plan.md#f2-mac-and-iphone-shells) and the Mac mini and real-push checks pass. |
| **R1** ready for real data | See [R1 scope and tickets](#r1-ready-for-real-data). | The [R1 acceptance cases](docs/test-plan.md#r1-ready-for-real-data) pass with synthetic readers. |
| Later | P9, R3, A5–A6, F11–F21, S6, E6–E10, async sub-agents, external memory adapters other than mem0, memory consolidation, video agent, software factory | — |

### M4 experiment agent

Exercise the harness on a long-running learning-to-rank campaign using public data. Prove that an approved plan can run through durable job waits and server recovery, enforce a compute budget and produce an honest final score. Run the same agent on MovieLens and MIND-small to prove the dataset boundary. See the owner’s decisions and scope in [#421](https://github.com/mlu-ai-lab/agent-harness/issues/421).

The baseline is a LightGBM LambdaRank ranker on MovieLens. Reuse the durable pause and the browser approval and run-history interfaces. The experiment agent changes hyperparameters and feature selections. Its reusable capabilities ship as add-ons. The kernel stays unchanged.

T0 ([#422](https://github.com/mlu-ai-lab/agent-harness/issues/422)) starts after the spec PR merges and writes the strict expected-failure acceptance cases in the [M4 test plan](docs/test-plan.md#m4-experiment-agent). The linked issues define the work and its dependency order.

| Spec ID | Slice | Owning issue | Decisions (ADR) |
|---|---|---|---|
| M4.1 | Durable job launch and local add-ons | [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423) | 0217, 0218, 0221, 0227 |
| M4.2 | Experiment records and final score | [#424](https://github.com/mlu-ai-lab/agent-harness/issues/424) | 0220, 0221, 0226 |
| M4.3 | Planning, approval and job budget | [#425](https://github.com/mlu-ai-lab/agent-harness/issues/425) | 0219, 0222, 0225 |
| M4.4 | Campaign execution and failure handling | [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426) | 0217, 0223, 0224, 0226 |
| M4.5 | Dataset swap | [#427](https://github.com/mlu-ai-lab/agent-harness/issues/427) | 0221, 0223, 0227 |
| M4.6 | Nightly measurement, settings and documentation | [#428](https://github.com/mlu-ai-lab/agent-harness/issues/428) | 0228, 0229 |

Scripted acceptance cases gate PRs. The nightly real-model MovieLens campaign measures gain over the published baseline, cost and steps. M4 uses public data downloaded at test time. Code editing by the agent, live research and cloud runners are deferred. The retro records the gaps this use case found and which became add-ons under the rule of two (ADR 0230).

### F2 Mac and iPhone shells

The [F2 spec issue](https://github.com/mlu-ai-lab/agent-harness/issues/435) defines the scope, deployment boundary and deferred work. [T0 (#436)](https://github.com/mlu-ai-lab/agent-harness/issues/436) starts after the spec PR merges and writes the cases in the [F2 test plan](docs/test-plan.md#f2-mac-and-iphone-shells). The issues below define each slice and its dependencies.

| Spec ID | Slice | Owning issue | Decisions (ADR) |
|---|---|---|---|
| F2.1 | Tailscale sign-in | [#437](https://github.com/mlu-ai-lab/agent-harness/issues/437) | 0233 |
| F2.2 | Mac mini deployment | [#438](https://github.com/mlu-ai-lab/agent-harness/issues/438) | 0232 |
| F2.3 | Mac app | [#439](https://github.com/mlu-ai-lab/agent-harness/issues/439) | 0231, 0234, 0236, 0237 |
| F2.4 | iPhone app | [#440](https://github.com/mlu-ai-lab/agent-harness/issues/440) | 0231, 0234, 0236, 0237 |
| F2.5 | Notifications | [#441](https://github.com/mlu-ai-lab/agent-harness/issues/441) | 0234, 0235, 0236 |

### R1 Ready for real data

The [R1 spec issue](https://github.com/mlu-ai-lab/agent-harness/issues/460) defines the scope and decisions. T0 ([#461](https://github.com/mlu-ai-lab/agent-harness/issues/461)) starts after the spec PR merges and writes the cases in the [R1 test plan](docs/test-plan.md#r1-ready-for-real-data). The owning issues define each slice and its dependencies.

| Spec ID | Slice | Owning issue | Decisions (ADR) |
|---|---|---|---|
| R1.1 | Real-data mode, destination allowlist and audit add-on | [#462](https://github.com/mlu-ai-lab/agent-harness/issues/462) | 0242, 0243, 0249 |
| R1.2 | Stand-in codes, field declarations and detector safety net | [#463](https://github.com/mlu-ai-lab/agent-harness/issues/463) | 0244, 0245, 0246 |
| R1.3 | Runner and admin roles | [#464](https://github.com/mlu-ai-lab/agent-harness/issues/464) | 0248 |
| R1.4 | Erasure and retention | [#465](https://github.com/mlu-ai-lab/agent-harness/issues/465) | 0247, 0250, 0251 |
| R1.5 | Generic GCP deployment profile | [#466](https://github.com/mlu-ai-lab/agent-harness/issues/466) | 0249, 0252 |

**R1.4 follow-up ([#479](https://github.com/mlu-ai-lab/agent-harness/issues/479)).** The existing admin erase route and command return a receipt with confirmed removals and identify each store whose erase-by-code result is pending. The erasure remains scoped to the admin's tenant. A durable job rechecks pending stores after a configurable delay (24 hours by default), deletes any matching data that remains or reappears, and verifies its absence. Record the outcome in the coded audit trail and close the receipt only after every store confirms removal. If a store still holds matching data or absence cannot be verified, leave the receipt open and raise an alert. SQLite and Postgres preserve pending work and confirmed results across crashes and idempotent retries.

The generic GCP profile uses this path for asynchronous trace deletion through the tracing adapter. The [R1 test plan](docs/test-plan.md#r1-ready-for-real-data) exercises the existing seams with synthetic readers and stand-ins.

## 10. Stack (pin; verify on install)

Agent Harness ships as one Python distribution. The bare install includes PlainHost, SQLite stores, Pydantic, PyYAML, JSON Schema and its reference resolver, Cyclopts, the provider-free Pydantic AI Slim base for tool schemas, and GenAI Prices. LangGraph, Postgres, the hosted model providers and other adapters are installable extras. The default dev and CI environment installs `agent-harness[all]`; mem0 retains its separate protobuf 6 environment (ADR 0142).

Python 3.14 · `pydantic` 2.13 · `langgraph` 1.2.17 + `langgraph-checkpoint-sqlite` 3.1.2 + `langgraph-checkpoint-postgres` 3.2.1 · `psycopg` 3.3 (binary, with `psycopg-pool`) · `jsonschema` 4.26.0 · `pydantic-ai-slim` 2.82.0 (with its `openai` and `google` extras: the Ollama and OpenAI providers; Gemini through `google-genai`) · `pydantic-ai-harness` 0.82.0 (requires `pydantic-ai-slim` 2.82.0 exactly; extras `e2b` and `prompt-injection-defender`, #156, ADR 0069) · `mem0ai` and `a2ui-agent-sdk` (building blocks, pinned in their tickets) · Docker (the default sandbox) · `anthropic` 2.3.0 · `mcp` 2.3.0 · `ag-ui-protocol` 1.0.0 · `opentelemetry-sdk` 1.46.1 + `opentelemetry-exporter-otlp-proto-http` 1.46.1 (Langfuse Cloud for development, self-hosted Langfuse once real user data flows; ADR 0090) · `genai-prices` 0.3.0 (moved with Pydantic AI 2.82, ADR 0091) · `pyyaml` · FastAPI · Postgres (one pinned Docker image for tests and CI's service container) + pgvector (later, when memory search needs vectors; M3's metric search keeps its index in process) · Claude on Vertex AI (first provider; `anthropic[vertex]`, Google Application Default Credentials) · Ollama (second provider, M1b, through Pydantic AI's Ollama provider) · Gemini, Claude and GPT on personal API keys (nightly live checks, ADR 0064) · Doppler (secrets for providers with API keys) · `import-linter` 2.17 (dev only, the layer rule D1) · `cyclopts` 5.7.6 (`just run`'s options, D2, ADR 0067) · M2, each pinned in its ticket: Authlib or PyJWT (S3), `standardwebhooks` (S5), `google-cloud-secret-manager` and `boto3` (S4, optional extras), `cryptography` (S4's token encryption), the `langfuse` SDK (E4's scores, optional extra) · M3, each pinned in its ticket: `duckdb` (A4), `pydantic-evals` (E3), `braintrust` (E1's sampled export, optional extra), `sentence-transformers` through `pydantic-ai-slim`'s extra (P7's local model, dev only), `dbt-semantic-interfaces` (MF1, test only), `google-cloud-bigquery` (only if the GA4 slice must be fetched, #218) · later: `autoevals`, `a2a-sdk` 1.x, `gepa`

## 11. Decisions already made

| Decision | Reason |
|---|---|
| Own the agent loop | The owner can read the enforcement path in a kernel of about 2,500 lines. A spike with Pydantic AI's loop passed the crash suite on Temporal and lost parallel sub-agent runs on DBOS. Approval binding, outbox and ledger still needed our contracts |
| Borrow everything that isn't the loop or a guarantee | Write only what no one else has |
| Pydantic AI for model access and tool schemas, not LangChain or LiteLLM | Bake-off: tied on fidelity; Pydantic AI current on SDKs, typed caching, smallest footprint. LangChain failed 4 of 5 schema tests. LiteLLM doesn't retry on overload by default and its installs failed without undeclared dependencies |
| Copy code from one main source; take designs from others | Pieces fit together; one upstream to track |
| Depend for anything external; copy only stable logic, tracked in `vendor.toml` | Provider and protocol changes arrive with a version bump instead of going stale in copied code |
| LangGraph is the engine; DBOS first alternative; Temporal for long waits or scale; Restate or AWS Lambda durable functions if hosting decides it; not Prefect | Familiar and crash-tested; any engine must pass the crash suite. LangSmith Deployment is reachable through the LangGraph adapter (R3) |
| Each sub-agent in its own LangGraph task | LangGraph matches cached results by call order; parallel children swapped results without this |
| Approval store, scoped per run | A crash lost an approval; then a second run reused the first run's approval. |
| Unknown tool names rejected before the tool layer | A model could reach the host's skill-snapshot tool. Pinning is now a runtime step, not a tool (C3) |
| Keep standard Harness defaults and allow explicit embedded opt-outs | Standard runs retain their operational evidence. See #316, #317, #319 and #320 |
| Save the model outcome on every fresh durable run and keep the old layout for in-flight runs | Paid answers can be reused with or without UI output. See #317 |
| Approve protected import-path moves with identical test behavior and preserve kernel-owned observer types and core entry points | The layer rule stays enforceable and the acceptance criteria stay fixed. See #316, #320–#322 |
| Keep K11 allocation and admission in the kernel, with physical-call accounting as a required contract for capped durable live runs | The budget authority is visible in the loop and accounting can be verified at its port. See #318 and #319 |
| Keep the batch runner and fixed pipeline order in the kernel | Ordering and the pause barrier are part of the crash protocol. See #321 |
| Adopted from the frameworks' own practices (Oct 2026 review) | Validate arguments before approval and typed resume values (Pydantic AI, LangGraph); final answer with other tool calls handled gracefully and open tool calls repaired (Pydantic AI); stream reconnection, no secrets in sandboxes (Deep Agents); synchronous checkpoints, no stacked retries, pinned effect paths (LangGraph, Pydantic AI); MCP tool lists pinned per run; provider-native tools off by default; one compaction layer with a fallback; prompt caching in M3 |
| AG-UI 1.0 emitted by us | Exactly-once delivery and sub-agent events; Pydantic AI's adapter is on 1.0 with interrupts but has neither |
| Tracing: OpenTelemetry behind our `Observer` protocol, exported to Langfuse; spans emitted inside durable steps; random trace id persisted per run | One readable contract and one adapter module; vendor-neutral standard, Langfuse as backend by config; correct under replay, retries, pauses and worker changes; engine callback handlers tie tracing to one engine |
| Operations built in (S7–S9) | Crash safety only helps if something resumes runs without a human; debuggability needs a tool to look inside a live run |
| Memory pluggable, built-in always on | The data agent needs past investigations and org knowledge more than user modelling |
| Evals: we build the blocks (E1–E10), Pydantic Evals runs and scores them in CI, a sample goes to Braintrust, metrics are borrowed through adapters | We own what needs knowledge of the run (records, replay, safe trials, scorer interface, trajectory metrics); an open-source runner scores every case without a quota, and Braintrust keeps the comparisons and dashboards for a sample inside its free tier; eval code watches from outside, so it can't change agent behaviour (ADR 0112) |
| A2A only across process or organisation boundaries (later) | In-process sub-agents stay `RunAgent`; our approvals, ledger and outbox stay at the boundary |
| M1 split into M1a (real models) and M1b (storage and visibility) | Each half has one demonstrable "done"; real model calls and replay don't wait on Postgres and tracing (ADR 0020) |
| Our own `Msg` with typed parts is the transcript; Pydantic AI messages only inside the model adapter | Stored runs outlive framework releases, and a round-trip test per part type proves nothing is lost (ADR 0021) |
| Claude on Vertex first, Ollama second | Google credentials need no key file, and the first agent runs on Claude (ADR 0022) |
| Agents write spec PRs; Mi merges them; code PRs auto-merge when every check is green | The spec stays human-approved without Mi retyping a grilling's results (ADR 0028) |
| Postgres for every store, tested in Docker with a fresh schema per test; SQLite stays for unit tests and local runs; both run the same contract tests | Production runs on Postgres, and one suite proves both backends keep the same promises (ADR 0046) |
| Tracing: Langfuse in Docker for development, an in-memory exporter for tests, production backend with M2; metadata only unless content is opted in | Traces leave the run's storage, so content is an explicit choice; the production backend depends on M2's hosting (ADR 0047) |
| MCP tools are non-idempotent writes unless configured per tool; server annotations never change behaviour; tool lists pinned at run start | An unknown remote tool may change something, and annotations are untrusted input (ADR 0048) |
| Run context saved at run start; secrets looked up at use through a resolver, never stored | A resumed run acts for the same user, and a secret never held can't leak into state, recordings or traces (ADR 0049) |
| One execution per thread on Postgres: an advisory lock plus a fencing token checked on every write | Postgres drops an advisory lock with its connection while the holder may still run (ADR 0050) |
| Upstream tracking (T5) after M2; GitHub security alerts meanwhile | The conformance tests already gate manual bumps (ADR 0051) |
| The import order between our packages is a rule checked in CI (`import-linter`), not a convention | Pi keeps its layers apart as separate packages; we keep one package tree, so a check is what stops an adapter importing the agent layer, as `ports/` did before the message types moved to `contract/` (ADR 0065, ADR 0066) |
| `just run` runs any agent from the shell, with JSON output (a stop's `reason`, and the cost so far, a paused run's included) and an exit code per status; resuming from the shell waits for its own grilling | Smoke tests and nightly checks shouldn't need Python; approving writes from a shell touches a fail-closed guarantee, so it is decided separately (ADR 0065, ADR 0067) |
| A building blocks milestone between M1b and M2, proved by three reference agents; a block is done when two of them use it unchanged | Every later agent needs the blocks, and one user can't show a block is general (ADR 0068) |
| Borrow pydantic-ai-harness 0.82 pieces inside thin extensions of ours, never inside Pydantic AI's loop; one `ports/harness.py` | The loop and the guarantees stay ours; G2 allows one module per library (ADR 0069) |
| Sandbox per run with a stable name, rebuilt from its command log when gone; sandbox commands are `contained` | Reattach is exact, a rebuild repeats no model call, and a command that can't leave the sandbox needs no approval (ADR 0070) |
| Workspace changes reach real files only through one approved patch | A crash or a bad edit never touches the user's files (ADR 0071) |
| Questions and approvals share one pause and one store; questions are A2UI cards too | One resume path and one crash story; any A2UI client can render them (ADR 0076) |
| Deep Agents not used as a sub-agent by default | A wrapped agent brings its own checkpoints, approval pauses and stream outside our crash suite. Exception: an existing, working Deep Agents agent when cheaper than rebuilding; it then uses only our wrapped tools, never approval-gated ones, and passes the sub-agent contract test |
| M2 split into M2a (a run as a service) and M2b (operations) | Each half has one demonstrable "done": a run driven over HTTP, then runs that survive a dead worker and can be inspected and forked (ADR 0081) |
| The run API is FastAPI with LangGraph Agent Server's resource names, AG-UI over SSE straight from the outbox; `just resume` and the API share `Host.resume`; feedback is a POST on the run, sent to Langfuse as scores | Familiar names without cloning a platform; the outbox already gives exactly-once replay of a stream; one resume path means one set of checks (ADR 0082) |
| Company OIDC tokens plus per-user API keys; user and tenant come from the token; every store scoped by tenant; secrets from an existing secret manager, MCP OAuth through the `mcp` SDK | Sign-in stays with the company's identity provider and its maintained libraries; a run acts only for its verified caller (ADR 0083) |
| Mid-run input is a steer or a follow-up, saved in a fenced inbox and read at a step boundary; cancel and timeouts stop at the next boundary, dropping model calls (charged) and finishing tool calls (ledgered) | A step boundary is the one place the kernel can change course without breaking invariants 3, 4 and 6; Pi's two kinds cover interrupting and queuing (ADR 0084) |
| One shared `psycopg-pool` per server; migrations as numbered plain-SQL changes plus a version table, as LangGraph's checkpointer does | A long-lived server shouldn't connect per operation; the pattern needs no migration tool and is tested on a fresh and the previous schema (ADR 0085) |
| Workers: our own Postgres lease table, claimed with `FOR UPDATE SKIP LOCKED`, fencing number on takeover; version-tagged workers drain old runs; no job-queue library or workflow engine | The loop and its guarantees stay ours; the fence token already guards every write (ADR 0086) |
| No scheduler inside the harness: one idempotent start route, schedules from outside tools, Standard Webhooks signatures | A trigger fired twice starts one run, and scheduling is a solved problem outside (ADR 0087) |
| Replay from step k moves from M3 to M2 as the inspector's fork; LangGraphHost wraps time travel, PlainHost forks from the recording; no UI of our own | An operator can't fix a run without forking it, and Langfuse already draws traces (ADR 0088) |
| Retention: a per-tenant window, a nightly job that keeps a stub per run; encryption at rest from the database; per-tenant keys only if needed | A kept ledger key still stops a side effect repeating; the database already encrypts (ADR 0089) |
| Tracing stays backend-neutral (OpenTelemetry GenAI); Langfuse Cloud for development, self-hosted Langfuse once real user data flows | Self-hosting is a deployment job, not harness code (ADR 0090) |
| Vertex in the nightly checks through Workload Identity stays parked until a GCP admin can set it up; T5 follows M2 | Nothing in M2 needs it, and the API-key providers already run nightly (ADR 0081) |
| Public and synthetic data only: a seeded news site with one planted cause per eval case; a slice of Google's public GA4 sample as the real-data demo | The repo is public, and a planted cause is the only sure right answer (ADR 0111) |
| Spend limits per user and tenant, per day and month, counted with Harness spend stores; at a limit the run pauses to ask, and a hard ceiling (2x) always stops it | A per-run cap can't stop many runs; one pause mechanism with approvals; the ceiling bounds a careless allowance (ADR 0113) |
| DuckDB behind one read-only `sql` tool; metric definitions in the dbt MetricFlow YAML format behind `search_metrics` | An embedded engine needs no server in CI; a published metric format people already write (ADR 0114) |
| Strict citations: every number checked against its query before the answer is accepted; two failed tries fail the run | An invented number is the data agent's worst failure (ADR 0115) |
| Prompt caching on by default with a cache-bust warning; embeddings through Pydantic AI with a local model in CI; the run record a public, redacted contract | Cost, a key-free CI, and one shape every scorer and sink reads (ADR 0116) |

## 12. Open questions

1. Resolved (ADR 0083): company OIDC tokens, the provider configurable, plus per-user API keys.
2. When async sub-agents land: before or with the video agent.
3. Resolved (ADR 0074): the first external memory provider is mem0. Honcho's server is AGPL-3.0, so it only ever runs as a separate service.
4. If we deploy on LangSmith (R3): re-answer approvals from the store inside the graph, or keep our server in front?
5. Resolved (ADR 0090): backend-neutral OpenTelemetry; Langfuse Cloud for development, self-hosted Langfuse once real user data flows.
6. Editing a paused run's state in place and resuming it (S8's old "edit"): not decided in the M2 grilling, which fixes a run by forking it on changed code. Decide before it is built.
7. Full erasure of a tenant or thread, including derived memory and the treatment of retention stubs, needs a workflow before real user data. Live memory deletion is covered by S1 (#262).
8. Resolved (#230). F8 specifies who may answer a tenant-scope spend allowance.

The transcript question (Pydantic AI messages or our own) is resolved: our own `Msg` (P6, ADR 0021).

## 13. Development workflow

- **Tools:** Orca (one workspace per ticket) and Matt Pocock's skills, with the roles set in `AGENTS.md`: a Claude Code coordinator starts Claude Code workers, each implementing one ticket; difficult tickets go to an arena; Codex writes the acceptance tests. Don't mix in a second workflow or spec framework.
- **Per milestone** (`docs/prompts/milestone-start.md`): `/grill-with-docs` on this PRD for the milestone, ending with the public interfaces fixed → one spec PR with the grilling's changes → `/to-tickets` (GitHub issues with blocked-by edges; each lists its spec IDs and test IDs; T0 blocks the rest) → T0 by Codex, reviewed by Mi → the coordinator starts a worker per unblocked ticket, in parallel → each code PR auto-merges when every check is green. `/diagnosing-bugs` for crash-suite failures; spikes for open questions.
- **Every ticket** runs `just check`, `just verify` and `just formal` before its PR. A third-party "Graphify Formal Verification" check may report on PRs; it is not part of CI and never blocks a merge (ADR 0031).
- **The spec is human-approved:** agents change this file and the test plan only in a spec PR, one per grilling, with a plain-English summary of each decision on top. Mi reviews and merges every spec PR; it is never auto-merged. Code PRs auto-merge when every check is green (ADR 0028).
- **End of a milestone:** a retro and an architecture review (`/retro`, `/improve-codebase-architecture`), written to `docs/retro/<milestone>.md` (ADR 0029).
- **ADRs and `GLOSSARY.md`:** add an ADR for every new decision, one line of reason each, and every new term to the glossary. The coordinator reserves an ADR number for each worker at dispatch; a worker whose number is taken at rebase takes the next free one. An ADR's open edges become GitHub issues (ADR 0030).

## 14. References

- `reference/prototype/` (step7, step8): the prototype of the kernel, LangGraph adapter, ledger, approvals, skills, AG-UI outbox and the crash tests. `step8` supersedes `step7`. Read it; don't import it.
- `reference/spikes/pydantic_ai_trunk/`: the crash suite run against Pydantic AI's own loop on DBOS and Temporal; re-run it on major Pydantic AI releases.
- `docs/background/` (for humans; this PRD wins on any conflict): the decision brief, component evidence, and the Pydantic AI gap map.
