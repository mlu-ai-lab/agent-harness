"""The building-blocks test kit (#155): a fake sandbox, Docker's gate, mem0 on a
local config, secret sentinels and long scripted runs.

Each double sits behind a port the blocks define (`SandboxBackend`,
`MemoryProvider`) or wraps a library the blocks borrow (mem0); none reaches into
production code. tests/unit/test_blocks_testkit.py proves each one.
"""

import hashlib
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

import pytest

from contract.sandbox import CommandResult, SandboxGone
from tests.support import crash_at, final, response

# ---- Docker (docker_sandbox) -------------------------------------------------

# The small pinned image SB1 runs on; python so a coding agent's tests can run.
SANDBOX_IMAGE = "python:3.14.2-alpine3.23"


def docker_missing() -> str | None:
    """Why Docker can't run containers here, or None when it can."""
    if shutil.which("docker") is None:
        return "the docker CLI is not installed"
    probe = subprocess.run(
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if probe.returncode != 0:
        return f"the Docker daemon is not reachable ({probe.stderr.strip()[:120]})"
    return None


def require_docker(missing: str | None, *, ci: bool) -> None:
    """Skip locally when Docker is missing; in CI, where Docker is always there,
    fail instead, so SB1 never silently skips."""
    if missing is None:
        return
    if ci:
        pytest.fail(f"Docker is required in CI: {missing}")
    pytest.skip(f"Docker is missing locally: {missing}; CI runs this test")


def docker_name(prefix: str = "harness-test") -> str:
    return f"{prefix}-{os.urandom(6).hex()}"


@dataclass
class DockerFixture:
    """A `DockerSandbox` on `SANDBOX_IMAGE`; every name it hands out is deleted
    after the test, through the backend and then `docker rm -f`."""

    backend: object
    names: list[str] = field(default_factory=list)

    def name(self) -> str:
        name = docker_name()
        self.names.append(name)
        return name

    def new_backend(self):
        from ports.harness import DockerSandbox

        return DockerSandbox(image=SANDBOX_IMAGE)

    def cleanup(self) -> None:
        for name in self.names:
            subprocess.run(
                ["docker", "rm", "-f", name], capture_output=True, check=False
            )


# ---- fake_sandbox -------------------------------------------------------------


class FakeSandboxBackend:
    """A `SandboxBackend` kept in a folder, so a sandbox outlives a killed process
    the way a running container does (X12).

    Each sandbox is `<root>/<name>/`: its files, its settings and a log of every
    command it ran, appended as the command starts. `<root>/events.jsonl` keeps
    every create, delete, run and write (with the bytes written), so a test can
    look after a sandbox is gone. `lose(name)` makes a sandbox vanish as a reboot
    would (X13). Commands are a tiny shell, enough for the
    blocks' tests: `echo` (with `>` and `>>`), `cat`, `ls`, `env`, `true`,
    `false`, `exit N`, `sleep S`, and `curl`/`wget`, which fail without network.
    Each command calls `crash_at("sandbox:<command>")` once it is logged.
    """

    ENV: ClassVar[dict[str, str]] = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": "/root",
    }

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _folder(self, name: str) -> Path:
        if not name or "/" in name or name.startswith("."):
            raise ValueError(f"bad sandbox name {name!r}")
        return self.root / name

    def _event(self, op: str, name: str, **details: str) -> None:
        with (self.root / "events.jsonl").open("a") as stream:
            stream.write(json.dumps({"op": op, "name": name, **details}) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    async def create(self, name: str, *, network: bool = False) -> FakeSandbox:
        folder = self._folder(name)
        if folder.exists():
            raise FileExistsError(f"a sandbox called {name!r} exists")
        (folder / "files").mkdir(parents=True)
        settings = {"network": network, "created_at": time.time()}
        (folder / "settings.json").write_text(json.dumps(settings))
        self._event("create", name)
        return FakeSandbox(self, name)

    async def attach(self, name: str) -> FakeSandbox:
        if not self._folder(name).exists():
            raise SandboxGone(name)
        return FakeSandbox(self, name)

    async def delete(self, name: str) -> None:
        shutil.rmtree(self._folder(name), ignore_errors=True)
        self._event("delete", name)

    # What tests look at

    def lose(self, name: str) -> None:
        """The sandbox vanishes with no delete, as after a reboot."""
        shutil.rmtree(self._folder(name), ignore_errors=True)

    def names(self) -> list[str]:
        return sorted(p.name for p in self.root.iterdir() if p.is_dir())

    def events(self) -> list[dict]:
        path = self.root / "events.jsonl"
        lines = path.read_text().splitlines() if path.exists() else []
        return [json.loads(line) for line in lines]

    def history(self) -> list[tuple[str, str]]:
        """Every command any sandbox ran, as (name, command), deleted ones too."""
        return [(e["name"], e["command"]) for e in self.events() if e["op"] == "run"]

    def written(self) -> list[dict]:
        """Every file write, deleted sandboxes' too: name, path and data."""
        return [e for e in self.events() if e["op"] == "write"]

    def created(self, name: str | None = None) -> int:
        return sum(
            1
            for e in self.events()
            if e["op"] == "create" and name in (None, e["name"])
        )

    def commands(self, name: str) -> list[str]:
        """Every command `name` ran, in the order they started."""
        path = self._folder(name) / "commands.log"
        return path.read_text().splitlines() if path.exists() else []

    def files(self, name: str) -> dict[str, bytes]:
        base = self._folder(name) / "files"
        return {
            "/" + str(p.relative_to(base)): p.read_bytes()
            for p in sorted(base.rglob("*"))
            if p.is_file()
        }

    def settings(self, name: str) -> dict:
        return json.loads((self._folder(name) / "settings.json").read_text())


class FakeSandbox:
    def __init__(self, backend: FakeSandboxBackend, name: str):
        self.backend, self.name = backend, name
        self.folder = backend._folder(name)

    def _alive(self) -> None:
        if not self.folder.exists():
            raise SandboxGone(self.name)

    def _path(self, path: str) -> Path:
        base = (self.folder / "files").resolve()
        target = (base / path.lstrip("/")).resolve()
        if not target.is_relative_to(base):
            raise ValueError(f"{path!r} is outside the sandbox")
        return target

    async def write(self, path: str, data: bytes) -> None:
        self._alive()
        target = self._path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        self.backend._event(
            "write", self.name, path=path, data=data.decode(errors="replace")
        )

    async def read(self, path: str) -> bytes:
        self._alive()
        target = self._path(path)
        if not target.is_file():
            raise FileNotFoundError(path)
        return target.read_bytes()

    async def run(
        self, command: str, *, timeout_s: float | None = None
    ) -> CommandResult:
        self._alive()
        with (self.folder / "commands.log").open("a") as stream:
            stream.write(command.replace("\n", " ") + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.backend._event("run", self.name, command=command)
        crash_at("sandbox:" + command)
        return self._shell(command)

    def _shell(self, command: str) -> CommandResult:
        words = shlex.split(command)
        if not words:
            return CommandResult(exit_code=0, stdout="", stderr="")
        verb, args = words[0], words[1:]
        if verb == "echo":
            for op in (">>", ">"):
                if op in args:
                    at = args.index(op)
                    text, target = " ".join(args[:at]) + "\n", args[at + 1]
                    path = self._path(target)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    old = path.read_text() if op == ">>" and path.exists() else ""
                    path.write_text(old + text)
                    return CommandResult(exit_code=0, stdout="", stderr="")
            return CommandResult(exit_code=0, stdout=" ".join(args) + "\n", stderr="")
        if verb == "cat":
            out = []
            for arg in args:
                path = self._path(arg)
                if not path.is_file():
                    return _failed(1, f"cat: {arg}: No such file or directory")
                out.append(path.read_text())
            return CommandResult(exit_code=0, stdout="".join(out), stderr="")
        if verb == "ls":
            path = self._path(args[0] if args else "/")
            names = sorted(p.name for p in path.iterdir()) if path.is_dir() else []
            return CommandResult(exit_code=0, stdout="\n".join(names), stderr="")
        if verb == "env":
            env = "".join(f"{k}={v}\n" for k, v in FakeSandboxBackend.ENV.items())
            return CommandResult(exit_code=0, stdout=env, stderr="")
        if verb in ("curl", "wget"):
            if self.backend.settings(self.name)["network"]:
                return CommandResult(
                    exit_code=0, stdout=f"fetched {args[-1]}\n", stderr=""
                )
            return _failed(6, f"{verb}: could not resolve host (no network)")
        if verb == "sleep":
            time.sleep(float(args[0]))
            return CommandResult(exit_code=0, stdout="", stderr="")
        if verb == "true":
            return CommandResult(exit_code=0, stdout="", stderr="")
        if verb == "false":
            return _failed(1, "")
        if verb == "exit":
            return _failed(int(args[0]), "")
        return _failed(127, f"{verb}: command not found")


def _failed(code: int, stderr: str) -> CommandResult:
    return CommandResult(exit_code=code, stdout="", stderr=stderr)


# ---- mem0_local ---------------------------------------------------------------

DIMS = 64
# Set in the mem0 CI job (`just mem0`): a mem0 test fails there rather than skip.
MEM0_REQUIRED = "HARNESS_REQUIRE_MEM0"


def mem0_missing() -> str | None:
    """Why mem0 can't be imported here, or None when it can. mem0 is the optional
    extra `agent-harness[mem0]` (ADR 0108): it needs protobuf 6, the core keeps 7."""
    import importlib.util

    if importlib.util.find_spec("mem0") is None:
        return (
            "mem0 is the optional extra agent-harness[mem0], not installed here"
            " (`just mem0` installs it and runs these tests)"
        )
    return None


def require_mem0(missing: str | None, *, required: bool) -> None:
    """Skip a mem0 test when the extra is missing; where it is required (the mem0
    CI job), fail instead, so a mem0 test never silently skips there."""
    if missing is None:
        return
    if required:
        pytest.fail(f"mem0 is required here ({MEM0_REQUIRED}): {missing}")
    pytest.skip(missing)


def needs_mem0(item) -> bool:
    """A test that imports mem0: it uses `mem0_local` or names mem0 (X16's
    `memory-mem0` leg runs mem0 in its own processes)."""
    return "mem0" in item.nodeid or "mem0_local" in getattr(item, "fixturenames", ())


class HashEmbedding:
    """mem0 embeddings with no model: a bag of hashed words, so a search for words
    a memory holds finds it, offline and the same in every process."""

    def __init__(self, config=None):
        self.config = config

    def embed(self, text, memory_action=None):
        vector = [0.0] * DIMS
        for word in text.lower().split():
            digest = hashlib.sha256(word.strip(".,!?").encode()).hexdigest()
            vector[int(digest, 16) % DIMS] += 1.0
        return vector


def mem0_offline() -> None:
    """Point mem0 at no network: telemetry off and the hash embedder, for this
    process. Call before mem0 builds a `Memory`."""
    os.environ["MEM0_TELEMETRY"] = "False"
    from mem0.utils.factory import EmbedderFactory

    EmbedderFactory.create = classmethod(
        lambda cls, provider, config, vector_config: HashEmbedding()
    )


def mem0_config(folder: Path) -> dict:
    """mem0 as a library: a local Qdrant under `folder` (on disk, so a crash
    test's processes share it), the hash embedder, and an OpenAI LLM that is
    never called because fact extraction is off (`infer=False`)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    return {
        "vector_store": {
            "provider": "qdrant",
            "config": {
                "collection_name": "harness",
                "embedding_model_dims": DIMS,
                "path": str(folder / "qdrant"),
                "on_disk": True,
            },
        },
        "embedder": {"provider": "openai", "config": {"embedding_dims": DIMS}},
        "llm": {"provider": "openai", "config": {"api_key": "unused-infer-off"}},
        "history_db_path": str(folder / "history.db"),
    }


# ---- secret_sentinels ---------------------------------------------------------


@dataclass
class SecretSentinels:
    """A secret and a piece of personal data that Harness's default detectors
    redact (a GitHub token and an email), and a search for them anywhere."""

    secret: str = "ghp_SENTINEL0a1b2c3d4e5f6g7h8i9j0k1l2m3n4"
    personal: str = "jane.sentinel@example.com"

    @property
    def values(self) -> tuple[str, str]:
        return (self.secret, self.personal)

    def text(self) -> str:
        """A tool result that carries both."""
        return f"token {self.secret} belongs to {self.personal}"

    def leaks(self, **places: object) -> dict[str, list[str]]:
        """Where each sentinel appears: `places` are JSON values, strings, bytes,
        or paths to files and folders (SQLite databases are read row by row)."""
        found: dict[str, list[str]] = {}
        for label, place in places.items():
            for where, blob in _blobs(label, place):
                hits = [v for v in self.values if v in blob]
                if hits:
                    found[where] = hits
        return found


def _blobs(label: str, place: object):
    if isinstance(place, Path):
        paths = sorted(place.rglob("*")) if place.is_dir() else [place]
        for path in paths:
            if not path.is_file():
                continue
            if path.read_bytes()[:16] == b"SQLite format 3\x00":
                yield from _sqlite_blobs(f"{label}:{path.name}", path)
            else:
                yield f"{label}:{path.name}", path.read_bytes().decode(errors="replace")
    elif isinstance(place, bytes):
        yield label, place.decode(errors="replace")
    elif isinstance(place, str):
        yield label, place
    else:
        yield label, json.dumps(place, default=str)


def _sqlite_blobs(label: str, path: Path):
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        tables = [
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        for table in tables:
            for row in db.execute(f'SELECT * FROM "{table}"'):
                yield (
                    f"{label}:{table}",
                    " ".join(
                        v.decode(errors="replace") if isinstance(v, bytes) else str(v)
                        for v in row
                    ),
                )


# ---- long_runs ----------------------------------------------------------------


@dataclass
class LongRun:
    """A long scripted run on today's tool loop: an agent file, its tools and one
    model reply per turn (`("llm:<k>",)`). Stand-ins for the coding and chat
    reference agents until #157 and #159 record real ones."""

    name: str
    agent: str
    agent_file: str
    tools: list
    task: str
    turns: list
    answer: str

    def script(self, summaries: dict[int, str] | None = None) -> dict:
        """The scripted model's replies by path; `summaries` adds a reply per
        summary step, `("summary:<n>",)` (ADR 0077)."""
        script: dict = {(f"llm:{k}",): turn for k, turn in enumerate(self.turns)}
        for n, text in (summaries or {}).items():
            script[(f"summary:{n}",)] = response(text)
        return script

    def folder(self, root: Path, *, frontmatter: str = "") -> Path:
        """`root/agents` with this run's agent file, plus `frontmatter` lines."""
        folder = Path(root) / "agents"
        folder.mkdir(parents=True, exist_ok=True)
        text = self.agent_file.replace("---\n", "---\n" + frontmatter, 1)
        (folder / f"{self.agent}.md").write_text(text)
        return folder


def _big(label: str, n: int, size: int) -> str:
    line = f"{label} {n}: " + "lorem ipsum dolor sit amet " * 3
    return "\n".join(f"{line}#{i}" for i in range(size // len(line) + 1))[:size]


def long_run_tools():
    from agents.tools import tool

    @tool
    def read_file(path: str) -> str:
        """Read a project file."""
        return _big(f"file {path}", len(path), 8000)

    @tool
    def run_tests() -> str:
        """Run the project's tests."""
        return _big("pytest", 0, 8000) + "\n1 failed, 41 passed"

    @tool
    def search_notes(query: str) -> str:
        """Search the user's notes."""
        return _big(f"note on {query}", len(query), 8000)

    return read_file, run_tests, search_notes


def long_runs() -> dict[str, LongRun]:
    read_file, run_tests, search_notes = long_run_tools()
    coding_turns = []
    for k in range(12):
        call = (
            ("run_tests", {})
            if k % 4 == 3
            else ("read_file", {"path": f"src/module_{k}.py"})
        )
        coding_turns.append(response(f"Step {k}.", calls=[(f"call_{k}", *call)]))
    coding_turns.append(final("Fixed the failing test in src/module_5.py."))
    chat_turns = [
        response(
            f"Looking up topic {k}.",
            calls=[(f"call_{k}", "search_notes", {"query": f"topic {k}"})],
        )
        for k in range(12)
    ]
    chat_turns.append(final("Your trip is on 3 March; you prefer aisle seats."))
    return {
        "coding": LongRun(
            name="coding",
            agent="coder",
            agent_file=(
                "---\ndescription: Fixes code\ntools: [read_file, run_tests]\n---\n"
                "You fix failing tests. Keep the user's instructions.\n"
            ),
            tools=[read_file, run_tests],
            task="Make the failing test pass. Never edit tests/.",
            turns=coding_turns,
            answer="Fixed the failing test in src/module_5.py.",
        ),
        "chat": LongRun(
            name="chat",
            agent="assistant",
            agent_file=(
                "---\ndescription: Chats\ntools: [search_notes]\n---\n"
                "You are a helpful assistant.\n"
            ),
            tools=[search_notes],
            task="When is my trip, and which seat do I like? Answer in one line.",
            turns=chat_turns,
            answer="Your trip is on 3 March; you prefer aisle seats.",
        ),
    }


@dataclass
class LongRuns:
    """`long_runs` fixture: the runs, and `record(name)` to run one on a fresh
    Harness under `root` and return the harness and its recorded run id."""

    root: Path
    runs: dict[str, LongRun] = field(default_factory=long_runs)

    @property
    def coding(self) -> LongRun:
        return self.runs["coding"]

    @property
    def chat(self) -> LongRun:
        return self.runs["chat"]

    async def record(self, name: str):
        from agents.harness import Harness
        from tests.support import ScriptedModel

        run = self.runs[name]
        home = self.root / name
        model = ScriptedModel(run.script())
        harness = Harness.from_dir(
            run.folder(home), model=model, tools=run.tools, home=home / "home"
        )
        status = await harness.run(run.agent, run.task, thread=f"long-{name}")
        return harness, status, model


# ---- reference agents (B1-B3) -------------------------------------------------

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
# Each reference agent and the ticket that builds it (ADR 0068).
REFERENCE_AGENTS = {
    "coding": "#157",
    "recommender": "#158",
    "chat": "#159",
    "data_agent": "#228",
}


def reference_agent(name: str) -> Path:
    """`examples/<name>/`; a missing folder raises NotImplementedError naming its
    ticket, like a T0 stub. Layout (ADR 0077): `agents/<name>.md` is the entry
    agent, `tools.py` the @tool module, `data/` its data."""
    folder = EXAMPLES / name
    if not (folder / "agents" / f"{name}.md").is_file():
        raise NotImplementedError(
            f"{REFERENCE_AGENTS[name]}: the {name} reference agent (examples/{name}/)"
        )
    return folder


def reference_tools(name: str) -> list:
    """Every @tool in `examples.<name>.tools`, as `just run --tools` collects them."""
    import importlib

    from agents.tools import FunctionTool

    module = importlib.import_module(f"examples.{name}.tools")
    return [v for v in vars(module).values() if isinstance(v, FunctionTool)]


# ---- building a Harness from agent files ---------------------------------------


def agent_files(root: Path, files: dict[str, str]) -> Path:
    """`root/agents` holding `files` (agent name -> file text)."""
    folder = Path(root) / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / f"{name}.md").write_text(text)
    return folder


def blocks_harness(root: Path, files: dict[str, str], model, **options):
    """A Harness on LangGraph over `files`, with its home under `root`."""
    from agents.harness import Harness

    options.setdefault("runtime", "langgraph")
    return Harness.from_dir(
        agent_files(root, files), model=model, home=Path(root) / "home", **options
    )


def seen(request) -> str:
    """Everything a model request showed the model, as one text."""
    from tests.support import text

    return "\n".join(text(message) for message in request.messages)


def requests_at(model, path: tuple[str, ...]) -> list:
    return [r for r in model.requests if tuple(r.path) == path]


def run_blocks(folder: Path, scenario: str, mode: str, *, crash: str | None = None):
    """One step of tests/blocks_scenario.py in a fresh process: (0, result), or
    (9, None) when `crash` killed it. A stub's NotImplementedError is raised here."""
    import sys

    from tests.support import ROOT

    env = {k: v for k, v in os.environ.items() if k != "CRASH_AT"}
    if crash:
        env["CRASH_AT"] = crash
    process = subprocess.run(
        [sys.executable, "-m", "tests.blocks_scenario", str(folder), scenario, mode],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert process.returncode in (0, 9), process.stderr
    if process.returncode == 9:
        return 9, None
    result = json.loads(process.stdout.splitlines()[-1])
    if result.get("stub") == "NotImplementedError":
        raise NotImplementedError(result["message"])
    return 0, result
