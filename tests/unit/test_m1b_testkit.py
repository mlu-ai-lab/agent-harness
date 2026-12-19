"""The M1b test kit works before any M1b code does (T0): the Postgres schema per
test, the span exporter, fake credentials and the fake MCP server."""

import os
import re
import sys
from pathlib import Path

import anyio
import httpx2
import psycopg
import pytest
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

from tests.support import (
    NO_POSTGRES,
    ROOT,
    TEST_DATABASE_URL,
    backends,
    mcp_tool,
    postgres_schema,
    with_search_path,
)

needs_postgres = pytest.mark.skipif(
    not os.environ.get(TEST_DATABASE_URL), reason=NO_POSTGRES
)


def schema_of(url):
    with psycopg.connect(url) as db:
        return db.execute("SELECT current_schema()").fetchone()[0]


@needs_postgres
def test_each_postgres_case_gets_a_fresh_schema_dropped_after():
    with postgres_schema() as first, postgres_schema() as second:
        schemas = schema_of(first), schema_of(second)
        assert schemas[0] != schemas[1]
        assert all(re.fullmatch(r"t_[0-9a-f]{32}", s) for s in schemas)
        with psycopg.connect(first, autocommit=True) as db:
            db.execute("CREATE TABLE probe (x int)")  # lands in the fresh schema
        with psycopg.connect(second) as db:
            assert db.execute("SELECT to_regclass('probe')").fetchone()[0] is None
    with psycopg.connect(os.environ[TEST_DATABASE_URL]) as db:
        left = db.execute(
            "SELECT count(*) FROM pg_namespace WHERE nspname = ANY(%s)",
            (list(schemas),),
        ).fetchone()[0]
    assert left == 0


@pytest.mark.parametrize("tmp_stores", ["postgres"], indirect=True)
def test_postgres_tmp_stores_names_its_schema(tmp_stores):
    assert tmp_stores.backend == "postgres"
    assert schema_of(tmp_stores.database).startswith("t_")


def test_postgres_cases_skip_without_a_url_and_name_just_postgres(monkeypatch):
    monkeypatch.delenv(TEST_DATABASE_URL, raising=False)
    with pytest.raises(pytest.skip.Exception, match="just postgres"), postgres_schema():
        pass


def test_search_path_replaces_any_options():
    url = with_search_path("postgresql://u:p@h:1/db?options=-cx%3Dy&sslmode=off", "s1")
    assert url == "postgresql://u:p@h:1/db?sslmode=off&options=-csearch_path%3Ds1"


def test_backends_mark_only_the_legs_not_built():
    sqlite, postgres = backends("#96")
    assert sqlite.values == ("sqlite",) and not sqlite.marks
    assert postgres.values == ("postgres",)
    [mark] = postgres.marks
    assert mark.kwargs == {
        "strict": True,
        "raises": NotImplementedError,
        "reason": "#96",
    }
    assert backends("#97", sqlite="#97")[0].marks[0].kwargs["reason"] == "#97"


def test_ci_runs_the_image_just_postgres_starts():
    image = re.search(r'postgres_image := "([^"]+)"', (ROOT / "justfile").read_text())
    workflow = (ROOT / ".github" / "workflows" / "pytest-shard.yml").read_text()
    assert image and f"image: {image[1]}" in workflow
    assert "TEST_DATABASE_URL" in workflow


def test_span_exporter_keeps_finished_spans(span_exporter):
    tracer = span_exporter.provider.get_tracer("test")
    with tracer.start_as_current_span("outer"), tracer.start_as_current_span("inner"):
        pass
    inner, outer = span_exporter.spans()
    assert (inner["name"], outer["name"]) == ("inner", "outer")
    assert inner["parent_id"] == outer["span_id"] and outer["parent_id"] is None
    assert inner["trace_id"] == outer["trace_id"]


async def test_fake_credentials_log_each_lookup(fake_credentials):
    from kernel.context import CredentialMissing, CredentialsHandle

    handle = CredentialsHandle(ref="user:42")
    secret = await fake_credentials.resolve(handle, "token")
    assert secret.get_secret_value() == fake_credentials.sentinel("token", "user:42")
    assert "SENTINEL" not in repr(secret)
    assert fake_credentials.sentinel("token") != fake_credentials.sentinel(
        "token", "user:42"
    )
    fake_credentials.missing.add("other")
    with pytest.raises(CredentialMissing):
        await fake_credentials.resolve(handle, "other")
    assert fake_credentials.lookups == [("user:42", "token"), ("user:42", "other")]


def client(server, secret):
    """An `mcp` client for the fake server, sending `secret` as X-Token."""
    if server.transport == "stdio":
        command, *args = server.command
        params = StdioServerParameters(
            command=command, args=args, env={**os.environ, "X-Token": secret}
        )
        return Client(params)
    http = httpx2.AsyncClient(headers={"X-Token": secret})
    return Client(streamable_http_client(server.url, http_client=http))


@pytest.mark.parametrize("transport", ["stdio", "streamable_http"])
async def test_fake_mcp_server_lists_calls_counts_and_changes(
    fake_mcp_server, transport
):
    fake_mcp_server.set_tools(
        [
            mcp_tool("lookup", annotations={"readOnlyHint": True}),
            mcp_tool("broken", error="is_error"),
        ]
    )
    fake_mcp_server.log_credentials("X-Token")
    server = fake_mcp_server.server(transport)
    async with client(server, "s3cret") as session:
        listed = (await session.list_tools()).tools
        assert [t.name for t in listed] == ["lookup", "broken"]
        assert listed[0].annotations.read_only_hint is True
        result = await session.call_tool("lookup", {"value": "a"})
        assert [c.text for c in result.content] == ["lookup ok"]
        assert (await session.call_tool("broken", {"value": "b"})).is_error
        async with session.listen(tools_list_changed=True) as changes:
            fake_mcp_server.add_tool(mcp_tool("added"))
            fake_mcp_server.change_schema("lookup", {"q": {"type": "integer"}})
            with anyio.fail_after(10):
                await anext(aiter(changes))
        listed = {t.name: t for t in (await session.list_tools()).tools}
        assert set(listed) == {"lookup", "broken", "added"}
        assert listed["lookup"].input_schema["properties"] == {"q": {"type": "integer"}}
    assert [c["tool"] for c in fake_mcp_server.calls()] == ["lookup", "broken"]
    assert fake_mcp_server.calls("lookup")[0] == {
        "tool": "lookup",
        "arguments": {"value": "a"},
        "credentials": {"X-Token": "s3cret"},
    }


@pytest.mark.parametrize("transport", ["stdio", "streamable_http"])
async def test_fake_mcp_server_crash_dies_after_the_call_arrived(
    fake_mcp_server, transport
):
    fake_mcp_server.set_tools([mcp_tool("send", error="crash")])
    server = fake_mcp_server.server(transport)
    # The transport decides which error a dead server gives.
    with pytest.raises(BaseException):  # noqa: B017
        async with client(server, "") as session:
            with anyio.fail_after(20):
                await session.call_tool("send", {"value": "x"})
    assert len(fake_mcp_server.calls("send")) == 1


def test_fake_mcp_server_runs_without_the_repo_on_its_path(fake_mcp_server):
    command = fake_mcp_server.command()
    assert command[0] == sys.executable
    assert Path(command[1]).is_file() and "-m" not in command
