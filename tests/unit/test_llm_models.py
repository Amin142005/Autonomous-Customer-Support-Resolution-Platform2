"""The model listing helper: a "model not found" should cost seconds, not a guess.

Model ids on free tiers move. ``scripts/check_llm.py --models`` asks the endpoint what the key can
actually use, and these helpers turn that listing into an answer instead of a wall of ids.
"""

import pytest
from app.services.llm_status import RECIPES, model_hint, model_ids


def test_model_ids_sorts_and_ignores_junk():
    listing = {"data": [{"id": "b-model"}, {"id": ""}, {"nope": 1}, "junk", {"id": "a-model"}]}
    assert model_ids(listing) == ["a-model", "b-model"]
    assert model_ids({}) == []
    assert model_ids({"data": None}) == []


def test_model_hint_is_empty_when_the_model_exists():
    assert model_hint(["gemini-4-hydrogen"], "gemini-4-hydrogen") == ""


def test_model_hint_points_at_a_close_id():
    ids = ["gemini-4-hydrogen", "gemini-4-carbon", "gemini-embedding-2", "text-embedding-3-small"]
    hint = model_hint(ids, "gemini-3.8-flash")
    assert "gemini-4-hydrogen" in hint


def test_model_hint_admits_when_nothing_is_close():
    assert "no similar id" in model_hint(["gemini-4-hydrogen"], "zzz-qqq")


def test_the_google_recipe_uses_the_openai_compatible_endpoint():
    google = RECIPES["google"]
    assert google["OPENAI_BASE_URL"] == "https://generativelanguage.googleapis.com/v1beta/openai/"
    assert google["LLM_MODEL"].startswith("gemini-")


def test_the_model_id_loses_google_models_prefix(monkeypatch):
    pytest.importorskip("langchain_openai")
    from app.core.config import get_settings
    from app.core.llm import get_llm

    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_API_KEY", "test-key-not-real")
    monkeypatch.setenv("LLM_MODEL", "models/gemini-4-hydrogen")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1")
    get_settings.cache_clear()
    try:
        llm = get_llm()
    finally:
        get_settings.cache_clear()
    # Google's native listing prefixes ids with "models/"; the API wants the bare id.
    assert llm.model_name == "gemini-4-hydrogen"
    # Chat completions only: most compatible endpoints 404 on /responses.
    assert llm.use_responses_api is False
