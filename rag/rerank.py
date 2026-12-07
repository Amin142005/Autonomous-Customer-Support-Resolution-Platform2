"""P5-5: let the model pick the best of the fused candidates.

Reciprocal rank fusion is good at getting the right article somewhere into the top ten and bad at
ordering that top ten, which is the part the customer actually reads. This asks the model which
candidate answers the question and moves that one to the front, leaving the rest of the fused order
alone. It never drops a candidate: an answer of "none" changes nothing at all.

With ``LLM_PROVIDER=fake`` the offline answer is always "none", so the test suite and the offline
demo keep exactly the fused order they had before.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:  # pragma: no cover - import for type checkers only
    from rag.retriever import Evidence

logger = logging.getLogger("clouddesk.retrieval")

CANDIDATES = 10
SNIPPET_CHARS = 220
NONE = -1
# A provider that is down should not make every search wait for it twice.
MAX_FAILURES = 2

SYSTEM = (
    "You choose which knowledge base article answers a customer's question. You are given the "
    "question and numbered candidate articles. Reply with the number of the single candidate that "
    "answers it, or -1 when none of them does. Never explain and never invent a number."
)

USER_TEMPLATE = """Question: {query}

Candidates:
{candidates}

Which candidate answers the question? Reply with its number, or -1 if none does."""

_failures = 0


class Choice(BaseModel):
    """1-based number of the candidate that answers the question, or -1 for none."""

    index: int = Field(ge=NONE)


def _offline() -> Choice:
    """The fake provider's answer: keep the fused order."""
    return Choice(index=NONE)


def _enabled() -> bool:
    try:
        from app.core.config import get_settings

        return bool(getattr(get_settings(), "retrieval_rerank_enabled", True))
    except Exception:  # noqa: BLE001 - settings are advisory here; never fail a search over them
        return True


def _limit() -> int:
    try:
        from app.core.config import get_settings

        return max(1, int(getattr(get_settings(), "retrieval_rerank_candidates", CANDIDATES)))
    except Exception:  # noqa: BLE001
        return CANDIDATES


def _candidate_block(results: list[Evidence]) -> str:
    lines = []
    for position, item in enumerate(results, start=1):
        snippet = " ".join(str(item.snippet or "").split())[:SNIPPET_CHARS]
        lines.append(f"{position}. {item.title} - {snippet}")
    return "\n".join(lines)


async def rerank(
    query: str, results: list[Evidence], *, limit: int | None = None
) -> list[Evidence]:
    """Put the candidate the model picks at the front. Never drops, never raises.

    The rest keep the fused order, so a wrong pick costs one position, not the whole answer.
    """
    global _failures
    if len(results) < 2 or not _enabled() or _failures >= MAX_FAILURES:
        return results

    head = results[: limit or _limit()]
    try:
        from app.core.llm import call_structured

        result = await call_structured(
            Choice,
            system=SYSTEM,
            user=USER_TEMPLATE.format(
                query=" ".join(str(query or "").split()),
                candidates=_candidate_block(head),
            ),
            offline=_offline,
            agent="retrieval-rerank",
        )
        index = int(result.output.index)
    except Exception as exc:  # noqa: BLE001 - any provider problem keeps the fused order
        _failures += 1
        logger.warning("retrieval rerank skipped (%s: %s)", type(exc).__name__, str(exc)[:160])
        return results

    _failures = 0
    if index < 1 or index > len(head):
        return results
    picked = head[index - 1]
    reordered = [picked, *head[: index - 1], *head[index:], *results[len(head) :]]
    if index != 1:
        logger.info("retrieval reranked", extra={"picked": picked.source})
    return reordered


def reset_failures() -> None:
    """Tests only: forget the provider failures counted so far."""
    global _failures
    _failures = 0
