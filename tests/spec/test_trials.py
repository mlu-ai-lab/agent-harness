"""U82 (M3, #227): the case format and the trial runner on Pydantic Evals (E3).

`run_trials` runs a Harness's agent on each case. Write tools are swapped for
the fakes `run_trials(fakes=...)` gives; a case tagged `model-played:<tool>`
needs none (ADR 0117). A trial passes when every scorer passed.
"""

import math
import statistics

import pytest

from agents.evals import (
    CaseResult,
    TrialReport,
    TrialResult,
    paired_difference,
    run_trials,
)
from agents.tools import tool
from contract.evals import HELD_OUT, Case, Environment, Score, pass_at_k, pass_hat_k
from kernel.ports import Finished
from tests.blocks import blocks_harness
from tests.m3 import run_record
from tests.support import ScriptedModel, final, response, stub_xfail

pytestmark = stub_xfail("#227")

LEAD = """---
description: Looks up and publishes
tools: [lookup, publish]
---
Look up, then publish.
"""


class AnswerIs:
    name, version = "answer_is", "1"

    async def score(self, record, expected):
        ok = record.answer == expected["answer"]
        return Score(
            value=float(ok),
            passed=ok,
            reason="compared",
            grader=self.name,
            grader_version="1",
        )


def tools(service, lookups):
    @tool
    def lookup(key: str) -> str:
        """Look a key up."""
        lookups.append(key)
        return f"value of {key}"

    @tool(risk="write")
    def publish(text: str) -> str:
        """Publish a text."""
        return service.commit(text, text)

    return [lookup, publish]


def script():
    return {
        ("llm:0",): response(
            calls=[
                ("call_0", "lookup", {"key": "k"}),
                ("call_1", "publish", {"text": "found"}),
            ]
        ),
        ("llm:1",): final("done"),
    }


def case(case_id="c1", *, tags=(), task="Look k up and publish it."):
    return Case(
        case_id=case_id,
        task=task,
        expected={"answer": "done"},
        tags=list(tags),
        environment=Environment(),
    )


def build(tmp_path, fake_service, lookups=None, model=None):
    return blocks_harness(
        tmp_path,
        {"lead": LEAD},
        model or ScriptedModel(script()),
        runtime="plain",
        tools=tools(fake_service, [] if lookups is None else lookups),
    )


FAKES = {"publish": lambda text: f"faked {text}"}


async def test_U82_each_trial_runs_on_its_own_thread_with_fakes(tmp_path, fake_service):
    h = build(tmp_path, fake_service)
    report = await run_trials(
        h, [case()], [AnswerIs()], agent="lead", trials=3, fakes=FAKES
    )
    [result] = report.cases
    assert result.error is None and len(result.trials) == 3
    records = [t.record for t in result.trials]
    assert len({r.thread_id for r in records}) == 3  # no thread shared
    assert len({r.run_id for r in records}) == 3
    keys = [s.idempotency_key for r in records for s in r.outcome]
    assert len(keys) == len(set(keys)) == 3  # no ledger row shared
    assert fake_service.calls() == []  # the fake answered, not the service
    publish = [e for r in records for e in r.effects if e.kind == "tool:publish"]
    assert [e.result for e in publish] == ["faked found"] * 3
    assert all(t.passed for t in result.trials)
    assert (result.pass_at_k, result.pass_hat_k) == (1.0, 1.0)
    assert (report.k, report.pass_at_k, report.pass_hat_k) == (3, 1.0, 1.0)
    assert report.steps == 6  # two model calls per trial


async def test_U82_a_write_tool_with_no_fake_fails_the_case_at_build(
    tmp_path, fake_service
):
    model = ScriptedModel(script())
    h = build(tmp_path, fake_service, model=model)
    report = await run_trials(h, [case()], [AnswerIs()], agent="lead")
    [result] = report.cases
    assert result.trials == [] and "publish" in (result.error or "")
    assert model.requests == [] and fake_service.calls() == []
    played = await run_trials(
        h, [case(tags=["model-played:publish"])], [AnswerIs()], agent="lead"
    )
    assert played.cases[0].error is None and len(played.cases[0].trials) == 1
    assert fake_service.calls() == []  # the model played it


async def test_U82_the_dev_split_never_loads_a_held_out_case(tmp_path, fake_service):
    model = ScriptedModel(script())
    h = build(tmp_path, fake_service, model=model)
    cases = [
        case("dev-1"),
        case("held-1", tags=[HELD_OUT], task="SECRET held-out task"),
    ]
    dev = await run_trials(h, cases, [AnswerIs()], agent="lead", fakes=FAKES)
    assert [c.case_id for c in dev.cases] == ["dev-1"]
    assert "SECRET" not in str([r.messages for r in model.requests])
    held = await run_trials(
        h, cases, [AnswerIs()], agent="lead", split="held-out", fakes=FAKES
    )
    assert [c.case_id for c in held.cases] == ["held-1"]
    both = await run_trials(
        h, cases, [AnswerIs()], agent="lead", split="all", fakes=FAKES
    )
    assert sorted(c.case_id for c in both.cases) == ["dev-1", "held-1"]


# (passes, k) -> (pass@k, pass^k), by hand: 1 - C(n-c, k)/C(n, k) and C(c, k)/C(n, k).
TABLE = [
    ([True, False, True], 1, 2 / 3, 2 / 3),
    ([True, False, True], 2, 1.0, 1 / 3),
    ([True, False, True], 3, 1.0, 0.0),
    ([False, False, False], 2, 0.0, 0.0),
    ([True, True, True, True], 3, 1.0, 1.0),
    ([True, False, False, False, False], 2, 0.4, 0.0),
    ([True, True, False, False, False], 2, 0.7, 0.1),
]


@pytest.mark.parametrize(("passes", "k", "at", "hat"), TABLE)
def test_U82_pass_at_k_and_pass_hat_k_match_a_hand_computed_table(passes, k, at, hat):
    assert pass_at_k(passes, k) == pytest.approx(at)
    assert pass_hat_k(passes, k) == pytest.approx(hat)


def test_U82_k_above_the_trials_is_refused():
    with pytest.raises(ValueError):
        pass_at_k([True, False], 3)


def report_of(means):
    cases = [
        CaseResult(
            case_id=f"c{i}",
            trials=[
                TrialResult(
                    record=run_record(run_id=f"r{i}"),
                    scores=[
                        Score(
                            value=v,
                            passed=v >= 0.5,
                            reason="",
                            grader="g",
                            grader_version="1",
                        )
                    ],
                    passed=v >= 0.5,
                )
            ],
            pass_at_k=1.0,
            pass_hat_k=1.0,
        )
        for i, v in enumerate(means)
    ]
    return TrialReport(
        k=1, cases=cases, pass_at_k=1.0, pass_hat_k=1.0, cost_usd=None, steps=0
    )


def test_U82_a_paired_comparison_gives_the_mean_difference_with_a_95_interval():
    a = report_of([0.5, 0.6, 0.7, 0.8, 0.9])
    b = report_of([0.6, 0.8, 0.7, 1.0, 1.0])
    paired = paired_difference(a, b)
    diffs = [0.1, 0.2, 0.0, 0.2, 0.1]
    half = 2.7764451 * statistics.stdev(diffs) / math.sqrt(5)  # Student's t, 4 df
    assert paired.n == 5
    assert paired.mean_difference == pytest.approx(0.12)
    assert (paired.low, paired.high) == (
        pytest.approx(0.12 - half, abs=1e-4),
        pytest.approx(0.12 + half, abs=1e-4),
    )


async def test_U82_an_environment_whose_checksum_differs_fails_its_case(
    tmp_path, fake_service
):
    h = build(tmp_path, fake_service)
    bad = case("generated").model_copy(
        update={
            "environment": Environment(
                generator="news_data", seed=7, cause=None, checksum="0" * 64
            )
        }
    )
    report = await run_trials(h, [bad], [AnswerIs()], agent="lead", fakes=FAKES)
    [result] = report.cases
    assert result.trials == [] and "checksum" in (result.error or "")


async def test_U82_a_recorded_run_becomes_a_case_whose_tools_are_served(
    tmp_path, fake_service
):
    lookups = []
    h = build(tmp_path, fake_service, lookups)
    done = await h.run("lead", "Look k up and publish it.", thread="original")
    assert isinstance(done, Finished) and lookups == ["k"]
    served = Case.from_recording(done.run_id, {"answer": "done"})
    assert served.environment.recording == done.run_id
    calls = len(fake_service.calls())
    report = await run_trials(h, [served], [AnswerIs()], agent="lead")
    [result] = report.cases
    assert result.error is None and result.trials[0].passed
    assert lookups == ["k"]  # the recording answered, not the tool
    assert len(fake_service.calls()) == calls  # nor the write tool
    [lookup] = [e for e in result.trials[0].record.effects if e.kind == "tool:lookup"]
    assert lookup.result == "value of k"


async def test_U82_the_report_is_pydantic_evals_report_with_our_scores(
    tmp_path, fake_service
):
    h = build(tmp_path, fake_service)
    report = await run_trials(
        h, [case("c1"), case("c2")], [AnswerIs()], agent="lead", trials=2, fakes=FAKES
    )
    evals = report.report
    assert type(evals).__name__ == "EvaluationReport"
    assert len(evals.cases) == 4  # two cases, two trials each
    for row in evals.cases:
        assert row.scores["answer_is"].value == 1.0
        assert row.assertions["answer_is.passed"].value is True
