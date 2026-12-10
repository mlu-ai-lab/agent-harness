"""Markdown agent files (ADR 0018): `<name>.md`, YAML frontmatter, then the prompt.

    ---
    name: counter                # optional; must match the file name
    description: Counts words    # required: describes the agent's delegate tool
    model: small                 # sent as CallLLM.settings["model"]
    tools: [count_words]         # @tool names passed to the Harness, or module:attr
    delegates: [helper]          # agents this one runs, through ask_<name> tools
    skills: [triage]
    max_steps: 20                # default 50
    brain: mypkg.brains:MyLoop   # default agents.toolloop:ToolLoopBrain
    output: mypkg.models:Verdict # the answer's type; default a string
    answer_retries: 2            # default 2
    text_nudges: 1               # default 1
    max_cost_usd: 0.50           # default no cap
    mcp: [github]                # MCP servers from <folder>/mcp.yaml
    ---
    You count words.

The file is the agent's prompt file (A2): its hash covers the whole file, so a
change to the frontmatter changes the version stamp like a change to the prompt.
Unknown keys raise. features/skills.py parses the frontmatter, as the one module
that imports yaml (invariant 1).
"""

import importlib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agents.prompts import Prompts, prompts_of
from features.skills import split_frontmatter


class Frontmatter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = Field(min_length=1)
    model: str | None = None
    tools: list[str] = Field(default_factory=list)
    delegates: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    max_steps: int = Field(50, gt=0)
    brain: str | None = None
    output: str | None = None  # module:Class, the answer's type (A3)
    answer_retries: int | None = Field(None, strict=True, ge=0)  # None: the brain's
    text_nudges: int | None = Field(None, strict=True, ge=0)  # default
    max_cost_usd: float | None = None  # this agent's cost cap (K11)
    mcp: list[str] = Field(default_factory=list)  # MCP servers by name (P3)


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
        **Frontmatter.model_validate(meta).model_dump(),
        prompt=body.strip(),
        path=path,
        prompts=prompts_of({path.name: raw}),
    )


def resolve(ref: str) -> Any:
    """The object `module:attr` names (`attr` may be dotted)."""
    module, _, attr = ref.partition(":")
    if not module or not attr:
        raise ValueError(f"{ref!r} is not module:attr")
    found: Any = importlib.import_module(module)
    for part in attr.split("."):
        found = getattr(found, part)
    return found
