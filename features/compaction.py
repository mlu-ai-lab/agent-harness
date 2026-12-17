"""The compaction block (F4, ADR 0072): trims as a pure `model_view` step, and
summaries as saved model steps the tool-loop brain emits. Both off by default.
"""

from collections.abc import Sequence
from typing import Literal

from kernel.pipeline import Stage

type Trim = Literal[
    "clear_tool_results", "deduplicate_file_reads", "clamp_oversized_messages"
]

# The summary prompt, vendored from Pi (MIT) and Codex (Apache-2.0) by #162 after
# its replay bake-off, with entries in vendor.toml and THIRD_PARTY_NOTICES.
SUMMARY_PROMPT = ""


class CompactionExtension:
    stage = Stage.TOOL
    provides = frozenset({"compaction"})

    def __init__(
        self,
        *,
        trims: Sequence[Trim] = (),
        threshold_tokens: int | None = None,
        compact_tool: bool = False,
        keep_tokens: int = 20000,
    ):
        raise NotImplementedError("#162: CompactionExtension (F4)")
