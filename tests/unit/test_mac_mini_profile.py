"""Keep machine-specific deployment wiring out of reusable application code."""

import re

from tests.support import ROOT


def test_mac_mini_dependencies_stay_in_the_profile():
    # F2.1's selectable authentication adapter and its explicit web wiring are
    # portable. These are the only application files that name that provider.
    sign_in = {
        "server/auth.py",
        "server/tailscale.py",
        "clients/web/server.mjs",
        "clients/web/server/sign-in.js",
        "clients/web/server/sign-in-provider.mjs",
        "clients/web/server/tailscale-ingress.mjs",
    }
    hosting = re.compile(
        r"mac[_ -]?mini|launch(?:ctl|d|agents|daemons)|doppler|\.ts\.net|"
        r"__serve/|tailscale\s+(?:serve|funnel)",
        re.IGNORECASE,
    )
    source_extensions = {
        ".py",
        ".swift",
        ".mjs",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".pbxproj",
    }
    violations = []
    for surface in ("server", "clients/web", "clients/apple"):
        for source in (ROOT / surface).rglob("*"):
            path = source.relative_to(ROOT)
            if source.suffix not in source_extensions or any(
                part.startswith(".") or part == "node_modules" for part in path.parts
            ):
                continue
            code = source.read_text()
            if path.as_posix() in sign_in:
                code = code.replace("/__serve/", "").replace("Tailscale Serve", "")
            else:
                assert "tailscale" not in code.lower(), path
            if hosting.search(code):
                violations.append(path.as_posix())
    assert not violations, violations


def test_deployment_entry_point_uses_the_profile():
    justfile = (ROOT / "justfile").read_text()
    assert "python -m deployments.mac_mini" in justfile
