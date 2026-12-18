"""PE1 (M3, #227): the Pydantic Evals adapter, pinned (E3, ADR 0112).

`run_dataset` turns three fixed cases into a Pydantic Evals dataset; the task
returns a fixed record per case, and two of our scorers run as evaluators. Each
scorer reports as the score `<name>` and the assertion `<name>.passed`
(ADR 0117). The report's case names, scores and assertions are pinned, so a
Pydantic Evals bump that changes them fails here.
"""

from contract.evals import Case, Environment, Score
from ports.evals import run_dataset
from tests.m3 import run_record
from tests.support import stub_xfail

pytestmark = stub_xfail("#227")

CASES = [
    Case(
        case_id=f"case-{n}",
        task=f"task {n}",
        expected={"answer": f"answer {n}"},
        environment=Environment(),
    )
    for n in range(3)
]
OUTPUTS = {"case-0": "answer 0", "case-1": "answer 1", "case-2": "wrong"}


class Exact:
    name, version = "exact", "1"

    async def score(self, record, expected):
        ok = record.answer == expected["answer"]
        return Score(
            value=float(ok),
            passed=ok,
            reason="equal" if ok else "differs",
            grader="exact",
            grader_version="1",
        )


class Length:
    name, version = "length", "1"

    async def score(self, record, expected):
        value = min(1.0, len(str(record.answer)) / 8)
        return Score(
            value=value,
            passed=value >= 1.0,
            reason=f"{len(str(record.answer))} chars",
            grader="length",
            grader_version="1",
        )


async def task(case):
    return run_record(
        run_id=case.case_id, input=case.task, answer=OUTPUTS[case.case_id]
    )


async def test_PE1_a_fixed_dataset_gives_a_pinned_report():
    report = await run_dataset("pe1", CASES, task, [Exact(), Length()])
    rows = {
        row.name: (
            {k: (v.value, v.reason) for k, v in row.scores.items()},
            {k: v.value for k, v in row.assertions.items()},
        )
        for row in report.cases
    }
    assert rows == {
        "case-0": (
            {"exact": (1.0, "equal"), "length": (1.0, "8 chars")},
            {"exact.passed": True, "length.passed": True},
        ),
        "case-1": (
            {"exact": (1.0, "equal"), "length": (1.0, "8 chars")},
            {"exact.passed": True, "length.passed": True},
        ),
        "case-2": (
            {"exact": (0.0, "differs"), "length": (0.625, "5 chars")},
            {"exact.passed": False, "length.passed": False},
        ),
    }
    assert report.name == "pe1"


async def test_PE1_trials_repeat_each_case():
    report = await run_dataset("pe1", CASES[:1], task, [Exact()], trials=3)
    assert len(report.cases) == 3
    assert all(row.scores["exact"].value == 1.0 for row in report.cases)
