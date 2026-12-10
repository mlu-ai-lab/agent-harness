"""P2: the schemas `@tool` generates for fixed sample functions equal pinned JSON
files, built by `ports.model.tool_schema` from `pydantic_ai.Tool` (ADR 0023)."""

import inspect
import json

import pytest

from agents.tools import tool
from ports.model import tool_schema
from tests.contract.tool_samples import PINNED, SAMPLES

pytestmark = pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#45")


@pytest.mark.parametrize("fn", SAMPLES, ids=lambda fn: fn.__name__)
def test_P2_tool_schemas_equal_the_pinned_files(fn):
    pinned = json.loads((PINNED / f"{fn.__name__}.json").read_text())
    description = inspect.getdoc(fn) or ""
    assert tool_schema(fn, name=fn.__name__, description=description) == pinned
    spec = tool(fn)
    assert spec.input_schema == pinned
    assert spec.description == description
