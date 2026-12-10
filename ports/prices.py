"""Prices (P5): the one module that imports genai_prices.

`price(model, usage)` is the dollar cost of one call's `Usage`; the model adapter
sets `Usage.cost_usd` with it on every call.
"""

from decimal import Decimal

from kernel.ports import Usage


def price(model: str, usage: Usage) -> Decimal | None:
    """`model` as "provider:name" or a bare name; None for a model with no price."""
    raise NotImplementedError("#44: price")
