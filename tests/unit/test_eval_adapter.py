from contract.evals import Case, Environment
from ports.evals import run_dataset
from tests.m3 import run_record


async def test_a_raising_scorer_contributes_a_failed_score_to_each_repeat():
    class Broken:
        name = "broken"
        version = "1"

        async def score(self, record, expected):
            raise ValueError("invalid expectation")

    async def task(case):
        return run_record(run_id=case.case_id)

    case = Case(case_id="case", task="task", expected=None, environment=Environment())
    report = await run_dataset("eval", [case], task, [Broken()], trials=2)
    assert len(report.cases) == 2
    assert all(row.scores["broken"].value == 0 for row in report.cases)
    assert all(row.assertions["broken.passed"].value is False for row in report.cases)
