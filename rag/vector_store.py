"""P5-2: embeddings and the vector store.

``VectorStoreService`` is the only thing the rest of the code knows. ``InMemoryVectorStore`` runs
offline; ``QdrantVectorStore`` is the cloud implementation. ``VECTOR_STORE`` picks one.

The embeddings come from ``rag.embeddings``: the offline fake by default, or any OpenAI-compatible
``/embeddings`` endpoint when ``EMBEDDING_PROVIDER=openai``. The store asks for vectors through the
async methods and takes the collection size from the model, never from a hard-coded number.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from rag.chunking import Chunk
from rag.embeddings import DEFAULT_DIMENSIONS, Embeddings, FakeEmbeddings, get_embeddings

__all__ = [
    "DEFAULT_DIMENSIONS",
    "FakeEmbeddings",
    "InMemoryVectorStore",
    "QdrantVectorStore",
    "ScoredChunk",
    "VectorStoreService",
    "get_embeddings",
    "get_vector_store",
    "reset_vector_store",
    "size_mismatch_message",
]


@dataclass(frozen=True)
class ScoredChunk:
    chunk: Chunk
    score: float


class VectorStoreService(Protocol):
    """What retrieval needs from a store. Chunks go in as text; the store embeds them."""

    async def add_documents(self, chunks: Sequence[Chunk]) -> int: ...

    async def search(
        self, query: str, top_k: int = 5, category: str | None = None
    ) -> list[ScoredChunk]: ...

    async def delete(self, article_ids: Sequence[str] | None = None) -> int:
        """Remove the chunks of these articles, or recreate the whole collection when ``None``."""
        ...

    async def count(self) -> int: ...

    async def health(self) -> bool: ...

    async def list_chunks(self, category: str | None = None) -> list[Chunk]:
        """Every stored chunk. Keyword search builds its index from this."""
        ...


# A cluster in another region needs more than httpx's 5-second default, and a whole knowledge
# base must not be written in one request.
DEFAULT_TIMEOUT_SECONDS = 120
UPSERT_BATCH_SIZE = 128


def size_mismatch_message(collection: str, existing: int, wanted: int) -> str:
    """What to tell the operator when a collection was built by a different embedding model."""
    return (
        f"Qdrant collection {collection!r} holds {existing}-dimensional vectors but the embedding "
        f"model now returns {wanted}. Delete the collection (or set a new QDRANT_COLLECTION name), "
        "then reindex: POST /api/v1/knowledge/reindex"
    )


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


class InMemoryVectorStore:
    """Dict of ``chunk id -> (chunk, vector)``. Cosine similarity is a dot product on unit vectors."""

    def __init__(self, embeddings: Embeddings | None = None) -> None:
        self.embeddings: Embeddings = embeddings or FakeEmbeddings()
        self._items: dict[str, tuple[Chunk, list[float]]] = {}

    async def add_documents(self, chunks: Sequence[Chunk]) -> int:
        vectors = await self.embeddings.aembed_documents([c.text for c in chunks])
        for chunk, vector in zip(chunks, vectors, strict=True):
            self._items[chunk.id] = (chunk, vector)
        return len(chunks)

    async def search(
        self, query: str, top_k: int = 5, category: str | None = None
    ) -> list[ScoredChunk]:
        query_vector = await self.embeddings.aembed_query(query)
        scored = [
            ScoredChunk(chunk, _dot(query_vector, vector))
            for chunk, vector in self._items.values()
            if category is None or chunk.category == category
        ]
        scored = [s for s in scored if s.score > 0]
        scored.sort(key=lambda s: (-s.score, s.chunk.id))
        return scored[:top_k]

    async def delete(self, article_ids: Sequence[str] | None = None) -> int:
        if article_ids is None:
            removed = len(self._items)
            self._items.clear()
            return removed
        wanted = set(article_ids)
        doomed = [cid for cid, (chunk, _) in self._items.items() if chunk.article_id in wanted]
        for chunk_id in doomed:
            del self._items[chunk_id]
        return len(doomed)

    async def count(self) -> int:
        return len(self._items)

    async def health(self) -> bool:
        return True

    async def list_chunks(self, category: str | None = None) -> list[Chunk]:
        chunks = [chunk for chunk, _ in self._items.values()]
        if category is not None:
            chunks = [c for c in chunks if c.category == category]
        return sorted(chunks, key=lambda c: c.id)


class QdrantVectorStore:
    """Qdrant over HTTP. Needs ``qdrant-client`` (not a default dependency) and a running server.

    The collection is created with the size the embedding model actually returns, and an existing
    collection of a different size is reported instead of silently mixing two vector spaces.
    """

    def __init__(
        self,
        url: str,
        api_key: str = "",
        collection: str = "clouddesk_knowledge",
        embeddings: Embeddings | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        try:
            from qdrant_client import AsyncQdrantClient
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError("VECTOR_STORE=qdrant needs: uv add qdrant-client") from exc
        self.embeddings: Embeddings = embeddings or FakeEmbeddings()
        self.collection = collection
        self.timeout = timeout
        self._client: Any = AsyncQdrantClient(
            url=url, api_key=api_key or None, timeout=timeout
        )
        self._ready = False

    async def _ensure_collection(self) -> None:
        if self._ready:
            return
        from qdrant_client.models import Distance, VectorParams

        size = await self.embeddings.get_dimensions()
        if not await self._client.collection_exists(self.collection):
            await self._client.create_collection(
                self.collection,
                vectors_config=VectorParams(size=size, distance=Distance.COSINE),
            )
        else:
            info = await self._client.get_collection(self.collection)
            vectors = info.config.params.vectors
            existing = getattr(vectors, "size", None)
            if existing is None and isinstance(vectors, dict):  # named vectors
                existing = next(iter(vectors.values())).size
            if existing is not None and int(existing) != size:
                raise RuntimeError(size_mismatch_message(self.collection, int(existing), size))
        self._ready = True

    @staticmethod
    def _point_id(chunk_id: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, chunk_id))

    async def add_documents(self, chunks: Sequence[Chunk]) -> int:
        from qdrant_client.models import PointStruct

        await self._ensure_collection()
        vectors = await self.embeddings.aembed_documents([c.text for c in chunks])
        points = [
            PointStruct(id=self._point_id(c.id), vector=v, payload=c.to_payload())
            for c, v in zip(chunks, vectors, strict=True)
        ]
        for start in range(0, len(points), UPSERT_BATCH_SIZE):
            await self._client.upsert(
                self.collection, points=points[start : start + UPSERT_BATCH_SIZE]
            )
        return len(points)

    async def search(
        self, query: str, top_k: int = 5, category: str | None = None
    ) -> list[ScoredChunk]:
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        await self._ensure_collection()
        flt = (
            Filter(must=[FieldCondition(key="category", match=MatchValue(value=category))])
            if category
            else None
        )
        response = await self._client.query_points(
            self.collection,
            query=await self.embeddings.aembed_query(query),
            limit=top_k,
            query_filter=flt,
            with_payload=True,
        )
        return [ScoredChunk(Chunk.from_payload(p.payload), float(p.score)) for p in response.points]

    async def delete(self, article_ids: Sequence[str] | None = None) -> int:
        from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchAny

        removed = await self.count() if self._ready or article_ids is None else 0
        if article_ids is None:
            await self._client.delete_collection(self.collection)
            self._ready = False
            await self._ensure_collection()
            return removed
        await self._ensure_collection()
        selector = FilterSelector(
            filter=Filter(
                must=[FieldCondition(key="article_id", match=MatchAny(any=list(article_ids)))]
            )
        )
        await self._client.delete(self.collection, points_selector=selector)
        return 0

    async def count(self) -> int:
        await self._ensure_collection()
        return int((await self._client.count(self.collection, exact=True)).count)

    async def health(self) -> bool:
        try:
            await self._client.get_collections()
            return True
        except Exception:  # noqa: BLE001 - health must not raise
            return False

    async def list_chunks(self, category: str | None = None) -> list[Chunk]:
        await self._ensure_collection()
        chunks: list[Chunk] = []
        offset = None
        while True:
            points, offset = await self._client.scroll(
                self.collection, limit=256, offset=offset, with_payload=True
            )
            chunks.extend(Chunk.from_payload(p.payload) for p in points)
            if offset is None:
                break
        if category is not None:
            chunks = [c for c in chunks if c.category == category]
        return sorted(chunks, key=lambda c: c.id)


_stores: dict[str, VectorStoreService] = {}


def get_vector_store() -> VectorStoreService:
    """One store per process, chosen by ``VECTOR_STORE``."""
    from app.core.config import get_settings

    settings = get_settings()
    key = (
        f"memory:{settings.embedding_provider}:{settings.embedding_model}:{settings.embedding_dimensions}"
        if settings.vector_store == "memory"
        else f"qdrant:{settings.qdrant_url}:{settings.embedding_provider}:{settings.embedding_model}"
    )
    store = _stores.get(key)
    if store is None:
        embeddings = get_embeddings()
        if settings.vector_store == "memory":
            store = InMemoryVectorStore(embeddings)
        else:
            store = QdrantVectorStore(
                settings.qdrant_url,
                settings.qdrant_api_key.get_secret_value(),
                settings.qdrant_collection,
                embeddings,
                settings.qdrant_timeout_seconds,
            )
        _stores[key] = store
    return store


def reset_vector_store() -> None:
    """Forget the cached store (tests, or after a settings change)."""
    _stores.clear()
