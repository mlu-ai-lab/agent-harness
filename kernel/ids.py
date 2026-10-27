from pydantic import BaseModel


class RunScope(BaseModel):
    thread_id: str
    run_id: str
    path: tuple[str, ...]


def llm_id(turn: int) -> str:
    raise NotImplementedError


def tool_id(turn: int, index: int) -> str:
    raise NotImplementedError


def agent_id(turn: int, index: int) -> str:
    raise NotImplementedError


def ask_id(tool_effect_id: str, number: int) -> str:
    raise NotImplementedError


def child_path(parent: tuple[str, ...], effect_id: str) -> tuple[str, ...]:
    raise NotImplementedError
