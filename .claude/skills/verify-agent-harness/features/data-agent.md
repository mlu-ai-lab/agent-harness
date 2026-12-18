# The data agent: a metric drop investigated with cited numbers (J6)

The data agent (`examples/data_agent/`, B4) investigates a drop in the synthetic news site's traffic: it searches the metric definitions, measures the drop with the read-only `sql` tool, fans out sub-agents per dimension and a data-quality check, and answers with the planted cause, every number cited and checked (F10). It runs under a user day spend limit (F8): at the limit it pauses with a question, and `just resume --answer <id> allow` lets it go on.

## Sub-features

- `data_agent.langgraph`: three steps, each a fresh process in the agent's own copied folder. `start` runs it on LangGraph with a $0.0075 user day limit (`HARNESS_SPEND`), played by a FunctionModel behind `PydanticAIModel` (`tests/data_agent.py`'s `Investigator`), and pauses before delegation. The allowance covers the remaining scripted investigation. `answer` runs `just resume <thread> --answer <id> allow`, killed by `CRASH_AT=model_call:6` mid-investigation. `resume` continues the thread in a fresh process to the end.
- Checks: one spend question (`.../spend:1`) at the pause; the answer step was killed (exit 9); the resumed run is done and its answer carries `[q:<id>]` markers.

## How to get to it (user POV)

- From `examples/data_agent`, set `HARNESS_SPEND` to a JSON list of `SpendLimit` fields and set `model` to your provider's model ID. Start with `just run data_agent 'Why did sessions drop?' --model "$model"`. At the pause, run `just resume <thread> --answer <id> allow --model "$model"` with the same model.

## Driving it with verify.py

- Run `$V drive data_agent`. Expect `PASS data_agent.langgraph`. The verdict records the pause, crash exit code and cited result.
- **Proof.** `evidence/data_agent.langgraph/step-0N-*.json` hold each step's status; the scratch snapshot holds the agent's `.harness/harness.sqlite` dumped as JSON (spend windows, recordings, the question).

## Gotchas

- The model is played generically (it calls every `ask_*` tool it is given), so the journey holds however many sub-agents #228 writes.
- `model_call:<n>` counts calls across processes through `executions.log`.
