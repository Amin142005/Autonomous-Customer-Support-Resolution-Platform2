"""LLM access (F14). Every model call in the project goes through ``call_structured``.

``LLM_PROVIDER=fake`` (the default) runs offline: the caller supplies an ``offline`` function that
builds the answer deterministically, and the call still returns validated output, token counts and
timing, so the workflow behaves the same with or without an API key. Real providers go through
LangChain's ``init_chat_model`` with structured output.

``core`` must not import ``agents/``, so this module knows nothing about specialists.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

from pydantic import BaseModel, ValidationError

from app.core.config import get_settings
from app.schemas.workflow import TokenUsage

logger = logging.getLogger("clouddesk.llm")

T = TypeVar("T", bound=BaseModel)

MAX_ATTEMPTS = 2
FAKE_PROVIDER = "fake"


class LLMError(RuntimeError):
    """The model could not produce valid structured output."""


@dataclass(frozen=True)
class StructuredResult(Generic[T]):
    output: T
    usage: TokenUsage
    duration_ms: int


def estimate_tokens(text: str) -> int:
    """Rough token estimate (about four characters each). Telemetry only."""
    return max(1, len(text) // 4)


def is_fake_provider() -> bool:
    return get_settings().llm_provider == FAKE_PROVIDER


# provider name -> pip package that LangChain needs for it (installed with ``uv sync --extra <name>``)
PROVIDER_PACKAGES = {
    "openai": "langchain-openai",
    "anthropic": "langchain-anthropic",
    "google_genai": "langchain-google-genai",
}
LLM_TIMEOUT_SECONDS = 60
LLM_TEMPERATURE = 0


def get_llm():
    """A LangChain chat model for the configured real provider. Never called for ``fake``."""
    settings = get_settings()
    provider = settings.llm_provider
    if provider == FAKE_PROVIDER:
        raise LLMError("the fake provider has no chat model; use call_structured with offline=")
    if provider not in PROVIDER_PACKAGES:
        raise LLMError(
            f"LLM_PROVIDER={provider!r} is not supported; use 'fake' or one of "
            f"{', '.join(sorted(PROVIDER_PACKAGES))}"
        )
    if not settings.llm_model:
        raise LLMError("LLM_MODEL must be set for a real provider")
    key = settings.llm_api_key.get_secret_value()
    if not key:
        raise LLMError("LLM_API_KEY must be set for a real provider")
    from langchain.chat_models import init_chat_model

    options: dict[str, object] = {}
    model = settings.llm_model.strip()
    if model.startswith("models/"):
        # Google's native model listing returns ids as "models/<id>"; the API wants "<id>".
        model = model.split("/", 1)[1]
    base_url = settings.openai_base_url.strip()
    if provider == "openai":
        if base_url:
            options["base_url"] = base_url  # any OpenAI-compatible endpoint (OpenRouter, Groq, ...)
        # Chat completions is the path every compatible endpoint implements. Newer langchain
        # versions may otherwise pick the Responses API (/responses), which most of them 404.
        options["use_responses_api"] = False
    try:
        return init_chat_model(
            model,
            model_provider=provider,
            api_key=key,
            temperature=LLM_TEMPERATURE,
            timeout=LLM_TIMEOUT_SECONDS,
            max_retries=2,
            **options,
        )
    except ImportError as exc:
        raise LLMError(
            f"missing package for {provider}: run `uv sync --extra {provider}` "
            f"({PROVIDER_PACKAGES[provider]})"
        ) from exc


# Structured output methods, tried in order. Compatibility endpoints often reject json_schema
# while accepting tool calling, and the other way round.
STRUCTURED_METHODS = ("json_schema", "function_calling", "json_mode")


def provider_error_detail(exc: Exception) -> str:
    """The provider's own words: class, HTTP status and message. Never the request or the key."""
    status = getattr(exc, "status_code", None)
    response = getattr(exc, "response", None)
    if status is None and response is not None:
        status = getattr(response, "status_code", None)

    message = ""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "")
        elif error is not None:
            message = str(error)
        elif body.get("message"):
            message = str(body["message"])
    elif isinstance(body, str):
        message = body
    if not message and response is not None:
        message = getattr(response, "text", "") or ""
    if not message:
        message = str(exc)
    message = " ".join(str(message).split())[:300]

    head = type(exc).__name__ + (f" HTTP {status}" if status is not None else "")
    return f"{head}: {message}" if message else head


def _real_usage(raw: object, fallback_in: int, fallback_out: int) -> TokenUsage:
    """Token counts the provider reported (``usage_metadata``), else the rough estimate."""
    meta = getattr(raw, "usage_metadata", None) or {}
    input_tokens = int(meta.get("input_tokens") or fallback_in)
    output_tokens = int(meta.get("output_tokens") or fallback_out)
    return _usage(input_tokens, output_tokens)


async def call_structured(
    schema: type[T],
    *,
    system: str,
    user: str,
    offline: Callable[[], T],
    agent: str = "agent",
) -> StructuredResult[T]:
    """Ask the model for ``schema``. Retries once on invalid output, then raises ``LLMError``.

    ``offline`` is the deterministic answer used by the fake provider. Raw prompts are never
    logged or returned; only sizes are.
    """
    started = time.perf_counter()
    input_tokens = estimate_tokens(system) + estimate_tokens(user)

    if is_fake_provider():
        output = schema.model_validate(offline().model_dump())
        output_tokens = estimate_tokens(output.model_dump_json())
        return StructuredResult(
            output=output,
            usage=_usage(input_tokens, output_tokens),
            duration_ms=_ms(started),
        )

    last_error: Exception | None = None
    invalid_attempts = 0
    method_index = 0
    while True:
        method = STRUCTURED_METHODS[method_index]
        try:
            runnable = get_llm().with_structured_output(schema, include_raw=True, method=method)
            result = await runnable.ainvoke(
                [("system", system), ("human", user)],
            )
            parsed = result.get("parsed")
            if parsed is None:
                raise ValueError(str(result.get("parsing_error") or "no parsed output"))
            output = parsed if isinstance(parsed, schema) else schema.model_validate(parsed)
            return StructuredResult(
                output=output,
                usage=_real_usage(
                    result.get("raw"), input_tokens, estimate_tokens(output.model_dump_json())
                ),
                duration_ms=_ms(started),
            )
        except (ValidationError, ValueError) as exc:
            last_error = exc
            invalid_attempts += 1
            logger.warning(
                "structured output invalid (%s, method %s, attempt %d)",
                agent,
                method,
                invalid_attempts,
            )
            if invalid_attempts >= MAX_ATTEMPTS:
                raise LLMError(
                    f"{agent}: no valid structured output after {MAX_ATTEMPTS} attempts"
                ) from last_error
        except LLMError:
            raise
        except Exception as exc:
            detail = provider_error_detail(exc)
            if method_index + 1 < len(STRUCTURED_METHODS):
                method_index += 1
                logger.warning(
                    "structured call failed (%s, method %s); retrying with %s",
                    detail,
                    method,
                    STRUCTURED_METHODS[method_index],
                )
                continue
            raise LLMError(f"{agent}: {detail}") from exc


def _usage(input_tokens: int, output_tokens: int) -> TokenUsage:
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
        cost_usd=0.0,  # estimates only; pricing is not tracked in v1
        calls=1,
    )


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
