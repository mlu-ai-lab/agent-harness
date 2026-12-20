"""Required checks must report on the merge queue's combined commit."""

import os
import subprocess
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def load_workflow(name):
    return yaml.load((WORKFLOWS / name).read_text(), Loader=yaml.BaseLoader)


def test_required_checks_run_for_merge_groups():
    workflow = load_workflow("tests.yml")
    triggers = workflow["on"]
    assert "merge_group" in triggers
    assert triggers["merge_group"] == {"types": ["checks_requested"]}
    check = workflow["jobs"]["check"]
    assert check.get("name", "check") == "check"
    assert check["if"] == "${{ always() }}"


def test_required_check_needs_every_parallel_check_to_succeed():
    jobs = load_workflow("tests.yml")["jobs"]
    check = jobs["check"]
    suites = {
        job: settings["with"]
        for job, settings in jobs.items()
        if settings.get("uses") == "./.github/workflows/pytest-shard.yml"
    }
    assert set(check["needs"]) == {"static", "core", "f1-browser", *suites}
    assert all("if" not in jobs[job] for job in check["needs"])
    assert sorted(
        (suite["suite"], int(suite["shard"]), int(suite["shards"]))
        for suite in suites.values()
    ) == [("crash", i, 4) for i in range(1, 5)] + [("test", i, 2) for i in range(1, 3)]
    [step] = check["steps"]
    assert step["env"] == {"RESULTS": "${{ join(needs.*.result, ' ') }}"}
    for results, passed in [
        ("success success", True),
        ("failure success", False),
        ("success cancelled", False),
        ("success skipped", False),
        ("", False),
    ]:
        result = subprocess.run(
            ["bash", "-ec", step["run"]],
            env={**os.environ, "RESULTS": results},
            check=False,
        )
        assert (result.returncode == 0) == passed


def test_tests_workflow_runs_for_prs_and_only_main_pushes():
    triggers = load_workflow("tests.yml")["on"]
    assert triggers["push"] == {"branches": ["main"]}
    assert "pull_request" in triggers


def test_only_pr_runs_share_a_cancelable_concurrency_group():
    concurrency = load_workflow("tests.yml")["concurrency"]
    assert concurrency["group"] == (
        "${{ github.workflow }}-"
        "${{ github.event_name == 'pull_request' && github.ref || github.run_id }}"
    )
    assert (
        concurrency["cancel-in-progress"]
        == "${{ github.event_name == 'pull_request' }}"
    )


def test_live_checks_do_not_run_for_merge_groups():
    assert "merge_group" not in load_workflow("nightly.yml")["on"]
