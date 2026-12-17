"""The large-outputs block (F5, ADR 0073): a tool output over the limit is saved in
full as a run file; the model sees its head, its tail and its path, and reads
more with the read tool `read_output`.

The wrapper runs inside the tool's durable step, under the ledger (stage
REDACT), so the file is written before the step's result is saved, and a write
tool's ledger entry keeps the view the model saw. A re-run step writes the same
file (it is keyed by thread, run and effect path); a resume reuses the saved
view; a replay serves the recorded view and the recorded `read_output` results.
"""

import json
from collections.abc import Callable

from pydantic import JsonValue

from contract.files import RunFiles
from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.pipeline import Stage
from kernel.ports import ToolContext, ToolPort

type Cut = Callable[[str], tuple[str, str] | None]

READ_OUTPUT = ToolSpec(
    name="read_output",
    description=(
        "Read part of a tool output that was too long to show in full. `path` is"
        " the file the shortened output names; `offset` and `limit` count"
        " characters from the start of the full output."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "offset": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1},
        },
        "required": ["path"],
        "additionalProperties": False,
    },
    idempotent=True,
)


class LargeOutputsExtension:
    stage = Stage.REDACT
    provides = frozenset({"outputs"})

    def __init__(
        self,
        files: RunFiles,
        *,
        limit_chars: int,
        head_chars: int,
        tail_chars: int,
        cut: Cut | None = None,
    ):
        """`cut` gives an output's head and tail when it is over the limit: the
        Harness passes `ports.harness.harness_limits` (features never import
        ports); None slices by the three sizes. `read_output` returns at most
        `limit_chars` characters, so what it reads is never cut again."""
        if limit_chars < 1 or head_chars < 0 or tail_chars < 0:
            raise ValueError("outputs: limit_chars must be >= 1, head and tail >= 0")
        if head_chars + tail_chars >= limit_chars:
            raise ValueError(
                "outputs: head_chars + tail_chars must be under limit_chars"
            )
        self.files, self.limit_chars = files, limit_chars
        self.cut: Cut = cut or _slices(limit_chars, head_chars, tail_chars)

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        return _OutputTools(tools, self)


def _slices(limit_chars: int, head_chars: int, tail_chars: int) -> Cut:
    def cut(text: str) -> tuple[str, str] | None:
        if len(text) <= limit_chars:
            return None
        return text[:head_chars], text[len(text) - tail_chars :]

    return cut


def shortened(head: str, tail: str, total: int, path: str) -> str:
    """What the model sees of an output over the limit: the path verbatim, in
    backticks, so the model can pass it to read_output (ADR 0077)."""
    left_out = total - len(head) - len(tail)
    note = (
        f"[{left_out:,} of {total:,} characters not shown. The full output is"
        f" saved as `{path}`: call {READ_OUTPUT.name} with that path, an offset"
        f" and a limit to read any part; the part not shown starts at offset"
        f" {len(head):,}.]"
    )
    return "\n".join(part for part in (head, note, tail) if part)


class _OutputTools(ToolPort):
    """Answers read_output from the run's files; saves and shortens every other
    tool's output over the limit."""

    def __init__(self, inner: ToolPort, extension: LargeOutputsExtension):
        self.inner, self.extension = inner, extension

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if call.name == READ_OUTPUT.name:
            return self._read(call, ctx)
        value = await self.inner.run(call, ctx)
        text = (
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        )
        piece = self.extension.cut(text)
        if piece is None:
            return value
        saved = self.extension.files.put(ctx.scope, text.encode())
        head, tail = piece
        return shortened(head, tail, len(text), saved.path)

    def _read(self, call: ToolCall, ctx: ToolContext) -> str:
        """Characters of a file of this run (thread and run from the call's own
        scope), at most the limit."""
        path, offset = call.args.get("path"), call.args.get("offset", 0)
        limit = call.args.get("limit", self.extension.limit_chars)
        if not isinstance(path, str) or type(offset) is not int or offset < 0:
            raise ToolFailure(
                "invalid_args",
                "read_output needs a path and an offset >= 0",
                nothing_sent=True,
            )
        if type(limit) is not int or limit < 1:
            raise ToolFailure(
                "invalid_args", "read_output's limit must be >= 1", nothing_sent=True
            )
        scope = ctx.scope
        try:
            data = self.extension.files.read(scope.thread_id, scope.run_id, path)
        except FileNotFoundError:
            raise ToolFailure(
                "invalid_args",
                f"{path!r} is not a saved output of this run",
                nothing_sent=True,
            ) from None
        text = data.decode()
        return text[offset : offset + min(limit, self.extension.limit_chars)]
