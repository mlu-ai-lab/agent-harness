import pytest

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from contract.settings import cli_spend_limits, retention_windows
from tests.support import ScriptedModel


def test_file_and_env_defaults_reach_the_harness(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_MAX_STEPS", "9")
    (tmp_path / "harness.toml").write_text(
        "max_steps = 7\nrun_step_budget = 30\nmax_cost_usd = 1.25\n"
        'model = "test-model"\ncompaction_threshold_tokens = 1234\n'
    )
    (tmp_path / "lead.md").write_text("---\ndescription: Lead\ncompaction: {}\n---\nHi")
    (tmp_path / "other.md").write_text(
        "---\ndescription: Other\nmax_steps: 4\nmodel: other-model\n"
        "max_cost_usd: null\n---\nHi"
    )

    harness = Harness.from_dir(tmp_path, model=ScriptedModel({}))
    lead, other = (harness.registry.agents[name] for name in ("lead", "other"))
    assert harness.registry.run_step_budget == 30
    assert (lead.max_steps, lead.max_cost_usd) == (9, 1.25)
    assert (other.max_steps, other.max_cost_usd) == (4, None)
    assert isinstance(lead.brain, ToolLoopBrain) and isinstance(
        other.brain, ToolLoopBrain
    )
    assert lead.brain.compaction is not None
    assert lead.brain.settings["model"] == "test-model"
    assert other.brain.settings["model"] == "other-model"
    assert lead.brain.compaction.threshold_tokens == 1234
    assert other.brain.compaction is None


async def test_http_body_limit_file_and_legacy_env(tmp_path, monkeypatch, api_client):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "harness.toml").write_text("max_request_body_bytes = 32\n")
    files = {"lead": "---\ndescription: Test agent\n---\nAnswer briefly."}
    for override, status in [(None, 413), ("64", 422)]:
        if override is not None:
            monkeypatch.setenv("HARNESS_MAX_REQUEST_BODY_BYTES", override)
        api = await api_client(files, ScriptedModel({}), auth="header")
        client = api.client()
        thread = (await client.post("/threads")).json()["thread_id"]
        response = await client.post(
            f"/threads/{thread}/runs",
            content=b"{" + b" " * 32,
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == status


def test_unknown_setting_reports_a_typo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "harness.toml").write_text("max_step = 7\n")
    with pytest.raises(ValueError, match="max_step"):
        Harness.from_dir(tmp_path, model=ScriptedModel({}))


def test_explicit_file_and_existing_json_overrides(tmp_path, monkeypatch):
    config = tmp_path / "owner.toml"
    config.write_text(
        '[[spend]]\nscope = "tenant"\nwindow = "day"\nusd = 25\n'
        "[retention_days]\ntenant-a = 14\n"
    )
    monkeypatch.setenv("HARNESS_CONFIG", str(config))

    assert cli_spend_limits()[0].usd == 25
    assert retention_windows() == {"tenant-a": 14}
    monkeypatch.setenv("HARNESS_SPEND", '[{"scope":"tenant","window":"day","usd":10}]')
    monkeypatch.setenv("HARNESS_RETENTION_DAYS", '{"tenant-a":7}')
    assert cli_spend_limits()[0].usd == 10
    assert retention_windows() == {"tenant-a": 7}
