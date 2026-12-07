"""The Qdrant adapter's offline surface: imports, stable point ids, size-mismatch message.

The adapter itself was exercised against a real Qdrant server by hand (see docs/QDRANT.md);
these tests keep the parts that do not need a server from regressing.
"""

import sys
import uuid

import pytest

from rag.chunking import Chunk
from rag.vector_store import (
    DEFAULT_TIMEOUT_SECONDS,
    UPSERT_BATCH_SIZE,
    QdrantVectorStore,
    size_mismatch_message,
)


def test_missing_qdrant_client_is_a_clear_error(monkeypatch):
    # A None entry in sys.modules makes the import fail the way a missing package does.
    monkeypatch.setitem(sys.modules, "qdrant_client", None)
    with pytest.raises(RuntimeError, match="qdrant-client"):
        QdrantVectorStore("http://127.0.0.1:6333")


def test_point_ids_are_stable_and_unique_per_chunk():
    first = QdrantVectorStore._point_id("kb://refund-policy#policy")
    assert first == QdrantVectorStore._point_id("kb://refund-policy#policy")
    assert first != QdrantVectorStore._point_id("kb://refund-policy#not-eligible")
    # A real UUID, so Qdrant accepts it and a reindex overwrites the same point.
    assert uuid.UUID(first).version == 5


def test_size_mismatch_message_names_both_sizes_and_the_fix():
    message = size_mismatch_message("clouddesk_knowledge", 384, 3072)
    assert "clouddesk_knowledge" in message
    assert "384" in message and "3072" in message
    assert "reindex" in message


class _FakeEmbeddings:
    """Four numbers per text: enough to shape points, cheap enough to build 300 of them."""

    async def aembed_documents(self, texts):
        return [[0.1, 0.2, 0.3, 0.4] for _ in texts]

    async def aembed_query(self, text):
        return [0.1, 0.2, 0.3, 0.4]

    async def get_dimensions(self):
        return 4


class _FakeClient:
    def __init__(self) -> None:
        self.batches: list[int] = []

    async def upsert(self, collection, points):
        self.batches.append(len(points))


def _chunk(index: int) -> Chunk:
    return Chunk(
        id=f"kb://article#{index}",
        article_id="article",
        slug="article",
        title="Article",
        category="billing",
        heading=f"Step {index}",
        content="text",
        ordinal=index,
    )


async def test_add_documents_upserts_in_slices_instead_of_one_big_request():
    store = QdrantVectorStore("http://127.0.0.1:6333", embeddings=_FakeEmbeddings())
    store._client = _FakeClient()
    store._ready = True

    total = await store.add_documents([_chunk(i) for i in range(300)])

    assert total == 300
    assert store._client.batches == [UPSERT_BATCH_SIZE, UPSERT_BATCH_SIZE, 300 - 2 * UPSERT_BATCH_SIZE]
    assert all(size <= UPSERT_BATCH_SIZE for size in store._client.batches)


async def test_no_chunks_sends_no_request():
    store = QdrantVectorStore("http://127.0.0.1:6333", embeddings=_FakeEmbeddings())
    store._client = _FakeClient()
    store._ready = True

    assert await store.add_documents([]) == 0
    assert store._client.batches == []


def test_the_read_timeout_defaults_to_something_a_cloud_region_survives():
    store = QdrantVectorStore("http://127.0.0.1:6333")
    assert store.timeout == DEFAULT_TIMEOUT_SECONDS
    assert DEFAULT_TIMEOUT_SECONDS >= 30  # httpx's 5-second default is the bug this fixes
