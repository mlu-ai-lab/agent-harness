"""Prompts as versioned files (A2): every file under `agents/<agent>/prompts/`, or
one markdown agent file `<agent>.md` hashed the same way (`prompts_of`).

The hash is what the version stamp records (K9): `kernel.ids.content_hash` over
each file's POSIX relative path and raw bytes. A file `tools/<tool name>.md` overrides that tool's description.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import BaseModel

from kernel.effects import ToolSpec
from kernel.ids import content_hash

TOOL_DESCRIPTIONS = "tools/"


class Prompts(BaseModel):
    files: dict[str, str]
    hash: str

    def describe(self, tools: Sequence[ToolSpec]) -> list[ToolSpec]:
        """`tools` with each description a `tools/<name>.md` file overrides."""
        described = []
        for tool in tools:
            text = self.files.get(f"{TOOL_DESCRIPTIONS}{tool.name}.md")
            if text is not None:
                tool = tool.model_copy(update={"description": text.strip()})
            described.append(tool)
        return described


def load_prompts(folder: Path) -> Prompts:
    """Every file under `folder`, as UTF-8 text with its bytes untouched."""
    raw: dict[str, bytes] = {}
    for path in folder.rglob("*"):
        name = path.relative_to(folder).as_posix()
        if path.is_symlink():
            raise ValueError(f"Prompt file {name} is a symlink")
        if path.is_file():
            raw[name] = path.read_bytes()
    return prompts_of(raw)


def prompts_of(raw: Mapping[str, bytes]) -> Prompts:
    """Prompt files by POSIX relative path, hashed as `load_prompts` hashes a folder."""
    files = {}
    for name in sorted(raw):
        try:
            files[name] = raw[name].decode()
        except UnicodeDecodeError as exc:
            raise ValueError(f"Prompt file {name} is not UTF-8") from exc
    return Prompts(files=files, hash=content_hash(raw))
