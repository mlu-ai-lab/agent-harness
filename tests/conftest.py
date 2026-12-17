import os
import tempfile
from pathlib import Path

import pytest

from tests.blocks import (
    SANDBOX_IMAGE,
    DockerFixture,
    FakeSandboxBackend,
    LongRuns,
    SecretSentinels,
    docker_missing,
    mem0_config,
    mem0_offline,
    require_docker,
)
from tests.support import (
    CrashSink,
    ExecutionLog,
    FakeCredentials,
    FakeMCPServer,
    FakeService,
    PostgresTestStores,
    ScriptedModel,
    check_stream,
    postgres_schema,
    run_process,
    span_capture,
    stores,
    write_skill,
)

# mem0 reads these once, when it is first imported (mem0_local): no telemetry,
# and its own files in a temp folder rather than ~/.mem0.
os.environ.setdefault("MEM0_TELEMETRY", "False")
os.environ.setdefault("MEM0_DIR", str(Path(tempfile.gettempdir()) / "harness-mem0"))


def pytest_collection_modifyitems(items):
    layers = {"spec", "crash", "contract", "arch", "unit", "live"}
    for item in items:
        for part in Path(item.path).parts:
            if part in layers:
                item.add_marker(getattr(pytest.mark, part))


@pytest.fixture
def exec_log(tmp_path):
    return ExecutionLog(tmp_path / "executions.log")


@pytest.fixture
def scripted_model(exec_log):
    return lambda script: ScriptedModel(script, exec_log)


@pytest.fixture
def fake_service(tmp_path):
    return FakeService(tmp_path / "service.sqlite")


@pytest.fixture
def crash_runner(tmp_path, tmp_stores):
    """Steps of tests/scenario.py in fresh processes, on `tmp_stores`' backend."""
    database = tmp_stores.database if tmp_stores.backend == "postgres" else None

    def run(mode, **options):
        return run_process(tmp_path, mode, database=database, **options)

    return run


@pytest.fixture
def crash_sink():
    return CrashSink


@pytest.fixture
def stream_checker():
    return check_stream


@pytest.fixture
def skill_factory(tmp_path):
    return lambda version="v1", **options: write_skill(tmp_path, version, **options)


@pytest.fixture
def tmp_stores(request, tmp_path):
    """SQLite by default; parametrise with `backends(...)` (tests/support.py) and
    `indirect=True` for both. Postgres is a fresh schema on TEST_DATABASE_URL, and
    skips without it (ADR 0046)."""
    if getattr(request, "param", "sqlite") == "sqlite":
        yield stores(tmp_path)
        return
    with postgres_schema() as url:
        yield PostgresTestStores(database=url)


@pytest.fixture
def span_exporter():
    """(M1b) OpenTelemetry's in-memory exporter behind a tracer provider:
    `.provider`, `.exporter`, and `.spans()` as JSON."""
    capture = span_capture()
    yield capture
    capture.provider.shutdown()


@pytest.fixture
def fake_mcp_server(tmp_path):
    """(M1b) An MCP server built with the `mcp` SDK, on stdio or streamable HTTP."""
    server = FakeMCPServer(tmp_path / "mcp")
    yield server
    server.close()


@pytest.fixture
def fake_credentials():
    """(M1b) A CredentialResolver with a sentinel secret per name; logs lookups."""
    return FakeCredentials()


@pytest.fixture
def function_model():
    """A Pydantic AI FunctionModel (no network), named like a priced model (P1)."""
    from pydantic_ai.models.function import FunctionModel

    return lambda fn, name="claude-sonnet-4-5": FunctionModel(fn, model_name=name)


@pytest.fixture
def docker_sandbox():
    """(Building blocks) A `DockerSandbox` on `SANDBOX_IMAGE`; each name from
    `.name()` is deleted after the test. Skips locally without Docker; fails in
    CI, which always has it."""
    require_docker(docker_missing(), ci=bool(os.environ.get("CI")))
    from ports.harness import DockerSandbox

    fixture = DockerFixture(DockerSandbox(image=SANDBOX_IMAGE))
    yield fixture
    fixture.cleanup()


@pytest.fixture
def fake_sandbox(tmp_path):
    """(Building blocks) A `SandboxBackend` in a folder: files and a command log
    per name, `lose(name)` for a rebuild, command counts."""
    return FakeSandboxBackend(tmp_path / "sandboxes")


@pytest.fixture
def mem0_local(tmp_path, monkeypatch):
    """(Building blocks) A mem0 config with no network: local Qdrant under
    tmp_path, a hash embedder, fact extraction off."""
    from mem0.utils.factory import EmbedderFactory

    # Restores mem0's own embedder factory after the test.
    monkeypatch.setattr(EmbedderFactory, "create", EmbedderFactory.__dict__["create"])
    mem0_offline()
    return mem0_config(tmp_path / "mem0")


@pytest.fixture
def secret_sentinels():
    """(Building blocks) A sentinel secret and piece of personal data, and
    `leaks(**places)` to find them in rows, spans, events and views."""
    return SecretSentinels()


@pytest.fixture
def long_runs(tmp_path):
    """(Building blocks) Long scripted runs of a coding and a chat agent, and
    `record(name)` to record one."""
    return LongRuns(tmp_path / "long-runs")
