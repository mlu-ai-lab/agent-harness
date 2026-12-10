# Dev commands. Every tool runs through `uv run`, pinned by uv.lock.

# List recipes
default:
    @just --list

# Install the locked environment
setup:
    uv sync

# Lint with ruff
lint:
    uv run ruff check

# Reformat the code with ruff
fmt:
    uv run ruff format

# Check formatting without changing files
fmt-check:
    uv run ruff format --check

# Type check with ty
typecheck:
    uv run ty check

# Fast suites (no crash, no live)
test *args:
    uv run pytest -m "not crash and not live" {{args}}

# Crash suite (real process kills; required before any PR merges)
crash *args:
    uv run pytest tests/crash tests/contract tests/unit -m crash {{args}}

# Drive every verify-agent-harness journey and keep evidence
verify *args:
    uv run python .claude/skills/verify-agent-harness/scripts/verify.py drive all {{args}}

# Live provider checks (L1): real Claude calls on Vertex AI with Google ADC; never in CI (ADR 0041).
# Strict tool schemas stay off on Vertex until the project allows structured_outputs; `HARNESS_STRICT_OFF= just live` turns them on (ADR 0042)
live *args:
    HARNESS_LIVE_MODEL="${HARNESS_LIVE_MODEL:-anthropic-vertex:claude-sonnet-4-6}" HARNESS_STRICT_OFF="${HARNESS_STRICT_OFF-anthropic-vertex}" uv run pytest -m live -rxXs {{args}}

# Everything CI runs
check: lint fmt-check typecheck test crash

# Model-check the ledger's side-effect promises with TLC (formal-verify skill; first run downloads a pinned JRE and TLC)
formal *args:
    uv run python .claude/skills/formal-verify/scripts/formal.py {{args}}
