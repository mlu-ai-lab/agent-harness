# 0154 · Parallel test shards behind the required check

Status: proposed for Mi's review, 2026-12-19

- Run the static checks and the pytest shards in parallel, with two fast shards and four crash shards. Reason: crash tests took 23–26 minutes in the serial job, and each shard gets an independent runner.
- Use pinned pytest-split through the existing `just test` and `just crash` recipes, with the same Postgres service on every shard. Reason: keep the existing selectors and both storage backends, and let the plugin partition the collected tests.
- Require `check` and `formal` on main. The `check` job succeeds only when every static check and pytest shard succeeds. Reason: the existing PR and merge queue rules can use the same stable contexts as the shard count changes. Every shard is a separate dependency so an unassigned shard cannot be masked by a successful matrix result.
- Turn on setup-uv's dependency cache in jobs that install dependencies. Reason: avoid repeated downloads across PR and merge queue runs.
