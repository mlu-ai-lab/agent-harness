"""The workspace block (F2, ADR 0071): the agent edits a copy of its folder inside
the run's sandbox, with contained file tools, and `apply_changes` (irreversible,
needs approval) writes the copy's changes to the real files once, as a patch.
"""

from pathlib import Path

from kernel.pipeline import Stage


class WorkspaceExtension:
    stage = Stage.TOOL
    provides = frozenset({"workspace"})

    def __init__(self, folder: Path | str):
        raise NotImplementedError("#161: WorkspaceExtension (F2)")
