# Postgres: every store and the checkpointer

With `Harness(database="postgresql://…")`, every store and LangGraph's checkpointer live in one Postgres schema (the URL's `search_path`). A paused run resumes in another process, a kill inside a resume is resumed again, and each write tool still runs once (ADR 0046, ADR 0057).

## Sub-features

- `postgres-langgraph`: `lead.md` calls `fetch` (a read tool that resolves a secret) and `publish` (an approved write) in one turn, then answers. `start` pauses on the approval. `resume` approves and is killed right after the last model call (`CRASH_AT=after_llm:/llm:1`). A second `resume` finishes. `inspect` reads every table of the schema, then drops it.
- Checks: paused on `publish`; the first resume exits 9; the second finishes with `Published.`; `publish` ran once and only the killed model call ran again; the Postgres ledger holds one `done` entry; `thread_fences` holds token 3 (three executions); the checkpoints and the host's tables are in the schema; no table holds the secret.

## How to get to it (user POV)

- `just postgres`, then `Harness.from_dir(folder, model=..., runtime="langgraph", database=os.environ["TEST_DATABASE_URL"])`.
- `paused = await harness.run(...)`; in another process, `await harness.resume(paused, answers)`.

## Driving it with verify.py

Preconditions:

- `just postgres` has run and `TEST_DATABASE_URL` is exported. Without it the journey fails and names the missing variable.

- Run `$V drive postgres`. Expect `PASS postgres.langgraph`.
- **Proof.** `evidence/postgres.langgraph/verdict.json`; `scratch/postgres-tables.json` holds every row the schema had before it was dropped.

## Gotchas

- Each run makes its own schema (`verify_<hex>`) and drops it in `inspect`. A run that fails earlier leaves its schema behind; it is disposable.
- The killed model call is not charged again here: the agent has no cost cap, so no call marks are kept (ADR 0062).
