"""The chat assistant's tools (B3): a calculator and a lookup over its notes.

Both only read, so neither needs the ledger or an approval. `lookup_note` reads
`data/notes.json` beside this file.
"""

import ast
import json
import operator
from collections.abc import Callable
from pathlib import Path
from typing import cast

from agents.tools import tool

NOTES = Path(__file__).parent / "data" / "notes.json"
BINARY: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
UNARY: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}
MAX_EXPONENT = 100  # keeps 9**9**9 from running for ever


def _value(node: ast.expr) -> float:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return cast(float, node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in UNARY:
        return UNARY[type(node.op)](_value(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in BINARY:
        left, right = _value(node.left), _value(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_EXPONENT:
            raise ValueError(f"exponent {right} is too large")
        return BINARY[type(node.op)](left, right)
    raise ValueError(f"not arithmetic: {ast.unparse(node)}")


@tool
def calculate(expression: str) -> str:
    """Evaluate an arithmetic expression (+, -, *, /, //, %, ** and brackets),
    for example "(12.5 + 7) * 3". Returns the result, or why it can't."""
    try:
        result = _value(ast.parse(expression, mode="eval").body)
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError) as error:
        return f"error: {error}"
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    return str(result)


@tool
def lookup_note(query: str) -> str:
    """Search the user's saved notes for a word or phrase. Returns each matching
    note as "title: text", or says that nothing matched."""
    notes = json.loads(NOTES.read_text())
    words = query.lower().split()
    found = [
        f"{note['title']}: {note['text']}"
        for note in notes
        if any(w in f"{note['title']} {note['text']}".lower() for w in words)
    ]
    return "\n".join(found) if found else f"no note matches {query!r}"
