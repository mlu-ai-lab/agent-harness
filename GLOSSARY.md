# Agent Harness

The words used for running AI agents with crash safety: what a brain asks for, how a run is identified, and what a run returns.

## Effects and identity

**Effect**:
A request from a brain for something to happen (model call, tool call, human question, sub-agent, finish). Data, not action.
_Avoid_: action, step (when you mean the request)

**Effect id**:
An effect's name within one turn of one agent, given by position (turn and call index), never by the model's own call id.
_Avoid_: call id (that is the model's id for a tool call)

**Effect path**:
The effect ids of the parent sub-agents plus the effect's own id. The same on every replay and every run of the same scenario.
_Avoid_: execution id

**Thread**:
A conversation that holds one or more runs.

**Run**:
One execution of an agent on a thread, from start to finished, stopped or failed. May pause and resume many times.

**Run id**:
The run's identity, created once when the run starts and kept across every pause, crash and resume.

**Segment**:
One stretch of a run between pauses, counted from 0. What a UI sees as one AG-UI run.
_Avoid_: AG-UI run (when you mean our run), leg

**Pin**:
The versions of skills (and later memory index and MCP tool lists) a run fixed when it started. Every read in that run uses them; a new run pins again.
_Avoid_: snapshot (the act of taking a pin)

**Run scope**:
Thread, run id and effect path together: the identity of one effect in one run. Idempotency keys and approvals are bound to it.
_Avoid_: idempotency key (the key is derived from the run scope)

## Agents

**Brain**:
One agent's pure decision logic and its prompts, tools and skills.

**State**:
A brain's own versioned record of where it is. Holds the transcript but never interprets the kernel's records.

**Transcript**:
The messages of one agent's conversation as they happened. Never rewritten.
_Avoid_: history, model view (the model view is built from it)

**Agent result**:
What an agent returns when its run ends: done, stopped (step or cost budget spent) or failed (a model failure, a model with no price under a cost cap, or the brain gave up: an answer retry or text nudge limit spent), with its answer or partial answer, the steps taken, the usage, and the side effects that ran or have an unknown outcome.

## Approvals

**Approval request**:
A question to a human about one exact tool call in one run scope, bound to a hash of its arguments.

**Decision**:
A human's answer to one approval request: approved or denied, the arguments hash it saw, and who answered. A cancelled answer is a denial.
_Avoid_: resume value, verdict

**Stale decision**:
A decision whose arguments hash doesn't match the request, or that arrived after the request expired. Never executes; the human is asked again.

**Pause**:
A run stopped waiting for humans. One pause carries every open approval request of the run at once.
_Avoid_: interrupt (that is the AG-UI event that announces a pause)

## Tool outcomes

**Unknown outcome**:
A side effect that may or may not have happened. Never retried blindly; reconciled instead.
_Avoid_: timeout (a timeout after sending is one cause of it)

## Models and messages

**Message part**:
One typed piece of a message: text with citations, tool call, tool result, thinking with signature, image or document. The stored transcript is a list of messages made of parts.
_Avoid_: content block (the provider's word), chunk

**Output type**:
The Pydantic model an agent's final answer must match. Without one, the answer is a string.
_Avoid_: response format, schema (when you mean the type)

**Answer retry**:
Another model turn after a final answer failed validation, with the validation error sent back.

**Text nudge**:
A message sent after a reply with text and no tool call, asking the model to call `final_answer`.
_Avoid_: retry (an answer retry follows an invalid answer, a nudge follows no answer)

**Usage**:
The tokens one model call used (input, output, cache read, cache write) and what it cost in US dollars.

## Versions and replay

**Version stamp**:
What one agent in a run ran on, recorded at run start: agent, prompt hash, model, tool schema hashes, skill versions and state version.
_Avoid_: version (alone), pin (a pin fixes skill reads; a stamp records everything)

**Version change**:
A difference between a run's recorded stamp and the current code when the run continues. A model or tool change stops the run unless the caller accepts it; a prompt change doesn't, because the run keeps its prompt.

**Version step**:
The durable step at `<agent path>/version`, right after the pin step, that saves an agent's version stamp and the state its brain started with. Every replay goes on from that saved state.
_Avoid_: start step

**Accepted version change**:
A resume with `accept_new_version=True` that goes on with a changed model or tool schema. The host records the new stamp next to the old one; a state version with no upgrade path is never accepted.

**Recording**:
One model or tool result of a run, stored by thread, run, effect path and attempt, with a hash of its request.
_Avoid_: trace (traces are for watching, recordings are for replay), cassette

**Replay**:
Running a recorded run again from its recordings, with no live model or tool calls.

**First divergence**:
The effect path where a replay with one change first asks for something the recording doesn't hold. The replay stops there.

**Request hash**:
The sha256 of what an effect asked for, in compact, key-sorted UTF-8 JSON: a model call's messages, tools and settings, or a tool call's name and arguments. A replay compares it with the recording's to find the first divergence.
_Avoid_: args hash (that one binds an approval to one call's arguments)

**Live call**:
A call that reaches one of the harness's real model or tool ports. A replay counts them as `live_calls`; a correct replay makes none.

## Budgets

**Step budget**:
The most steps a run and its sub-agents may take together.

**Cost cap**:
The most a run and its sub-agents may spend on model calls together, in US dollars (`max_cost_usd`). Checked before each model call.
_Avoid_: spend limit (that is F8's per-user and per-period budgets)

**Spend**:
What a run and its sub-agents have paid for model calls so far, summed from their saved results. A resumed or replayed run counts the same.

**Cost share**:
What one sub-agent may spend: what its parent had left when the batch started, split evenly among the batch's delegations. Unused share returns to the parent.

## Process

**Spec PR**:
The one pull request per grilling that changes the spec, the test plan and the ADRs. Mi merges it; it is never auto-merged.

**Coordinator**:
The Claude Code bot that starts a worker per unblocked ticket and merges code PRs when every check is green.

**Worker**:
A Claude Code session in poteto mode that implements one ticket in its own Orca workspace.

**Arena**:
Two candidate implementations of one difficult ticket, by Claude Opus and GPT-6.2-Sol, judged by Gemini 4 Neon.
_Avoid_: bake-off (a one-off comparison of libraries)
