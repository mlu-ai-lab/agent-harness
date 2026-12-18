"""CI2 (M3, #229): the eval workflow's shape (ADR 0112).

`.github/workflows/evals.yml` runs the dev split on PRs that change the data
agent, `evals/`, the data or citation code or the eval code, one trial, without
blocking (skipped with a note while no provider key is set, as CI1); and every
case, held-out included, with three trials and the Braintrust export, nightly
and on dispatch. "Done" also needs one green nightly run visible in Braintrust,
which this test can't see; the PR shows it.
"""

import pytest
import yaml

from tests.m3 import ROOT

pytestmark = pytest.mark.xfail(strict=True, reason="#229")

WORKFLOW = ROOT / ".github" / "workflows" / "evals.yml"
PATHS = {
    "examples/data_agent/**",
    "evals/**",
    "features/data.py",
    "features/citations.py",
}


def load():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    return workflow, workflow.get(
        "on", workflow.get(True)
    )  # YAML 1.1 reads `on` as True


def runs(workflow):
    return [
        step.get("run", "")
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
    ]


def test_CI2_prs_that_change_the_agent_or_eval_code_run_the_dev_split():
    workflow, on = load()
    paths = set(on["pull_request"]["paths"])
    assert paths >= PATHS
    assert any(
        p.startswith(("agents/evals", "ports/evals", "contract/evals")) for p in paths
    )
    commands = " ".join(runs(workflow))
    assert (
        "just evals" in commands
        and "--split dev" in commands
        and "--trials 1" in commands
    )


def test_CI2_nightly_and_on_dispatch_every_case_goes_to_braintrust():
    workflow, on = load()
    assert on["schedule"] and "cron" in on["schedule"][0]
    assert "workflow_dispatch" in on
    commands = " ".join(runs(workflow))
    assert (
        "--split all" in commands
        and "--trials 3" in commands
        and "--braintrust" in commands
    )


def test_CI2_the_pr_job_reports_without_blocking_and_skips_without_a_key():
    workflow, _ = load()
    text = WORKFLOW.read_text()
    assert "continue-on-error: true" in text or any(
        job.get("continue-on-error") for job in workflow["jobs"].values()
    )
    assert "BRAINTRUST_API_KEY" in text
    assert "skip" in text.lower()  # a note, not a failure, while the key is unset
