# Cost recording and cap

Every model call reports its `Usage` (tokens and `cost_usd` from genai-prices), and `AgentResult.usage` sums a run's calls, its sub-agents' included. With `max_cost_usd` set on an agent (markdown key or `make_agent`) or a run (`harness.run`, `Host.start`), the tighter cap applies. The kernel checks the spend before each model call: a spent cap ends the run `stopped` with error `cost budget spent`, its partial answer, steps, usage and the side effects that ran or are `unknown_outcome`, the root's included. A sub-agent gets what its parent has left when it starts. A replay of a capped run stops at the same step with no live call (K11, ADR 0027, ADR 0040, #49).

## Sub-features

- `cost-plain`: `lead.md` (own cap 0.05, a write tool `note`, delegate `helper`) run on `PlainHost` with a run cap of 0.03. Every model call costs 0.01. The lead's first call writes a note and asks the helper; the helper (share 0.02) writes a note and answers in two calls; the lead stops before its second call.
- `cost-langgraph`: the same run on `LangGraphHost`.
- Both variants check: `stopped` with `cost budget spent`; exactly three model calls (the run's cap beat the agent's); usage sums the helper's calls (300 input tokens, 0.03); both notes listed as side effects; the replay, in a fresh process with a `RaisingModel` and a raising tool, gives the same result with `live_calls == 0`; each note ran once.

## How to get to it (user POV)

- Add `max_cost_usd: 0.50` to an agent file, or pass `make_agent(brain, max_cost_usd=0.50)`.
- `status = await harness.run("lead", task, max_cost_usd=0.03)`; read `status.result.usage` and, when it stopped, `status.result.side_effects`.

## Driving it with verify.py

Preconditions:

- `$V doctor` shows `Harness: implemented`.

- **Plain.** Run `$V drive cost --variant plain`. Expect `PASS cost.plain`.
- **LangGraph.** Run `$V drive cost --variant langgraph`. Expect `PASS cost.langgraph`.
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/cost.<variant>/verdict.json`; `step-01-run.json` holds the stopped status and the model paths, `step-02-replay.json` the replay report.

## Gotchas

- The scripted model answers every call with the test kit's fixed `USAGE` (0.01), so the journey checks the cap's arithmetic, not genai-prices; the `model` journey checks real prices.
- The script has an answer for the lead's second call (`llm:1`). A cap that failed to stop the run would reach it and make a fourth model request, which the model-path check catches.
