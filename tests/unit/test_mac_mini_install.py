"""Exercise profile settings and service wiring with external commands stood in."""

import json
import os
import plistlib
import socket
from contextlib import contextmanager
from subprocess import CompletedProcess

import pytest

from deployments.mac_mini import __main__ as mini


@contextmanager
def listening(port):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen()
        yield listener.getsockname()[1]


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    web = tmp_path / "web"
    (web / ".next").mkdir(parents=True)
    (web / ".next/BUILD_ID").touch()
    monkeypatch.setattr(mini, "WEB", web)
    monkeypatch.setattr(
        mini, "launchctl_state", lambda name: "" if "." in name else "ok"
    )
    monkeypatch.setattr(mini.Profile, "wait", lambda self, ports, target: None)
    return mini.Profile(tmp_path / "profile", "com.harness.test")


@pytest.fixture
def commands(monkeypatch):
    calls = []
    config = {
        "TCP": {"8443": {"HTTPS": True}},
        "Web": {
            "fixture.example.ts.net:8443": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}}
            }
        },
    }
    settings = {}
    configs = set()

    def command(args, **kwargs):
        calls.append(args)
        tool, *parts = args
        code, stdout = 0, ""
        if tool.endswith("node"):
            assert parts[0] == "--print"
            version = "26.0.0" if tool.startswith("/default") else "22.22.0"
            stdout = json.dumps([version, f"/runtime/{version}/bin/node"])
        elif tool.endswith("tailscale"):
            if parts[:2] == ["serve", "status"]:
                stdout = json.dumps(config)
            elif parts[0] == "status":
                stdout = json.dumps(
                    {
                        "Self": {"DNSName": "fixture.example.ts.net.", "UserID": 1},
                        "User": {"1": {"LoginName": "owner@example.test"}},
                    }
                )
            else:
                port = next(
                    flag.split("=")[1] for flag in parts if flag.startswith("--https=")
                )
                host = f"fixture.example.ts.net:{port}"
                if parts[-1] == "off":
                    del config["Web"][host]["Handlers"]["/"]
                else:
                    config["TCP"][port] = {"HTTPS": True}
                    config["Web"][host] = {"Handlers": {"/": {"Proxy": parts[-1]}}}
        elif tool.endswith("doppler"):
            if parts[:2] == ["configs", "get"]:
                code = int(not configs)
            elif parts[:2] == ["configs", "create"]:
                configs.add(parts[2])
            elif parts[0] == "run" and "-c" in parts:
                assert "--no-exit-on-missing-only-secrets" in parts
                stdout = json.dumps(
                    {
                        key: settings.get(key, "")
                        for key in parts[parts.index("-c") + 2 :]
                    }
                )
            elif parts[:2] == ["secrets", "set"]:
                settings[parts[2]] = kwargs["input"].rstrip("\n")
        elif tool.endswith("git"):
            stdout = "a" * 40
        return CompletedProcess(args, code, stdout, "private command output")

    monkeypatch.setattr(mini.subprocess, "run", command)
    monkeypatch.setattr(mini, "executable", lambda tool: f"/fixture/{tool}")
    monkeypatch.setenv("PATH", "/default/bin" + os.pathsep + "/other/bin")
    monkeypatch.setattr(
        mini.shutil,
        "which",
        lambda name, path=None: (
            f"{path}/node"
            if name == "node" and path in ("/default/bin", "/other/bin")
            else None
        ),
    )
    return calls, config, configs, settings


def test_occupied_ports_refuse_then_use_overrides(profile, commands, monkeypatch):
    calls, routes, _, settings = commands
    settings["OPENAI_API_KEY"] = "fixture-only"
    with listening(0) as alternative:
        monkeypatch.setenv("MAC_MINI_WEB_PORT", str(alternative))
    with listening(3000):
        with listening(8443):
            monkeypatch.delenv("MAC_MINI_WEB_PORT")
            with pytest.raises(mini.DeploymentError, match="MAC_MINI_WEB_PORT"):
                profile.install()
            monkeypatch.setenv("MAC_MINI_WEB_PORT", str(alternative))
            with pytest.raises(mini.DeploymentError, match="MAC_MINI_HTTPS_PORT"):
                profile.install()
        with pytest.raises(mini.DeploymentError, match="Tailscale port 8443"):
            profile.install()
        assert all(call[-1] == "--json" for call in calls)
        monkeypatch.setenv("MAC_MINI_HTTPS_PORT", "10000")
        with listening(8443):
            profile.install()
    assert routes["Web"]["fixture.example.ts.net:8443"]["Handlers"]["/"][
        "Proxy"
    ].endswith(":9999")
    web_job = plistlib.loads(profile.plist("web").read_bytes())
    assert "/runtime/22.22.0/bin/node" in web_job["ProgramArguments"]
    assert web_job["EnvironmentVariables"]["MAC_MINI_WEB_PORT"] == str(alternative)
    assert settings["WEB_ORIGIN"] == "https://fixture.example.ts.net:10000"
    assert all("fixture-only" not in arg for call in calls for arg in call)
    # A reassigned root must survive cleanup, even if it resembles the harness route.
    routes["Web"]["fixture.example.ts.net:10000"]["Handlers"]["/"]["Proxy"] += (
        "-changed"
    )
    profile.uninstall()
    assert "/" in routes["Web"]["fixture.example.ts.net:10000"]["Handlers"]


@pytest.mark.parametrize("override", [None, "personal-project"])
def test_creates_and_reuses_config_and_only_requests_owner_key(
    profile, commands, monkeypatch, override
):
    calls, _, configs, settings = commands
    monkeypatch.delenv("MAC_MINI_DOPPLER_PROJECT", raising=False)
    if override is not None:
        monkeypatch.setenv("MAC_MINI_DOPPLER_PROJECT", override)
    monkeypatch.setenv("MAC_MINI_HTTPS_PORT", "10000")
    for _ in range(2):
        with pytest.raises(
            mini.DeploymentError,
            match=r"Missing owner-supplied Doppler settings: OPENAI_API_KEY\.$",
        ):
            profile.install()
    doppler_calls = [call for call in calls if call[0].endswith("/doppler")]
    project = override or "agent-harness"
    assert all(f"--project={project}" in call for call in doppler_calls)
    assert all(
        "--config=prd_mac_mini" in call
        for call in doppler_calls
        if call[1:3] != ("configs", "create")
    )
    assert configs == {"prd_mac_mini"}
    assert sum(call[1:3] == ("configs", "create") for call in calls) == 1
    assert {
        "POSTGRES_PASSWORD",
        "WEB_TAILSCALE_SERVE_MARKER",
        "WEB_ORIGIN",
        "HARNESS_AGENTS_DIR",
        "HARNESS_CODE_VERSION",
        "TAILSCALE_IDENTITIES",
    } <= settings.keys()
    assert not profile.state.exists()
    for key in ("POSTGRES_PASSWORD", "WEB_TAILSCALE_SERVE_MARKER"):
        assert sum(call[1:4] == ("secrets", "set", key) for call in calls) == 1
        assert all(settings[key] not in arg for call in calls for arg in call)


class HealthResponse:
    status = 200

    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self, size):
        return self.body[:size]


def test_check_rejects_reassigned_route_and_foreign_http_200(
    profile, commands, monkeypatch
):
    _, routes, _, settings = commands
    settings["OPENAI_API_KEY"] = "fixture-only"
    monkeypatch.setenv("MAC_MINI_HTTPS_PORT", "10000")
    profile.install()
    monkeypatch.setattr(mini, "launchctl_state", lambda _: "state = running")

    def fetch(url, **kwargs):
        if url.startswith("https://"):
            return HealthResponse(b"another service")
        return HealthResponse(
            mini.SERVER_HEALTH if ":8123/" in url else mini.WEB_HEALTH
        )

    monkeypatch.setattr(mini.FETCH, "open", fetch)
    with pytest.raises(mini.DeploymentError, match="did not return Agent Harness"):
        profile.check()

    root = routes["Web"]["fixture.example.ts.net:10000"]["Handlers"]["/"]
    root["Proxy"] = "http://127.0.0.1:9999"
    with pytest.raises(mini.DeploymentError, match="reassigned"):
        profile.check()

    monkeypatch.setattr(
        mini.FETCH, "open", lambda *args, **kwargs: HealthResponse(b"ok")
    )
    with pytest.raises(mini.DeploymentError, match="Services are unavailable"):
        profile.check()


def test_probe_requires_harness_health(monkeypatch):
    origin = "https://fixture.example.ts.net:10000"
    monkeypatch.setattr(
        mini.FETCH, "open", lambda *args, **kwargs: HealthResponse(b"another service")
    )
    for off_tailnet in (False, True):
        with pytest.raises(mini.DeploymentError):
            mini.probe(origin, off_tailnet=off_tailnet)
    monkeypatch.setattr(
        mini.FETCH, "open", lambda *args, **kwargs: HealthResponse(mini.WEB_HEALTH)
    )
    mini.probe(origin, off_tailnet=False)
