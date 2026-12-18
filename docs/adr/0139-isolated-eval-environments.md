# 0139 · Eval trials rebuild the Harness around their environment

- Build each trial on a disposable SQLite home, retaining the source Harness's model and runtime. Reason: trial ledgers, checkpoints and files must never point at the source run.
- Intercept declared writes at the tool port, retaining their schemas and ledger policy. For a model-played tool, request a simulated result on the existing model turn and mark the returned result as model-played. Reason: simulation uses the normal model budget and needs no extra model effect.
- Answer approval requests for simulated writes inside the trial; use the original answer for a recorded trial when its path and request match. Reason: the regular approval checks and ledger still apply to the isolated run.
- Treat a case's `public-or-synthetic` tag as its author's attestation and reject recordings with user, tenant or credential identity or carried thread state. Reason: the existing recording contract has no data classification field.
- Freeze skill contents after checking their pins and remove generator truth from the files exposed to the agent. Reason: neither edits between trials nor the grader's reference answer should influence the agent's environment.
- Refuse external MCP, sandbox and custom extension wiring, and reject memory pins until the Harness can open a memory snapshot. Reason: the runner cannot recreate these environments with isolated state.
- Load `SCORERS` and optional `FAKES` from `evals/<agent>/scorers.py`. Reason: the CLI and CI need the same declarations as the programmatic runner.
- Use SciPy's Student t quantile for per-case paired differences. Reason: the 95% interval uses the degrees of freedom of the matched cases, including small samples.

Isolation follows [Anthropic's eval guidance](https://www.anthropic.com/research/demystifying-evals-for-ai-agents).
