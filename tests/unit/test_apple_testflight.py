"""TestFlight upload guards, diagnostics, and cleanup without Apple credentials."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

UPLOAD = Path(__file__).resolve().parents[2] / "clients/apple/upload-testflight.sh"


def test_upload_skips_and_lists_all_unset_apple_secrets(tmp_path: Path) -> None:
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(
        [bash, str(UPLOAD), str(tmp_path / "HarnessShell.xcarchive")],
        env={
            "PATH": str(tmp_path),
            "APPLE_TEAM_ID": "REPLACE_ME",
            "APP_STORE_CONNECT_KEY_ID": "",
            "APP_STORE_CONNECT_API_KEY": "test-key-content",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines() == [
        "TestFlight upload skipped. Set these secrets in Doppler agent-harness/ci.",
        "  APPLE_TEAM_ID",
        "  APP_STORE_CONNECT_KEY_ID",
        "  APP_STORE_CONNECT_ISSUER_ID",
    ]
    assert result.stderr == ""


@pytest.mark.parametrize("detach_status", [0, 9])
def test_upload_prints_redacted_errors_and_detaches_volume(
    tmp_path: Path, detach_status: int
) -> None:
    bash = shutil.which("bash")
    assert bash is not None
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    mock = tmp_path / "mock"
    mock.write_text(
        f"#!{bash}\n"
        + r"""
set -eu
case "${0##*/}" in
    hdiutil)
        [[ "$1" == attach ]]
        echo /dev/disk-fixture
        ;;
    sudo)
        case "$1" in
            mount) mkdir "${5}/.fseventsd" ;;
            hdiutil)
                [[ "$*" == 'hdiutil detach /dev/disk-fixture -force' ]]
                : > "$RUNNER_TEMP/detach-called"
                exit "$DETACH_STATUS"
                ;;
        esac
        ;;
    plutil) ;;
    xcodebuild)
        key_path=
        while (( $# )); do
            case "$1" in
                -authenticationKeyPath) key_path=$2; shift ;;
                -authenticationKeyID) [[ "$2" == 'fixture-key-id' ]]; shift ;;
                -authenticationKeyIssuerID) [[ "$2" == 'fixture-issuer-id' ]]; shift ;;
                -allowProvisioningUpdates) provisioning=enabled ;;
            esac
            shift
        done
        [[ "$provisioning" == enabled ]]
        [[ $(<"$key_path") == $'-----BEGIN PRIVATE KEY-----\nfixture-private-key\n-----END PRIVATE KEY-----' ]]
        [[ -z ${APP_STORE_CONNECT_API_KEY:-}${DOPPLER_TOKEN:-} ]]
        echo 'Verbose setup that should stay private'
        echo 'error: exportArchive No signing certificate found for fixture-team-id' >&2
        echo 'ERROR: [altool] ITMS-12345 Invalid Bundle ID for fixture-key-id' >&2
        echo 'error: fixture-private-key fixture-issuer-id fixture-doppler-token' >&2
        echo 'error: Authorization: Bearer eyJaaaa.bbbbb.ccccc' >&2
        mkdir "$TMPDIR/example.xcdistributionlogs"
        echo 'NSLocalizedDescription=No app record was found' > "$TMPDIR/example.xcdistributionlogs/IDEDistribution.standard.log"
        exit 42
        ;;
esac
"""
    )
    mock.chmod(0o755)
    for name in ("hdiutil", "sudo", "plutil", "xcodebuild"):
        (tmp_path / name).symlink_to(mock)
    result = subprocess.run(
        [bash, str(UPLOAD), str(tmp_path / "HarnessShell.xcarchive")],
        env={
            "PATH": os.pathsep.join((str(tmp_path), os.environ["PATH"])),
            "RUNNER_TEMP": str(runner_temp),
            "DETACH_STATUS": str(detach_status),
            "APPLE_TEAM_ID": "fixture-team-id",
            "APP_STORE_CONNECT_KEY_ID": "fixture-key-id",
            "APP_STORE_CONNECT_ISSUER_ID": "fixture-issuer-id",
            "APP_STORE_CONNECT_API_KEY": (
                "-----BEGIN PRIVATE KEY-----\r\n"
                "fixture-private-key\r\n"
                "-----END PRIVATE KEY-----\r\n"
            ),
            "DOPPLER_TOKEN": "fixture-doppler-token",
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 42
    assert (
        "error: exportArchive No signing certificate found for [redacted]"
        in result.stderr
    )
    assert (
        "ERROR: [altool] ITMS-12345 Invalid Bundle ID for [redacted]" in result.stderr
    )
    assert "No app record was found" in result.stderr
    combined = result.stdout + result.stderr
    for hidden in (
        "fixture-team-id",
        "fixture-key-id",
        "fixture-issuer-id",
        "fixture-private-key",
        "fixture-doppler-token",
        "eyJaaaa.bbbbb.ccccc",
        "Verbose setup that should stay private",
    ):
        assert hidden not in combined
    assert (runner_temp / "detach-called").exists()
    if detach_status:
        (scratch,) = runner_temp.glob("harness-testflight.*")
        assert list((scratch / "key").iterdir()) == [scratch / "key/.fseventsd"]
        assert not (scratch / "work").exists()
    else:
        assert not list(runner_temp.glob("harness-testflight.*"))
