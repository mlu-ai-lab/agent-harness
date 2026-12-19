"""The wheel's core path runs without optional adapters or the shared test kit."""

import pytest

from examples.counter.demo import run


@pytest.mark.asyncio
async def test_counter_uses_agent_files_tools_and_sqlite(tmp_path):
    answer, steps = await run(None, "plain", tmp_path)
    assert answer == "Counter said: [LLM counter] 4 words"
    assert "agent:0.0/tool:0.0" in steps
    assert (tmp_path / "harness.sqlite").is_file()


@pytest.mark.asyncio
async def test_hosted_embeddings_name_the_models_extra(monkeypatch):
    from contract.extras import MissingExtra
    from ports.model import PydanticAIEmbedder

    embedder = PydanticAIEmbedder("openai:text-embedding-3-small")

    async def missing_provider(*args, **kwargs):
        raise ImportError("OpenAI SDK is missing")

    monkeypatch.setattr(embedder._embedder, "embed_documents", missing_provider)
    with pytest.raises(MissingExtra, match=r"agent-harness\[models\]"):
        await embedder.embed(["text"])
