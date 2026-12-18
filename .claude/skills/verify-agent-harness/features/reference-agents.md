# Reference agents (J1–J3)

The three agents in `examples/` that prove the building blocks (ADR 0068): a coding agent that fixes a toy project (B1), a recommender on synthetic data (B2) and a chat assistant (B3). An agent author runs each from its agent files and `@tool` module alone, so each journey drives it the same way, with a scripted model, in fresh processes, with one kill and a resume.

## Sub-features

- `coding` (J1, #157): the coding agent asks which fix to use and then fixes its toy project; the project's tests pass in the journey's copy afterwards.
- `recommender` (J2, #158): recommends three unseen items for `user-007`, killed after its second model call and resumed; then reads the whole catalogue, which is over its `outputs:` limit, and reads the shortened middle back with `read_output` (#163); then answers the fixed data question (`Outdoor`) on the same thread. Its data and `data/checks.json` come from `scripts/recommender_data.py`.
- `chat` (J3, #159): three turns on one thread, with a free-text clarification in turn 3; turn 2 is killed before its `calculate` call and resumed in a new process; turns 2 and 3 see the earlier turns in their model views (ADR 0095).
- Each block ticket extends the journeys of the two agents it switches over.

## How to get to it (user POV)

- `examples/<agent>/agents/<agent>.md` is the entry agent, `examples/<agent>/tools.py` its `@tool` module, `examples/<agent>/data/` its data (ADR 0077).
- From the shell: `cd examples/<agent> && just run <agent> '<ask>' --tools examples.<agent>.tools --runtime langgraph`.

## Driving it with verify.py

- `$V drive coding`, `$V drive recommender`, `$V drive chat` (variant `langgraph`).
- Each journey reads `scripts/journeys/<agent>.json`, which the agent's ticket writes:
  - `turns`: a list of `{"task": "...", "script": {"llm:0": {"text": "...", "calls": [["call_0", "tool", {...}]]}, "agent:0.1/llm:0": {...}}}`, one per run on the thread.
  - `crash` and `crash_turn`: the `CRASH_AT` label that kills that turn's first process; a resume in a new process finishes it. With `crash_on_answer: true`, the kill is armed when the journey answers the first pause instead. Labels: `before_tool:<name>`, `after_tool:<name>` and `after_saved:<effect path>` (the scenario's `CrashObserver`, between saved steps), `sandbox:<command>`, or `after_llm:/<effect path>`.
  - `sandbox`: true when the agent's file turns the sandbox on; the journey then gives the Harness a `FakeSandboxBackend`.
  - A turn's `choices` maps question text to the answer's fields. The journey sends them by question id and checks the model saw them.
  - A turn's `sees`: texts every model call of that turn must show, for example an earlier turn's task on the same thread (ADR 0095).
  - `answer` or `answer_contains`: the last turn's answer.
  - `run_files`: `{"<path>": "<text>"}`: a run file the journey saved at that path (large outputs, F5) holds the text, read from `home/harness.sqlite`.
  - `commands`: `{"cwd": "project", "argv": ["python", "-m", "pytest", "-q"]}` entries run in the journey's copy of the agent's folder, each expected to exit 0.
- Checks: every turn ends done (approving each pause), the killed turn finishes after its resume, each turn's model sees its `sees` texts, no model call runs twice within a turn except the call an `after_llm:` kill lost, which runs once more, the last answer matches, each run file holds its text, and each command exits 0.

## Gotchas

- `PENDING` until the agent's folder exists and then until its journey file exists; the line names the ticket.
- The journey copies `examples/<agent>/` into the scratch dir first, so a run never edits the repo's files.
- Each step runs from the copy's folder, as `just run` does: the coding agent's tools work on `./project` until the workspace (#161) roots them at the agent file's folder.
- `coding` kills its turn at `after_llm:/llm:4`, after the edit is saved; the evidence's `executions.log` shows `llm /llm:4` twice and every other call once.
