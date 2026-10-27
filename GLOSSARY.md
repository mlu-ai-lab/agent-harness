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
What an agent returns when its run ends: done, stopped (step budget spent) or failed, with its answer or partial answer, the steps taken, and the side effects that ran or have an unknown outcome.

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
