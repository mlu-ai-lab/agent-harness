"""Helpers for the data block's tests (A4, F10; #219, #221, #224, #228).

The data block's tools are reached two ways: through `DataExtension.wrap_tools`
directly (`run_sql`, `search`), or through a Harness built from agent files with
the `data:` key (`analyst_files`), as an agent author would.
"""

import json
from pathlib import Path

from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope
from kernel.ports import ToolContext

METRICS = Path(__file__).parent / "spec" / "data" / "metrics"


class NoTools:
    """The port under the data block: any call reaching it is a test failure."""

    def __init__(self):
        self.calls = []

    async def run(self, call, ctx):
        self.calls.append(call.name)
        raise AssertionError(f"{call.name} reached the port under the data block")


def context(name: str, path: str = "tool:0.0") -> ToolContext:
    scope = RunScope(thread_id="t", run_id="r", path=(path,))
    spec = ToolSpec(name=name, description=name, input_schema={"type": "object"})
    return ToolContext(scope=scope, idempotency_key="k-" + path, attempt=1, spec=spec)


async def call_tool(extension, name: str, args: dict):
    port = extension.wrap_tools(NoTools())
    return await port.run(ToolCall(id="c", name=name, args=args), context(name))


def run_sql(extension, query: str):
    """The `sql` tool's result, as JSON; a refusal raises its `ToolFailure`."""
    import asyncio

    result = asyncio.run(call_tool(extension, "sql", {"query": query}))
    return json.loads(result) if isinstance(result, str) else result


async def sql(extension, query: str):
    result = await call_tool(extension, "sql", {"query": query})
    return json.loads(result) if isinstance(result, str) else result


async def search(extension, text: str, limit: int = 5):
    result = await call_tool(
        extension, "search_metrics", {"text": text, "limit": limit}
    )
    return json.loads(result) if isinstance(result, str) else result


async def refusal(extension, query: str) -> str:
    """The kind of the `ToolFailure` the `sql` tool raises for `query`."""
    try:
        await sql(extension, query)
    except ToolFailure as failure:
        return failure.kind
    raise AssertionError(f"sql ran {query!r}")


def analyst_file(
    files: Path | str,
    *,
    metrics: Path | str | None = None,
    citations: bool = False,
    extra: str = "",
    tools: str = "",
    delegates: str = "",
) -> str:
    """An agent file that turns the data block on over `files` (and `metrics`)."""
    data = f"files: {files}"
    if metrics is not None:
        data += f", metrics: {metrics}"
    lines = [
        "---",
        "description: Analyses the news site's traffic",
        f"data: {{{data}}}",
    ]
    if citations:
        lines.append("citations: strict")
    if tools:
        lines.append(f"tools: [{tools}]")
    if delegates:
        lines.append(f"delegates: [{delegates}]")
    if extra:
        lines.append(extra)
    lines += ["---", "You investigate drops in the news site's traffic."]
    return "\n".join(lines) + "\n"


def tool_names(harness, agent: str) -> dict[str, str]:
    """The agent's tools by name, with their risk."""
    brain = harness.registry.agents[agent].brain
    return {spec.name: spec.risk for spec in brain.tools}


def tool_results(requests, name: str) -> list:
    """The results of every `name` call the model saw, parsed, in order."""
    from agents.messages import Msg, ToolCallPart, ToolResultPart
    from tests.support import text

    found, names = [], {}
    for request in requests:
        for raw in request.messages:
            message = Msg.model_validate(raw)
            for part in message.parts:
                if isinstance(part, ToolCallPart):
                    names[part.id] = part.name
                if isinstance(part, ToolResultPart) and names.get(part.call_id) == name:
                    shown = text(Msg(role="tool", parts=[part]))
                    try:
                        value = json.loads(shown)
                    except ValueError:
                        value = shown
                    if value not in found:
                        found.append(value)
    return found


def tiny_news(folder: Path) -> Path:
    """A small news-shaped dataset the kit writes (U74, DQ1's neighbours): 10 days
    x 3 sections x 2 devices x 5 sources of traffic, and a sections table. Fixed
    values, so a query over it has a known answer; no planted cause."""
    import csv

    folder.mkdir(parents=True, exist_ok=True)
    sections = ["news", "sport", "culture"]
    with (folder / "traffic.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["date", "section", "device", "source", "sessions", "clicks"])
        for day in range(1, 11):
            for s, section in enumerate(sections):
                for d, device in enumerate(["desktop", "mobile"]):
                    for n, source in enumerate(
                        ["search", "social", "newsletter", "direct", "partner"]
                    ):
                        sessions = 100 + 10 * s + 5 * d + n + day
                        writer.writerow(
                            [
                                f"2026-11-{day:02d}",
                                section,
                                device,
                                source,
                                sessions,
                                sessions // 4,
                            ]
                        )
    with (folder / "sections.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["section", "desk"])
        writer.writerows([["news", "City"], ["sport", "Sport"], ["culture", "Arts"]])
    return folder
