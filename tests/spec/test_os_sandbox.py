"""OSB-S1, S3–S5: select the native sandbox in an agent file and drive HTTP."""

import json
import shutil
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from shlex import quote
from threading import Thread

import pytest

from agents.agentfile import Sandbox
from contract.sandbox import sandbox_name
from ports.harness import DockerSandbox, E2BSandbox
from runtimes.wiring import Backend
from tests.os_sandbox_worker import agent, command_script, finish, results
from tests.support import ScriptedModel

EXECUTION = pytest.mark.xfail(strict=True, reason="#470", raises=NotImplementedError)
NETWORK = pytest.mark.xfail(strict=True, reason="#471")


@EXECUTION
async def test_OSB_S1_configured_agent_runs_inside_its_scratch(api_client):
    commands = ["pwd -P; printf 'local' > file", "cat file"]
    api = await api_client(
        {"runner": agent()}, ScriptedModel(command_script(commands)), auth="header"
    )
    client = api.client()
    thread, run, _ = await api.start(client, "runner", "Run the local commands")
    events = await finish(api, client, thread, run)
    first, second = map(json.loads, results(events))
    assert first["exit_code"] == 0
    assert Path(first["stdout"].strip()).name == sandbox_name(thread, run)
    assert (second["exit_code"], second["stdout"]) == (0, "local")
    assert all((e.data.get("outcome") or {}).get("type") != "interrupt" for e in events)


@pytest.mark.parametrize(
    ("missing", "diagnostic"),
    [
        ("srt", ("sandbox-runtime", "srt")),
        pytest.param(
            "bwrap",
            ("bubblewrap", "bwrap"),
            marks=pytest.mark.skipif(
                sys.platform != "linux", reason="bubblewrap is the Linux prerequisite"
            ),
        ),
    ],
)
@EXECUTION
async def test_OSB_S3_missing_prerequisite_stops_without_fallback(
    api_client, monkeypatch, tmp_path, missing, diagnostic
):
    # A private PATH removes exactly the selected prerequisite from the runtime.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in (
        "srt",
        "bwrap",
        "socat",
        "rg",
        "node",
        "sh",
        "bash",
        "uname",
        "which",
        "env",
    ):
        if tool != missing and (found := shutil.which(tool)) is not None:
            (bin_dir / tool).symlink_to(found)
    monkeypatch.setenv("PATH", str(bin_dir))

    def unexpected_backend(*args, **kwargs):
        pytest.fail("A different sandbox backend was started")

    monkeypatch.setattr(DockerSandbox, "__init__", unexpected_backend)
    monkeypatch.setattr(E2BSandbox, "__init__", unexpected_backend)
    marker = tmp_path / "ran"
    model = ScriptedModel(
        command_script([f"printf reached; touch {quote(str(marker))}"])
    )
    api = await api_client({"runner": agent()}, model, auth="header")
    client = api.client()
    thread, run, _ = await api.start(client, "runner", "Run a command")
    terminal = await api.wait(
        client, thread, run, "failed", "stopped", "done", "paused"
    )
    assert terminal["status"] in ("failed", "stopped"), terminal
    events = await api.stream(client, thread, run)
    errors = [
        str(
            event.data.get("message")
            or (event.data.get("result") or {}).get("error")
            or ""
        )
        for event in events
    ]
    errors.append(str(terminal.get("error", "")))
    assert any(name in " ".join(errors).lower() for name in diagnostic), errors
    assert all("reached" not in result for result in results(events))
    assert not marker.exists()
    assert Backend(api.database).sandboxes.commands(thread, run) == []
    assert len(model.requests) <= 1, "a startup failure must stop the run"


@pytest.fixture
def destination() -> Iterator[tuple[int, list[str]]]:
    requests: list[str] = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"controlled destination")

        def log_message(self, format: str, *args) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, requests
        finally:
            server.shutdown()
            thread.join()


def fetch(host: str, port: int, path: str) -> str:
    # Use the sandbox's configured HTTP proxy even for the controlled endpoint.
    return f"curl --noproxy '' -fsS --max-time 5 http://{host}:{port}/{path}"


@NETWORK
async def test_OSB_S4_omitted_allowlist_denies_the_request(api_client, destination):
    port, requests = destination
    api = await api_client(
        {"runner": agent()},
        ScriptedModel(command_script([fetch("127.0.0.1", port, "default")])),
        auth="header",
    )
    assert not Sandbox(backend="os").allowed_domains
    client = api.client()
    thread, run, _ = await api.start(client, "runner", "Try the test destination")
    [refused] = map(json.loads, results(await finish(api, client, thread, run)))
    assert refused["exit_code"] != 0
    assert requests == []


@NETWORK
async def test_OSB_S5_allowlist_is_per_agent_and_refusals_are_audited(
    api_client, destination
):
    port, requests = destination
    commands = [
        fetch("127.0.0.1", port, "listed"),
        fetch("localhost", port, "unlisted"),
    ]
    api = await api_client(
        {
            "allowed": agent('\n  network: true\n  allowed_domains: ["127.0.0.1"]'),
            "default": agent("\n  network: true"),
        },
        ScriptedModel(command_script(commands)),
        auth="header",
    )
    client = api.client()
    thread, run, _ = await api.start(client, "allowed", "Try both destinations")
    allowed, refused = map(
        json.loads, results(await finish(api, client, thread, run, approvals=2))
    )
    assert (allowed["exit_code"], allowed["stdout"]) == (0, "controlled destination")
    assert refused["exit_code"] != 0
    assert requests == ["/listed"]
    assert any(
        line.run_id == run
        and line.detail.get("domain") == "localhost"
        and line.outcome == "refused"
        for line in api.audit()
    )

    thread, run, _ = await api.start(client, "default", "Try both destinations")
    denied = list(
        map(json.loads, results(await finish(api, client, thread, run, approvals=2)))
    )
    assert len(denied) == 2 and all(result["exit_code"] != 0 for result in denied)
    assert requests == ["/listed"]
