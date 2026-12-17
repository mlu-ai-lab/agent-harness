"""Version stamps (K9, ADR 0025, ADR 0038, ADR 0043): what each agent ran on,
recorded at its start.

A paused or crashed run never silently switches version: on resume the host
stamps the current code and compares it with the recorded stamp.

Each agent's version step (`<agent path>/version`, right after its pin step)
saves its stamp together with the state its brain started with (`Started`).
Every replay goes on from that saved state, never from a fresh `start` with
the current code: so a run finishes on the prompt it started with, and its
state is stored in the version its stamp records, for `upgrades` to lift.
"""

import json
from collections.abc import Sequence
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, JsonValue

from kernel.agent import Agent, load_state
from kernel.brain import Pins, servers


class ToolPolicy(BaseModel):
    """What a tool's spec says about running it, beyond its schema (ADR 0043)."""

    risk: Literal["read", "contained", "write", "irreversible"]
    requires_approval: bool


class VersionStamp(BaseModel):
    agent: str
    prompt_hash: str
    model: str | None
    tool_schemas: dict[str, str]  # tool name -> sha256 of its canonical input schema
    skills: dict[str, str]  # skill name -> pinned version (C3)
    state_version: int
    # None in a stamp saved before ADR 0043, which didn't record them.
    tool_policies: dict[str, ToolPolicy] | None = None
    answer_schema: str | None = None  # sha256 of final_answer's schema; "" without


class VersionChanged(Exception):
    """A resumed run's code differs from its recorded stamp: field -> (recorded, current)."""

    def __init__(self, diff: dict[str, tuple[JsonValue, JsonValue]]):
        super().__init__(f"Version changed: {sorted(diff)}")
        self.diff = diff


class Started(BaseModel):
    """What an agent's version step saves: its stamp and its brain's start state."""

    stamp: VersionStamp
    state: dict[str, JsonValue]


def started(agent: Agent, task: str, pins: Pins) -> Started:
    """The version step's body: stamp `agent` and start its brain on `task`."""
    state = load_state(agent.brain, agent.brain.start(task, pins))
    return Started(stamp=stamp(agent, pins), state=state.model_dump(mode="json"))


def stamp(agent: Agent, pins: Pins) -> VersionStamp:
    """`agent`'s stamp under `pins`; prompt_hash, model and answer_schema come
    from the brain's optional `prompt_hash`, `model` and `answer_schema` ("",
    None and "" without them)."""
    brain = agent.brain
    answer = getattr(brain, "answer_schema", None)
    tools = agent.with_pins(pins).tools if pins.mcp else list(brain.tools)
    return VersionStamp(
        agent=brain.name,
        prompt_hash=getattr(brain, "prompt_hash", ""),
        model=getattr(brain, "model", None),
        tool_schemas={tool.name: schema_hash(tool.input_schema) for tool in tools},
        skills={name: pin.version for name, pin in pins.skills.items()},
        state_version=brain.State.model_fields["v"].default,
        tool_policies={
            tool.name: ToolPolicy(
                risk=tool.risk, requires_approval=tool.requires_approval
            )
            for tool in tools
        },
        answer_schema="" if answer is None else schema_hash(answer),
    )


def schema_hash(schema: dict[str, JsonValue]) -> str:
    """sha256 hex of the schema's canonical UTF-8 JSON: sorted keys, `(",", ":")`,
    as C2 hashes arguments. Stored in stamps: never change it."""
    encoded = json.dumps(
        schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return sha256(encoded.encode()).hexdigest()


def resumed(
    stamps: Sequence[VersionStamp],
    agent: Agent,
    *,
    accept: bool = False,
    pins: Pins | None = None,
) -> VersionStamp:
    """The stamp an agent that recorded `stamps` (oldest first) goes on with on
    `agent`'s code.

    The prompt hash and skills stay as recorded: the agent goes on from its saved
    start state, which holds its prompt, and reads its pins (C3). That state is
    in the first stamp's version, whatever was accepted since, so a state version
    with no `upgrades` path from it raises `VersionChanged` even when accepted
    (K8); any other change from the latest stamp raises it unless `accept`.
    So does a change to the agent's MCP servers, even when accepted: adding or
    removing its pin step can move saved task positions (ADR 0059).
    """
    pinned, named = sorted((pins or Pins()).mcp), sorted(set(servers(agent.brain)))
    if pinned != named:
        old: list[JsonValue] = list(pinned)
        new: list[JsonValue] = list(named)
        raise VersionChanged({"mcp": (old, new)})
    recorded, stored = stamps[-1], stamps[0].state_version
    current = stamp(agent, pins or Pins()).model_copy(
        update={"prompt_hash": recorded.prompt_hash, "skills": recorded.skills}
    )
    diff = compare(recorded, current)
    new = current.state_version
    upgrades = agent.brain.upgrades
    readable = stored <= new and all(v in upgrades for v in range(stored, new))
    if not readable or (diff.keys() - {"state_version"} and not accept):
        raise VersionChanged(diff)
    return current


def compare(
    recorded: VersionStamp, current: VersionStamp
) -> dict[str, tuple[JsonValue, JsonValue]]:
    """Every field that differs: field -> (recorded, current)."""
    old, new = recorded.model_dump(mode="json"), current.model_dump(mode="json")
    return {
        field: (old[field], new[field]) for field in old if old[field] != new[field]
    }
