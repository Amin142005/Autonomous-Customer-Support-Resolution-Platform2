"""Call the configured real LLM once per schema and print what came back.

Usage (after setting LLM_PROVIDER, LLM_MODEL, LLM_API_KEY in .env):
    uv sync --extra openai        # or --extra anthropic
    PYTHONPATH=backend:. uv run python scripts/llm_smoke.py
"""

from __future__ import annotations

import asyncio
import sys

from app.core import llm
from app.schemas.common import Category
from app.schemas.workflow import Classification


async def main() -> int:
    if llm.is_fake_provider():
        print("LLM_PROVIDER is 'fake'. Set LLM_PROVIDER, LLM_MODEL and LLM_API_KEY first.")
        return 2
    try:
        result = await llm.call_structured(
            Classification,
            system="Classify the support ticket into one category and summarise it in one line.",
            user="I was charged twice for my Pro plan this month and want a refund.",
            offline=lambda: Classification(category=Category.OTHER, summary="n/a"),
            agent="smoke",
        )
    except llm.LLMError as exc:
        print(f"FAILED: {exc}")
        return 1
    print("category:", result.output.category.value)
    print("summary:", result.output.summary)
    print("usage:", result.usage.model_dump())
    print(f"took {result.duration_ms} ms")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
