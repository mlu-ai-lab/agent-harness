# How do evals, replay and run records fit together?

## What does replay tell me?

`Harness.replay(run_id)` reruns decisions with recorded model and tool results and recorded human answers. It stops at the first effect whose request diverges and reports its path. Try a change by supplying an agent replacement by name. Replay runs in an isolated host over the recorded inputs and uses no live provider calls. Replay also works from the bare wheel without the UI extra. A fork instead reuses the first k turns and runs later turns live. An HTTP caller can fork a run only if its saved tenant and user match their own. [Harness.replay](../../agents/harness.py "symbol:Harness.replay") · [ADR 0044](../adr/0044-replay-edges-closed.md) · [ADR 0122](../adr/0122-inspector-and-fork-as-built.md)

The [replay report](../../ports/replay.py "symbol:ReplayReport") gives the caller the outcome, divergence location and live call count.

```python
class ReplayReport(BaseModel):
    result: AgentResult | None  # None when the replay stopped at a divergence
    first_divergence: tuple[str, ...] | None
    live_calls: int
```

[View on GitHub](../../ports/replay.py "symbol:ReplayReport")

## What can I grade from a run record?

`Harness.record(run_id)` builds a public record for a finished run from recordings, version stamps and ledger facts. A scorer can inspect the answer, which tools ran, which writes occurred and what the run spent. Observation and grading are separate from the running agent's decisions. [RunRecord](../../contract/records.py "symbol:RunRecord") · [Harness.record](../../agents/harness.py "symbol:Harness.record") · [ADR 0135](../adr/0135-public-run-record-observer.md)

## How are eval cases exercised?

A case supplies a task, expected evidence or behaviour and an environment fixture. Trials use isolated environments. The data agent's synthetic cases have planted causes that graders can check. The eval workflow runs the development split on relevant pull requests when configured, and the nightly run includes held-out cases. [Data agent cases](../../evals/data_agent/cases/) · [Trial](../../agents/eval_runtime.py "symbol:Trial") · [Eval workflow](../../.github/workflows/evals.yml) · [ADR 0112](../adr/0112-evals-pydantic-evals-braintrust-sample.md) · [PRD §7, public interface (M3)](../../prd.md#public-interface-m3)

Run `just evals --agent repo_qa` for the Repo Q&A development split. Build the
learning guide with `just docs-build` first so the graph questions can use the
graph at the checkout commit. Add `--split all --trials 1` for one trial of each
question, including the held-out split. A trial passes when all citations match
recorded source reads and the answer cites every required file and ADR.
The two scores measure provenance and source coverage. The cited lines are
available for a reader to assess the answer's meaning. [Repo Q&A cases](../../evals/repo_qa/cases/) · [ADR 0169](../adr/0169-repo-qa-grounding-evals.md)

New recordings replace recognized secret patterns in the saved input, effect arguments and outcomes. Replay uses the saved copy and may diverge if a replacement changes a decision or invalidates a call. Live execution still uses its original input. Keep trace content disabled until your deployment approves a sensitive-input policy. [ADR 0200](../adr/0200-strip-secrets-before-recording.md)
