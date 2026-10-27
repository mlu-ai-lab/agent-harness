from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from kernel.brain import Pins, SkillPin
from kernel.pipeline import Stage


class SkillError(ValueError):
    pass


class SkillSource(BaseModel):
    path: Path
    trusted: bool


class SkillLibrary:
    def __init__(self, sources: Sequence[SkillSource]):
        raise NotImplementedError

    def snapshot(self, names: Sequence[str]) -> Pins:
        raise NotImplementedError

    def read(self, pins: Pins, name: str, file: str = "SKILL.md") -> str:
        raise NotImplementedError


class SkillsExtension:
    stage = Stage.TOOL
    provides = frozenset({"skills"})

    def __init__(self, library: SkillLibrary):
        raise NotImplementedError

    def catalogue(self, pins: Pins) -> str:
        """Pure level-one model-view text, labelled by trust; no file bodies."""
        raise NotImplementedError


def parse_skill_md(path: Path) -> SkillPin:
    raise NotImplementedError


def validate(skill: SkillPin, folder: str) -> list[str]:
    raise NotImplementedError
