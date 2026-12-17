"""Prices (P5): the one module that imports genai_prices.

`price(model, usage)` is the dollar cost of one call's `Usage`; the model adapter
sets `Usage.cost_usd` with it on every call, and bounds a request's cost with it
and `window(model)`, the model's context window (ADR 0078).
"""

from decimal import Decimal

from genai_prices import Usage as Tokens
from genai_prices import calc_price
from genai_prices.types import PriceCalculation

from kernel.ports import Usage

# Model-name prefixes whose genai-prices provider has another name.
PROVIDERS = {"anthropic-vertex": "google", "google-gla": "google"}


def price(model: str, usage: Usage) -> Decimal | None:
    """`model` as "provider:name" or a bare name; None for a model with no price."""
    tokens = Tokens(
        input_tokens=usage.input,
        output_tokens=usage.output,
        cache_read_tokens=usage.cache_read,
        cache_write_tokens=usage.cache_write,
    )
    try:
        return _calc(model, tokens).total_price
    except LookupError:
        return None


def window(model: str) -> int | None:
    """The most tokens one call of `model` takes in and gives out together, its
    context window; None when genai-prices doesn't know it or the model."""
    try:
        return _calc(model, Tokens()).model.context_window
    except LookupError:
        return None


def _calc(model: str, tokens: Tokens) -> PriceCalculation:
    prefix, _, name = model.partition(":") if ":" in model else ("", "", model)
    provider = PROVIDERS.get(prefix, prefix) or None
    return calc_price(tokens, name, provider_id=provider)
