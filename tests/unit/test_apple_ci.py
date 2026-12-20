"""Pin Apple CI scheduling and exercise the actual workflow's Git comparison."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"


def workflow(name: str) -> dict:
    return yaml.load((WORKFLOWS / name).read_text(), Loader=yaml.BaseLoader)


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("kernel/brain.py", "false"),
        ("server/feedback.py", "false"),
        ("clients/apple/Shell/HostedSite.swift", "true"),
        ("clients/web/src/app/page.tsx", "true"),
        ("server/app.py", "true"),
        (".github/workflows/apple.yml", "true"),
        ("deployments/mac_mini/server.py", "true"),
    ],
)
def test_apple_jobs_detect_changes_against_event_base(
    tmp_path: Path, path: str, expected: str
) -> None:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "CI test")
    git(tmp_path, "config", "user.email", "ci@example.test")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "base")
    base = git(tmp_path, "rev-parse", "HEAD")
    changed = tmp_path / path
    changed.parent.mkdir(parents=True)
    changed.write_text("sample\n")
    git(tmp_path, "add", "--", path)
    git(tmp_path, "commit", "-qm", "queued change")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "another queued commit")

    gate = workflow("tests.yml")["jobs"]["apple-changes"]["steps"][-1]["run"]
    output = tmp_path / "output"
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", gate],
        cwd=tmp_path,
        env={**os.environ, "BASE": base, "GITHUB_OUTPUT": str(output)},
        check=True,
    )
    assert output.read_text() == f"run={expected}\n"


def test_apple_schedule_keeps_required_checks_and_both_platforms() -> None:
    tests = workflow("tests.yml")
    assert {"pull_request", "merge_group"} <= tests["on"].keys()
    jobs = tests["jobs"]
    assert {"apple-changes", "f2-apple", "f1-browser"} <= set(jobs["check"]["needs"])
    assert "formal" in jobs

    apple = workflow("apple.yml")
    assert {"workflow_call", "schedule"} <= apple["on"].keys()
    builds = apple["jobs"]["ui"]["strategy"]["matrix"]["include"]
    assert {build["platform"] for build in builds} == {"macOS", "iOS"}


def test_swift_scan_is_apple_scoped_and_weekly() -> None:
    triggers = workflow("codeql-swift.yml")["on"]
    assert triggers["schedule"][0]["cron"].split()[-1] in "0123456"
    for event in ("pull_request", "push"):
        assert "clients/apple/**" in triggers[event]["paths"]
        assert set(triggers[event]["paths"]) == {
            "clients/apple/**",
            ".github/workflows/codeql-swift.yml",
        }
