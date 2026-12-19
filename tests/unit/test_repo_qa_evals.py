from pathlib import Path

import pytest

from contract.evals import HELD_OUT, Case
from contract.records import SCHEMA_VERSION, EffectRecord, RunRecord
from evals.repo_qa.scorers import CitationGrounding, SourceCoverage, Sources
from features.skills import yaml_mapping
from kernel.effects import Usage

ROOT = Path(__file__).resolve().parents[2]
FILE = "docs/learn/guarantees.md"
ADR = "docs/adr/0009-ledger-and-tool-step.md"
SHA = "a" * 40
EXPECTED = {"files": [FILE], "adrs": [ADR]}


def citation(path, **change):
    return {"path": path, "commit": SHA, "start": 5, "end": 5, **change}


def effect(path, *, kind="tool:read_source", result=None):
    return EffectRecord(
        path="tool:1.0",
        kind=kind,
        arguments={},
        result={**citation(path), "lines": ["Source excerpt"]}
        if result is None
        else result,
        attempts=1,
        cost_usd=None,
    )


def record(citations, effects):
    return RunRecord(
        schema_version=SCHEMA_VERSION,
        thread_id="thread",
        run_id="run",
        trace_id=None,
        user_id=None,
        tenant_id=None,
        input="Question",
        answer={"claims": [{"text": "Claim", "citations": citations}]},
        citations=[],
        effects=effects,
        outcome=[],
        stamps=[],
        usage=Usage(),
        status="done",
    )


async def test_both_graders_pass_for_cited_reads():
    run = record([citation(FILE), citation(ADR)], [effect(FILE), effect(ADR)])
    for grader in (CitationGrounding(), SourceCoverage()):
        score = await grader.score(run, EXPECTED)
        assert score.passed and score.value == 1


@pytest.mark.parametrize(
    "bad",
    [
        effect(
            ADR, result={**citation(ADR, commit="b" * 40), "lines": ["Other commit"]}
        ),
        effect(ADR, result={**citation(ADR, start=4, end=4), "lines": ["Other line"]}),
        effect(ADR, result={**citation(ADR), "lines": []}),
        effect(ADR, result="The result was withheld"),
        effect(ADR, kind="tool:search_docs"),
        effect(ADR).model_copy(update={"path": "agent:0.0/tool:1.0"}),
    ],
)
async def test_false_citations_do_not_count_toward_coverage(bad):
    run = record([citation(FILE), citation(ADR)], [effect(FILE), bad])
    for grader in (CitationGrounding(), SourceCoverage()):
        score = await grader.score(run, EXPECTED)
        assert not score.passed and score.value == 0.5
    assert ADR in (await SourceCoverage().score(run, EXPECTED)).reason


async def test_a_read_without_a_citation_does_not_count_toward_coverage():
    run = record([citation(FILE)], [effect(FILE), effect(ADR)])
    assert (await CitationGrounding().score(run, EXPECTED)).passed
    assert not (await SourceCoverage().score(run, EXPECTED)).passed


@pytest.mark.parametrize(
    "answer", [None, {"claims": []}, {"claims": [{"text": "Missing citations"}]}]
)
async def test_missing_citations_fail_both_graders(answer):
    run = record([], []).model_copy(update={"answer": answer})
    for grader in (CitationGrounding(), SourceCoverage()):
        assert not (await grader.score(run, EXPECTED)).passed


def test_case_ids_splits_and_source_paths():
    paths = sorted((ROOT / "evals/repo_qa/cases").glob("*.yml"))
    cases = [
        Case.model_validate(yaml_mapping(p.read_text(), document=str(p))) for p in paths
    ]
    assert len(cases) >= 20 and len({c.case_id for c in cases}) == len(cases)
    assert 0.2 <= sum(HELD_OUT in c.tags for c in cases) / len(cases) <= 0.3
    for case, path in zip(cases, paths, strict=True):
        assert case.case_id == path.stem and case.task.strip()
        expected = Sources.model_validate(case.expected)
        assert all(
            (ROOT / source).is_file() for source in expected.files + expected.adrs
        )
        assert all(source.startswith("docs/adr/") for source in expected.adrs)
        assert all(not source.startswith("docs/adr/") for source in expected.files)


def test_screenshot_cases_attach_checked_images():
    from contract.run_input import attach_images

    paths = sorted((ROOT / "evals/repo_qa/cases").glob("screenshot-*.yml"))
    assert len(paths) >= 4
    for path in paths:
        case = Case.model_validate(yaml_mapping(path.read_text(), document=str(path)))
        task = attach_images(
            case.task, tuple(path.parent / image for image in case.image_files)
        )
        assert isinstance(task, dict)
