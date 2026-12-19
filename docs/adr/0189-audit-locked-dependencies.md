# 0189 · Audit locked release dependencies in CI

Status: proposed in #371, 2026-12-19.

- Export `core`, `all` and the separately installable `mem0` profile from `uv.lock` and scan them with pinned pip-audit. Reason: its pylock reader checks exact versions for every supported platform without installing the dependencies.
- Fail on fixable findings and require an advisory-specific exception with a reason and an expiry date for each unfixed finding. Reason: the job summary keeps deferred risks visible and a fix or expiry ends the exception.
- Run the same audit on pull requests, merge groups, main and overnight as an independent job. Reason: advisory data can change between commits and the merge queue keeps its existing required checks.
