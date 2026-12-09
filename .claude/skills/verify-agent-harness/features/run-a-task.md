# Run a task

An agent developer starts a run on a host and gets back an `AgentResult`. The loop calls the brain's `decide`, runs the batch, and `fold`s until a lone `Done`. It stops at the step budget, or ends `failed` when the model fails, with no kernel retry (K2, K5, U19, U32).

## Sub-features

- `loop-done` runs two model turns and finishes `done` with the brain's answer and step count.
- `loop-budget` stops with status `stopped` when `max_steps` is spent, without making the next model call.
- `loop-model-failure` ends `failed` with the provider's message when the model raises `ModelFailure`, after exactly one call.

## How to get to it (user POV)

- `make_agent(brain, max_steps=...)`, then `PlainHost(Registry(...), model=..., tools=...).start(thread, agent, task)`.
- On a durable runtime the same call goes through `LangGraphHost.start` (see [investigation](./investigation.md)).

## Driving it with verify.py

Preconditions:

- `$V doctor` shows `PlainHost: implemented`.

- **Finish a task.** Run `$V drive loop --variant done`. Prints `PASS loop.done`. `verdict.json` shows status `done`, answer `["first", "second"]`, 2 steps, model paths `llm:0` then `llm:1`, and `executions.log` with each call once.
- **Spend the budget.** Run `$V drive loop --variant budget`. Prints `PASS loop.budget`. Status `stopped`, steps 1, and only `llm:0` was called.
- **Model fails.** Run `$V drive loop --variant model-failure`. Prints `PASS loop.model-failure`. Status `failed`, error `provider down`, and `executions.log` holds `llm /llm:0` once (no retry).
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/loop.<variant>/verdict.json` and `scratch/executions.log`.

## Gotchas

- The brain here is a scripted test brain (`tests/support.py` `ScriptBrain`), not `ToolLoopBrain`. The tool-loop brain is still a stub until #11. Its journey is [investigation](./investigation.md).
- `PlainHost` raises `NotImplementedError` when constructed with a sink, pinner, attempts store or observers, or when started with an agent that has extensions. Those wait for #3–#10. The loop journey passes none.
- The run-wide step budget across sub-agents (U19's second half) is not driven here. It needs `RunAgent` (#6).
