"""The Qdrant adapter's offline surface: imports, stable point ids, size-mismatch message.

The adapter itself was exercised against a real Qdrant server by hand (see docs/QDRANT.md);
these tests keep the parts that do not need a server from regressing.
"""

import sys
import uuid

import pytest

from rag.vector_store import QdrantVectorStore, size_mismatch_message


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
