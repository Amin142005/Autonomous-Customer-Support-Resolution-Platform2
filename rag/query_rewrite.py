"""P5-5: rewrite the customer's question into the vocabulary the knowledge base uses.

The knowledge base is written in Modern Standard Arabic plus English technical terms, while the
customer writes Egyptian colloquial ("رقمى متحولش") or a short English sentence. BM25 can only match
words that are actually there, and embeddings are weak across that gap, so the question is rewritten
before either of them sees it.

One small model call through ``app.core.llm.call_structured`` - never a provider call made here -
cached in Redis, and a no-op when the model cannot answer. With ``LLM_PROVIDER=fake`` the offline
answer is the original question, so the test suite and the offline demo keep their exact behaviour.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger("clouddesk.retrieval")

CACHE_PREFIX = "rag-rewrite:"
CACHE_TTL_SECONDS = 24 * 60 * 60
MAX_QUERY_CHARS = 500
MAX_REWRITE_CHARS = 200
# A provider that is down should not make every search wait for it twice.
MAX_FAILURES = 2

SYSTEM = (
    "You rewrite a customer's question into the words a support knowledge base uses, so a search "
    "engine can find the right article. Keep the customer's meaning and every number, name and "
    "error message. Do not answer the question. Do not add details that are not in it."
)

USER_TEMPLATE = """Rewrite this question as one short search query for a telecom support knowledge base.

- Egyptian or Gulf colloquial becomes Modern Standard Arabic.
- Use the standard term for the idea, in the language the knowledge base is written in: for example
  نقل الرقم (porting a number), إلغاء الخط (cancellation), رمز التحقق / OTP, الواي فاي / Wi-Fi,
  الباقة / plan, الفاتورة / invoice.
- Keep numbers, names, dates and error text exactly as the customer wrote them.
- One line. No quotes, no explanation.

Question: {query}

Rewritten query:"""

_failures = 0


class Rewrite(BaseModel):
    """The model's rewrite of the question."""

    query: str = Field(min_length=1, max_length=MAX_REWRITE_CHARS)


def _offline(query: str) -> Rewrite:
    """The fake provider's answer: leave the question exactly as the customer wrote it."""
    return Rewrite(query=query[:MAX_REWRITE_CHARS])


def _enabled() -> bool:
    try:
        from app.core.config import get_settings

        return bool(getattr(get_settings(), "query_rewrite_enabled", True))
    except Exception:  # noqa: BLE001 - settings are advisory here; never fail a search over them
        return True


def _clean(text: str) -> str:
    """One line, no wrapping quotes, bounded length. The model's formatting is not trusted."""
    line = " ".join(str(text or "").split())
    if len(line) > 1 and line[0] == line[-1] and line[0] in "\"'«»":
        line = line[1:-1].strip()
    return line[:MAX_REWRITE_CHARS]


def _cache():
    try:
        from app.core.redis import get_redis

        return get_redis()
    except Exception:  # noqa: BLE001 - the cache is advisory
        return None


async def _cached(cache: Any | None, key: str) -> str | None:
    if cache is None:
        return None
    try:
        value = await cache.get(key)
    except Exception:  # noqa: BLE001 - the cache is advisory
        return None
    return value.decode() if isinstance(value, bytes) else value


async def _remember(cache: Any | None, key: str, value: str) -> None:
    if cache is None:
        return
    try:
        await cache.set(key, value, ex=CACHE_TTL_SECONDS)
    except Exception:  # noqa: BLE001 - the cache is advisory
        return


async def rewrite_query(query: str, *, cache: Any | None = None) -> str:
    """The query in the knowledge base's vocabulary, or ``query`` unchanged.

    Never raises: a rewrite is an improvement, not a requirement, so every failure returns the
    customer's own words.
    """
    global _failures
    text = " ".join(str(query or "").split())
    if not text or len(text) > MAX_QUERY_CHARS:
        return query
    if _failures >= MAX_FAILURES or not _enabled():
        return query

    store = cache if cache is not None else _cache()
    key = f"{CACHE_PREFIX}{text.lower()}"
    remembered = await _cached(store, key)
    if remembered:
        return remembered

    try:
        from app.core.llm import call_structured

        result = await call_structured(
            Rewrite,
            system=SYSTEM,
            user=USER_TEMPLATE.format(query=text),
            offline=lambda: _offline(text),
            agent="query-rewrite",
        )
        rewritten = _clean(result.output.query)
    except Exception as exc:  # noqa: BLE001 - any provider problem means "search the original"
        _failures += 1
        logger.warning("query rewrite skipped (%s: %s)", type(exc).__name__, str(exc)[:160])
        return query

    _failures = 0
    if not rewritten:
        return query
    await _remember(store, key, rewritten)
    if rewritten != text:
        logger.info("query rewritten", extra={"rewrite_chars": len(rewritten)})
    return rewritten


def reset_failures() -> None:
    """Tests only: forget the provider failures counted so far."""
    global _failures
    _failures = 0
