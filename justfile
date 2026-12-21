# Dev commands. Every tool runs through `uv run`, pinned by uv.lock.

# Recipes may pass their arguments on as "$@", keeping a quoted `-k "a or b"` whole.
set positional-arguments

# The one Postgres image for tests; CI's service container uses the same tag (ADR 0046)
postgres_image := "postgres:18.1-alpine"
postgres_port := "54329"

# L2's Ollama: the one place the image and the tool-calling model are pinned; `just live`
# and the nightly workflow (#55) both read them (ADR 0056)
ollama_image := "ollama/ollama:0.40.21"
ollama_model := "qwen2.5:3b"
ollama_port := "11434"

# List recipes
default:
    @just --list

# Install the locked environment
setup:
    uv sync

# Audit the locked release profiles against the Python advisory database
audit:
    uv run --locked --isolated --only-group audit python scripts/dependency_audit.py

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

# The layer rule (D1): our packages import only those below them (contract in pyproject.toml)
layers:
    uv run lint-imports --no-cache --no-logo

# Fast suites (no crash, no live)
test *args:
    uv run pytest -m "not crash and not live" {{args}}

# The mem0 tests, with the optional extra installed (ADR 0142): mem0ai needs protobuf 6,
# the dev environment keeps 7, so they run apart from `just check`, and never skip here
mem0 *args:
    HARNESS_REQUIRE_MEM0=1 uv run --locked --extra mem0 --no-group protobuf7 pytest -m mem0 {{args}}

# Crash suite (real process kills; required before any PR merges)
crash *args:
    uv run pytest tests/crash tests/contract tests/unit -m crash {{args}}

# Run the loopback web app and HTTP harness with a scripted model
web-dev:
    uv run --locked python -m scripts.web_dev

# Build the pinned web app and install the Playwright runner and Chromium for F1.
f1-browser-install *args:
    cd clients/web && npm ci
    cd clients/web && npm run build
    cd tests/browser && npm ci
    cd tests/browser && npm run install-browser -- {{args}}

# Scripted by default; the nightly workflow selects the real-model path.
f1-browser *args:
    cd tests/browser && npm test -- {{args}}

f1-live-verdict:
    cd tests/browser && node live-verdict.mjs

# Run F2-UI1 against the real loopback launcher outside the XCTest sandbox.
test-mac-shell *args:
    bash clients/apple/test-shell.sh macOS "$@"

# Run F2-UI2 in the iPhone simulator against the same launcher.
test-iphone-shell *args:
    bash clients/apple/test-shell.sh iOS "$@"

# Package a device build. TestFlight cloud signing happens at export.
archive-iphone-shell archive:
    xcodebuild archive -project clients/apple/HarnessShell.xcodeproj -scheme HarnessShell-iOS \
        -destination 'generic/platform=iOS' -archivePath {{quote(archive)}} \
        CODE_SIGNING_ALLOWED=NO CURRENT_PROJECT_VERSION="${GITHUB_RUN_NUMBER:-1}"

# Drive every verify-agent-harness journey and keep evidence
verify *args:
    uv run python .claude/skills/verify-agent-harness/scripts/verify.py drive all {{args}}

# `just run <agent> '<ask>' [--json] [--tools pkg.module] [--runtime plain|langgraph] [--model <id>] [--thread <id>] [--image <path>]...`
# reads ./agents in the folder you call it from (D2, ADR 0065, ADR 0067). Exit 0 done, 1 failed,
# 2 paused, 3 stopped, 64 a usage error. Secrets as for `just live`: keys through
# `doppler run -- just run ...`, Claude on Vertex through Google ADC, the same HARNESS_STRICT_OFF.
# Run an agent once from the shell; stdout holds the answer, or one JSON object with --json
[no-cd]
[no-exit-message]
run *args:
    @HARNESS_STRICT_OFF="${HARNESS_STRICT_OFF-anthropic-vertex}" PYTHONPATH="{{justfile_directory()}}${PYTHONPATH:+:$PYTHONPATH}" \
        uv run --quiet --project "{{justfile_directory()}}" python -m agents.cli "$@"

# `just resume <thread> [--approve <id>]... [--deny <id> --reason <text>]... [--answer <id> <choice>]...
# [--answers <json> | --answers-file <path>] [--json]` answers a paused run in ./.harness/ that
# `just run --runtime langgraph` left (D3, ADR 0082); exit codes as `just run`'s.
# Answer a paused run from the shell
[no-cd]
[no-exit-message]
resume *args:
    @HARNESS_STRICT_OFF="${HARNESS_STRICT_OFF-anthropic-vertex}" PYTHONPATH="{{justfile_directory()}}${PYTHONPATH:+:$PYTHONPATH}" \
        uv run --quiet --project "{{justfile_directory()}}" python -c 'import sys, agents.cli as cli; sys.exit(cli.resume())' "$@"

# Operations (S8 #51, S9 #128): each reads HARNESS_DATABASE (a postgresql:// URL or a
# SQLite file), or ./.harness/harness.sqlite, as `just run` writes it (ADR 0099).
# A thread's timeline: steps, tool calls, costs, approvals, stamps, unknown outcomes
[no-cd]
[no-exit-message]
inspect *args:
    @PYTHONPATH="{{justfile_directory()}}${PYTHONPATH:+:$PYTHONPATH}" \
        uv run --quiet --project "{{justfile_directory()}}" python -c 'import sys, agents.cli as cli; sys.exit(cli.inspect())' "$@"

# A new run on a new thread from a run's first k turns, the rest on the current code
[no-cd]
[no-exit-message]
fork *args:
    @HARNESS_STRICT_OFF="${HARNESS_STRICT_OFF-anthropic-vertex}" PYTHONPATH="{{justfile_directory()}}${PYTHONPATH:+:$PYTHONPATH}" \
        uv run --quiet --project "{{justfile_directory()}}" python -c 'import sys, agents.cli as cli; sys.exit(cli.fork())' "$@"

# The retention job once, for an outside scheduler (S9); --dry-run deletes nothing
[no-cd]
[no-exit-message]
retention *args:
    @PYTHONPATH="{{justfile_directory()}}${PYTHONPATH:+:$PYTHONPATH}" \
        uv run --quiet --project "{{justfile_directory()}}" python -c 'import sys, agents.cli as cli; sys.exit(cli.retention())' "$@"

# Evals (E3 #227, ADR 0112): an agent's cases in evals/<agent>/cases/ run by Pydantic Evals
# with its scorers; `--braintrust` sends the run's records to Braintrust (#225). Needs a provider key.
evals *args:
    @PYTHONPATH="{{justfile_directory()}}${PYTHONPATH:+:$PYTHONPATH}" \
        uv run --quiet --project "{{justfile_directory()}}" python -c 'import sys, agents.cli as cli; sys.exit(cli.evals())' "$@"

# The nightly-only public GA4 sample (ADR 0111).
ga4-slice *args:
    uv run --locked --extra ga4 python -m scripts.ga4_slice {{args}}

# Live provider checks: L1, real calls per provider (tests/live/test_providers.py: Claude on
# Vertex AI with Google ADC, ADR 0041; Claude, GPT and Gemini on API keys, each skipped while
# its key is unset, ADR 0064), and L2, the pinned model on the Ollama `just ollama` starts
# (ADR 0056); never in `just check`. `just live -k gemini` runs one provider.
# Strict tool schemas stay off on Vertex until the project allows structured_outputs; `HARNESS_STRICT_OFF= just live` turns them on (ADR 0042)
live *args:
    HARNESS_LIVE_MODEL="${HARNESS_LIVE_MODEL:-anthropic-vertex:claude-sonnet-4-6}" HARNESS_STRICT_OFF="${HARNESS_STRICT_OFF-anthropic-vertex}" \
        HARNESS_OLLAMA_MODEL="ollama:{{ollama_model}}" OLLAMA_BASE_URL="${OLLAMA_BASE_URL:-http://localhost:{{ollama_port}}/v1}" \
        uv run pytest -m live -rxXs "$@"

# Ollama in Docker with L2's pinned model (ADR 0056); CPU is enough. `just live` finds it
# at the URL this prints.
ollama:
    @docker start harness-ollama >/dev/null 2>&1 || docker run -d --name harness-ollama \
        -v harness-ollama:/root/.ollama -p {{ollama_port}}:11434 {{ollama_image}} >/dev/null
    @until docker exec harness-ollama ollama list >/dev/null 2>&1; do sleep 0.2; done
    @docker exec harness-ollama ollama pull {{ollama_model}} >/dev/null 2>&1
    @echo "export OLLAMA_BASE_URL=http://localhost:{{ollama_port}}/v1"

# Postgres in Docker for the backend-parametrised tests (ADR 0046): one server for every
# worktree, a fresh schema per test. Export the URL it prints as TEST_DATABASE_URL.
postgres:
    @docker start harness-postgres >/dev/null 2>&1 || docker run -d --name harness-postgres \
        -e POSTGRES_USER=harness -e POSTGRES_PASSWORD=harness -e POSTGRES_DB=harness \
        -p {{postgres_port}}:5432 {{postgres_image}} >/dev/null
    @until docker exec harness-postgres pg_isready -h 127.0.0.1 -U harness -d harness >/dev/null 2>&1; do sleep 0.2; done
    @echo "export TEST_DATABASE_URL=postgresql://harness:harness@localhost:{{postgres_port}}/harness"

# The pinned images in docker/langfuse/compose.yaml, on 127.0.0.1 only (P4, ADR 0047). With
# LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY in the environment (`doppler run -- just
# langfuse`) the first start makes a project with them; otherwise make one in the UI.
# `ports.otel.otlp_tracer_provider()` reads the variables this prints; the header is
# computed in your shell from those keys, never written to a file.
# Self-hosted Langfuse in Docker for development traces; prints the OTLP/HTTP exports
langfuse:
    docker compose -f docker/langfuse/compose.yaml up -d --wait
    @echo "# Langfuse UI: http://localhost:${LANGFUSE_PORT:-3000}"
    @echo "export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:${LANGFUSE_PORT:-3000}/api/public/otel"
    @printf '%s\n' 'export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Basic%20$(printf %s "$LANGFUSE_PUBLIC_KEY:$LANGFUSE_SECRET_KEY" | base64 | tr -d "\n")"'

# Covered code changed since the formal models were last confirmed (`just formal sync`, ADR 0123)
formal-stale:
    uv run python .claude/skills/formal-verify/scripts/formal.py stale

# The glossary, one file per term under docs/glossary/ (ADR 0123): print it all, or `check` its files
glossary *args:
    uv run python scripts/glossary.py {{args}}

# Render the learning guide, including both diagrams, and check source citations
docs-build:
    PYTHONHASHSEED=0 uv run --locked --isolated --only-group docs python -m mkdocs build --strict

# Everything CI runs
check: lint fmt-check typecheck layers (glossary "check") docs-build formal-stale test crash

# Model-check the ledger's side-effect promises with TLC (formal-verify skill; first run downloads a pinned JRE and TLC)
formal *args:
    uv run python .claude/skills/formal-verify/scripts/formal.py {{args}}

# F2.2 Mac mini deployment profile (#438).
mac-mini-install root label_prefix:
    uv run --locked python -m deployments.mac_mini install "$@"

mac-mini-uninstall root label_prefix:
    uv run --locked python -m deployments.mac_mini uninstall "$@"

mac-mini-check root label_prefix:
    uv run --locked python -m deployments.mac_mini check "$@"

mac-mini-probe network url:
    uv run --locked python -m deployments.mac_mini "$@"

# Read a reader identifier on stdin and erase through the deployment's admin endpoint.
erase *args:
    uv run python -m server.erase_cli {{args}}
