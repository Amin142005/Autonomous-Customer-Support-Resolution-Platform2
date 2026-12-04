"""What a real-LLM setup needs, as data.

Used by ``scripts/check_llm.py`` and the demo-only ``GET /api/v1/dev/llm-check``. It never
calls the provider and never prints the API key: it reports what is configured, what is
missing, and the exact env lines for the easiest providers. ``ready`` means the workflow would
use a real model on its next run.
"""

from __future__ import annotations

import importlib.util
import re
from typing import Any

from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.core.llm import PROVIDER_PACKAGES, LLMError, call_structured

FAKE_PROVIDER = "fake"

# The three ways to get a real model in front of CloudDesk. All of them speak the OpenAI
# protocol, so one client package (``openai``) covers every recipe. Model ids drift: when a
# call says "model not found", copy the current id from the provider's own model list.
RECIPES: dict[str, dict[str, str]] = {
    "google": {
        "LLM_PROVIDER": "openai",
        "OPENAI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "LLM_MODEL": "gemini-4-hydrogen",
        "LLM_API_KEY": "AIza... from aistudio.google.com/apikey",
        "extra": "uv sync --extra openai",
    },
    "groq": {
        "LLM_PROVIDER": "openai",
        "OPENAI_BASE_URL": "https://api.groq.com/openai/v1",
        "LLM_MODEL": "openai/gpt-oss-20b",
        "LLM_API_KEY": "gsk_... from console.groq.com/keys",
        "extra": "uv sync --extra openai",
    },
    "openrouter": {
        "LLM_PROVIDER": "openai",
        "OPENAI_BASE_URL": "https://openrouter.ai/api/v1",
        "LLM_MODEL": "google/gemma-4-31b-it:free",
        "LLM_API_KEY": "sk-or-... from openrouter.ai/keys",
        "extra": "uv sync --extra openai",
    },
}


def model_ids(listing: Any) -> list[str]:
    """The ids from an OpenAI-style ``GET /models`` body, sorted, ignoring malformed rows."""
    data = listing.get("data") if isinstance(listing, dict) else None
    ids = []
    for row in data or []:
        value = row.get("id") if isinstance(row, dict) else None
        if isinstance(value, str) and value:
            ids.append(value)
    return sorted(ids)


def model_hint(ids: list[str], wanted: str) -> str:
    """What to try instead when ``wanted`` is not one of ``ids``. Empty when it is available."""
    if not wanted or wanted in ids:
        return ""
    words = {part for part in re.split(r"[-/.:]", wanted) if len(part) > 2}
    ranked = sorted(
        ((len(words & set(re.split(r"[-/.:]", model))), model) for model in ids),
        key=lambda pair: (-pair[0], pair[1]),
    )
    close = [model for score, model in ranked if score > 0][:5]
    if close:
        return "closest available: " + ", ".join(close)
    return "no similar id here; pick one from the list above"


class ProbeReply(BaseModel):
    """The smallest structured answer. It proves schema output, not conversation quality."""

    answer: str = Field(description="the single word pong")


def _scrub(text: str, settings: Settings) -> str:
    """Never let the key travel into a message, a log line or a screenshot."""
    key = settings.llm_api_key.get_secret_value()
    return text.replace(key, "***") if key else text


async def probe(settings: Settings | None = None) -> dict[str, Any]:
    """One real call that proves the key, the endpoint and structured output together.

    The workflow only ever asks for structured output, so a plain text reply is not proof: a
    provider can answer text and still reject the schema. This asks for the same shape the
    agents ask for, once, and reports the answer, the tokens and the latency.
    """
    current = settings if settings is not None else get_settings()
    try:
        result = await call_structured(
            ProbeReply,
            system="You are a health check for a support platform.",
            user="Reply with answer='pong' and nothing else.",
            offline=lambda: ProbeReply(answer="pong"),
            agent="check_llm",
        )
    except LLMError as exc:
        return {"ok": False, "error": _scrub(str(exc), current)}
    except Exception as exc:  # noqa: BLE001 - the command prints a reason, never a traceback
        return {"ok": False, "error": _scrub(f"{type(exc).__name__}: {exc}", current)}
    return {
        "ok": True,
        "answer": result.output.answer,
        "tokens": result.usage.total_tokens,
        "duration_ms": result.duration_ms,
    }


def _installed(package: str) -> bool:
    return importlib.util.find_spec(package.replace("-", "_")) is not None


def llm_status(settings: Settings | None = None) -> dict[str, Any]:
    """A JSON-safe report: provider, model, readiness, what is missing, and the recipes."""
    current = settings if settings is not None else get_settings()
    provider = current.llm_provider
    base = {
        "provider": provider,
        "model": current.llm_model or None,
        "openai_base_url": current.openai_base_url or None,
        "embeddings": current.embedding_provider,
        "recipes": RECIPES,
    }
    if provider == FAKE_PROVIDER:
        return {
            **base,
            "ready": False,
            "mode": "offline",
            "missing": [],
            "note": (
                "The fake provider answers every workflow deterministically, so the app runs "
                "with no key. Replies are templates, not model output. Set a real provider "
                "below when the key arrives."
            ),
        }

    missing: list[str] = []
    if provider not in PROVIDER_PACKAGES:
        missing.append(
            f"LLM_PROVIDER={provider} is not supported (fake, {', '.join(sorted(PROVIDER_PACKAGES))})"
        )
    if not current.llm_model:
        missing.append("LLM_MODEL")
    if not current.llm_api_key.get_secret_value():
        missing.append("LLM_API_KEY")
    package = PROVIDER_PACKAGES.get(provider)
    package_ok = _installed(package) if package else False
    if package and not package_ok:
        missing.append(f"package {package} (run: uv sync --extra {provider})")
    return {
        **base,
        "ready": not missing,
        "mode": "real" if not missing else "incomplete",
        "key_present": bool(current.llm_api_key.get_secret_value()),
        "package_installed": package_ok,
        "missing": missing,
        "note": (
            "Ready: the workflow will call the real model on the next run."
            if not missing
            else "Set the missing values in .env, then restart the backend."
        ),
    }
