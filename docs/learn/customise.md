# Customise the harness

Put shared defaults in `harness.toml` in the working directory of the CLI, server or worker. Set `HARNESS_CONFIG` to use a different path. An explicitly named file must exist. The file is optional and can contain just the values you want to change.

    max_steps = 60
    run_step_budget = 250
    max_output_tokens = 3072
    sandbox_idle_ttl_s = 3600
    memory_recall_limit = 8

    [[spend]]
    scope = "tenant"
    window = "day"
    usd = 25

    [retention_days]
    tenant-a = 14

An environment variable overrides its file entry. Use `HARNESS_` plus the uppercase setting name, for example `HARNESS_MAX_STEPS=40`. Explicit agent frontmatter overrides the shared defaults, including an explicit `null` where the agent field accepts it. Keep feature blocks in the agent files. A shared compaction threshold, for example, applies to agents with a `compaction:` block. It leaves compaction off for the others. Restart components after changing the file. Use the same settings on the HTTP process and its workers, and drain in-flight runs on their original configuration before rolling out changes to run behaviour. [Deploy and drain](../deploy-drain.md)

## Agent defaults

These apply to Markdown agents built by the harness. For a custom brain named with `brain:`, configure the model, answer retries, nudges and compaction in that agent's own frontmatter or brain. Python brains, explicit `Agent` instances and custom extensions already have their own settings. [Agent files](building-an-agent.md)

| TOML key | Default | Agent override and trade-off |
| --- | --- | --- |
| `model` | None in frontmatter. The model port supplies its primary model. `just run` needs a model name or an injected port. | `model` or CLI `--model`. Models differ in quality, latency, price and tool support. |
| `max_steps` | 50 per agent | `max_steps`. More steps give an agent more opportunities to finish and more calls to pay for. |
| `max_cost_usd` | No agent cap | `max_cost_usd`. The tighter agent or run cap wins. A tighter cap can stop an investigation early. |
| `timeout_s` | No agent timeout | `timeout_s`. The tighter agent or run timeout wins. A shorter timeout reduces wait time at the cost of finishing fewer long runs. |
| `answer_retries` | 2 | `answer_retries`. More correction attempts can recover malformed structured answers at extra cost. |
| `text_nudges` | 1 | `text_nudges`. More nudges can recover replies that omit the final answer tool. Each can add a model call. |
| `sandbox_idle_ttl_s` | 86,400 seconds | `sandbox.ttl_s`. A shorter idle window frees resources sooner and may require rebuilding a sandbox on resume. |
| `workspace_max_bytes` | 16 MiB | `workspace.max_bytes`, also used for the shorthand `workspace: project`. A larger snapshot takes more copy time and storage. |
| `compaction_threshold_tokens` | No automatic summary threshold | `compaction.threshold_tokens`. Lower thresholds save context earlier and can create more summary calls. |
| `compaction_keep_tokens` | 20,000 estimated recent tokens | `compaction.keep_tokens`. Keeping more raw history costs more input tokens and preserves more detail. |
| `guardrails_redact` | True in an enabled guardrails block | `guardrails.redact`. Redaction masks detected secrets and personal data, which can also remove context from a result. |
| `memory_recall_limit` | 5 results when a `recall` call omits its limit | `memory.recall_limit`. More matches add context and input tokens. A call can still request 1–20 results explicitly. |

## Model, server and worker defaults

| TOML key | Default | Where it takes effect and trade-off |
| --- | --- | --- |
| `run_step_budget` | 500 across the run and its delegates | `Harness.from_dir` and the CLI. An explicit Python `run_step_budget` wins. A smaller shared budget bounds fan-out sooner. |
| `max_output_tokens` | 4,096 | The Pydantic AI model port. An explicit call limit such as agent `max_tokens` wins over a model instance's own default and the shared setting. The adapter respects a known context window. Smaller limits can truncate answers and lower the charge ceiling for a lost call. |
| `reasoning_max_output_tokens` | 8,192 for recognized GPT-5/6, o1/o3/o4 and Gemini 2.5/3/4 families | Same precedence as above. This limit includes billable reasoning where supported. |
| `max_request_body_bytes` | 8 MiB | HTTP request bodies across all routes. `HARNESS_MAX_REQUEST_BODY_BYTES` accepts a positive integer in bytes. Raise the gateway limit alongside it to admit larger payloads. Higher limits allow larger in-memory request bodies. |
| `worker_max_attempts` | 3 failed invocations for one queued run | A versioned worker uses this cap when recovery has no saved terminal outcome. Increasing it gives a transient failure more opportunities to clear and can delay a terminal error. |
| `mcp_safe_tools` | Empty map | In trusted deployment config, `[mcp_safe_tools]` maps a declared server name to an array of exact, reviewed tool names. `HARNESS_MCP_SAFE_TOOLS` takes a JSON object in the same shape. An explicit `safe_tools` on a server in `mcp.yaml` or Python wins, including an empty list. Listing a reviewed write can remove its routine approval prompt. Explicit per-tool approval still applies. [MCP approval policy](add-ons.md) |
| `spend` | No user or tenant windows | CLI and `Harness.from_dir`. Explicit Python `spend=` wins. `HARNESS_SPEND` continues to override the file for the CLI as a JSON array. Each rule has `scope` (`user` or `tenant`), `window` (`day` or `month`) and `usd`. Optional `ceiling` defaults to twice `usd`, `allow_usd` to half, and `overrides` to an empty map of id to USD. Lower limits prompt or stop runs sooner. |
| `retention_days` | 30 days for tenants without an override | `just retention` and the retention endpoint. `HARNESS_RETENTION_DAYS` remains a JSON object of tenant id to days. Shorter windows remove detailed run history earlier. |
| `real_data_retention_days` | 30 days | Default window for runs recorded in real-data mode. `HARNESS_REAL_DATA_RETENTION_DAYS` sets it. A tenant override in `retention_days` takes precedence. |

The run API accepts a cost cap and a timeout per start, and a caller can supply these directly to the Python harness. Use spend windows for aggregate costs and the run or agent cap for a single investigation. [Spend guarantees](guarantees.md)

## Real-data settings

`real_data` defaults to `false`. Set it to `true` in `harness.toml` or use
`HARNESS_REAL_DATA=true`. The destination allowlist groups approved origins by
`model`, `trace`, `storage` and `outbound`. The environment override
`HARNESS_DESTINATION_ALLOWLIST` takes the same mapping as JSON.

    real_data = true

    [destination_allowlist]
    model = ["https://model.example.test"]
    trace = ["https://trace.example.test"]
    storage = ["postgresql://store.example.test:5432"]
    outbound = ["https://readers.example.test"]

Specify the scheme, host and port if the transport declares one. Keep
credentials, query parameters and resource paths in the transport
configuration. The deployment supplies its destination declarations and an
audit sink to `Harness`. Use `harness.real_data_policy.require` before dispatch if an
adapter can select a different origin at runtime. A remote Postgres deployment
specifies a single host and port. SQLite and the local file audit sink need no
network approval.

In real-data mode, an admin can read the active destination allowlist with
`GET /settings` and replace it with `PATCH /settings` using a
`destination_allowlist` object. A replacement must include every destination
the running composition declared as fixed. Changes are audited and apply to that
server process. Update the deployment's configuration to carry a change across
restarts or to other replicas.
[Destination policy decision](../adr/0253-bind-real-data-destinations-at-composition.md)

Load the masking key with `agents.masking_secrets.masking_codes(secret_store, path)`
and pass the returned object to `Harness(masking_codes=...)`. Use the same key
on every worker for stable codes across runs. Supply source definitions through
`personal_sources`. Each source and each `@tool` declares `personal_fields`,
using an empty tuple when it has none. For a tool that reads from a registered
source, set `source` to its name. Put personal identifiers in named JSON fields,
including inside lists or nested objects. The detector also masks common email
and phone formats in text and sends a coded warning to the audit sink.

A tool can accept a code in a declared string argument. The source's lookup
receives the code, the function that computes codes, and the call context.
Use that context to limit the lookup to records the caller can access. Use the
same canonical identifier for lookup and tool results. Start with stores containing
only masked runs and memories. Use declared adapters for personal data sources.
The built-in data, sandbox and client-tool blocks are refused in this mode.
[Source resolution decision](../adr/0255-resolve-codes-in-the-owning-source.md)

## Other places to customise

| Dial | Default and location | Trade-off |
| --- | --- | --- |
| Agent wiring | Markdown frontmatter selects tools, delegates, skills and an optional answer schema or custom brain. Lists start empty, the built-in loop is the default and answers are strings by default. | Changes what the agent can do or return. [Building an agent](building-an-agent.md) |
| Sandbox backend, image and network | Agent `sandbox:`, Docker, backend image and network off. Docker uses `python:3.14.2-alpine3.23` and E2B uses its default template unless configured. | Set `backend: os` to use the host’s system tools in a private scratch directory. Docker and E2B images select the available tools. The OS backend requires the optional `@anthropic-ai/sandbox-runtime@0.0.81` CLI and either macOS Seatbelt or Linux bubblewrap. For setup, per-agent domain allowlisting and approvals, see [Choosing a sandbox backend](sandboxes.md). |
| Workspace source | Agent `workspace:`, off until a folder is supplied. | More files give an agent more context and increase the initial copy. |
| Compaction trims and manual summary | Agent `compaction.trims` defaults to an empty list, `compaction.compact_tool` to false. | Trimming reduces input size. Manual compaction lets the model request a summary. |
| Oversized tool results | Agent `outputs:`, off until `limit_chars`, `head_chars` and `tail_chars` are supplied. | Larger previews retain detail while increasing input tokens. The full output is available via `read_output`. |
| Memory scope and provider | Agent `memory.scope` defaults to user, with a run context override. The Python harness uses its built-in store unless given a provider. | Tenant or agent scope shares memory more broadly. The provider determines persistence and ranking. |
| Injection detection | Agent `guardrails.injection`: `warn`, `replace`, or `off`. Default `warn` in an enabled block. | Replacement reduces what suspicious content reaches the model and can discard legitimate text. |
| Human questions and tool approval | `ask_user` is off until enabled and expires after 604,800 seconds by default. Per-tool `@tool` options set risk, approval, expiry (3,600 seconds), timeout (none), and total attempts (1). | Longer answers remain valid for longer. More eligible tool attempts can ride out transient failures. [Add-ons](add-ons.md) |
| Data reads and citations | Agent `data:` enables files, optional metrics, 200-row results and a 30-second query timeout. `citations: strict` is opt-in. | Larger queries and results use more time and context. Strict citations require supported evidence for figures. |
| Primary model, fallback, concurrency, caching and strict schemas | Python `PydanticAIModel` needs a primary model, has no fallback or concurrency limit by default, and enables caching and strict tools where supported. `HARNESS_STRICT_OFF` defaults to an empty comma-separated list. | Fallback improves availability, concurrency controls load, caching can reduce repeated input charges, strict tools depend on provider support. |
| Stores, runtime and routing | `Harness` defaults to `.harness/harness.sqlite` and the plain runtime. CLI uses the durable runtime for named threads or spend windows unless overridden. Set `HARNESS_DATABASE` for shell stores and `HARNESS_CODE_VERSION` for versioned workers. | Durable execution can resume and recover work. A version tag keeps work on its compatible worker release. [Production](production.md) |
| Authentication, webhooks and MCP servers | Python server composition supplies auth and optional webhook senders. `agents/mcp.yaml` or Python `mcp=` declares MCP servers, credentials, OAuth and tool policies. | Deployment configuration determines which callers and tools a run can use. [Add-ons](add-ons.md) |
| OIDC and credentials | Python `OIDCConfig` requires issuer, audience and a JWKS URL. It defaults to `sub` and `tenant` claims, RS256 and ES256, zero clock leeway, and a key cache of 300 seconds with zero refetch cooldown and a 10-second fetch timeout. The Python harness defaults to environment credentials. Secret manager adapters accept their own naming templates. | Claim and algorithm settings must match the issuer. Cache and timeout settings affect key rotation and upstream load. [Production](production.md) |
| Erasure recheck delay | `erasure_recheck_delay_s` in harness settings or `HARNESS_ERASURE_RECHECK_DELAY_S`. Default 86,400 seconds. | Controls when an async erasure first becomes eligible for a scheduled recheck. [Production](production.md#how-does-an-admin-erase-a-reader-or-preserve-a-case) |
| Tracing and export | Python observers and record sinks are opt-in. CLI enables OTLP when `OTEL_EXPORTER_OTLP_ENDPOINT` or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is set. Trace content defaults to off and `OTEL_TRACES_SAMPLER` defaults to sampling every trace. | More detail helps debugging and increases telemetry volume and exposure. [Production](production.md) |
| Live and nightly models | L6 pins `openai:gpt-6.2-sol` in `tests/live/test_data_agent.py` with the data agent's $0.50 cap. `just live` defaults Vertex to `anthropic-vertex:claude-sonnet-4-6` via `HARNESS_LIVE_MODEL` and pins Ollama to `qwen2.5:3b`. The key-based provider checks have their own environment overrides. | Changing a model changes the quality, cost and comparability of live checks. [Live provider settings](../setup/live-keys.md) · [L6 model decision](../adr/0154-data-agent-nightly-model.md) |

## Internal limits

These are code or adapter defaults. They are listed here for diagnosing behaviour.

| Limit | Default and location | Trade-off |
| --- | --- | --- |
| Worker retry backoff and lease | Delays of 1 second, then 2 seconds with the default attempt cap, doubling for later failures in `ports/postgres.py`. Python `Worker` defaults to a 15-second lease, renews every 5 seconds, polls every 0.2 seconds when idle and waits 1 quiet second before completing a drain. | Shorter intervals recover and claim work faster and put more load on the store. |
| Database and outbox | The Postgres pool starts with one connection and can grow to 16 in `ports/postgres.py`. SQLite waits up to 30 seconds for a busy database in `contract/sqlite.py`. The HTTP outbox reader polls every 0.02 seconds in `server/runs.py`. | Larger pools and faster polling increase database load. Longer waits let more contending writes complete. |
| Sandbox command time and E2B lifetime | 300 seconds per command in `features/sandbox.py`. E2B's sandbox lifetime is 3,600 seconds in `ports/harness.py`. | Short bounds free resources sooner and cut off long commands. |
| Embedded memory bounds | 20 explicit recall results in `features/memory.py`, 1,000 recent entries per built-in pin and 4,000 characters per memory in `contract/memory.py`. | More memory increases pin, query and prompt sizes. |
| Compaction internals | Three recent tool-result pairs kept by the clear-results trim. The summary includes up to 2,000 characters of each tool result and budgets 20,000 tokens for user messages. See `ports/harness.py` and `features/compaction.py`. | Larger summaries preserve detail and use more model context. |
| Inline images | Four images and 5 MiB decoded in total in `contract/run_input.py`, in addition to the request-body cap. | Larger image limits use more upload bandwidth, storage and context. |
| MCP and webhook timing | MCP connects in 10 seconds, requests time out after 30 seconds and pending OAuth flows expire in 600 seconds in `ports/mcp.py`. Duplicate webhook starts wait up to 30 seconds, polling every 0.05 seconds. An unsettled claim is stale after 60 seconds in `server/triggers.py`. | Longer waits accommodate slow upstreams and leave more work pending. |
| Tool strikes and adapter timeouts | The third invalid-argument result per tool per agent run is permanent in `kernel/gate.py`. Secret reads and Langfuse score writes have 10-second request timeouts in `ports/secrets.py` and `ports/langfuse.py`. | Short bounds limit repeat failures and keep a slow upstream from blocking work for as long. |
