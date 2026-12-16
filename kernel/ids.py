import json
from collections.abc import Mapping
from hashlib import sha256

from pydantic import BaseModel


class RunScope(BaseModel):
    thread_id: str
    run_id: str
    path: tuple[str, ...]


def idempotency_key(scope: RunScope) -> str:
    """sha256 of compact UTF-8 JSON `[thread_id, run_id, [effect ids]]` (C1, ADR 0004).

    Every stored key depends on this encoding: never change it.
    """
    payload = [scope.thread_id, scope.run_id, list(scope.path)]
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return sha256(encoded.encode()).hexdigest()


def content_hash(files: Mapping[str, bytes]) -> str:
    """sha256 over sorted (POSIX path, bytes) pairs, each part framed by its eight-byte
    big-endian length (A2, ADR 0004).

    Prompt hashes (K9) and skill versions (C3) are stored: never change it.
    """
    digest = sha256()
    for name in sorted(files):
        for part in (name.encode(), files[name]):
            digest.update(len(part).to_bytes(8, "big") + part)
    return digest.hexdigest()


PIN = "pin"  # the pin step's effect id under its agent's path (C3)
VERSION = "version"  # the version step's, right after the pin step (K9)


def llm_id(turn: int) -> str:
    return f"llm:{turn}"


def tool_id(turn: int, index: int) -> str:
    return f"tool:{turn}.{index}"


def agent_id(turn: int, index: int) -> str:
    return f"agent:{turn}.{index}"


def ask_id(tool_effect_id: str, number: int) -> str:
    return f"{tool_effect_id}/ask:{number}"


def child_path(parent: tuple[str, ...], effect_id: str) -> tuple[str, ...]:
    return (*parent, effect_id)


def child_scope(scope: RunScope, effect_id: str) -> RunScope:
    """The run scope of the effect `effect_id` under `scope`'s path."""
    return scope.model_copy(update={"path": child_path(scope.path, effect_id)})


def parent_scope(scope: RunScope) -> RunScope:
    """The run scope `scope`'s effect runs under: its path without the last id."""
    return scope.model_copy(update={"path": scope.path[:-1]})
