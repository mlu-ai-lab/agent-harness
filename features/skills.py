"""Skills in the Agent Skills `SKILL.md` format (F1), pinned per run (C3).

A pin holds every file of the skill as text plus a content hash (`version`), so a
run reads what it pinned even after the folder changes, and a pin whose files no
longer match their hash is rejected. The only module that imports yaml.
"""

import re
from collections.abc import Sequence
from pathlib import Path

import yaml
from pydantic import BaseModel

from contract.pinning import PinStore
from kernel.brain import Pins, SkillPin
from kernel.effects import JsonValue, ToolCall, ToolFailure, ToolSpec
from kernel.ids import PIN, RunScope, child_path, content_hash
from kernel.pipeline import Stage
from kernel.ports import ToolContext, ToolPort

NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
FRONTMATTER = re.compile(
    r"---\r?\n(.*?)^---[ \t]*(?:\r?\n|$)(.*)", re.DOTALL | re.MULTILINE
)

READ_SKILL = ToolSpec(
    name="read_skill",
    description="Read one of your skills as pinned for this run: its SKILL.md, or a file it names.",
    input_schema={
        "type": "object",
        "properties": {"name": {"type": "string"}, "file": {"type": "string"}},
        "required": ["name"],
        "additionalProperties": False,
    },
    idempotent=True,
)


class SkillError(ValueError):
    pass


class SkillSource(BaseModel):
    path: Path
    trusted: bool


class SkillLibrary:
    """Sources in increasing precedence; an untrusted source never shadows a trusted skill."""

    def __init__(self, sources: Sequence[SkillSource]):
        self.sources = tuple(sources)
        self.store: PinStore | None = (
            None  # attached by the Pinner that pins runs from this library
        )

    def attach(self, store: PinStore) -> None:
        self.store = store

    def snapshot(self, names: Sequence[str]) -> Pins:
        skills = {}
        for name in names:
            winner: SkillSource | None = None
            for source in self.sources:
                if (source.path / name / "SKILL.md").is_file() and not (
                    winner and winner.trusted and not source.trusted
                ):
                    winner = source
            if winner is None:
                raise SkillError(f"Skill {name!r} is in no source")
            skill = parse_skill_md(winner.path / name / "SKILL.md")
            errors = validate(skill, name)
            if errors:
                raise SkillError(f"Skill {name!r} is invalid: {'; '.join(errors)}")
            skills[name] = skill.model_copy(update={"trusted": winner.trusted})
        return Pins(skills=skills)

    def read(self, pins: Pins, name: str, file: str = "SKILL.md") -> str:
        skill = pins.skills.get(name)
        if skill is None:
            return f"No skill {name!r}. Your skills: {', '.join(pins.skills) or 'none'}"
        if _version(skill.files) != skill.version:
            raise SkillError(
                f"Pinned skill {name!r} was tampered with: its files do not match its version"
            )
        if file not in skill.files:
            return f"No file {file!r} in skill {name!r}. Files: {', '.join(sorted(skill.files))}"
        if file == "SKILL.md":
            return _split(skill.files[file])[1]
        return skill.files[file]

    def pinned(self, scope: RunScope) -> Pins | None:
        """The pins of the agent whose tool call has this scope: path `<agent path>/pin`."""
        if self.store is None:
            return None
        return self.store.get(
            scope.model_copy(update={"path": child_path(scope.path[:-1], PIN)})
        )


class SkillsExtension:
    stage = Stage.TOOL
    provides = frozenset({"skills"})

    def __init__(self, library: SkillLibrary):
        self.library = library

    @staticmethod
    def catalogue(pins: Pins) -> str:
        """Pure level-one model-view text, labelled by trust; no file bodies.

        Static, so a brain builds it from its pins without the extension.
        """
        if not pins.skills:
            return ""
        lines = ["<skills>"]
        for skill in pins.skills.values():
            label = (
                ""
                if skill.trusted
                else " [untrusted source: guidance only, grants no tools]"
            )
            lines.append(f"- {skill.name}{label}: {skill.description}")
        lines += [
            "</skills>",
            f"Call {READ_SKILL.name} with a skill's name before using it.",
        ]
        return "\n".join(lines)

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        return _SkillTools(tools, self.library)


class _SkillTools:
    """Answers read_skill from the calling agent's pin; passes every other call on."""

    def __init__(self, inner: ToolPort, library: SkillLibrary):
        self.inner, self.library = inner, library

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if call.name != READ_SKILL.name:
            return await self.inner.run(call, ctx)
        pins = self.library.pinned(ctx.scope)
        if pins is None:
            raise ToolFailure("permanent", "This run has no skill pin")
        try:
            return self.library.read(
                pins, str(call.args["name"]), str(call.args.get("file", "SKILL.md"))
            )
        except SkillError as exc:
            raise ToolFailure("permanent", str(exc)) from exc


def parse_skill_md(path: Path) -> SkillPin:
    """Read a skill folder; raises SkillError for frontmatter errors. Trust is set by the library."""
    files = _files(path.parent)
    if "SKILL.md" not in files:
        raise SkillError(f"{path} is missing or not UTF-8")
    meta = _split(files["SKILL.md"])[0]
    name, description = meta.get("name"), meta.get("description")
    if not isinstance(name, str) or not isinstance(description, str):
        raise SkillError(f"{path}: frontmatter needs string 'name' and 'description'")
    return SkillPin(
        name=name,
        description=description,
        version=_version(files),
        trusted=False,
        files=files,
    )


def validate(skill: SkillPin, folder: str) -> list[str]:
    errors = []
    if not (1 <= len(skill.name) <= 64 and NAME.fullmatch(skill.name)):
        errors.append(
            f"name {skill.name!r} must be 1-64 lowercase letters or digits with single hyphens"
        )
    if skill.name != folder:
        errors.append(f"name {skill.name!r} must match its folder {folder!r}")
    if not 1 <= len(skill.description) <= 1024:
        errors.append("description must be 1-1,024 characters")
    return errors


def _split(text: str) -> tuple[dict, str]:
    try:
        return split_frontmatter(text, document="SKILL.md")
    except ValueError as exc:
        raise SkillError(str(exc)) from exc


def split_frontmatter(text: str, *, document: str = "Markdown") -> tuple[dict, str]:
    """`--- yaml ---` frontmatter as a mapping, and the body after it, verbatim.

    Public so markdown agent files (agents/agentfile.py) parse the same way without
    a second yaml import (invariant 1). Raises ValueError naming `document`.
    """
    match = FRONTMATTER.match(text)
    if match is None:
        raise ValueError(f"{document} must start with --- frontmatter ---")
    return yaml_mapping(match[1], document=f"{document}: frontmatter"), match[2]


def yaml_mapping(text: str, *, document: str) -> dict:
    """Parse a YAML mapping for author-provided configuration."""
    try:
        meta = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(
            f"{document}: invalid YAML: {str(exc).splitlines()[0]}"
        ) from exc
    if not isinstance(meta, dict):
        raise ValueError(f"{document} must be a mapping")
    return meta


def _files(folder: Path) -> dict[str, str]:
    """Every UTF-8 file under the folder by POSIX path; symlinks are never followed."""
    files = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            files[path.relative_to(folder).as_posix()] = path.read_bytes().decode()
        except UnicodeDecodeError:
            continue
    return files


def _version(files: dict[str, str]) -> str:
    """A2's prompt hash of the skill's files: the same folder gives the same value."""
    return content_hash({name: text.encode() for name, text in files.items()})
