"""Prompts as versioned files (A2): every file under `agents/<agent>/prompts/`, or
one markdown agent file `<agent>.md` hashed the same way (`prompts_of`).

The hash is what the version stamp records (K9): sha256 over the sorted (POSIX
relative path, raw bytes) pairs, each part framed by its eight-byte big-endian
length (ADR 0004). A file `tools/<tool name>.md` overrides that tool's description.
"""

import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import BaseModel

from kernel.effects import ToolSpec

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
    digest = hashlib.sha256()
    files = {}
    for name in sorted(raw):
        for part in (name.encode(), raw[name]):
            digest.update(len(part).to_bytes(8, "big") + part)
        try:
            files[name] = raw[name].decode()
        except UnicodeDecodeError as exc:
            raise ValueError(f"Prompt file {name} is not UTF-8") from exc
    return Prompts(files=files, hash=digest.hexdigest())
