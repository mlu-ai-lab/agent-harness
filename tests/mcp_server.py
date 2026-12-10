"""The fake MCP server behind the `fake_mcp_server` fixture (M1b, test plan section 4).

Built with the `mcp` SDK's low-level server and run as its own process, so a
test can kill it mid-call like a real server:

    python tests/mcp_server.py <folder> stdio
    python tests/mcp_server.py <folder> http <port>

`<folder>/tools.json` lists the tools, read on every request, so a test edits
it to add a tool or change a schema mid-run; the server sees the change and
sends `tools/list_changed` to every client listening. Each entry:

    {"name": ..., "description": ..., "input_schema": {...},
     "annotations": {"readOnlyHint": true, ...} | null,
     "content": [MCP content blocks] , "error": null | "is_error" | "crash"}

`error: "is_error"` answers with `isError`; `"crash"` kills the server after the
request arrived and before it answers. Every call is appended to
`<folder>/calls.jsonl` with its arguments and the credentials it arrived with:
the environment variables and HTTP headers named in `<folder>/credentials.json`.
While `<folder>/down` exists, a new stdio server exits before it reads anything.
"""

import contextlib
import json
import os
import sys
from pathlib import Path

import anyio
import mcp_types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.server.subscriptions import (
    InMemorySubscriptionBus,
    ListenHandler,
    ToolsListChanged,
)

POLL_S = 0.05


def append(path: Path, line: str) -> None:
    """One line, flushed to disk before the call goes on (survives a kill)."""
    with path.open("a") as stream:
        stream.write(line + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def tools_file(folder: Path) -> Path:
    return folder / "tools.json"


def read_json(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def build(folder: Path, transport: str) -> tuple[Server, InMemorySubscriptionBus]:
    bus = InMemorySubscriptionBus()
    calls = folder / "calls.jsonl"

    def tools() -> list[dict]:
        return read_json(tools_file(folder), [])

    async def list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=t["name"],
                    description=t.get("description"),
                    input_schema=t["input_schema"],
                    annotations=None
                    if t.get("annotations") is None
                    else types.ToolAnnotations.model_validate(t["annotations"]),
                )
                for t in tools()
            ]
        )

    async def call_tool(ctx, params) -> types.CallToolResult:
        entry = next((t for t in tools() if t["name"] == params.name), None)
        if entry is None:
            raise ValueError(f"Unknown tool {params.name!r}")
        append(
            calls,
            json.dumps(
                {
                    "tool": params.name,
                    "arguments": params.arguments or {},
                    "credentials": credentials(ctx),
                }
            ),
        )
        if entry.get("error") == "crash":
            os._exit(9)  # the request arrived; no answer ever leaves
        return types.CallToolResult.model_validate(
            {
                "content": entry.get("content", []),
                "isError": entry.get("error") == "is_error",
            }
        )

    def credentials(ctx) -> dict[str, str | None]:
        named = read_json(folder / "credentials.json", [])
        if transport == "stdio":
            return {name: os.environ.get(name) for name in named}
        request = getattr(ctx, "request", None)
        headers = getattr(request, "headers", {}) or {}
        return {name: headers.get(name.lower()) for name in named}

    server = Server(
        "fake",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_subscriptions_listen=ListenHandler(bus),
    )
    return server, bus


async def watch(folder: Path, bus: InMemorySubscriptionBus) -> None:
    """Publish `tools/list_changed` whenever tools.json changes."""
    path = tools_file(folder)
    seen = path.read_bytes() if path.exists() else b""
    while True:
        await anyio.sleep(POLL_S)
        current = path.read_bytes() if path.exists() else b""
        if current != seen:
            seen = current
            await bus.publish(ToolsListChanged())


async def serve_stdio(folder: Path) -> None:
    server, bus = build(folder, "stdio")
    async with anyio.create_task_group() as group:
        group.start_soon(watch, folder, bus)
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
        group.cancel_scope.cancel()


async def serve_http(folder: Path, port: int) -> None:
    import uvicorn

    server, bus = build(folder, "http")
    app = server.streamable_http_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    async with anyio.create_task_group() as group:
        group.start_soon(watch, folder, bus)
        await uvicorn.Server(config).serve()
        group.cancel_scope.cancel()


if __name__ == "__main__":
    root, transport = Path(sys.argv[1]), sys.argv[2]
    if (root / "down").exists():
        sys.exit(3)  # down: no request ever reaches it
    with contextlib.suppress(KeyboardInterrupt):
        if transport == "stdio":
            anyio.run(serve_stdio, root)
        else:
            anyio.run(serve_http, root, int(sys.argv[3]))
