"""The workspace's port (F2, ADR 0071, ADR 0104): file tools over the copy of the
agent's folder in the run's sandbox.

The protocol lives here so `features/workspace.py` and its adapter in
`ports/harness.py` (Harness `FileSystem`) can both import it (ADR 0069).
"""

from collections.abc import Callable, Collection, Mapping
from typing import Protocol

from pydantic import JsonValue

from contract.sandbox import Sandbox

# Where the copy sits in the sandbox, and where the file tools see it.
COPY_ROOT = "/workspace"


class FileTools(Protocol):
    """The workspace's file tools on one copy, by Harness `FileSystem`'s names
    (`read_file`, `write_file`, `edit_file`, `list_directory`, `search_files`,
    `find_files`), with paths relative to the copy."""

    async def call(self, tool: str, args: Mapping[str, JsonValue]) -> JsonValue:
        """The tool's result; a refused path raises ToolFailure."""
        raise NotImplementedError


# The file tools on the copy under COPY_ROOT in a sandbox, given the copy's files
# (relative paths): a sandbox lists nothing, so the workspace names them.
type OpenFiles = Callable[[Sandbox, Collection[str]], FileTools]
