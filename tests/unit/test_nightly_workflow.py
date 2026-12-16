"""CI1's workflow shape (#55, ADR 0058): `just live` every night and on manual dispatch,
with a Google identity from Workload Identity Federation and no key anywhere.

A green run needs the Google Cloud side (docs/setup/ci-identity.md); these checks
hold the parts a reviewer would otherwise have to read the YAML for.
"""

import re
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).parents[2] / ".github/workflows/nightly.yml"


def load():
    text = WORKFLOW.read_text()
    workflow = yaml.safe_load(text)
    # YAML 1.1 reads the bare key `on` as True
    return text, workflow, workflow.get("on", workflow.get(True))


def steps():
    _, workflow, _ = load()
    return [s for job in workflow["jobs"].values() for s in job["steps"]]


def test_runs_nightly_and_on_manual_dispatch():
    _, _, on = load()
    assert on["schedule"] and "cron" in on["schedule"][0]
    assert "workflow_dispatch" in on
    assert "push" not in on


def test_a_pr_runs_it_only_when_it_changes_this_workflow():
    _, _, on = load()
    assert on["pull_request"]["paths"] == [".github/workflows/nightly.yml"]


def test_no_key_file_and_no_secrets():
    text, _, _ = load()
    assert "credentials_json" not in text
    assert not re.search(r"\bsecrets\.\w", text)


def test_google_identity_comes_from_workload_identity_federation():
    _, workflow, _ = load()
    auth = [
        s
        for s in steps()
        if s.get("uses", "").startswith("google-github-actions/auth@")
    ]
    assert len(auth) == 1
    given = auth[0]["with"]
    assert (
        given["workload_identity_provider"]
        == "${{ vars.GCP_WORKLOAD_IDENTITY_PROVIDER }}"
    )
    assert given["service_account"] == "${{ vars.GCP_SERVICE_ACCOUNT }}"
    for job in workflow["jobs"].values():
        assert job["permissions"]["id-token"] == "write"


def test_starts_ollama_then_runs_just_live_with_its_defaults():
    runs = [s.get("run", "") for s in steps()]
    ollama = next(i for i, r in enumerate(runs) if "just ollama" in r)
    live = next(i for i, r in enumerate(runs) if "just live" in r)
    assert ollama < live
    text, _, _ = load()
    # HARNESS_STRICT_OFF and HARNESS_LIVE_MODEL keep `just live`'s defaults (ADR 0042)
    assert "HARNESS_STRICT_OFF" not in text
    assert "HARNESS_LIVE_MODEL" not in text


def test_skipped_not_failed_until_the_three_variables_exist():
    _, workflow, _ = load()
    condition = workflow["jobs"]["live"]["if"]
    for name in (
        "GCP_WORKLOAD_IDENTITY_PROVIDER",
        "GCP_SERVICE_ACCOUNT",
        "GCP_PROJECT_ID",
    ):
        assert f"vars.{name} != ''" in condition
    assert "github.event.pull_request.head.repo.full_name == github.repository" in (
        condition
    )
    assert not any("exit 1" in s.get("run", "") for s in steps())
