"""EM1 (M3, #220): embeddings through `PydanticAIEmbedder`, on the local model (P7).

`local_embedder` is the small pinned sentence-transformers model (no key, no
network once cached). Its vectors have the model's dimension and are the same
on two calls; a fixed query ranks fixed texts in a pinned order by cosine
similarity; an unknown model is a clear error naming it.
"""

import math

import pytest

from ports.model import PydanticAIEmbedder
from tests.m3 import LOCAL_EMBEDDING_DIMENSION
from tests.support import stub_xfail

pytestmark = stub_xfail("#220")

TEXTS = [
    "The share of article links that readers clicked.",
    "Heavy rain is expected in the mountains tomorrow.",
    "How many visits readers made to the site each day.",
]
QUERY = "click-through rate of links"
ORDER = [0, 2, 1]  # clicks first, the weather last


def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


async def test_EM1_vectors_have_the_pinned_dimension_and_repeat(local_embedder):
    first = await local_embedder.embed(TEXTS)
    second = await local_embedder.embed(TEXTS)
    assert len(first) == len(TEXTS)
    assert all(len(v) == LOCAL_EMBEDDING_DIMENSION for v in first)
    for a, b in zip(first, second, strict=True):
        assert a == pytest.approx(b, abs=1e-6)
    assert local_embedder.model.endswith("all-MiniLM-L6-v2")


async def test_EM1_a_fixed_query_ranks_fixed_texts_in_a_pinned_order(local_embedder):
    [query] = await local_embedder.embed([QUERY])
    vectors = await local_embedder.embed(TEXTS)
    ranked = sorted(range(len(TEXTS)), key=lambda i: -cosine(query, vectors[i]))
    assert ranked == ORDER


async def test_EM1_an_unknown_model_is_a_clear_error(local_embedder):
    assert await local_embedder.embed(["warm up"])  # the stub raises here first
    with pytest.raises((ValueError, LookupError)) as raised:
        embedder = PydanticAIEmbedder("no-such-provider:no-such-model")
        await embedder.embed(["hello"])
    assert "no-such" in str(raised.value)
