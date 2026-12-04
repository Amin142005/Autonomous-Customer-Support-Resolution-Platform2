"""Say whether real embeddings are configured, and prove them when there is a key.

    python scripts/check_embeddings.py          # report only, never calls the provider
    python scripts/check_embeddings.py --call   # embed three sentences and compare them

Exit code 0 when the configured embeddings are usable, 1 when a real provider is configured but
incomplete or failing. The API key is never printed.

``--call`` checks the two things that matter for this project: the model returns one fixed vector
size, and it puts an Arabic question near an English question with the same meaning.
"""

import argparse
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "backend"))

from app.core.config import get_settings

ENGLISH = "My verification code is not working and I cannot log in"
ARABIC = "رمز التحقق لا يعمل ولا أستطيع تسجيل الدخول"
UNRELATED = "How do I change the billing address on my invoice"


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def _report() -> int:
    settings = get_settings()
    provider = settings.embedding_provider or "fake"
    print(f"provider : {provider}")
    print(f"model    : {settings.embedding_model or '-'}")
    if provider == "openai":
        print(f"base url : {settings.embedding_endpoint() or '(provider default)'}")
        print(f"key      : {'set' if settings.embedding_key() else 'MISSING'}")
        size = settings.embedding_output_dimensions
        print(f"size     : {size or 'model default'}")
    print(f"store    : {settings.vector_store} ({settings.qdrant_collection})")

    if provider in ("", "fake"):
        print("\nEMBEDDING_PROVIDER=fake: knowledge search uses hashed word vectors.")
        print("They find shared words, including Arabic ones, but they do not know meaning.")
        print("For real embeddings put this in .env (Google AI Studio, free tier):")
        for line in (
            "EMBEDDING_PROVIDER=openai",
            "EMBEDDING_MODEL=gemini-embedding-2",
            "EMBEDDING_API_KEY=<your AI Studio key>",
            "EMBEDDING_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/",
            "EMBEDDING_OUTPUT_DIMENSIONS=0",
        ):
            print(f"  {line}")
        print("then restart the server and run this script again with --call.")
        return 0

    print("\nconfiguration looks complete; run with --call to prove the model answers.")
    return 0


async def _call() -> int:
    from rag.embeddings import get_embeddings

    settings = get_settings()
    try:
        embeddings = get_embeddings()
    except (ValueError, RuntimeError) as exc:
        print(f"\nnot ready: {exc}")
        return 1

    if embeddings.__class__.__name__ == "FakeEmbeddings":
        print("\nEMBEDDING_PROVIDER=fake: nothing to call. Set EMBEDDING_PROVIDER=openai first.")
        return 1

    print(f"\nembedding three sentences with {settings.embedding_model} ...")
    try:
        vectors = await embeddings.aembed_documents([ENGLISH, ARABIC, UNRELATED])
        size = await embeddings.get_dimensions()
    except Exception as exc:  # noqa: BLE001 - any provider failure is the answer here
        print(f"the call failed: {type(exc).__name__}: {exc}")
        return 1

    if len({len(v) for v in vectors}) != 1:
        print("the model returned vectors of different sizes; that cannot be indexed")
        return 1
    same_meaning = _cosine(vectors[0], vectors[1])
    unrelated = max(_cosine(vectors[0], vectors[2]), _cosine(vectors[1], vectors[2]))
    print(f"  size            {size}")
    print(f"  en <-> ar       {same_meaning:.3f}   (same meaning)")
    print(f"  en/ar <-> other {unrelated:.3f}   (different topic)")
    if same_meaning <= unrelated:
        print("\nWEAK: Arabic and English did not land closer than an unrelated sentence.")
        print("The model is probably English-only; Arabic questions will retrieve badly.")
        return 1
    print("\nWORKING: fixed vector size, and Arabic lands near its English translation.")
    if settings.vector_store == "qdrant":
        print("If you just changed the model, reindex before searching:")
        print("  POST /api/v1/knowledge/reindex as admin (docs/EMBEDDINGS.md)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--call", action="store_true", help="make one real embedding call")
    args = parser.parse_args()
    code = _report()
    if args.call:
        code = max(code, asyncio.run(_call()))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
