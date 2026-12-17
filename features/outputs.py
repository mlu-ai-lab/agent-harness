"""The large-outputs block (F5, ADR 0073): a tool output over the limit is saved in
full as a run file; the model sees its head, its tail and its path, and reads
more with the read tool `read_output`.
"""

from contract.files import RunFiles
from kernel.pipeline import Stage


class LargeOutputsExtension:
    stage = Stage.REDACT
    provides = frozenset({"outputs"})

    def __init__(
        self, files: RunFiles, *, limit_chars: int, head_chars: int, tail_chars: int
    ):
        raise NotImplementedError("#163: LargeOutputsExtension (F5)")
