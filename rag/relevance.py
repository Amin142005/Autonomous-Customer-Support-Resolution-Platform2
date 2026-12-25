"""Is a retrieved article about what the customer wrote?

A retrieval score cannot answer that. Ours is a reciprocal rank fusion (about 1/60) plus two small
boosts: it orders candidates, it is not a similarity, and it moves with the embedding provider. So
the question is asked twice, cheapest first:

1. word overlap with the article's title and snippet, which is free and deterministic;
2. only when that fails, one small model call over the top few passages, because the lexical test
   cannot see a paraphrase ("عايز أرقم جوالي" against an article about "نقل الرقم") and a short Arabic ticket shares one word with the right article.

An article that survives neither check is dropped. No evidence is a better answer than the wrong
evidence: the reply would otherwise be built on an article about something else (CD-3131: a question
about the plans came back with steps from the sign-in article).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from typing import Any

from pydantic import BaseModel, Field

from rag.text import tokenize

logger = logging.getLogger("clouddesk.retrieval")

#: Word overlap that makes an article "about" the customer's message. Two words, and at least a
#: third of the customer's words: one shared word is what a fake embedding surfaces on.
MIN_SHARED_TOKENS = 2
MIN_COVER_RATIO = 0.35

#: How many passages the model is asked about, and how much of each it is shown.
MAX_ASKED = 5
MAX_PASSAGE_CHARS = 400

SYSTEM = (
    "You decide which knowledge-base passages are about what the customer wrote. You are given the "
    "customer's message and numbered passages. Reply with the numbers of the passages that are on "
    "the customer's subject, or an empty list when none is. A passage about a different subject is "
    "not on it, even when it is the closest one you were given. Never invent a number."
)

USER_TEMPLATE = """Customer message:
{query}

Passages:
{passages}

Which passages are about the customer's subject? Numbers, or none."""


class Relevant(BaseModel):
    """1-based numbers of the passages that are about the customer's message."""

    indexes: list[int] = Field(default_factory=list)


def _offline(count: int) -> Relevant:
    """The fake provider's answer: keep everything, exactly as before this gate existed."""
    return Relevant(indexes=list(range(1, count + 1)))


def covers(text: str, title: str, snippet: str) -> bool:
    """True when the customer's own words are about what this article is about."""
    terms = set(tokenize(text))
    if len(terms) < MIN_SHARED_TOKENS:
        return False
    article = set(tokenize(f"{title} {snippet}"))
    shared = terms & article
    return len(shared) >= MIN_SHARED_TOKENS and len(shared) / len(terms) >= MIN_COVER_RATIO


def _get(item: Any, name: str) -> str:
    if isinstance(item, dict):
        return str(item.get(name) or "")
    return str(getattr(item, name, "") or "")


def kept_indexes(text: str, items: Sequence[Any]) -> list[int]:
    """The 1-based indexes of the passages whose words cover the customer's message."""
    return [
        index
        for index, item in enumerate(items, start=1)
        if covers(text, _get(item, "title"), _get(item, "snippet"))
    ]


def _ask(query: str, items: Sequence[Any]) -> tuple[str, str]:
    passages = "\n".join(
        f"[{index}] {_get(item, 'title')}: {' '.join(_get(item, 'snippet').split())[:MAX_PASSAGE_CHARS]}"
        for index, item in enumerate(list(items)[:MAX_ASKED], start=1)
    )
    return USER_TEMPLATE.format(query=query.strip(), passages=passages), passages


async def keep_relevant(query: str, items: Iterable[Any]) -> list[Any]:
    """The passages that are about the customer's message: word overlap, then one model call.

    A model that cannot answer keeps everything: this gate exists to drop evidence we know is
    wrong, never to make a search fail.
    """
    items = list(items)
    if not items:
        return []
    kept = kept_indexes(query, items)
    if kept:
        return [items[index - 1] for index in kept]
    if len(items) > MAX_ASKED:
        return items[:MAX_ASKED]

    from app.core.llm import call_structured

    user, _ = _ask(query, items)
    try:
        result = await call_structured(
            Relevant,
            system=SYSTEM,
            user=user,
            offline=lambda: _offline(len(items)),
            agent="relevance",
        )
        indexes = sorted({index for index in result.output.indexes if 1 <= index <= len(items)})
    except Exception:
        logger.warning("relevance check failed; keeping the retrieved passages", exc_info=True)
        return items
    return [items[index - 1] for index in indexes]
