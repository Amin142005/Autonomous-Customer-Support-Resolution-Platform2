"""Check the configured vector store, and search it the way the app does.

    python scripts/check_qdrant.py                      # is Qdrant reachable, what is in it
    python scripts/check_qdrant.py --ingest             # index the knowledge base in SAMPLE_DATA_DIR
    python scripts/check_qdrant.py --search "رمز التحقق لا يعمل"

With ``VECTOR_STORE=qdrant`` this talks to the real server at ``QDRANT_URL``. With
``VECTOR_STORE=memory`` it checks the in-process store instead (nothing to start).

``--search`` runs the full retrieval path (hybrid: semantic + keyword + rerank), which is what a
ticket goes through, so a good result here means knowledge search really works.
"""

import argparse
import asyncio
import contextlib
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "backend"))

from app.core.config import get_settings

from rag.retriever import retrieve
from rag.vector_store import get_vector_store

ROOT = _ROOT
ARABIC = "رمز التحقق لا يعمل"
ENGLISH = "my verification code is not working"


async def _collection_size(store: object) -> int | None:
    client = getattr(store, "_client", None)
    collection = getattr(store, "collection", None)
    if client is None or collection is None:
        return None
    if not await client.collection_exists(collection):
        return None
    info = await client.get_collection(collection)
    vectors = info.config.params.vectors
    size = getattr(vectors, "size", None)
    if size is None and isinstance(vectors, dict):
        size = next(iter(vectors.values())).size
    return int(size) if size is not None else None


async def _report() -> int:
    settings = get_settings()
    store = get_vector_store()
    print(f"store     : {settings.vector_store}")
    print(f"embeddings: {settings.embedding_provider} {settings.embedding_model or ''}".rstrip())

    if settings.vector_store == "qdrant":
        print(f"url       : {settings.qdrant_url or '(QDRANT_URL is empty)'}")
        print(f"collection: {settings.qdrant_collection}")
        healthy = await store.health()
        print(f"reachable : {'yes' if healthy else 'NO'}")
        if not healthy:
            print("\nStart Qdrant first (see docs/QDRANT.md), then run this again.")
            return 1
        client = getattr(store, "_client", None)
        # The version line is nice to have; an older server may not answer it.
        with contextlib.suppress(Exception):
            info = await client.info()
            print(f"version   : {getattr(info, 'version', '?')}")

    size = await _collection_size(store)
    count = await store.count()
    print(f"size      : {size if size is not None else 'not created yet'}")
    print(f"chunks    : {count}")
    if count == 0:
        print("\nThe collection is empty. Index the knowledge base:")
        print("  python scripts/check_qdrant.py --ingest")
    return 0


async def _ingest() -> int:
    from app.services.seed_service import load_article_files

    from rag.ingest import ingest_articles

    configured = Path(get_settings().sample_data_dir)
    data_dir = configured if configured.is_absolute() else ROOT / configured
    articles = load_article_files(data_dir)
    result = await ingest_articles(articles, recreate=True)
    print(f"indexed   : {result.chunks} chunks from {result.articles} articles ({data_dir.name})")
    return 0


async def _search(queries: list[str]) -> int:
    failed = 0
    for query in queries:
        evidence = await retrieve(query, mode="hybrid", top_k=3, use_cache=False)
        print(f"\nquery: {query}")
        if not evidence:
            print("  no results")
            failed += 1
            continue
        for item in evidence:
            print(f"  {item.score:.3f}  {item.title}  ({item.source})")
    return 1 if failed else 0


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ingest", action="store_true", help="index sample_data knowledge articles"
    )
    parser.add_argument(
        "--search",
        action="append",
        default=[],
        metavar="QUERY",
        help="run one hybrid retrieval (repeatable)",
    )
    args = parser.parse_args()

    code = await _report()
    if args.ingest:
        code = max(code, await _ingest())
    queries = args.search or ([ENGLISH, ARABIC] if args.ingest else [])
    if queries:
        code = max(code, await _search(queries))
    return code


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
