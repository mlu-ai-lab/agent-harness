"""CI3: check both browser workflow paths independently of any provider secret."""

import yaml

from tests.support import ROOT


def workflow(name):
    return yaml.load(
        (ROOT / ".github" / "workflows" / name).read_text(), Loader=yaml.BaseLoader
    )


def test_CI3_scripted_browser_gates_pull_requests():
    ci = workflow("tests.yml")
    assert "pull_request" in ci["on"]
    assert "f1-browser" in ci["jobs"]["check"]["needs"]
    [step] = [
        step
        for step in ci["jobs"]["f1-browser"]["steps"]
        if step.get("run") == "just f1-browser"
    ]
    assert step["env"] == {"F1_BROWSER_MODE": "scripted"}
    assert "continue-on-error" not in step


def test_CI3_nightly_surfaces_missing_credentials_and_requires_a_real_pass():
    ci = workflow("f1-browser-nightly.yml")
    assert ci["on"]["schedule"]
    assert "pull_request" not in ci["on"]
    steps = {
        step["name"]: step for step in ci["jobs"]["live"]["steps"] if "name" in step
    }
    assert (
        "OPENAI_API_KEY" in steps["Require real model credentials"]["env"]["CONFIGURED"]
    )
    assert "exit 1" in steps["Require real model credentials"]["run"]
    assert "GITHUB_STEP_SUMMARY" in steps["Require real model credentials"]["run"]
    assert steps["Run L7"]["env"]["F1_BROWSER_MODE"] == "live"
    assert "just f1-live-verdict" in steps["Record L7 verdict"]["run"]
    assert "continue-on-error" not in steps["Record L7 verdict"]


def test_CI3_live_verdict_is_independent_of_playwright_exit_status(tmp_path):
    import json
    import subprocess

    verdict = ROOT / "tests/browser/live-verdict.mjs"
    output = tmp_path / "test-results"
    output.mkdir()
    for expected, actual, status in [
        ("failed", "failed", 1),
        ("passed", "skipped", 1),
        ("failed", "passed", 1),
        ("passed", "passed", 0),
    ]:
        fixture = {
            "suites": [
                {
                    "specs": [
                        {
                            "title": "L7 real-model browser journey",
                            "tests": [
                                {
                                    "expectedStatus": expected,
                                    "results": [{"status": actual}],
                                }
                            ],
                        }
                    ]
                }
            ]
        }
        (output / "f1-results.json").write_text(json.dumps(fixture))
        run = subprocess.run(
            ["node", str(verdict)], cwd=tmp_path, capture_output=True, check=False
        )
        assert run.returncode == status, run.stderr.decode()
