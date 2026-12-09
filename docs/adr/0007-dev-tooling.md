# 0007 · Dev tooling: Python 3.14, just, ruff, ty

Status: proposed for Mi's review, 2026-12-09

- Python 3.14 (`requires-python = ">=3.14,<3.15"`, `.python-version`). Reason: every dependency installs and every suite passes on 3.14; prd.md section 10 still says 3.13 and needs Mi's edit.
- `just` recipes are the one entry point for agents, Orca setup and CI (`just check` = lint + format check + type check + fast suites + crash suite). Reason: one command list that can't drift between AGENTS.md, CI and the verify skill.
- ruff (lint and format, default line length 88) and ty are exact-pinned in the dev group with pytest and its plugins. Reason: lint, format and type results must match between machines and CI.
- `reference/` is excluded from ruff and ty. Reason: it is read-only and never imported.
- ty is strict on production code; in `tests/**` and `.claude/skills/**` the rules that flag test doubles, T0 stubs and unnarrowed `JsonValue` are off. Reason: protected tests can't be edited, and per-line ignores there would need Mi's approval.
