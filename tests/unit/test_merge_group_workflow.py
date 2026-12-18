"""Required checks must report on the merge queue's combined commit."""

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def load_workflow(name):
    return yaml.load((WORKFLOWS / name).read_text(), Loader=yaml.BaseLoader)


def test_required_checks_run_for_merge_groups():
    workflow = load_workflow("tests.yml")
    triggers = workflow["on"]
    assert "push" in triggers
    assert "pull_request" in triggers
    assert "merge_group" in triggers
    assert triggers["merge_group"] == {"types": ["checks_requested"]}
    check = workflow["jobs"]["check"]
    assert check.get("name", "check") == "check"
    assert "if" not in check


def test_live_checks_do_not_run_for_merge_groups():
    assert "merge_group" not in load_workflow("nightly.yml")["on"]
