from ports.model import PydanticAIEmbedder


async def test_empty_embedding_batch_does_not_initialize_a_provider():
    embedder = PydanticAIEmbedder("no-such-provider:no-such-model")
    assert await embedder.embed([]) == []
