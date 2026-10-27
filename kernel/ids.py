from pydantic import BaseModel


class RunScope(BaseModel):
    thread_id: str
    run_id: str
    path: tuple[str, ...]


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
