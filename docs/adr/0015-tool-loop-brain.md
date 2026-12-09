# 0015 · Tool-loop brain: positional calls, brain-answered calls, prompt files

Status: proposed for Mi's review in #11, 2026-12-09

- A model turn's calls are numbered by their position in the model's message: `tool:<turn>.<i>` or `agent:<turn>.<i>`, where `<turn>` counts the model calls folded so far. Reason: K1 wants positional ids, and one index per call lets `show`, `decide` and `fold` agree on what each call became without storing the batch in state.
- The brain answers two kinds of call itself, as they become no effect: `final_answer`, and a delegate call whose `task` isn't a string. Both get a tool message in call order. A malformed one counts as a failed call. Reason: the kernel validates only `CallTool` arguments, and a `RunAgent` with a bad task should reach the model as `invalid_args`, not start a sub-agent.
- A final answer with sibling calls waits for them. If they all end ok, the next decision is `Done` with the answer. If any doesn't, the model gets every result, and the final-answer call gets a "discarded" reply. Reason: A1, and the transcript keeps one tool message per call, as providers require.
- `final_answer` is in the model's tool list, not in `brain.tools`. Reason: the brain never emits it as a `CallTool`, so the kernel's allowlist shouldn't list it.
- Only the first well-formed `final_answer` in a turn counts. Later ones get an "ignored" reply. Reason: one answer, chosen by position, not by guesswork.
- Tool messages carry a string value as-is, any other value as JSON, a sub-agent's `answer` on success, and `Error (<kind>): <message>` plus the value's JSON on failure. Reason: a stopped sub-agent's partial answer and side effects must reach the parent model (ADR 0010).
- The skill catalogue is built once in `start` from the pins and kept in state, after the prompt in the system message. `SkillsExtension.catalogue` is a static method. Reason: C3 pins it for the run, and a pure brain has the pins but not the extension.
- `show` lists the calls that become effects. The message text and a well-formed final answer go into `text`. Reason: ADR 0014's `Shown` contract.
- A prompt file `tools/<tool name>.md` overrides that tool's description through `Prompts.describe(tools)`, with surrounding whitespace stripped. Prompt files must be UTF-8 regular files. Symlinks and non-UTF-8 files raise. Reason: A2 allows overrides, and a file that can't be shown as text, or that points outside the folder, shouldn't change the hash without anyone seeing it.
