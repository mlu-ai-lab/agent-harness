# 0125 · Durable input and cancellation at step boundaries

Status: proposed for #177 (K10). Builds on ADRs 0084, 0062, 0078, 0098 and 0110.

- Append migrations for the inbox, run control and recorded boundaries on both backends. Every row takes the tenant from the thread owner. Reason: migration preserves existing checkpoints and ownership follows the other run stores.
- Serialize senders, readers and terminal decisions on the run row. SQLite uses its fenced writer transaction and Postgres locks that run's row. Reason: a sender racing a successful final answer either contributes to that run or gets a conflict for that run ID.
- Commit the read marks and the boundary's complete result together, including an empty result. Address that record by run scope and boundary path, inside the agent's durable step. Reason: a kill between the store commit and the LangGraph checkpoint can reproduce the same input without moving existing LangGraph task positions.
- Pass opaque JSON only to the root's optional pure `fold_input` hook before a model batch or at a lone `Done`. The tool loop renders strings as user text and other JSON as user text containing JSON. Reason: the kernel remains format-independent and a steer stays behind the preceding tool results.
- Save one stop reason and an absolute run deadline. A model call watches for a stop while it runs. Queued effects stop at the boundary, in-flight tools finish through the ledger, and recovery settles killed tools by C1. Reason: a stop can discard a model response while preserving known tool outcomes.
- Mark capped requests immediately before dispatch and keep a dropped call's failure and charge with the model step outcome. A marked request that was already lost is charged without creating a new mark. Reason: charges survive recovery and a stop before dispatch does not invent another billed call. Use the request ceiling when available, then the prior basis, then the remaining cap, as in ADRs 0078 and 0062.
- Close approval requests with bound denials and store a closure for a question with no fabricated choice. Reason: an open request is settled through C2 and a later answer cannot start a cancelled tool.
- Replay reads boundary outcomes from the recording and serves model and ask outcomes through the established replay ports. Reason: replay uses the original inputs and stop decisions regardless of current inbox contents or wall clock.
- Forks carry the recorded input of their reused turns into the new run. Reason: the first live turn needs the same transcript that produced the reused model and tool results.
- The spend meter watches the same stop signal as other model calls and settles an interrupted call through its journal. Reason: each dropped request counts against the run and its spend windows.
- A live host schedules a paused run's deadline. A reopened host evaluates the persisted deadline on resume. Reason: the deadline survives a restart without requiring a new background worker in K10.
- A checkpoint created before K10 may already contain saved model and tool effects. Freeze empty reads through that prefix, then persist when each agent reaches its first uncached effect. Reason: a steer queued during an existing pause must follow its resumed results and must never change the input of a model call retrieved from the checkpoint.
- The inbox model checks stable empty reads, atomic read marks, fence validation and send versus normal completion. The cost model checks explicit stops in a smaller configuration alongside the existing budget and ceiling checks. Reason: these two commits can be interrupted independently.

Open edges: #128 covers retention of the inbox and its recorded reads with the rest of a run.
