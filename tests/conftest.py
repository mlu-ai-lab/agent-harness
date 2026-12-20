import os
import tempfile
from pathlib import Path

import pytest

from tests.blocks import (
    MEM0_REQUIRED,
    SANDBOX_IMAGE,
    DockerFixture,
    FakeSandboxBackend,
    LongRuns,
    SecretSentinels,
    docker_missing,
    mem0_config,
    mem0_missing,
    mem0_offline,
    needs_mem0,
    require_docker,
    require_mem0,
)
from tests.m3 import (
    LOCAL_EMBEDDING_MODEL,
    LOCAL_EMBEDDING_REVISION,
    CitedAnswers,
    FakeBraintrust,
    make_news_data,
)
from tests.server import (
    API,
    FakeOIDC,
    FakeSecretManager,
    HeaderAuth,
    load_previous,
    service_harness,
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
from tests.workers import FakeClock, WorkerPool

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
        if needs_mem0(item):
            item.add_marker(pytest.mark.mem0)


def pytest_runtest_setup(item):
    """mem0 is an optional extra (ADR 0142): its tests skip where it isn't
    installed, and fail instead where `HARNESS_REQUIRE_MEM0` is set."""
    if item.get_closest_marker("mem0") is not None:
        require_mem0(mem0_missing(), required=bool(os.environ.get(MEM0_REQUIRED)))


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


@pytest.fixture
def fake_oidc():
    """(M2a) An OIDC issuer in this process: JWKS over HTTP, tokens for any user,
    tenant, audience and expiry, `rotate()`; `.config` is its OIDCConfig."""
    issuer = FakeOIDC()
    yield issuer
    issuer.close()


@pytest.fixture
async def api_client(tmp_path, tmp_stores, fake_oidc):
    """(M2a) A factory for the FastAPI app over a LangGraph Harness on `tmp_stores`'
    backend: `await api_client(files, model, auth="oidc" | "header", scores=...,
    harness=..., **harness_options)` returns an `API` (tests/server.py) whose
    `client(user, tenant)` is an HTTPX client authenticated as that user.
    `webhooks` (M2b) are the senders `POST /webhooks/{source}` accepts.

    With auth "oidc" the app verifies `fake_oidc`'s tokens and the database's API
    keys; with "header" it trusts the test headers (`HeaderAuth`)."""
    made = []

    async def make(
        files=None,
        model=None,
        *,
        harness=None,
        auth="oidc",
        scores=None,
        webhooks=None,
        app_options=None,
        **options,
    ):
        from server.app import create_app

        database = tmp_stores.database if tmp_stores.backend == "postgres" else None
        if harness is None:
            root = tmp_path / f"api-{len(made)}"
            harness = service_harness(root, files, model, database=database, **options)
        if auth == "oidc":
            from server.auth import Authenticator, OIDCVerifier, api_keys

            keys = api_keys(harness.database)
            checker = Authenticator(oidc=OIDCVerifier(fake_oidc.config), keys=keys)
            api = API(harness, None, fake_oidc, keys=keys)
        else:
            checker, api = HeaderAuth(), API(harness, None, None)
        api.app = create_app(
            harness,
            auth=checker,
            scores=scores,
            webhooks=webhooks,
            **(app_options or {}),
        )
        lifespan = api.app.router.lifespan_context(api.app)
        await lifespan.__aenter__()
        made.append((api, lifespan))
        return api

    yield make
    for api, lifespan in reversed(made):
        await api.close()
        await lifespan.__aexit__(None, None, None)


@pytest.fixture
def fake_secret_manager():
    """(M2a) A `SecretStore` serving secrets by path; logs lookups; `lose(path)`."""
    return FakeSecretManager()


@pytest.fixture
def previous_schema(tmp_path, tmp_stores):
    """(M2a) Every store's tables as the last release made them, with sample rows,
    on `tmp_stores`' backend: a fresh SQLite file, or its fresh Postgres schema."""
    if tmp_stores.backend == "postgres":
        return load_previous("postgres", tmp_stores.database)
    return load_previous("sqlite", tmp_path / "previous.sqlite")


@pytest.fixture
def fake_clock(tmp_path):
    """(M2b) A clock in a file that the lease table, the workers and the retention
    job read: `fake_clock()`, `.advance(seconds)`, `.days(n)`. Starts at the real
    time."""
    return FakeClock(tmp_path / "pool" / "clock")


@pytest.fixture
def worker_pool(tmp_path, fake_clock):
    """(M2b) Worker processes on a fresh Postgres schema, each with a code version,
    reading `fake_clock`: `.start(name, ...)`, `.kill`, `.freeze`, `.thaw`,
    `.claims()`, `.submit`, `.answer`. Skips without TEST_DATABASE_URL."""
    with postgres_schema() as url:
        pool = WorkerPool(tmp_path / "pool", url, fake_clock)
        yield pool
        pool.close()


@pytest.fixture
def news_data(tmp_path):
    """(M3) `news_data(cause=None, seed=7)`: `scripts/news_data.py`'s dataset with
    that planted cause (None: the baseline) in a temp folder, as a `NewsData`
    (`.folder`, `.truth`, `.rows()`)."""
    return lambda cause=None, seed=7: make_news_data(tmp_path, cause, seed=seed)


@pytest.fixture
def spend_store(request, tmp_path):
    """(M3) A spend store, SQLite by default; parametrise with `backends(...)` and
    `indirect=True` for Harness's `PostgresSpendStore` on a fresh schema too."""
    if getattr(request, "param", "sqlite") == "sqlite":
        from contract.sqlite import SQLiteSpendStore

        yield SQLiteSpendStore(tmp_path / "spend.sqlite")
        return
    from ports.harness import harness_spend_store

    with postgres_schema() as url:
        yield harness_spend_store(url)


@pytest.fixture(scope="session")
def local_embedder(tmp_path_factory):
    """(M3) `PydanticAIEmbedder` on the small pinned sentence-transformers model:
    no key, and no network once CI has cached it (ADR 0116)."""
    from huggingface_hub import hf_hub_download

    from ports.model import PydanticAIEmbedder

    provider, name = LOCAL_EMBEDDING_MODEL.split(":", 1)
    # Downloads by commit use the local cache directly when the file is present.
    for filename in (
        "1_Pooling/config.json",
        "config.json",
        "config_sentence_transformers.json",
        "model.safetensors",
        "sentence_bert_config.json",
        "special_tokens_map.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "vocab.txt",
    ):
        hf_hub_download(
            f"{provider}/{name}",
            filename,
            revision=LOCAL_EMBEDDING_REVISION,
            token=False,
        )
    modules = hf_hub_download(
        f"{provider}/{name}",
        "modules.json",
        revision=LOCAL_EMBEDDING_REVISION,
        token=False,
    )
    # Pydantic AI accepts local model directories. Keep the model name in the
    # path while pointing at the immutable snapshot directory.
    model_dir = tmp_path_factory.mktemp("embeddings") / name
    model_dir.symlink_to(Path(modules).parent, target_is_directory=True)
    return PydanticAIEmbedder(f"{provider}:{model_dir}")


@pytest.fixture(scope="session")
def _braintrust_server():
    fake = FakeBraintrust()
    yield fake
    fake.close()


@pytest.fixture
def fake_braintrust(_braintrust_server, monkeypatch):
    """(M3) An in-process stand-in for Braintrust's API that records every row it
    is sent (`.rows()`, `.wait_rows(n)`); `.failing = True` makes it fail. The
    SDK finds it through BRAINTRUST_APP_URL, with a test key. One server for the
    session, emptied for each test: the SDK keeps its login process-wide."""
    _braintrust_server.reset()
    monkeypatch.setenv("BRAINTRUST_APP_URL", _braintrust_server.url)
    monkeypatch.setenv("BRAINTRUST_API_KEY", "test-key")
    yield _braintrust_server
    _braintrust_server.reset()


@pytest.fixture
def cited_answers():
    """(M3) Fixed `sql` results and answers over them: fully cited, uncited, an
    unknown query, a miscopied number, rounded percentages, dates and task numbers."""
    return CitedAnswers()
