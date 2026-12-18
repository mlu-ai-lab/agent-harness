# 0122 · Inspector and fork as built: a run timeline, time travel by checkpoint id, forks served below the gate

Status: proposed for Mi's review in the #51 PR, 2026-12-18

ADR 0088 decided the inspector and fork from step k, and ADR 0099 fixed their JSON, CLI functions and step numbering. This records how #51 builds them. It was an arena (GPT-6.2-Sol, Gemini 4 Neon, and a Claude Opus seat stopped mid-task); the synthesis note on the PR names the sources.

- **The run timeline.** `TimelineObserver` (`contract/timeline.py`) is an observer (invariant 18) on every Harness run. It notes each step's start and end (kind, tool name and arguments hash, attempt, status, a model call's usage and lost-call charge), each agent's version stamp, span and trace id (`AgentSpans`), and each approval's or question's ask and answer times, with who answered (`HumanWaits`; a question's answer is its option id or text, F9). The rows go in a `timeline` table keyed by thread, run, effect path and kind, carrying their thread's tenant. Reason: PlainHost keeps no stamps or trace id, and no store keeps a read call or an answer's time. Every fact already crosses the observer boundary, so the kernel is untouched.
- **The inspector reads where the facts live.** `agents/inspector.py` `inspect_thread(stores, thread_id, tenant_id=None)` builds ADR 0099's JSON from these sources:
  - runs and statuses from the outbox, as the run API reads them (ADR 0100);
  - agent and run context from the recording (E2);
  - write statuses and `unknown_outcome`s from the ledger, with the rule `side_effects` uses (K4);
  - `forked_from` from the fork log;
  - everything else from the timeline, with approvals and questions (F9) listed apart.

  The CLI prints it as JSON or as text. The route calls it with the caller's tenant. Reason: one function, so the route and `just inspect --json` can't differ (U69).
- **Inspecting never writes.** Before opening any store, `just inspect` reads the database's migration version on a read-only connection, and it refuses a missing SQLite file or a database behind the code. Reason: opening a store migrates, so inspecting an older database would be a write.
- **Step k is turn k.** A path belongs to root turn n+1 when its first id is `llm:n`, `tool:n.i` or `agent:n.i`. A fork reuses model calls, tool calls, sub-agents and questions of turns 1 to k, at any depth. The pin and version steps belong to no turn, so a fork pins again and records its own stamp (`contract/forks.py`). Reason: ADR 0099's definition, and the "new version stamp" U70 asks for.
- **LangGraphHost: time travel by checkpoint id.** A run's steps are tasks of its entrypoint, saved as pending writes of the one checkpoint that holds its input. LangGraph derives each task id from that checkpoint's id, the task's name (its effect path) and its call position, never from the thread. The fork's first checkpoint takes the source checkpoint's id and holds the fork's own input:
  - a new thread, run id and trace id;
  - the source's agent, task, cap, run context and continued state;
  - where the fork came from, with the task ids it may reuse.

  A reused task finds the source's saved result under its own id. Every other task runs live in the fork's run scope. A served result is saved in the fork's own checkpoint as the task returns, so a fork reads its source only until each reused step has run once. Reason: this is LangGraph's own keying, so the checkpoint format is unchanged, no private module is imported, and no result is copied or re-keyed by hand.
- **PlainHost: the recording, served below the gate.** A fork serves each reused model call, tool call and question from the source's recording, at its effect path and whatever its request now hashes to. It is served inside the runtime, below the kernel's gate: the gate's screening still runs, but reused writes never reach the ledger, and reused questions settle as recorded, with no human asked. Reason: this is E2's replay from step k. A changed prompt must still reuse the saved turns, and a reused write must neither run nor claim a new ledger key.
- **A fork spends under the current host's spend limits (F8);** its reused turns call nothing, so they spend nothing. Reason: the fork is a new run on the current code and deployment.
- **A paused batch resumes in the fork.** In the turn a source paused in, a question with no recorded answer is asked again in the fork's run scope, and the calls waiting on it run live. Reason: ADR 0099. `--from <last step>` is how a paused run moves to new code (#56).
- **What a fork records.** The new thread takes its source's owner tenant (ADR 0105). The `forks` table keeps the source (thread, run, k) per fork run. The reused recordings and decisions join the fork's own recording, so the fork replays and forks again. The route's audit line carries the new thread and run (ADR 0105's middleware). Reason: the inspector shows `forked_from`, and a fork is a run like any other.
- **`just fork` forks on the runtime the source ran on** unless `--runtime` says otherwise: a thread with a stamp log ran on LangGraphHost, any other on PlainHost. Reason: `just run` picks plain or langgraph by `--thread`, so no one default fits every source.
- **`Host.fork` implementations take an optional `into`,** the new thread's id. The run API names the thread before the fork's run starts. `Host.fork`'s section 7 signature is unchanged. Reason: the route returns the thread id once RUN_STARTED is in the outbox (ADR 0100), so it has to know which thread to read.
- **The SQLite outbox numbers rows without AUTOINCREMENT.** Six one-statement migrations rebuild the table, and the old counter moves to an insert-only `outbox_floor` (its `tenant_id` column only keeps ADR 0105's every-table rule: no run writes the floor). Each append takes the next number after the highest row and the floor, in the same write transaction as before. Reason: U70 checks that every row the database held before a fork is still there afterwards, and AUTOINCREMENT rewrites `sqlite_sequence` on every append. The floor keeps a number from ever being reused, once a job that deletes the newest rows records its floor (#128). Postgres needs no change.

Section 7 changes for the owner's next spec batch: `agents/inspector.py` `inspect_thread` and `render`; `Harness.fork(thread, *, from_step, into=None)`; `contract/timeline.py` (`Timeline`, `TimelineObserver`) and `contract/forks.py` (`ForkSource`, `ForkLog`, `ForkDiverged`).

Open edges:
- `just fork` doesn't yet stamp the fork with `HARNESS_CODE_VERSION`: that waits for the lease store and workers (#53, #56).
- Retention (#128) must delete timeline and fork rows with their run, and record the outbox floor when it deletes the newest outbox rows.
- Retention must keep a source's checkpoint while a fork of it hasn't yet run its reused steps (a fork started and killed before its first step).
- A LangGraph run started before this change has no timeline rows. The inspector shows its runs, statuses, ledger and recording, but no steps, stamps or trace id.
