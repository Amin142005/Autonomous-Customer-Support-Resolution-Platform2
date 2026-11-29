"""What a real-LLM setup needs, as data.

Used by ``scripts/check_llm.py`` and the demo-only ``GET /api/v1/dev/llm-check``. It never
calls the provider and never prints the API key: it reports what is configured, what is
missing, and the exact env lines for the easiest providers. ``ready`` means the workflow would
use a real model on its next run.
"""

from __future__ import annotations

import importlib.util
from typing import Any

from app.core.config import Settings, get_settings
from app.core.llm import PROVIDER_PACKAGES

FAKE_PROVIDER = "fake"

# The three ways to get a real model in front of CloudDesk. OpenRouter and Groq both speak the
# OpenAI protocol, so they need no extra provider package beyond ``openai``.
RECIPES: dict[str, dict[str, str]] = {
    "openrouter": {
        "LLM_PROVIDER": "openai",
        "OPENAI_BASE_URL": "https://openrouter.ai/api/v1",
        "LLM_MODEL": "openai/gpt-4o-mini",
        "LLM_API_KEY": "sk-or-... from openrouter.ai/keys",
        "extra": "uv sync --extra openai",
    },
    "groq": {
        "LLM_PROVIDER": "openai",
        "OPENAI_BASE_URL": "https://api.groq.com/openai/v1",
        "LLM_MODEL": "llama-3.3-70b-versatile",
        "LLM_API_KEY": "gsk_... from console.groq.com/keys",
        "extra": "uv sync --extra openai",
    },
    "google": {
        "LLM_PROVIDER": "google_genai",
        "LLM_MODEL": "gemini-2.0-flash",
        "LLM_API_KEY": "AIza... from aistudio.google.com/apikey",
        "extra": "uv sync --extra google_genai",
    },
    "anthropic": {
        "LLM_PROVIDER": "anthropic",
        "LLM_MODEL": "claude-3-5-sonnet-latest",
        "LLM_API_KEY": "sk-ant-... from console.anthropic.com",
        "extra": "uv sync --extra anthropic",
    },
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
        missing.append(f"LLM_PROVIDER={provider} is not supported (fake, {', '.join(sorted(PROVIDER_PACKAGES))})")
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
