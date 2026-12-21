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
        policy = json.loads(config.read_text())
        settings.append(policy["network"])
        if os_sandbox.sys.platform == "linux":
            runtime_directory = kwargs["env"]["TMPDIR"]
            assert Path(runtime_directory).parent == config.parent
            assert {"path": runtime_directory, "literal": True} in policy["filesystem"][
                "allowRead"
            ]
        marker, stderr_path = argv[argv.index("--") + 5 :][:2]
        stream = self.path / stderr_path
        stream.write_bytes(command_stderr)
        stream.unlink()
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
