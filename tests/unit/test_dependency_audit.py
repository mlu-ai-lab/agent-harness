from datetime import date

import pytest

from scripts.dependency_audit import read_allowlist, report_profile

TODAY = date(2026, 12, 19)


@pytest.mark.parametrize(
    ("fixes", "expiry", "blocked", "message"),
    [
        ([], "2027-01-19", False, "allowed through 2027-01-19"),
        ([], "2026-12-18", True, "exception expired"),
        ([], None, True, "no reviewed exception"),
        (["2.0"], "2027-01-19", True, "upgrade to 2.0"),
    ],
)
def test_advisory_policy(tmp_path, fixes, expiry, blocked, message):
    policy = tmp_path / "allowlist.toml"
    policy.write_text(
        f'[[exceptions]]\npackage = "example"\nid = "GHSA-test"\n'
        f'reason = "Upstream has no patch."\nexpires = {expiry}\n'
        if expiry
        else ""
    )
    scan = {
        "dependencies": [
            {
                "name": "example",
                "version": "1.0",
                "vulns": [
                    {
                        "id": "PYSEC-test",
                        "aliases": ["GHSA-test"],
                        "fix_versions": fixes,
                    }
                ],
            }
        ]
    }

    report, failed = report_profile("all", scan, read_allowlist(policy), TODAY)

    assert failed is blocked
    assert "example 1.0" in report
    assert "PYSEC-test" in report
    assert message in report
    if not blocked:
        assert "Upstream has no patch." in report


def test_skipped_package_fails_the_audit():
    scan = {"dependencies": [{"name": "example", "skip_reason": "not indexed"}]}

    report, blocked = report_profile("core", scan, {}, TODAY)

    assert blocked
    assert "example" in report
    assert "not indexed" in report


def test_clean_profile_reports_package_count():
    scan = {"dependencies": [{"name": "example", "version": "1.0", "vulns": []}]}

    report, blocked = report_profile("core", scan, {}, TODAY)

    assert not blocked
    assert "1 locked package" in report
    assert "No known vulnerabilities" in report
