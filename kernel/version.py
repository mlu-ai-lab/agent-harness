"""Version stamps (K9, ADR 0025): what each agent ran on, recorded at its start.

A paused or crashed run never silently switches version: on resume the host
stamps the current code and compares it with the recorded stamp.
"""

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
    raise NotImplementedError("#47: stamp")


def compare(
    recorded: VersionStamp, current: VersionStamp
) -> dict[str, tuple[JsonValue, JsonValue]]:
    """Every field that differs: field -> (recorded, current)."""
    raise NotImplementedError("#47: compare")
