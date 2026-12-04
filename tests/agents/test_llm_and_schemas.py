"""P9-1: workflow schemas and the fake-capable ``call_structured``."""

import pytest
from app.core import llm
from app.schemas.common import Category
from app.schemas.workflow import Classification, Diagnosis, TokenUsage, merge_usage
from pydantic import ValidationError


async def test_fake_provider_returns_validated_output_with_zero_cost():
    result = await llm.call_structured(
        Classification,
        system="sys",
        user="user text " * 20,
        offline=lambda: Classification(category=Category.BILLING, summary="s"),
    )
    assert result.output.category is Category.BILLING
    assert result.usage.calls == 1
    assert result.usage.cost_usd == 0.0
    assert result.usage.total_tokens == result.usage.input_tokens + result.usage.output_tokens > 0
    assert result.duration_ms >= 0


async def test_real_provider_without_a_model_is_a_typed_error(monkeypatch):
    class FakeSettings:
        llm_provider = "openai"
        llm_model = ""

    monkeypatch.setattr(llm, "get_settings", lambda: FakeSettings())
    with pytest.raises(llm.LLMError):
        await llm.call_structured(
            Classification,
            system="s",
            user="u",
            offline=lambda: Classification(category=Category.OTHER, summary="x"),
        )


def test_category_must_be_one_of_the_ten():
    with pytest.raises(ValidationError):
        Classification(category="made_up", summary="x")


def test_diagnosis_needs_causes_and_steps_and_numbers_them():
    with pytest.raises(ValidationError):
        Diagnosis(probable_causes=[], steps=[])
    d = Diagnosis(probable_causes=["a"], steps=["one", "two"])
    assert d.numbered() == ["1. one", "2. two"]


def test_usage_merge_sums():
    a = TokenUsage(input_tokens=1, output_tokens=2, total_tokens=3, calls=1).model_dump()
    merged = merge_usage(a, a)
    assert merged["total_tokens"] == 6 and merged["calls"] == 2
    assert merge_usage(None, None)["calls"] == 0


class _Settings:
    llm_provider = "openai"
    llm_model = "m"

    class llm_api_key:
        @staticmethod
        def get_secret_value():
            return "k"


class _FakeRunnable:
    def __init__(self, result):
        self.result = result

    async def ainvoke(self, _messages):
        return self.result


class _FakeModel:
    def __init__(self, result):
        self.result = result
        self.methods: list[str] = []

    def with_structured_output(self, _schema, include_raw=False, method="json_schema"):
        assert include_raw
        self.methods.append(method)
        return _FakeRunnable(self.result)


class _Raw:
    usage_metadata = {"input_tokens": 11, "output_tokens": 7}  # noqa: RUF012


async def test_real_provider_path_uses_reported_usage(monkeypatch):
    parsed = Classification(category=Category.BILLING, summary="s")
    monkeypatch.setattr(llm, "get_settings", lambda: _Settings())
    monkeypatch.setattr(
        llm, "get_llm", lambda: _FakeModel({"parsed": parsed, "raw": _Raw(), "parsing_error": None})
    )
    result = await llm.call_structured(
        Classification, system="s", user="u", offline=lambda: parsed
    )
    assert result.output.category is Category.BILLING
    assert (result.usage.input_tokens, result.usage.output_tokens) == (11, 7)


async def test_real_provider_unparseable_output_retries_then_raises(monkeypatch):
    monkeypatch.setattr(llm, "get_settings", lambda: _Settings())
    monkeypatch.setattr(
        llm, "get_llm", lambda: _FakeModel({"parsed": None, "raw": _Raw(), "parsing_error": "bad"})
    )
    with pytest.raises(llm.LLMError):
        await llm.call_structured(
            Classification,
            system="s",
            user="u",
            offline=lambda: Classification(category=Category.OTHER, summary="x"),
        )


def test_get_llm_rejects_unknown_provider_and_missing_key(monkeypatch):
    class S(_Settings):
        llm_provider = "bogus"

    monkeypatch.setattr(llm, "get_settings", lambda: S())
    with pytest.raises(llm.LLMError, match="not supported"):
        llm.get_llm()

    class NoKey(_Settings):
        class llm_api_key:
            @staticmethod
            def get_secret_value():
                return ""

    monkeypatch.setattr(llm, "get_settings", lambda: NoKey())
    with pytest.raises(llm.LLMError, match="LLM_API_KEY"):
        llm.get_llm()


def _capture_init(monkeypatch, base_url, provider="openai"):
    """Run ``get_llm`` with a stand-in for LangChain and return the keyword arguments it got."""
    from langchain import chat_models

    seen = {}

    class S(_Settings):
        llm_provider = provider
        openai_base_url = base_url

    monkeypatch.setattr(llm, "get_settings", lambda: S())
    monkeypatch.setattr(chat_models, "init_chat_model", lambda *a, **kw: seen.update(kw) or object())
    llm.get_llm()
    return seen


def test_openai_base_url_is_passed_when_set(monkeypatch):
    seen = _capture_init(monkeypatch, " https://openrouter.ai/api/v1 ")
    assert seen["base_url"] == "https://openrouter.ai/api/v1"
    assert seen["model_provider"] == "openai" and seen["api_key"] == "k"


def test_openai_base_url_empty_means_provider_default(monkeypatch):
    assert "base_url" not in _capture_init(monkeypatch, "")


def test_base_url_is_ignored_for_other_providers(monkeypatch):
    assert "base_url" not in _capture_init(monkeypatch, "https://example.test/v1", provider="anthropic")
