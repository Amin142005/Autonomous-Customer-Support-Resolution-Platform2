"""Shared pieces for the six specialists: result envelope, the one way to run a tool, and the one
way a knowledge-base passage is written into a prompt."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from app.schemas.workflow import TokenUsage, ToolCallRecord
from app.tools import ToolRegistry, ToolResult, get_registry

T = TypeVar("T")


@dataclass
class AgentResult(Generic[T]):
    """What a specialist hands back to its graph node: output plus what the tracer records."""

    output: T
    usage: TokenUsage = field(default_factory=TokenUsage)
    duration_ms: int = 0
    tool_calls: list[ToolCallRecord] = field(default_factory=list)


async def run_tool(
    registry: ToolRegistry | None,
    name: str,
    args: dict[str, Any],
    calls: list[ToolCallRecord],
    *,
    approved: bool = False,
) -> ToolResult:
    """Execute a tool through ``ToolRegistry`` (never directly) and record timing and status."""
    started = time.perf_counter()
    result = await (registry or get_registry()).execute(name, args, approved=approved)
    calls.append(
        ToolCallRecord(
            tool=name,
            ok=result.ok,
            status=result.status,
            duration_ms=int((time.perf_counter() - started) * 1000),
            error=result.error,
        )
    )
    return result


def elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


#: How many passages and how much of each go into a prompt. Enough to answer the question the
#: customer asked, short enough that the ticket is still the biggest thing in the prompt.
MAX_EXCERPTS = 3
MAX_EXCERPT_CHARS = 400

#: How many of them the *reply* reads. A reply that carries steps reads its best article whole (its
#: sections are short and the steps live in one of them); a question with no steps reads one
#: passage. This is the safety cap on the first case, not the rule.
MAX_REPLY_PASSAGES = 6


def excerpt_facts(
    items: list[dict],
    *,
    mark_best: bool = False,
    limit: int | None = None,
    same_article: bool = False,
) -> list[str]:
    """One line per passage: the article title and the start of the snippet, nothing else.

    The reply must never name the article, so the title is only there to tell the model which
    subject the passage is about; the snippet is what it can actually answer from. Both the
    follow-up path (0043) and the reply path (0052) read their passages through this function, so
    a passage is trimmed the same way wherever it is used.

    ``mark_best`` labels the first passage as the best match. Evidence arrives ranked, and the
    reply path was handed three passages with nothing saying which one answered the question, so
    the model blended them (CD-3132: a price question answered with another article's payment
    steps). The label is on the first passage only; the follow-up path leaves it off.
    ``limit`` caps how many passages this prompt reads; the reply passes ``MAX_REPLY_PASSAGES``.
    ``same_article`` keeps only the sections of the best-ranked article: a troubleshooting article
    holds its steps in a section of their own, and a fixed number of passages could drop them.
    """
    if same_article and items:
        best_article = items[0].get("article_id")
        items = [item for item in items if item.get("article_id") == best_article]
    lines: list[str] = []
    for position, item in enumerate(items[: MAX_EXCERPTS if limit is None else limit], start=1):
        snippet = " ".join((item.get("snippet") or "").split())
        if not snippet:
            continue
        title = " ".join((item.get("title") or "").split())
        text = snippet[:MAX_EXCERPT_CHARS]
        label = "(best match) " if mark_best and position == 1 else ""
        lines.append(f"- {label}{title}: {text}" if title else f"- {label}{text}")
    return lines
