"""Prices (P5): the one module that imports genai_prices.

`price(model, usage)` is the dollar cost of one call's `Usage`; the model adapter
sets `Usage.cost_usd` with it on every call.
"""

from decimal import Decimal

from genai_prices import Usage as Tokens
from genai_prices import calc_price

from kernel.ports import Usage

# Model-name prefixes whose genai-prices provider has another name.
PROVIDERS = {"anthropic-vertex": "google", "google-gla": "google"}


def price(model: str, usage: Usage) -> Decimal | None:
    """`model` as "provider:name" or a bare name; None for a model with no price."""
    prefix, _, name = model.partition(":") if ":" in model else ("", "", model)
    tokens = Tokens(
        input_tokens=usage.input,
        output_tokens=usage.output,
        cache_read_tokens=usage.cache_read,
        cache_write_tokens=usage.cache_write,
    )
    provider = PROVIDERS.get(prefix, prefix) or None
    try:
        return calc_price(tokens, name, provider_id=provider).total_price
    except LookupError:
        return None
