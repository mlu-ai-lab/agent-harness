"""Markdown agent files (ADR 0018): `<name>.md`, YAML frontmatter, then the prompt.

    ---
    name: counter                # optional; must match the file name
    description: Counts words    # required: describes the agent's delegate tool
    model: small                 # sent as CallLLM.settings["model"]
    max_tokens: 4096             # optional per-call output limit
    tools: [count_words]         # @tool names passed to the Harness, or module:attr
    delegates: [helper]          # agents this one runs, through ask_<name> tools
    skills: [triage]
    max_steps: 20                # default 50
    brain: mypkg.brains:MyLoop   # default agents.toolloop:ToolLoopBrain
    output: mypkg.models:Verdict # the answer's type; default a string
    answer_retries: 2            # default 2
    text_nudges: 1               # default 1
    max_cost_usd: 0.50           # default no cap
    timeout_s: 600               # default none; the run's own, if tighter, wins (K10)
    mcp: [github]                # MCP servers from <folder>/mcp.yaml
    # The building blocks (ADRs 0068-0076), each off unless its key is set:
    sandbox: {backend: docker, image: python:3.14-slim, network: false, ttl_s: 86400}
    workspace: project           # a folder, copied into the sandbox; needs sandbox
    compaction: {trims: [clear_tool_results], threshold_tokens: 100000}
    outputs: {limit_chars: 20000, head_chars: 2000, tail_chars: 2000}
    memory: {scope: user}
    guardrails: {redact: true, injection: warn}
    ask_user: true               # or {ttl_s: 604800}
    data: {files: data, metrics: metrics, max_rows: 200, timeout_s: 30}   # A4 (M3)
    citations: strict            # F10 (M3); needs data
    ---
    You count words.

The file is the agent's prompt file (A2): its hash covers the whole file, so a
change to the frontmatter changes the version stamp like a change to the prompt.
Unknown keys raise. features/skills.py parses the frontmatter, as the one module
that imports yaml (invariant 1).
"""

import importlib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from agents.prompts import Prompts, prompts_of
from contract.settings import HarnessSettings
from features.sandbox import DEFAULT_IDLE_TTL_S
from features.skills import split_frontmatter
from features.workspace import DEFAULT_SNAPSHOT_MAX_BYTES


class _Block(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Sandbox(_Block):
    """F7: network true makes run_command a write tool that needs approval."""

    backend: Literal["docker", "e2b", "os"] = "docker"
    allowed_domains: tuple[str, ...] = ()
    image: str | None = None  # None: the backend's default image
    network: bool = False
    ttl_s: float = Field(DEFAULT_IDLE_TTL_S, gt=0)


class Workspace(_Block):
    """F2: snapshot a folder relative to the agent file, up to max_bytes raw bytes."""

    folder: str = Field(min_length=1)
    max_bytes: int = Field(DEFAULT_SNAPSHOT_MAX_BYTES, strict=True, gt=0)


class Compaction(_Block):
    """F4: both triggers off by default."""

    trims: list[
        Literal[
            "clear_tool_results", "deduplicate_file_reads", "clamp_oversized_messages"
        ]
    ] = Field(default_factory=list)
    threshold_tokens: int | None = Field(None, gt=0)
    compact_tool: bool = False
    keep_tokens: int = Field(20000, gt=0)


class Outputs(_Block):
    """F5: an output over limit_chars reaches the model as its head and tail."""

    limit_chars: int = Field(gt=0)
    head_chars: int = Field(ge=0)
    tail_chars: int = Field(ge=0)


class Memory(_Block):
    """F3: the scope when the run context names none; the provider is the Harness's."""

    scope: Literal["user", "tenant", "agent"] = "user"
    recall_limit: int = Field(5, strict=True, ge=1, le=20)


class Guardrails(_Block):
    """F6: redaction of tool results, and what an injection detection does."""

    redact: bool = True
    injection: Literal["warn", "replace", "off"] = "warn"

    @field_validator("injection", mode="before")
    @classmethod
    def _off(cls, value: object) -> object:
        return "off" if value is False else value  # YAML reads a bare `off` as false


class AskUser(_Block):
    """F9: how long a question waits before an answer to it is stale."""

    ttl_s: int = Field(604800, gt=0)


class Data(_Block):
    """A4: the read tools sql and search_metrics over `files` (Parquet or CSV) and
    `metrics` (MetricFlow YAML), both folders relative to the agent file."""

    files: str
    metrics: str | None = None
    max_rows: int = Field(200, gt=0)
    timeout_s: float = Field(30, gt=0)


class Frontmatter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = Field(min_length=1)
    model: str | None = None
    max_tokens: int | None = Field(None, strict=True, gt=0)
    tools: list[str] = Field(default_factory=list)
    delegates: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    max_steps: int = Field(50, gt=0)
    brain: str | None = None
    output: str | None = None  # module:Class, the answer's type (A3)
    answer_retries: int | None = Field(None, strict=True, ge=0)  # None: the brain's
    text_nudges: int | None = Field(None, strict=True, ge=0)  # default
    max_cost_usd: float | None = None  # this agent's cost cap (K11)
    timeout_s: float | None = Field(None, gt=0)  # this agent's run timeout (K10)
    mcp: list[str] = Field(default_factory=list)  # MCP servers by name (P3)
    # The building blocks, off by default (ADRs 0068-0076).
    sandbox: Sandbox | None = None
    workspace: str | Workspace | None = None
    compaction: Compaction | None = None
    outputs: Outputs | None = None
    memory: Memory | None = None
    guardrails: Guardrails | None = None
    ask_user: bool | AskUser = False
    # M3 (ADRs 0114, 0115)
    data: Data | None = None
    citations: Literal["strict"] | None = None  # needs data
    # F22 config declarations; #412 wires them into run admission.
    client_tools: list[str] = Field(default_factory=list)
    client_tool_timeout_s: float = Field(600, gt=0, allow_inf_nan=False)
    client_tool_approval: StrictBool = False


class AgentFile(Frontmatter):
    """A parsed agent file: its frontmatter, the prompt (the body) and the A2 hash."""

    prompt: str
    path: Path
    prompts: Prompts


def load_agent_file(path: Path) -> AgentFile:
    if path.is_symlink():
        raise ValueError(f"Agent file {path} is a symlink")
    raw = path.read_bytes()
    meta, body = split_frontmatter(raw.decode(), document=str(path))
    meta.setdefault("name", path.stem)
    if meta["name"] != path.stem:
        raise ValueError(f"{path}: name {meta['name']!r} must match the file name")
    return AgentFile(
        **Frontmatter.model_validate(meta).model_dump(exclude_unset=True),
        prompt=body.strip(),
        path=path,
        prompts=prompts_of({path.name: raw}),
    )


def apply_defaults(file: AgentFile, settings: HarnessSettings) -> AgentFile:
    """Fill omitted fields on a copy, including fields of enabled blocks."""

    def omitted(block: BaseModel, **values: Any) -> dict[str, Any]:
        return {
            key: value
            for key, value in values.items()
            if value is not None and key not in block.model_fields_set
        }

    updates = omitted(
        file,
        model=settings.model if not file.brain else None,
        max_steps=settings.max_steps,
        max_cost_usd=settings.max_cost_usd,
        timeout_s=settings.timeout_s,
        answer_retries=settings.answer_retries if not file.brain else None,
        text_nudges=settings.text_nudges if not file.brain else None,
    )
    workspace = file.workspace
    if isinstance(workspace, str) and settings.workspace_max_bytes is not None:
        workspace = Workspace(folder=workspace)
    for name, block, values in (
        ("sandbox", file.sandbox, {"ttl_s": settings.sandbox_idle_ttl_s}),
        ("workspace", workspace, {"max_bytes": settings.workspace_max_bytes}),
        (
            "compaction",
            file.compaction,
            {
                "threshold_tokens": (
                    settings.compaction_threshold_tokens if not file.brain else None
                ),
                "keep_tokens": settings.compaction_keep_tokens
                if not file.brain
                else None,
            },
        ),
        ("guardrails", file.guardrails, {"redact": settings.guardrails_redact}),
        ("memory", file.memory, {"recall_limit": settings.memory_recall_limit}),
    ):
        if isinstance(block, BaseModel) and (defaults := omitted(block, **values)):
            updates[name] = block.model_copy(update=defaults)
    return file.model_copy(update=updates)


def resolve(ref: str) -> Any:
    """The object `module:attr` names (`attr` may be dotted)."""
    module, _, attr = ref.partition(":")
    if not module or not attr:
        raise ValueError(f"{ref!r} is not module:attr")
    found: Any = importlib.import_module(module)
    for part in attr.split("."):
        found = getattr(found, part)
    return found
