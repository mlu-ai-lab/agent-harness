"""The pinned runtime settings and refusal report stay inside the OS port."""

import json
from pathlib import Path

from contract.sandbox import NetworkCommandResult
from ports import os_sandbox


async def test_policy_and_refusals_come_from_the_runtime(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime" / "dist" / "cli.js"
    helper = runtime.parent.parent / "vendor" / "seccomp" / "x64" / "apply-seccomp"
    helper.parent.mkdir(parents=True)
    helper.touch(mode=0o700)
    monkeypatch.setattr(os_sandbox.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(os_sandbox, "_runtime", lambda _: runtime)
    settings = []
    refusal = b"[SandboxDebug] No matching config rule, denying: localhost:8080\n"
    command_stderr = (
        b"[SandboxDebug] No matching config rule, denying: fake.example:443\n"
    )

    async def spawn(self, argv, **kwargs):
        config = Path(argv[argv.index("--settings") + 1])
        settings.append(json.loads(config.read_text())["network"])
        marker, stderr_path = argv[argv.index("--") + 5 :][:2]
        (self.path / stderr_path).write_bytes(command_stderr)
        return (
            (0 if len(settings) == 1 else 7),
            b"command output",
            refusal + marker.encode() + b"\n" + refusal,
        )

    monkeypatch.setattr(os_sandbox._Scratch, "_spawn", spawn)

    backend = os_sandbox.OsSandbox(
        tmp_path / "scratch", allowed_domains=("example.com:443",)
    )
    await backend.create("run", network=True)
    result = await (await backend.attach("run")).run("command")

    assert (
        settings
        == [
            {
                "allowedDomains": ["example.com:443"],
                "deniedDomains": [],
                "strictAllowlist": True,
            }
        ]
        * 2
    )
    assert isinstance(result, NetworkCommandResult)
    assert result.refused_domains == ("localhost",)
    assert result.model_dump() == {
        "exit_code": 7,
        "stdout": "command output",
        "stderr": command_stderr.decode(),
    }
