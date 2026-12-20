"""The TestFlight guard skips before it invokes any signing tools."""

import shutil
import subprocess
from pathlib import Path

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
