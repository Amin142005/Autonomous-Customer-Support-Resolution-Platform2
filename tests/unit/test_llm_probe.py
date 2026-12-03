"""The structured probe and the free recipes: no key, no network, nothing secret printed."""

from app.core.config import Settings
from app.services import llm_status as status_module
from app.services.llm_status import RECIPES, probe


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


def test_every_recipe_is_one_openai_client_and_three_settings():
    assert {"google", "groq", "openrouter"} == set(RECIPES)
    for name, recipe in RECIPES.items():
        assert recipe["LLM_PROVIDER"] == "openai", name
        assert recipe["OPENAI_BASE_URL"].startswith("https://"), name
        assert recipe["LLM_MODEL"], name
        assert recipe["extra"] == "uv sync --extra openai", name


async def test_probe_reports_the_offline_answer_without_a_key(monkeypatch):
    monkeypatch.setattr(status_module, "get_settings", lambda: _settings())

    result = await probe()

    assert result["ok"] is True
    assert result["answer"] == "pong"
    assert result["tokens"] > 0
    assert result["duration_ms"] >= 0


async def test_probe_never_prints_the_key(monkeypatch):
    secret = "sk-live-must-not-appear"

    async def explode(*args, **kwargs):
        raise status_module.LLMError(f"401 from the provider using {secret}")

    monkeypatch.setattr(status_module, "call_structured", explode)
    monkeypatch.setattr(status_module, "get_settings", lambda: _settings(llm_api_key=secret))

    result = await probe()

    assert result["ok"] is False
    assert secret not in result["error"]
    assert "***" in result["error"]
