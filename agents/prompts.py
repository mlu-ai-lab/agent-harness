from pathlib import Path

from pydantic import BaseModel


class Prompts(BaseModel):
    files: dict[str, str]
    hash: str


def load_prompts(folder: Path) -> Prompts:
    raise NotImplementedError
