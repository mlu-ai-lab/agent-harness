"""P5: `price` matches genai-prices for fixed usage on a sample of models, cache
tokens included; an unknown model has no price (ports/prices.py)."""

import pytest
from genai_prices import Usage as PriceUsage
from genai_prices import calc_price

from kernel.ports import Usage
from ports.prices import price

pytestmark = pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#44")

# `input` counts every input token, cache reads and writes included.
USAGE = Usage(input=12_000, output=800, cache_read=9_000, cache_write=1_500)

SAMPLES = [
    # (model as the harness names it, genai-prices provider, genai-prices model)
    ("anthropic:claude-sonnet-4-5", "anthropic", "claude-sonnet-4-5"),
    ("anthropic:claude-opus-4-5", "anthropic", "claude-opus-4-5"),
    ("anthropic-vertex:claude-sonnet-5-5", "google", "claude-sonnet-5-5"),
    ("openai:gpt-4o", "openai", "gpt-4o"),
    ("claude-haiku-4-5", None, "claude-haiku-4-5"),
]


def expected(provider, ref, usage=USAGE):
    tokens = PriceUsage(
        input_tokens=usage.input,
        output_tokens=usage.output,
        cache_read_tokens=usage.cache_read,
        cache_write_tokens=usage.cache_write,
    )
    return calc_price(tokens, ref, provider_id=provider).total_price


@pytest.mark.parametrize(("model", "provider", "ref"), SAMPLES)
def test_P5_price_matches_genai_prices(model, provider, ref):
    assert price(model, USAGE) == expected(provider, ref)
    uncached = Usage(input=USAGE.input, output=USAGE.output)
    assert price(model, uncached) == expected(provider, ref, uncached)
    assert price(model, uncached) != price(model, USAGE)  # cache tokens count


@pytest.mark.parametrize("model", ["anthropic:no-such-model", "no-such-model"])
def test_P5_an_unknown_model_has_no_price(model):
    assert price(model, USAGE) is None
