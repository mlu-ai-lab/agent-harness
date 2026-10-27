from collections.abc import Sequence

from kernel.effects import ToolSpec


class PermissionsExtension:
    def __init__(
        self,
        tools: Sequence[ToolSpec],
        *,
        limits: dict[str, int] | None = None,
        native_tools: Sequence[ToolSpec] = (),
    ):
        raise NotImplementedError
