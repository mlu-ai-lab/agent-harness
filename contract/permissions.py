from collections.abc import Sequence

from kernel.effects import ToolSpec
from kernel.pipeline import Stage


class PermissionsExtension:
    stage = Stage.ALLOWLIST
    provides = frozenset({"permissions"})

    def __init__(
        self,
        tools: Sequence[ToolSpec],
        *,
        limits: dict[str, int] | None = None,
        native_tools: Sequence[ToolSpec] = (),
    ):
        raise NotImplementedError
