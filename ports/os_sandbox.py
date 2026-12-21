"""The optional Anthropic sandbox-runtime CLI backend (F7, ADRs 0262–0264)."""

import asyncio
import json
import logging
import os
import platform
import re
import shutil
import signal
import stat
import sys
import tempfile
from contextlib import suppress
from pathlib import Path, PurePosixPath
from uuid import uuid4

from contract.sandbox import (
    CommandResult,
    NetworkCommandResult,
    Sandbox,
    SandboxBackend,
    SandboxGone,
    SandboxUnavailable,
)

_log = logging.getLogger(__name__)

# The CLI needs the host's tool search path. Inside the sandbox use only the
# system tool directories, and point HOME and TMPDIR at the run's scratch.
_SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
_RUNTIME_READS = (
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/System",
    "/Library/Apple",
)
_IO_TIMEOUT = 30
# Diagnostic emitted by the pinned CLI's strict allowlist filter. Capture only
# the destination host, never request URLs, credentials or debug output.
_REFUSAL = re.compile(
    rb"^\[SandboxDebug\] No matching config rule, denying: "
    rb"([A-Za-z0-9._:\[\]%-]{1,253}):[0-9]{1,5}$",
    re.MULTILINE,
)

# srt launches the OS sandbox. This wrapper owns its process group and watches
# a pipe held by the worker so the CLI is stopped even if the worker is killed.
_SUPERVISE = """
hold=$1
shift
( IFS= read -r _ <&"$hold"; kill -KILL "-$$" ) &
watcher=$!
( eval "exec $hold<&-"; exec "$@" )
status=$?
kill "$watcher" 2>/dev/null
wait "$watcher" 2>/dev/null
exit "$status"
"""

# The marker is emitted from inside the OS sandbox just before invoking the
# command. It distinguishes failure to start from a command's own exit code.
_COMMAND = """
printf '%s\n' "$1" >&2
exec 2>"$2"
/bin/rm -f "$2"
export PATH="$3" HOME="$PWD" TMPDIR="$PWD"
command=$4
shift 4
exec /bin/sh -c "$command" sh "$@"
"""


class OsSandbox(SandboxBackend):
    def __init__(
        self,
        root: Path | None = None,
        *,
        allowed_domains: tuple[str, ...] = (),
    ) -> None:
        uid = os.getuid() if sys.platform in ("linux", "darwin") else "unsupported"
        self.root = (
            root
            if root is not None
            else Path(tempfile.gettempdir()) / f"harness-os-{uid}"
        ).absolute()
        self.allowed_domains = allowed_domains

    def _path(self, name: str) -> Path:
        if not name or name in (".", "..") or "/" in name:
            raise ValueError("An OS sandbox name must be one path component")
        return self.root / name

    async def attach(self, name: str) -> Sandbox:
        path = self._path(name)
        if not path.exists():
            raise SandboxGone(name)
        _require_private(self.root)
        _require_private(path)
        return _Scratch(name, path.resolve(), self.allowed_domains)

    async def create(self, name: str, *, network: bool = False) -> Sandbox:
        if self.allowed_domains and not network:
            raise SandboxUnavailable(
                "An OS sandbox allowlist requires network approval"
            )
        if sys.platform not in ("linux", "darwin"):
            raise SandboxUnavailable(
                "OS sandbox requires Linux bubblewrap or macOS Seatbelt"
            )
        path = self._path(name)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _require_private(self.root)
        path.mkdir(mode=0o700, exist_ok=True)
        box = await self.attach(name)
        probe = await box.run(":", timeout_s=_IO_TIMEOUT)
        if probe.exit_code:
            raise SandboxUnavailable(
                "OS sandbox-runtime readiness check did not finish"
            )
        return box

    async def delete(self, name: str) -> None:
        path = self._path(name)
        if self.root.exists():
            _require_private(self.root)
            with suppress(FileNotFoundError):
                await asyncio.to_thread(shutil.rmtree, path)


def _require_private(path: Path) -> None:
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise SandboxUnavailable("OS sandbox scratch must be a private directory")


def _runtime(search_path: str) -> Path:
    if not search_path or (runtime := shutil.which("srt", path=search_path)) is None:
        raise SandboxUnavailable(
            "OS sandbox requires Anthropic sandbox-runtime (srt) on PATH"
        )
    if sys.platform == "linux":
        for tool, package in (("bwrap", "bubblewrap"), ("socat", "socat")):
            if shutil.which(tool, path=search_path) is None:
                raise SandboxUnavailable(
                    f"OS sandbox requires {package} ({tool}) on PATH"
                )
    elif sys.platform == "darwin":
        if not os.access("/usr/bin/sandbox-exec", os.X_OK):
            raise SandboxUnavailable(
                "OS sandbox requires macOS Seatbelt (sandbox-exec)"
            )
    else:
        raise SandboxUnavailable(
            "OS sandbox requires Linux bubblewrap or macOS Seatbelt"
        )
    return Path(runtime).absolute()


class _Scratch:
    def __init__(self, name: str, path: Path, allowed_domains: tuple[str, ...]):
        self.name = name
        self.path = path
        self.allowed_domains = allowed_domains

    async def run(
        self, command: str, *, timeout_s: float | None = None
    ) -> CommandResult:
        result, _ = await self._execute(command, timeout_s=timeout_s)
        return result

    @staticmethod
    def _file(path: str) -> str:
        relative = PurePosixPath(path)
        if relative.is_absolute():
            # The workspace feature addresses its copy at /workspace.
            relative = relative.relative_to("/")
            if not relative.parts or relative.parts[0] != "workspace":
                raise ValueError(
                    "OS sandbox file paths must be inside the scratch folder"
                )
        if not relative.parts or ".." in relative.parts:
            raise ValueError("OS sandbox file paths must be inside the scratch folder")
        return "./" + relative.as_posix()

    async def read(self, path: str) -> bytes:
        file = self._file(path)
        result, data = await self._execute(
            'if [ ! -e "$1" ]; then exit 44; fi\nexec cat "$1"',
            args=(file,),
            timeout_s=_IO_TIMEOUT,
        )
        if result.exit_code == 44:
            raise FileNotFoundError(path)
        if result.exit_code:
            raise OSError(result.stderr)
        return data

    async def write(self, path: str, data: bytes) -> None:
        file = self._file(path)
        result, _ = await self._execute(
            'mkdir -p "${1%/*}" && cat > "$1"',
            args=(file,),
            data=data,
            timeout_s=_IO_TIMEOUT,
        )
        if result.exit_code:
            raise OSError(result.stderr)

    async def _execute(
        self,
        command: str,
        *,
        timeout_s: float | None,
        args: tuple[str, ...] = (),
        data: bytes | None = None,
    ) -> tuple[CommandResult, bytes]:
        # srt searches PATH after changing to the untrusted working directory.
        search_path = os.pathsep.join(
            item for item in os.get_exec_path() if os.path.isabs(item)
        )
        runtime = _runtime(search_path)
        marker = f"srt-started-{uuid4().hex}"
        # Make the pinned npm package's native helpers readable after srt
        # applies its read policy, even when npm installed under the user's home.
        vendor = runtime.resolve().parent.parent / "vendor"
        if sys.platform == "linux":
            arch = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine(), "")
            if not os.access(vendor / "seccomp" / arch / "apply-seccomp", os.X_OK):
                raise SandboxUnavailable(
                    "OS sandbox requires the sandbox-runtime seccomp helper"
                )
        scratch = {"path": str(self.path), "literal": True}
        allowed_reads = [
            *_RUNTIME_READS,
            scratch,
            {"path": str(vendor), "literal": True},
        ]
        config = {
            "network": {
                "allowedDomains": self.allowed_domains,
                "deniedDomains": [],
                "strictAllowlist": True,
            },
            "filesystem": {
                "denyRead": ["/"],
                "allowRead": allowed_reads,
                "allowWrite": [scratch],
                "denyWrite": ["/tmp/claude", "/private/tmp/claude"],
            },
        }
        # A sandboxed command can print any text to stderr. Keep that stream
        # apart from the CLI's diagnostics. The launcher opens and unlinks the
        # file before executing the command. The harness retains a read handle.
        with (
            tempfile.TemporaryDirectory(
                prefix="harness-srt-", dir="/tmp" if sys.platform == "linux" else None
            ) as settings_dir,
            tempfile.NamedTemporaryFile(
                dir=self.path, prefix=".srt-stderr-", delete=False
            ) as command_stderr,
        ):
            settings = Path(settings_dir) / "settings.json"
            env = {"PATH": search_path}
            if sys.platform == "linux":
                # The runtime's proxy relay needs its own socket after the read
                # policy hides /tmp. Restore only its private directory.
                runtime_tmp = settings.parent / "runtime"
                runtime_tmp.mkdir(mode=0o700)
                allowed_reads.append({"path": str(runtime_tmp), "literal": True})
                env["TMPDIR"] = str(runtime_tmp)
            settings.write_text(json.dumps(config), encoding="utf-8")
            stderr_path = Path(command_stderr.name)
            try:
                exit_code, stdout, stderr = await self._spawn(
                    (
                        str(runtime),
                        "--debug",
                        "--settings",
                        str(settings),
                        "--",
                        "/bin/sh",
                        "-c",
                        _COMMAND,
                        "sh",
                        marker,
                        "./" + stderr_path.name,
                        _SYSTEM_PATH,
                        command,
                        *args,
                    ),
                    env=env,
                    data=data,
                    timeout_s=timeout_s,
                )
            except OSError as error:
                raise SandboxUnavailable(
                    "OS sandbox could not launch sandbox-runtime"
                ) from error
            finally:
                with suppress(FileNotFoundError):
                    stderr_path.unlink()
            stderr_text = command_stderr.read().decode(errors="replace")
        _, started, diagnostics = stderr.partition(f"{marker}\n".encode())
        if not started:
            _log.warning("sandbox-runtime startup failed with exit code %s", exit_code)
            support = "bubblewrap" if sys.platform == "linux" else "Seatbelt"
            raise SandboxUnavailable(
                f"OS sandbox could not start sandbox-runtime with {support}"
            )
        return NetworkCommandResult(
            exit_code=exit_code,
            stdout=stdout.decode(errors="replace"),
            stderr=stderr_text,
            refused_domains=tuple(
                match.decode("ascii") for match in _REFUSAL.findall(diagnostics)
            ),
        ), stdout

    async def _spawn(
        self,
        argv: tuple[str, ...],
        *,
        env: dict[str, str],
        data: bytes | None,
        timeout_s: float | None,
    ) -> tuple[int, bytes, bytes]:
        reader, hold = os.pipe()
        try:
            try:
                child = await asyncio.create_subprocess_exec(
                    "/bin/bash",
                    "-c",
                    _SUPERVISE,
                    "sh",
                    str(reader),
                    *argv,
                    cwd=self.path,
                    env=env,
                    pass_fds=(reader,),
                    start_new_session=True,
                    stdin=asyncio.subprocess.DEVNULL
                    if data is None
                    else asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            finally:
                os.close(reader)
            output = asyncio.create_task(child.communicate(data))
            try:
                stdout, stderr = await asyncio.wait_for(
                    asyncio.shield(output), timeout_s
                )
            except TimeoutError:
                _kill_group(child.pid)
                stdout, stderr = await output
                return 124, stdout, stderr
            except asyncio.CancelledError:
                _kill_group(child.pid)
                await output
                raise
            assert child.returncode is not None
            return child.returncode, stdout, stderr
        finally:
            os.close(hold)


def _kill_group(pid: int) -> None:
    with suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)
