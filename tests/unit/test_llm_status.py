"""The real-LLM preflight: what is configured, what is missing, and no secrets in the report."""

from app.core.config import Settings
from app.services.llm_status import llm_status


def _settings(**overrides) -> Settings:
    base = {
        "_env_file": None,
        "llm_provider": "fake",
        "llm_model": "",
        "llm_api_key": "",
        "openai_base_url": "",
    }
    base.update(overrides)
    return Settings(**base)


def test_fake_provider_is_offline_ready_and_offers_recipes():
    status = llm_status(_settings())
    assert status["provider"] == "fake"
    assert status["mode"] == "offline"
    assert status["ready"] is False
    assert status["missing"] == []
    assert {"openrouter", "groq", "google"} <= set(status["recipes"])


def test_real_provider_without_a_key_lists_the_missing_key():
    status = llm_status(_settings(llm_provider="openai", llm_model="gpt-4o-mini"))
    assert status["ready"] is False
    assert status["mode"] == "incomplete"
    assert "LLM_API_KEY" in status["missing"]
    assert status["key_present"] is False


def test_real_provider_without_a_model_lists_the_model():
    status = llm_status(_settings(llm_provider="openai", llm_api_key="sk-test-123456"))
    assert "LLM_MODEL" in status["missing"]


def test_the_report_never_contains_the_key():
    secret = "sk-test-super-secret-value"
    status = llm_status(
        _settings(llm_provider="openai", llm_model="gpt-4o-mini", llm_api_key=secret)
    )
    assert status["key_present"] is True
    assert secret not in repr(status)
