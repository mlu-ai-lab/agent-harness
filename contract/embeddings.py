"""Embeddings behind a port (P7, #220, ADR 0116).

In `contract/` so the data block (`features/`) can rank by it; the adapter,
`PydanticAIEmbedder`, is in `ports/model.py`, the one `pydantic_ai` module.
Embedding calls are I/O: they run only inside a tool's durable step (invariant 3).
"""

from collections.abc import Sequence
from typing import Protocol


class Embedder(Protocol):
    model: str

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text, in order, each of the model's dimension."""
        raise NotImplementedError
