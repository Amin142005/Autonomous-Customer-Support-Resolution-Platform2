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


def excerpt_facts(items: list[dict]) -> list[str]:
    """One line per passage: the article title and the start of the snippet, nothing else.

    The reply must never name the article, so the title is only there to tell the model which
    subject the passage is about; the snippet is what it can actually answer from. Both the
    follow-up path (0043) and the reply path (0052) read their passages through this function, so
    a passage is trimmed the same way wherever it is used.
    """
    lines: list[str] = []
    for item in items[:MAX_EXCERPTS]:
        snippet = " ".join((item.get("snippet") or "").split())
        if not snippet:
            continue
        title = " ".join((item.get("title") or "").split())
        text = snippet[:MAX_EXCERPT_CHARS]
        lines.append(f"- {title}: {text}" if title else f"- {text}")
    return lines
