"""The guardrails block (F6, ADR 0075): redaction and the injection check in the
redact-result stage, and policies in the guardrails stage, before approval.
"""

from collections.abc import Callable, Sequence
from typing import Literal

from contract.guardrails import InjectionCheck, Redactor
from kernel.effects import CallTool
from kernel.pipeline import Allow, Block, CheckContext, NeedsApproval, Stage

type Policy = Callable[[CallTool, CheckContext], Allow | Block | NeedsApproval]


class GuardrailsExtension:
    stage = Stage.GUARDRAILS
    provides = frozenset({"guardrails"})

    def __init__(
        self,
        *,
        redactor: Redactor | None = None,
        injection: InjectionCheck | None = None,
        on_injection: Literal["warn", "replace"] = "warn",
        policies: Sequence[Policy] = (),
    ):
        raise NotImplementedError("#165: GuardrailsExtension (F6)")
