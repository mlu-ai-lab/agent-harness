# 0112 · Evals: Pydantic Evals runs and scores every case in CI, a sample goes to Braintrust, Langfuse keeps the traces

Status: proposed for Mi's review in the M3 spec PR, 2026-12-17 (M3 grilling, decision Q2 and the eval split)

- Pydantic Evals runs and scores every eval case in CI (E3, #227): our cases become its `Dataset`, each trial is its task, and our scorers (E5, #226) run as its evaluators. `pydantic-evals` is imported only in `ports/evals.py`. Reason: an open-source runner in our own CI needs no account and no quota, and it comes from the same upstream as our model access.
- This replaces "Braintrust runs the evals; `pydantic-evals` is the open-source fallback" (section 2, section 11, E-block intro). Braintrust is now where a sample of results goes for comparison and dashboards, not the runner. Reason: Braintrust's free tier can't take every trial of every PR.
- A sample of results goes to Braintrust (`ports/braintrust.py`, an optional extra, #225): every row of the nightly run, or 1 in N for other runs. Each row links the run's Langfuse trace. Reason: the nightly run is the one comparison worth keeping, and it stays inside the free tier.
- Langfuse keeps the run traces (ADR 0090); a Braintrust row holds only a link to its trace. Reason: one place for traces, one for scores.
- The split: at least 20 cases per agent, about a quarter (20% to 30%) tagged `held-out`, run nightly only (80%, bot-decided). Reason: held-out cases are never seen while tuning, so they measure what tuning didn't overfit.
- When CI runs them (bot-decided, the grilling left "every PR or nightly" open): the development split runs on PRs that change the data agent, `evals/` or the data, citation or eval code, one trial per case, reporting without blocking until Mi makes it required; every case, held-out included, runs nightly with three trials and goes to Braintrust (CI2, #229). Reason: a PR that can change the agent's behaviour gets a signal before merge, and the full suite's cost is paid once a day.
- Cases and scorers live in `evals/<agent>/`, never only in a platform UI, and stay Mi's (AGENTS.md). Reason: unchanged from the PRD; restated because the runner changed.

Open edges: none beyond #229 (making the PR eval job required is Mi's call once it is stable).
