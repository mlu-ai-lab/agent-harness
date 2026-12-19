"""Apply the repository's policy to pip-audit's locked dependency reports."""

import json
import os
import subprocess
import sys
import tomllib
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

Allowlist = dict[tuple[str, str], tuple[date, str]]


def read_allowlist(path: Path) -> Allowlist:
    allowlist: Allowlist = {}
    for entry in tomllib.loads(path.read_text()).get("exceptions", []):
        key = (entry["package"], entry["id"])
        expires, reason = entry["expires"], entry["reason"]
        if key in allowlist or type(expires) is not date or not reason.strip():
            raise ValueError(f"Invalid or duplicate audit exception for {key}")
        allowlist[key] = expires, reason
    return allowlist


def report_profile(
    profile: str, scan: dict, allowlist: Allowlist, today: date
) -> tuple[str, bool]:
    packages = scan["dependencies"]
    lines = [f"### {profile}", "", f"{len(packages)} locked packages", ""]
    blocked = False
    for package in packages:
        name = package["name"]
        if "skip_reason" in package:
            lines.append(f"- {name}: audit skipped ({package['skip_reason']})")
            blocked = True
            continue
        for vuln in package["vulns"]:
            advisory = vuln["id"]
            fixes = vuln["fix_versions"]
            exceptions = [
                allowlist[name, advisory_id]
                for advisory_id in [advisory, *vuln["aliases"]]
                if (name, advisory_id) in allowlist
            ]
            if fixes:
                status = f"upgrade to {', '.join(fixes)}"
                blocked = True
            elif not exceptions:
                status = "no fix, no reviewed exception"
                blocked = True
            else:
                expires, reason = min(exceptions)
                status = f"no fix, allowed through {expires} ({reason})"
                if expires < today:
                    status = f"no fix, exception expired on {expires} ({reason})"
                    blocked = True
            lines.append(f"- {name} {package['version']} · {advisory} · {status}")
    if len(lines) == 4:
        lines.append("No known vulnerabilities.")
    return "\n".join(lines), blocked


def scan_profile(extra: str | None) -> dict:
    with TemporaryDirectory() as directory:
        extra_args = ["--extra", extra] if extra else []
        subprocess.run(
            [
                "uv",
                "export",
                "--locked",
                "--quiet",
                "--format",
                "pylock.toml",
                "--no-default-groups",
                "--no-emit-project",
                *extra_args,
                "--output-file",
                str(Path(directory) / "pylock.toml"),
            ],
            check=True,
        )
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip_audit",
                "--locked",
                "--strict",
                "--desc",
                "off",
                "--aliases",
                "on",
                "--format",
                "json",
                directory,
            ],
            stdout=subprocess.PIPE,
            text=True,
            check=False,
        )
    if result.returncode not in (0, 1) or not result.stdout.strip():
        raise ValueError(
            f"pip-audit failed with exit code {result.returncode} and no usable report"
        )
    scan = json.loads(result.stdout)
    if not scan["dependencies"]:
        raise ValueError("pip-audit returned an empty package list")
    return scan


def main() -> int:
    allowlist = read_allowlist(Path(".github/dependency-audit-allowlist.toml"))
    today = datetime.now(UTC).date()
    reports = []
    blocked = False
    for extra in (None, "all", "mem0"):
        profile = extra or "core"
        try:
            report, failed = report_profile(
                profile, scan_profile(extra), allowlist, today
            )
        except (subprocess.CalledProcessError, ValueError) as error:
            report, failed = f"### {profile}\n\nAudit failed: {error}", True
        reports.append(report)
        blocked |= failed
    summary = "\n\n".join(reports)
    print(summary)
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary_path).open("a") as output:
            output.write(summary + "\n")
    return int(blocked)


if __name__ == "__main__":
    sys.exit(main())
