"""Version stamps (K9, ADR 0025, ADR 0038): what each agent ran on, recorded at its start.

A paused or crashed run never silently switches version: on resume the host
stamps the current code and compares it with the recorded stamp.
"""

import json
from hashlib import sha256

from pydantic import BaseModel, JsonValue

from kernel.agent import Agent
from kernel.brain import Pins


class VersionStamp(BaseModel):
    agent: str
    prompt_hash: str
    model: str | None
    tool_schemas: dict[str, str]  # tool name -> sha256 of its canonical input schema
    skills: dict[str, str]  # skill name -> pinned version (C3)
    state_version: int


class VersionChanged(Exception):
    """A resumed run's code differs from its recorded stamp: field -> (recorded, current)."""

    def __init__(self, diff: dict[str, tuple[JsonValue, JsonValue]]):
        super().__init__(f"Version changed: {sorted(diff)}")
        self.diff = diff


def stamp(agent: Agent, pins: Pins) -> VersionStamp:
    """`agent`'s stamp under `pins`; prompt_hash and model come from the brain's
    optional `prompt_hash` and `model` ("" and None without them)."""
    brain = agent.brain
    return VersionStamp(
        agent=brain.name,
        prompt_hash=getattr(brain, "prompt_hash", ""),
        model=getattr(brain, "model", None),
        tool_schemas={
            tool.name: schema_hash(tool.input_schema) for tool in brain.tools
        },
        skills={name: pin.version for name, pin in pins.skills.items()},
        state_version=brain.State.model_fields["v"].default,
    )


def schema_hash(schema: dict[str, JsonValue]) -> str:
    """sha256 hex of the schema's canonical UTF-8 JSON: sorted keys, `(",", ":")`,
    as C2 hashes arguments. Stored in stamps: never change it."""
    encoded = json.dumps(
        schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return sha256(encoded.encode()).hexdigest()


def compare(
    recorded: VersionStamp, current: VersionStamp
) -> dict[str, tuple[JsonValue, JsonValue]]:
    """Every field that differs: field -> (recorded, current)."""
    old, new = recorded.model_dump(mode="json"), current.model_dump(mode="json")
    return {
        field: (old[field], new[field]) for field in old if old[field] != new[field]
    }
