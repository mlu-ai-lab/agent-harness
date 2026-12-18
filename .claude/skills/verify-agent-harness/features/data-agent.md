# The data agent: a metric drop investigated with cited numbers (J6)

The data agent (`examples/data_agent/`, B4) investigates a drop in the synthetic news site's traffic: it searches the metric definitions, measures the drop with the read-only `sql` tool, fans out sub-agents per dimension and a data-quality check, and answers with the planted cause, every number cited and checked (F10). It runs under a user day spend limit (F8): at the limit it pauses with a question, and `just resume --answer <id> allow` lets it go on.

## Sub-features

- `data_agent.langgraph`: three steps, each a fresh process in the agent's own copied folder. `start` runs it on LangGraph with a $0.01 user day limit (`HARNESS_SPEND`), played by a FunctionModel behind `PydanticAIModel` (`tests/data_agent.py`'s `Investigator`), and pauses at the limit. `answer` runs `just resume <thread> --answer <id> allow`, killed by `CRASH_AT=model_call:6` mid-investigation. `resume` continues the thread in a fresh process to the end.
- Checks: one spend question (`.../spend:1`) at the pause; the answer step was killed (exit 9); the resumed run is done and its answer carries `[q:<id>]` markers.

## How to get to it (user POV)

- `cd examples/data_agent && just run data_agent 'Why did sessions drop?'`, with `HARNESS_SPEND` set to a JSON list of `SpendLimit` fields; `just resume <thread> --answer <id> allow` at the pause.

## Driving it with verify.py

- Run `$V drive data_agent`. Expect `PASS data_agent.langgraph`; `PENDING` names the first stub (`#228`'s agent, then #219, #221, #223, #224, #147) until #229 lands.
- **Proof.** `evidence/data_agent.langgraph/step-0N-*.json` hold each step's status; the scratch snapshot holds the agent's `.harness/harness.sqlite` dumped as JSON (spend windows, recordings, the question).

## Gotchas

- The model is played generically (it calls every `ask_*` tool it is given), so the journey holds however many sub-agents #228 writes.
- `model_call:<n>` counts calls across processes through `executions.log`.
