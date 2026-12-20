"""F2-D1 (#438), exercised by the macOS CI job with isolated launchd labels."""

import os
import shlex
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from tests.support import ROOT, stub_xfail


@pytest.mark.skipif(sys.platform != "darwin", reason="launchd requires macOS")
@stub_xfail("#438")
def test_F2_D1_install_starts_services_and_uninstall_removes_them(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    log = tmp_path / "external-commands"
    # launchd starts with its own environment. Keep the disposable settings
    # and the command log path with the test-owned stand-ins.
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "lead.md").write_text(
        "---\ndescription: CI agent\n---\nRespond to chat.\n"
    )
    settings = {
        "F2_COMMAND_LOG": str(log),
        "WEB_ORIGIN": "https://fixture.example.ts.net:8443",
        "WEB_TAILSCALE_SERVE_MARKER": "fixture-only-marker-for-the-serve-test",
        "TAILSCALE_IDENTITIES": '{"fixture@example.test":{"user_id":"ci","tenant_id":"ci"}}',
        "HARNESS_AGENTS_DIR": str(agents),
        "HARNESS_AGENT": "lead",
        "HARNESS_MODEL": "openai:gpt-4.1-mini",
        "OPENAI_API_KEY": "fixture-only",
        "POSTGRES_PASSWORD": "fixture-only",
    }
    fixture_env = "\n".join(
        f"export {key}={shlex.quote(value)}" for key, value in settings.items()
    )
    for name, body in {
        "tailscale": """
printf "tailscale %s\\n" "$*" >> "$F2_COMMAND_LOG"
if [ "$2" = status ]; then printf '{}\\n'; fi
""",
        "doppler": """
printf "doppler %s\\n" "$*" >> "$F2_COMMAND_LOG"
if [ "$1" = run ]; then
    while [ "$#" -gt 0 ] && [ "$1" != -- ]; do shift; done
    shift
    exec "$@"
fi
""",
        "docker": 'printf "docker %s\\n" "$*" >> "$F2_COMMAND_LOG"',
    }.items():
        fake = tools / name
        fake.write_text("#!/bin/sh\nset -eu\n" + fixture_env + "\n" + body + "\n")
        fake.chmod(0o755)

    prefix = f"com.agent-harness.test.{uuid4().hex}"
    domain = f"gui/{os.getuid()}"
    services = [f"{domain}/{prefix}.{role}" for role in ("server", "web")]
    env = os.environ | {
        "PATH": str(tools) + os.pathsep + os.environ["PATH"],
        "F2_COMMAND_LOG": str(log),
    }

    def deploy(action):
        result = subprocess.run(
            [
                "just",
                f"mac-mini-{action}",
                str(tmp_path / "profile"),
                prefix,
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

        if result.returncode and action == "install":
            for service_log in (tmp_path / "profile").glob("*.log"):
                result.stderr += f"\n{service_log.name}\n{service_log.read_text()}"
        return result

    def inspect(service):
        return subprocess.run(
            ["/bin/launchctl", "print", service],
            capture_output=True,
            text=True,
            check=False,
        )

    # Check runner setup before allowing the installer stub to xfail.
    launch_domain = inspect(domain)
    assert launch_domain.returncode == 0, launch_domain.stderr
    assert all(inspect(service).returncode != 0 for service in services)
    installed = deploy("install")
    if "NotImplementedError: #438 Mac mini deployment" in installed.stderr.splitlines():
        raise NotImplementedError("#438 Mac mini deployment")
    try:
        assert installed.returncode == 0, installed.stderr
        for service in services:
            result = inspect(service)
            assert result.returncode == 0, result.stderr
            assert "state = running" in result.stdout, result.stdout
        calls = Path(log).read_text().splitlines()
        assert any(call.startswith("doppler run ") for call in calls)
        assert any(call.startswith("tailscale serve ") for call in calls)
        assert any(
            call.startswith(("docker run ", "docker compose ")) for call in calls
        )
    finally:
        removed = deploy("uninstall")
        assert removed.returncode == 0, removed.stderr
        assert all(inspect(service).returncode != 0 for service in services)
