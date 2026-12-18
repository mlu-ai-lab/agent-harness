import sys
from types import ModuleType

from opentelemetry.sdk.trace import TracerProvider

from agents import cli
from agents.evals.graders import ExactMatch
from ports import otel
from tests.support import ScriptedModel, final


def test_eval_cli_exports_graded_rows_with_trace_links(
    tmp_path, fake_braintrust, monkeypatch, capsys
):
    agents = tmp_path / "examples" / "lead" / "agents"
    agents.mkdir(parents=True)
    (agents / "lead.md").write_text(
        "---\ndescription: Lead\nmodel: test\n---\nGive the answer.\n"
    )
    cases = tmp_path / "evals" / "lead" / "cases"
    cases.mkdir(parents=True)
    (cases / "example.yaml").write_text(
        "case_id: example\ntask: What happened?\nexpected: {answer: done}\n"
        "environment: {}\n"
    )
    scorers = ModuleType("evals.lead.scorers")
    scorers.__dict__["SCORERS"] = [ExactMatch()]
    monkeypatch.setitem(sys.modules, scorers.__name__, scorers)
    monkeypatch.setattr(cli, "__file__", str(tmp_path / "agents" / "cli.py"))
    model = ScriptedModel({("llm:0",): final("done")})
    monkeypatch.setattr(cli, "PydanticAIModel", lambda *args, **kwargs: model)
    monkeypatch.setattr(otel, "otlp_tracer_provider", TracerProvider)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://unused")
    monkeypatch.setenv("LANGFUSE_PROJECT_ID", "test-project")

    assert cli.evals(["--agent", "lead", "--trials", "2", "--braintrust"]) == 0
    assert "Overall  pass@2=1.000  pass^2=1.000" in capsys.readouterr().out
    rows = fake_braintrust.wait_rows(2)
    assert len({row["metadata"]["run_id"] for row in rows}) == 2
    for row in rows:
        assert row["scores"] == {"exact_match": 1.0}
        assert "/project/test-project/traces/" in row["metadata"]["trace_url"]
