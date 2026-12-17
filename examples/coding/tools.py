"""The coding reference agent's tools (B1, #157).

The agent edits a copy of `project/` in its sandbox, through its agent file's
`workspace: ../project` (F2) and `sandbox: {}` (F7): the file tools work on the
copy, `run_command` runs the tests there, and `apply_changes` writes the fix to
the real project once a person approves the patch. Nothing here touches the
project; the one tool checks Python source without running it.
"""

import ast

from agents.tools import tool


@tool
def check_python(source: str) -> str:
    """Check Python source for syntax errors without running it: "ok", or the
    first error and its line."""
    try:
        ast.parse(source)
    except SyntaxError as error:
        return f"syntax error on line {error.lineno}: {error.msg}"
    return "ok"
