"""The answer grader accepts JSON values and resolves only in-memory references."""

from agents.evals.graders import AnswerSchema, safe_score
from tests.m3 import run_record


async def test_schema_grader_validates_scalar_answers_and_local_refs():
    grader = AnswerSchema(
        {"$defs": {"count": {"type": "integer"}}, "$ref": "#/$defs/count"}
    )
    assert (await grader.score(run_record(answer=5), {})).passed
    score = await grader.score(run_record(answer="5"), {})
    assert not score.passed and "integer" in score.reason


async def test_schema_grader_does_not_load_external_files(tmp_path):
    external_schema = tmp_path / "schema.json"
    external_schema.write_text('{"type": "integer"}')
    grader = AnswerSchema({"$ref": external_schema.as_uri()})
    score = await safe_score(grader, run_record(answer=5), {})
    assert not score.passed
    assert "Unresolvable" in score.reason
