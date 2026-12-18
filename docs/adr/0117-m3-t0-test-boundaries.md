# 0117 · Concrete M3 test boundaries

Status: proposed for Mi's review in the M3 T0 PR (#216), 2026-12-18

`prd.md` section 7 "Public interface (M3)" fixes the M3 module paths and the shapes of the spend hook, the data block, citations, the run record, cases and scores, but leaves open what the tests need to observe them. As ADRs 0098 and 0099 did for M2, T0 records its choices here so the M3 tickets share one definition of done. Every new operation is a `NotImplementedError` stub naming its ticket; a changed signature raises only for a non-default value. Tests are `xfail(strict=True, raises=NotImplementedError, reason="#<ticket>")`, except where the first failure is an assertion (the `cache=True` default, files a ticket adds): those are strict xfail without `raises`.

## Spend limits (#223)

- `contract/spend.py`'s `SpendStore` mirrors pydantic-ai-harness's `BatchSpendStore` (`get_many`, `add_many` of `SpendEntry`s with a `token`), not its `SpendStore`. Reason: Harness deprecates the single-key protocol, and only the batch one carries the token that keeps a re-run step from counting twice.
- `SpendLimits(limits, store, *, clock=time.time)` reads "now" from `clock`, and `SpendLimits.spent(context, window) -> Decimal` reads a window ("user:day", "tenant:month") at that time. Reason: `fake_clock` rolls days and months, and U77 needs a reading that doesn't depend on store keys.
- The guard reaches the kernel through the hosts: `PlainHost(..., spend=)` and `LangGraphHost(..., spend=)`; `Harness(spend=[...])` builds `SpendLimits` on `Backend(database).spend`, which is `SQLiteSpendStore` or `harness_spend_store(url)`. Reason: "Host.start takes nothing new"; a host's constructor is where its other ports come in.
- A spend question's options are `allow` and `stop`; the answer is a `Choice` with that option id. Its text names the scope and window and reads "$<spent> of $<limit>" with the allowance in dollars. Reason: U78 checks the question a person sees.
- `just run` and `just resume` read spend limits from `HARNESS_SPEND`, a JSON list of `SpendLimit` fields (J6). Reason: the journey's answer step is `just resume`, which builds its own Harness; #223 or #229 may move this into a config file with a spec change.

## Data block (#219, #221) and citations (#224)

- The data block's tools are `sql(query)` and `search_metrics(text, limit=5)`. A result is the `QueryResult` (or the hit list) as JSON; a refusal is a `ToolFailure` (`invalid_args`, or `permanent` past `timeout_s`). Reason: the model sees them like any tool's result or error.
- `DataExtension.provides == {"data"}`: an agent whose own extensions provide it keeps them, and the Harness builds no second one. Reason: U74 and U75 count engine and embedding calls through a wrapped engine, as the outputs block's tests do.
- U74 runs on `tiny_news`, a small news-shaped CSV the kit writes, not on `news_data`. Reason: #219 is blocked only by T0, not by the generator (#217).
- DuckDB returns dates as ISO 8601 strings, decimals as JSON numbers and nulls as null; `DuckDBEngine.connection` is its configured connection, on which DQ1 runs refused statements past the parser. Reason: DQ1 pins results and "the refusals hold through DuckDB's own settings with the parser check bypassed". The expected-value run found that `allowed_directories` alone lets `COPY` and `EXPORT` write inside the data folder, so DQ1 also refuses those.
- U75 pins each fixed query's best hit, not the whole order. Reason: the order of weaker hits depends on what text of a definition is embedded, which is #221's choice.
- The citation checker reads the results of tools named `sql` in the transcript, so U79 runs with a `@tool sql` serving fixed results and needs no DuckDB. `[metric:<name>]` for a name `search_metrics` didn't return is `unknown_query`. `citation_retries=2` works as A3's `answer_retries`: two answers are sent back, a third bad one fails the run. Reason: one retry rule in the brain; Mi may read "after 2 failed tries" as two answers in total instead.
- `Harness.record` lists the answer's citations from its markers and the run's `sql` results whether or not `citations: strict` is on. Reason: #225 needn't wait for #224.

## Run record and export (#225)

- An effect's `kind` is "llm", "human", "tool:<name>" or "agent:<name>"; `path` is the effect path joined with "/". Reason: graders name tools, and the section 7 shape has no tool field.
- T0 wrote `contract/records.schema.json` from the section 7 `RunRecord`, and `SCHEMA_VERSION = 1`. Reason: RR1 compares against a pin, and the shape is the spec's.
- `BraintrustExporter` finds the API through the SDK's `BRAINTRUST_APP_URL` and `BRAINTRUST_API_KEY`. A row's `scores` are each score's value by grader name; `metadata` holds `run_id`, `thread_id`, the stamps and `trace_url` (ending in the trace id, null without one). `sample=N` sends a record when sha256 of its run id is 0 modulo N; a name sends every record to the experiment of that name. Reason: BT1 pins the row and a sampling rule a re-export repeats.

## Scorers (#226) and the trial runner (#227)

- Code graders read one key of `expected` each (the table in `features/graders.py`): `ExactMatch` (answer), `NumericTolerance(rel)` (numbers), `AnswerSchema(schema)`, `RequiredTools` (tools), `ForbiddenTools` (forbidden_tools), `ArgumentsMatch` (arguments), `StepBudget` (max_steps), `CostBudget` (max_cost_usd), `LedgerOutcome` (side_effects). A missing key raises; `safe_score(scorer, record, expected)` turns any error into a failed `Score`. Reason: section 7 says "the code graders" without names, and "a grader that raises gives a failed Score" needs one place that catches.
- `RubricJudge(model, rubric, *, home=None)`: the judge's answer is `{value, passed, reason}` or `{winner, reason}`; `judge_model` is the answering `ModelResult.model`; `grader_version` is a prefix of the rubric's sha256 (at least 12 hex digits). Reason: U81 checks all three, and the judge's own run needs stores somewhere.
- `run_trials(..., fakes={tool: function})` gives the fakes for `write` and `irreversible` tools; a case tagged `model-played:<tool>` needs none. `TrialReport` holds `cases` (`CaseResult`: trials, `error`, pass@k, pass^k), overall pass@k and pass^k, cost, steps and Pydantic Evals' `report`; `paired_difference(a, b)` gives the mean difference with a Student's t 95% interval. pass@k and pass^k are the unbiased estimators `1 - C(n-c,k)/C(n,k)` and `C(c,k)/C(n,k)`. `Case.from_recording` leaves the task to be read from the recording when the trial runs. Reason: section 7 names the runner but not where fakes come from or what the report holds.
- `run_dataset(name, cases, task, scorers, *, trials=1)` reports each scorer as the score `<name>` and the assertion `<name>.passed`. Reason: PE1 pins the report, and Pydantic Evals needs distinct names for a score and an assertion.

## Data, fixtures and the data agent (#217, #218, #228, #229)

- `scripts/news_data.py` writes CSV (`traffic.csv` at one row per date, section, device, region and source; a user-level file with fake people) and a `truth.json` whose keys its docstring lists, including `noise`, `range`, `checksum` and a reference query in the SQL DuckDB and SQLite share giving `before` and `after`. Reason: U72 checks the data with the standard library and SQLite, so it needs no DuckDB.
- `scripts/ga4_slice.py` has `write_manifest(folder, *, dataset, start, end)` and `check(folder)`; GA4 columns are the export schema's names joined with "_". Reason: U73 checks a manifest with or without a committed slice.
- The data agent is `examples/data_agent/agents/data_agent.md` and its sub-agents, answering in text; the news site's metric files are `examples/data_agent/metrics/` (written by #221). A3 and J6 play it generically: the lead is whichever agent has `ask_*` tools. Reason: the tests must script it before #228 names its sub-agents.
- CI2's shape test and G7 are in `tests/arch/`, X20 runs on SQLite. Reason: they check the repository, as G6 does; the spend crash suite's Postgres leg is #223's to add with its store.

Open edges: #223 confirms the spend hook (section 7 says so); `expected` in a Braintrust row has no way through `RecordSink.export(record, scores)` and is not pinned (an open edge issue).
