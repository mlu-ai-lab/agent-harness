"""CI1's workflow shape (#55, ADRs 0058, 0064): the live checks every night and on
manual dispatch, each provider only when its credentials exist and skipped (not
failed) otherwise. Claude, GPT and Gemini run on API keys from repository secrets,
one job per key that exists, and only that job sees its key; Ollama runs with
Gemini. Claude on Vertex AI runs on a Google identity from Workload Identity
Federation once its three repo variables exist, with no key file anywhere.

A green run needs the secrets or the Google Cloud side (docs/setup/live-keys.md,
docs/setup/ci-identity.md); these checks hold the parts a reviewer would otherwise
have to read the YAML for.
"""

import json
import re
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
WORKFLOW = ROOT / ".github/workflows/nightly.yml"
KEYS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
KEYS["gemini"] = "GEMINI_API_KEY"
COLLECT = ("uv", "run", "pytest", "--collect-only", "-q", "-m", "live")


def load():
    text = WORKFLOW.read_text()
    workflow = yaml.safe_load(text)
    # YAML 1.1 reads the bare key `on` as True
    return text, workflow, workflow.get("on", workflow.get(True))


def job(name):
    return load()[1]["jobs"][name]


def runs(name):
    return [s.get("run", "") for s in job(name)["steps"]]


def providers(**have):
    """The matrix the `keys` job builds when the named secrets exist."""
    [step] = job("keys")["steps"]
    env = {name.upper(): str(have.get(name, False)).lower() for name in KEYS}
    with tempfile.TemporaryDirectory() as folder:
        with_output = Path(folder) / "output"
        subprocess.run(
            ["bash", "-c", step["run"]],
            env={
                **env,
                "PATH": "/usr/bin:/bin",
                "GITHUB_OUTPUT": str(with_output),
                "GITHUB_STEP_SUMMARY": "/dev/null",
            },
            check=True,
        )
        [line] = with_output.read_text().splitlines()
    name, _, value = line.partition("=")
    assert name == "providers"
    return json.loads(value)


def test_runs_nightly_and_on_manual_dispatch():
    _, _, on = load()
    assert on["schedule"] and "cron" in on["schedule"][0]
    assert "workflow_dispatch" in on
    assert "push" not in on


def test_a_pr_runs_it_only_when_it_changes_this_workflow():
    _, _, on = load()
    assert on["pull_request"]["paths"] == [".github/workflows/nightly.yml"]


def test_no_key_file_and_only_the_expected_secrets():
    text, workflow, _ = load()
    assert "credentials_json" not in text
    assert set(re.findall(r"\bsecrets\.(\w+)", text)) == {
        *KEYS.values(),
        "DOPPLER_TOKEN",
    }
    for steps in (j["steps"] for j in workflow["jobs"].values()):
        assert not any("secrets." in s.get("run", "") for s in steps)


def test_doppler_token_is_only_available_to_the_configured_sm1_test():
    _, workflow, _ = load()
    sm1 = job("sm1-doppler")
    assert sm1["if"] == "github.event_name != 'pull_request'"
    config, *setup, contract_test = sm1["steps"]
    checks = (
        "secrets.DOPPLER_TOKEN != ''",
        "vars.HARNESS_SM1_DOPPLER_PROJECT != ''",
        "vars.HARNESS_SM1_DOPPLER_CONFIG != ''",
    )
    assert set(config["env"]) == {"CONFIGURED"}
    assert " ".join(config["env"]["CONFIGURED"].split()) == (
        "${{ " + " && ".join(checks) + " }}"
    )
    assert all(
        step["if"] == "steps.config.outputs.configured == 'true'"
        for step in [*setup, contract_test]
    )
    assert contract_test["env"]["DOPPLER_TOKEN"] == "${{ secrets.DOPPLER_TOKEN }}"
    node = (
        "tests/contract/test_secret_managers.py::"
        "test_SM1_a_resolver_reads_fixed_secrets_through_its_template[doppler]"
    )
    assert contract_test["run"] == f"just test -rs '{node}'"
    for name, candidate in workflow["jobs"].items():
        assert "secrets.DOPPLER_TOKEN" not in str(candidate.get("env", {}))
        if name != "sm1-doppler":
            assert "secrets.DOPPLER_TOKEN" not in str(candidate)
    assert all("secrets.DOPPLER_TOKEN" not in str(step) for step in setup)


def test_the_keys_job_reads_whether_each_key_exists_not_its_value():
    [step] = job("keys")["steps"]
    for provider, secret in KEYS.items():
        assert step["env"][provider.upper()] == f"${{{{ secrets.{secret} != '' }}}}"
    assert job("keys")["permissions"] == {}


def test_only_providers_whose_key_exists_get_a_job():
    assert providers() == []
    assert [p["provider"] for p in providers(openai=True)] == ["openai"]
    every = providers(anthropic=True, openai=True, gemini=True)
    assert [p["provider"] for p in every] == ["anthropic", "openai", "gemini"]
    # Ollama runs with Gemini, whose job starts it.
    assert [p.get("ollama", False) for p in every] == [False, False, True]


def test_the_keyed_job_is_skipped_not_failed_when_no_key_exists():
    keyed = job("keyed")
    assert keyed["needs"] == "keys"
    assert keyed["if"] == "needs.keys.outputs.providers != '[]'"
    include = keyed["strategy"]["matrix"]["include"]
    assert include == "${{ fromJSON(needs.keys.outputs.providers) }}"
    assert keyed["strategy"]["fail-fast"] is False
    assert keyed["permissions"] == {"contents": "read"}


def test_each_job_sees_only_its_own_providers_key():
    [live] = [s for s in job("keyed")["steps"] if "just live" in s.get("run", "")]
    for provider, secret in KEYS.items():
        gated = f"${{{{ matrix.provider == '{provider}' && secrets.{secret} || '' }}}}"
        assert live["env"][secret] == gated
    assert live["env"]["TESTS"] == "${{ matrix.tests }}"
    assert live["run"].startswith('just live -k "$TESTS"')


@pytest.mark.parametrize("provider", list(KEYS))
def test_each_providers_selection_runs_exactly_its_live_checks(provider):
    [entry] = [
        p
        for p in providers(anthropic=True, openai=True, gemini=True)
        if p["provider"] == provider
    ]
    collected = subprocess.run(
        [*COLLECT, "-k", entry["tests"], "tests/live"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    ids = [line for line in collected.splitlines() if "::" in line]
    l1 = [i for i in ids if i.startswith("tests/live/test_providers.py::")]
    assert len(l1) == 4 and all(i.endswith(f"[{provider}]") for i in l1)
    l2 = [i for i in ids if i.startswith("tests/live/test_ollama.py::")]
    assert bool(l2) == (provider == "gemini")
    assert len(ids) == len(l1) + len(l2)


def test_ollama_starts_before_just_live_in_the_job_that_runs_it():
    steps = job("keyed")["steps"]
    ollama = next(i for i, s in enumerate(steps) if s.get("run") == "just ollama")
    live = next(i for i, s in enumerate(steps) if "just live" in s.get("run", ""))
    assert steps[ollama]["if"] == "matrix.ollama" and ollama < live


def test_vertex_identity_comes_from_workload_identity_federation():
    vertex = job("vertex")
    auth = [
        s
        for s in vertex["steps"]
        if s.get("uses", "").startswith("google-github-actions/auth@")
    ]
    assert len(auth) == 1
    given = auth[0]["with"]
    assert (
        given["workload_identity_provider"]
        == "${{ vars.GCP_WORKLOAD_IDENTITY_PROVIDER }}"
    )
    assert given["service_account"] == "${{ vars.GCP_SERVICE_ACCOUNT }}"
    assert vertex["permissions"]["id-token"] == "write"
    assert "id-token" not in job("keyed")["permissions"]
    assert any(r.startswith("just live -k vertex") for r in runs("vertex"))


def test_vertex_is_skipped_not_failed_until_the_three_variables_exist():
    condition = job("vertex")["if"]
    for name in (
        "GCP_WORKLOAD_IDENTITY_PROVIDER",
        "GCP_SERVICE_ACCOUNT",
        "GCP_PROJECT_ID",
    ):
        assert f"vars.{name} != ''" in condition
    assert "github.event.pull_request.head.repo.full_name == github.repository" in (
        condition
    )


def test_just_live_keeps_its_defaults_and_nothing_forces_a_failure():
    text, workflow, _ = load()
    # HARNESS_STRICT_OFF and the model variables keep `just live`'s defaults (ADR 0042)
    assert "HARNESS_STRICT_OFF" not in text
    assert "_MODEL" not in text
    for steps in (j["steps"] for j in workflow["jobs"].values()):
        assert not any("exit 1" in s.get("run", "") for s in steps)
