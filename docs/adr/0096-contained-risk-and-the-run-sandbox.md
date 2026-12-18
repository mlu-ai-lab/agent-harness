# 0096 · The contained risk level, and the run sandbox reattached or rebuilt from its log

Status: proposed in the PR for #160, 2026-12-17. Closes ADR 0070's open edge (the exit-code mismatch). A kernel change (invariant 17): the crash suite passes.

## Kernel

- A `contained` tool needs extensions that provide `"ledger"` and `"sandbox"`; `make_agent` fails closed and names the one missing (`required_capabilities`). Reason: invariant 9 for a tool whose world is the sandbox: without the ledger a killed command could run twice, without the sandbox it has nowhere to run.
- The ledger and `_Boundary` take a `contained` call down the `write` path unchanged: claimed before it runs, `unknown_outcome` on a timeout or crash, retried only with `nothing_sent`; no approval. Reason: ADR 0070; one path keeps `Ledger.tla`'s write tool a model of it.
- Every `AgentResult` lists the side effects under its path, a done one too, when its ledger can list; a stopped or failed one still fails closed when it can't (`AgentStep.start`). Reason: ADR 0077 reads contained calls from a done run's `side_effects`, and a ledger with no index (U17) must not fail a run that succeeded.

## The sandbox block

- Two stages. `SandboxExtension` (TOOL, inside the ledger) runs `run_command` in the run's sandbox and appends it to the `SandboxLog` once it returned; its `reattach` stage (APPROVAL, the last before the ledger) gets the run's sandbox for every contained call before the ledger decides it. Reason: on resume the ledger answers the call a kill left `started` without reaching the TOOL stage, so only a stage outside it can reattach or rebuild then (X12, X13).
- The reattach stage is best effort: a backend error there passes the call on, and the TOOL stage reports a sandbox it can't reach as `retryable` with `nothing_sent`. Reason: it must never hide the ledger's answer, and a command that reached no sandbox sent nothing.
- The sandbox is created at the run's first contained call and attached by name on every call; no handle is cached between calls. Reason: an agent that runs no command costs no sandbox, and a cached handle could outlive a sweep.
- A log entry is `{"op": "run", "command", "timeout_s", "exit_code"}`, appended after the command returns and before the ledger's `finish`. Reason: the log records what the sandbox holds, so a kill between the two still replays that command into a rebuild; `op` lets #161 add file writes without a migration.
- With `network: true`, no command is logged, so a rebuilt networked sandbox starts empty. Reason: a networked command is a `write` approved for one send (invariant 7); replaying it would send it again without approval.
- The index marks a sandbox building from before its create until its replay ends. An attach that finds one still building deletes it and rebuilds. Reason: a kill mid-replay leaves a sandbox that exists but lacks the later commands, and attaching it would silently lose them.
- Exit-code mismatch: a rebuild replays every logged command in finish order and keeps the rebuilt sandbox. The next call that would run in it fails once as `permanent`, naming each command whose exit code differs and saying that call did not run; later calls run normally. The reattach stage never raises it, so a call the ledger answers (a stored result, or `unknown_outcome` for a killed one) keeps that answer. Reason: the model must learn its world changed before it acts on it, failing every later call would strand the run, a ledger answer must never be hidden, and stdout isn't compared because timestamps change it on every run. The notice is held in memory, so a kill before the next call loses it.
- `run_command` stops a command after 300 s; a stopped command returns exit code 124 with its output so far. Reason: its outcome is known, so it is a result the model reads and the log replays, not an error.
- `sandbox(scope)` is public: the run's sandbox, attached or rebuilt as `run_command` gets it. Reason: the workspace block (#161) needs the same sandbox for its contained file tools.
- `sandbox_name` is `harness-` and 32 hex digits of the sha256 of `[thread_id, run_id]` in the idempotency key's JSON encoding. Reason: stable, lowercase, a valid Docker name, DNS label and E2B metadata value, and neither id can stand in for the other.
- Agents that can share a run, through delegation, must agree on `sandbox:`'s backend, image and network; the Harness refuses them otherwise. Reason: one sandbox per run, and a networked delegate's sandbox would let its parent's unapproved commands reach out.

## Backends (`ports/harness.py`)

- Docker: Harness `DockerContainerBackend` creates the container, labelled `agent-harness.sandbox=<name>`, then we `docker rename` it to the name and attach with `ref=`; `delete` also removes every container with the label. Reason: Harness keeps its keep-alive, process limit and PID tmpfs, which a copied `docker run` would have to track; a kill between create and rename leaves only a labelled container, which `delete` finds.
- E2B: we create the sandbox with the E2B SDK (the name in `metadata`, `allow_internet_access`, a 3,600 s lifetime after which E2B kills it) and hand it to Harness `E2BSandboxBackend`; attach and delete find it by metadata. `ports/harness.py` is also `e2b`'s one module (G2). Reason: Harness's backend sets no metadata, and E2B's lifetime caps a sandbox no sweep reaches.
- Files go through Pydantic AI's `Workspace`: Docker's over commands, E2B's native. `ports/model.py` gains `workspace`, `workspace_ref` and `workspace_gone`. Reason: Harness's backends take Pydantic AI types, and `ports/harness.py` never imports `pydantic_ai` (ADR 0069).
- With `Harness(sandbox=None)`, one `DockerSandbox(image=...)` or `E2BSandbox(template=...)` per backend and image; `DockerSandbox`'s default image is `python:3.14.2-alpine3.23`. Reason: section 7's default, on the pinned image SB1 runs, so a rebuild replays on what the run started on.

## Clean-up

- `SandboxIndex`, optional beside `SandboxLog` as `LedgerIndex` is beside `LedgerStore`, records each sandbox the harness creates: name, backend class and expiry. `SQLiteSandboxLog` and `PostgresSandboxLog` implement both. A sandbox is tracked before it is created. Reason: `SandboxBackend` lists nothing, and tracking first means a kill mid-create leaves a row the sweep cleans.
- `Harness.run` sweeps the expired sandboxes on its backends before it starts a run (`features.sandbox.sweep`); `run` and `resume` delete a finished run's sandbox (`release`). A failed delete is logged and stays tracked for the next sweep. M2's retention job can call `sweep`. Reason: ADR 0077's trigger, and a clean-up error must never hide a finished run's result.
- A sandbox expires `ttl_s` after its run last used it (prd.md's default, 3,600 s): each attach moves the expiry. Reason: the sweep is for runs that never finish (F7), and a sliding expiry keeps it from deleting a working run's sandbox under it without a thread lock; a run paused past `ttl_s` is rebuilt on resume (option D). The issue comment's 24 h disagrees with prd.md, and the spec wins until Mi decides.
- The sweep deletes each expired sandbox on its own; one that can't be deleted stays tracked for the next sweep. Reason: one stuck container must not keep the rest alive.
- The run id and expiry live in the harness's index, not in container labels or E2B metadata; the container carries only its name label. Reason: section 7's `SandboxBackend.create(name, *, network)` carries neither, and the sweep reads the index; labels would need a spec change for a second copy of the same facts (issue #160's comment asked for labels).
- A replay gives each sandboxed agent a stub that provides `"sandbox"` and runs nothing, so the recording answers `run_command`. Reason: E2; a replay touches no sandbox.

Rejected: a cached handle per run (stale after a sweep), executing `run_command` in the Harness's tool port (a second routing path, and only the Harness would get it), and comparing stdout on a rebuild (never equal for commands that print times).

Open edges:

1. A TOOL-stage extension that answers a tool itself (`run_command`, as `read_skill` already does) sits above the REDACT stage's wrappers, so F5's large outputs and F6's redaction don't see its results until #163 or #165 places them (#205). Closed by ADR 0124: its results now pass the later stages' wrappers.
2. The reference agents can switch to the sandbox only with #161: the coding project and the recommender's data reach the sandbox through the workspace, and pandas needs an image that has it, since the sandbox can't install it (noted on #161).
3. The default `ttl_s`: prd.md's 3,600 s or the issue comment's 24 h (#206).
