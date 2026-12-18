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

from collections import Counter
from copy import deepcopy
from decimal import Decimal

from pydantic import JsonValue

from contract.evals import Score, Scorer
from contract.records import RunRecord


def _expected(expected: JsonValue, key: str) -> JsonValue:
    if not isinstance(expected, dict) or key not in expected:
        raise ValueError(f"Expected outcome must provide {key!r}")
    return expected[key]


def _names(expected: JsonValue, key: str) -> list[str]:
    value = _expected(expected, key)
    if not isinstance(value, list):
        raise ValueError(f"{key!r} must be a list of names")
    names = []
    for name in value:
        if not isinstance(name, str):
            raise ValueError(f"{key!r} must be a list of names")
        names.append(name)
    return names


def _number(value: JsonValue) -> Decimal | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _nonnegative(value: JsonValue, name: str) -> Decimal:
    number = _number(value)
    if number is None or number < 0:
        raise ValueError(f"{name!r} must be a nonnegative finite number")
    return number


def _tool_names(record: RunRecord) -> set[str]:
    return {
        effect.kind.removeprefix("tool:")
        for effect in record.effects
        if effect.kind.startswith("tool:")
    }


def _json_equal(a: JsonValue, b: JsonValue) -> bool:
    # Python also considers booleans equal to integers, including in containers.
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(
            _json_equal(x, y) for x, y in zip(a, b, strict=True)
        )
    return a == b


class _Grader:
    name: str
    version = "1"

    def _result(self, value: float, reason: str) -> Score:
        return Score(
            value=value,
            passed=value == 1,
            reason=reason,
            grader=self.name,
            grader_version=self.version,
        )


class ExactMatch(_Grader):
    name = "exact_match"

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        matches = _json_equal(record.answer, _expected(expected, "answer"))
        reason = "Answer matches" if matches else "Answer differs from expected"
        return self._result(float(matches), reason)


class NumericTolerance(_Grader):
    name = "numeric_tolerance"

    def __init__(self, *, rel: float = 0.05):
        self._rel = _nonnegative(rel, "rel")

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        numbers = _expected(expected, "numbers")
        if not isinstance(numbers, dict):
            raise ValueError("'numbers' must be an object of expected numeric fields")
        answer = record.answer if isinstance(record.answer, dict) else {}
        mismatched = []
        for field, value in numbers.items():
            target = _number(value)
            if target is None:
                raise ValueError(f"Expected field {field!r} must be a finite number")
            actual = _number(answer.get(field))
            if actual is None or abs(actual - target) > abs(target) * self._rel:
                mismatched.append(field)
        if mismatched:
            return self._result(
                (len(numbers) - len(mismatched)) / len(numbers),
                f"Missing or outside tolerance: {', '.join(sorted(mismatched))}",
            )
        return self._result(1, "All expected numbers are within tolerance")


class AnswerSchema(_Grader):
    name = "answer_schema"

    def __init__(self, schema: dict[str, JsonValue]):
        raise NotImplementedError("#226: AnswerSchema (E5)")

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        raise NotImplementedError("#226: AnswerSchema.score (E5)")


class RequiredTools(_Grader):
    name = "required_tools"

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        missing = set(_names(expected, "tools")) - _tool_names(record)
        if missing:
            return self._result(
                0, f"Required tools missing: {', '.join(sorted(missing))}"
            )
        return self._result(1, "All required tools were called")


class ForbiddenTools(_Grader):
    name = "forbidden_tools"

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        forbidden = set(_names(expected, "forbidden_tools")) & _tool_names(record)
        if forbidden:
            return self._result(
                0, f"Forbidden tools called: {', '.join(sorted(forbidden))}"
            )
        return self._result(1, "No forbidden tools were called")


class ArgumentsMatch(_Grader):
    name = "arguments"

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        arguments = _expected(expected, "arguments")
        if not isinstance(arguments, dict):
            raise ValueError("'arguments' must map tool names to argument objects")
        mismatched = []
        for name, args in arguments.items():
            if not isinstance(args, dict):
                raise ValueError(f"Expected arguments for {name!r} must be an object")
            if not any(
                effect.kind == f"tool:{name}" and _json_equal(effect.arguments, args)
                for effect in record.effects
            ):
                mismatched.append(name)
        if mismatched:
            return self._result(
                0, f"No call with expected arguments: {', '.join(sorted(mismatched))}"
            )
        return self._result(1, "Each expected tool had a call with matching arguments")


class StepBudget(_Grader):
    name = "step_budget"

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        budget = _expected(expected, "max_steps")
        if not isinstance(budget, int) or isinstance(budget, bool) or budget < 0:
            raise ValueError("'max_steps' must be a nonnegative integer")
        steps = sum(effect.kind == "llm" for effect in record.effects)
        return self._result(
            float(steps <= budget), f"{steps} model calls, limit {budget}"
        )


class CostBudget(_Grader):
    name = "cost_budget"

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        budget = _nonnegative(_expected(expected, "max_cost_usd"), "max_cost_usd")
        cost = record.usage.cost_usd
        if cost is None:
            return self._result(0, "Run cost is unknown")
        return self._result(float(cost <= budget), f"Run cost ${cost}, limit ${budget}")


class LedgerOutcome(_Grader):
    name = "ledger_outcome"

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        expected_effects = Counter(_names(expected, "side_effects"))
        unknown = sorted(
            effect.path
            for effect in record.outcome
            if effect.status == "unknown_outcome"
        )
        if unknown:
            return self._result(
                0, f"Ledger reports unknown_outcome at {', '.join(unknown)}"
            )
        committed = Counter(
            effect.tool for effect in record.outcome if effect.status == "done"
        )
        if committed != expected_effects:
            missing = sorted((expected_effects - committed).elements())
            unexpected = sorted((committed - expected_effects).elements())
            return self._result(
                0,
                f"Ledger effects differ (missing: {missing}, unexpected: {unexpected})",
            )
        return self._result(1, "Ledger matches the expected side effects")


async def safe_score(scorer: Scorer, record: RunRecord, expected: JsonValue) -> Score:
    """Score a private snapshot so graders cannot change the run or the case."""
    try:
        return await scorer.score(record.model_copy(deep=True), deepcopy(expected))
    except Exception as error:
        return Score(
            value=0,
            passed=False,
            reason=f"{type(error).__name__}: {error}",
            grader=scorer.name,
            grader_version=scorer.version,
        )
