"""Code graders (E5, #226, ADR 0112): pure `Scorer`s over a `RunRecord`.

Each reads one key of the case's expected outcome (`expected`, a JSON object)
and gives a `Score` with value, pass, reason, its name and version (ADR 0117):

| Grader | Name | Reads | Passes when |
|---|---|---|---|
| `ExactMatch()` | exact_match | `answer` | the record's answer equals it |
| `NumericTolerance(rel=0.05)` | numeric_tolerance | `numbers` ({field: value}) | each answer field is within `rel` of its value; value is the share that are |
| `AnswerSchema(schema)` | answer_schema | (none) | the answer validates against the JSON Schema |
| `RequiredTools()` | required_tools | `tools` | every named tool was called |
| `ForbiddenTools()` | forbidden_tools | `forbidden_tools` | none was called |
| `ArgumentsMatch()` | arguments | `arguments` ({tool: {arg: value}}) | some call of each tool had those arguments |
| `StepBudget()` | step_budget | `max_steps` | the run made at most that many model calls |
| `CostBudget()` | cost_budget | `max_cost_usd` | the run's cost is known and at most that |
| `LedgerOutcome()` | ledger_outcome | `side_effects` (tool names) | the ledger committed exactly those, none unknown |

A tool call is an effect whose kind is "tool:<name>"; a model call is "llm".
A grader whose key is missing raises ValueError: `safe_score` turns that, or any
error, into a failed `Score` naming it. Nothing a grader does changes a run
(invariant 18).
"""

from pydantic import JsonValue

from contract.evals import Score, Scorer
from contract.records import RunRecord


class _Grader:
    name: str
    version = "1"

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        raise NotImplementedError(f"#226: {type(self).__name__}.score (E5)")


class ExactMatch(_Grader):
    name = "exact_match"

    def __init__(self):
        raise NotImplementedError("#226: ExactMatch (E5)")


class NumericTolerance(_Grader):
    name = "numeric_tolerance"

    def __init__(self, *, rel: float = 0.05):
        raise NotImplementedError("#226: NumericTolerance (E5)")


class AnswerSchema(_Grader):
    name = "answer_schema"

    def __init__(self, schema: dict[str, JsonValue]):
        raise NotImplementedError("#226: AnswerSchema (E5)")


class RequiredTools(_Grader):
    name = "required_tools"

    def __init__(self):
        raise NotImplementedError("#226: RequiredTools (E5)")


class ForbiddenTools(_Grader):
    name = "forbidden_tools"

    def __init__(self):
        raise NotImplementedError("#226: ForbiddenTools (E5)")


class ArgumentsMatch(_Grader):
    name = "arguments"

    def __init__(self):
        raise NotImplementedError("#226: ArgumentsMatch (E5)")


class StepBudget(_Grader):
    name = "step_budget"

    def __init__(self):
        raise NotImplementedError("#226: StepBudget (E5)")


class CostBudget(_Grader):
    name = "cost_budget"

    def __init__(self):
        raise NotImplementedError("#226: CostBudget (E5)")


class LedgerOutcome(_Grader):
    name = "ledger_outcome"

    def __init__(self):
        raise NotImplementedError("#226: LedgerOutcome (E5)")


async def safe_score(scorer: Scorer, record: RunRecord, expected: JsonValue) -> Score:
    """The one way a scorer is called: an error becomes a failed `Score` (value 0)
    whose reason names it, graded as the scorer's name and version."""
    raise NotImplementedError("#226: safe_score (E5)")
