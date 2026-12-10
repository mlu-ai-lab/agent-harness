"""P2's sample tools, and the generator of their pinned schemas.

Each sample covers one shape: scalars, optional and default values, a nested
model, a list, an enum, a docstring description, and a ToolContext parameter that
is left out of the schema. The pinned files in tool_schemas/ hold
`pydantic_ai.Tool(fn).tool_def.parameters_json_schema` at the pinned
pydantic-ai-slim version (prd.md section 10). Regenerate them only when a
Pydantic AI upgrade is meant to change a schema (ADR 0023):

    uv run python -m tests.contract.tool_samples
"""

import inspect
import json
from enum import Enum
from pathlib import Path

from pydantic import BaseModel

from kernel.ports import ToolContext

PINNED = Path(__file__).with_name("tool_schemas")


class Channel(Enum):
    PAID_SEARCH = "paid_search"
    ORGANIC = "organic"
    EMAIL = "email"


class Address(BaseModel):
    street: str
    city: str
    postcode: str | None = None


def scalars(metric: str, days: int, threshold: float, cumulative: bool) -> str:
    """Scalars of every JSON kind."""
    return ""


def optional_values(query: str, limit: int = 10, cursor: str | None = None) -> str:
    """Optional and default values."""
    return ""


def nested_model(recipient: str, address: Address) -> str:
    """A nested model next to a scalar."""
    return ""


def list_values(metrics: list[str], weights: list[float] | None = None) -> str:
    """Lists of values."""
    return ""


def enum_value(channel: Channel, also: list[Channel] = []) -> str:  # noqa: B006
    """An enum, alone and in a list."""
    return ""


def docstring(metric: str, by: str = "channel") -> str:
    """Split a metric by one dimension.

    Args:
        metric: The metric's name, as in the catalogue.
        by: The dimension to split by.
    """
    return ""


def with_context(ctx: ToolContext, campaign: str, reason: str = "") -> str:
    """Pause a campaign; the context is not a model argument.

    Args:
        campaign: The campaign's id.
        reason: Why it is paused.
    """
    return ""


SAMPLES = [
    scalars,
    optional_values,
    nested_model,
    list_values,
    enum_value,
    docstring,
    with_context,
]


def _without_context(fn):
    """`fn` as Pydantic AI should see it: the ToolContext parameter dropped."""
    signature = inspect.signature(fn, eval_str=True)
    kept = [p for p in signature.parameters.values() if p.annotation is not ToolContext]

    def shown(*args, **kwargs):
        return fn(*args, **kwargs)

    shown.__name__, shown.__doc__ = fn.__name__, fn.__doc__
    shown.__signature__ = signature.replace(parameters=kept)  # ty: ignore[missing-attribute]
    shown.__annotations__ = {
        name: p.annotation for name, p in signature.parameters.items() if p in kept
    } | {"return": signature.return_annotation}
    return shown


def generate() -> None:
    from pydantic_ai import Tool

    PINNED.mkdir(exist_ok=True)
    for fn in SAMPLES:
        schema = Tool(
            _without_context(fn), name=fn.__name__, description=inspect.getdoc(fn)
        ).tool_def.parameters_json_schema
        path = PINNED / f"{fn.__name__}.json"
        path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n")
        print(path.relative_to(Path.cwd()))


if __name__ == "__main__":
    generate()
