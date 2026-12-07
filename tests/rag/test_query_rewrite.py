"""P5-5: the query rewrite - offline no-op, cache, and a provider that fails."""

import fakeredis
import pytest
from app.core.llm import StructuredResult
from app.schemas.workflow import TokenUsage

from rag import query_rewrite

QUESTION = "رقمى متحولش"
REWRITE = "لم يتم نقل الرقم إلى NileTel"


@pytest.fixture
def cache():
    """A cache per test: the default one is shared, and a cached rewrite would leak across tests."""
    return fakeredis.FakeAsyncRedis(decode_responses=True)


@pytest.fixture(autouse=True)
def _forget_failures():
    query_rewrite.reset_failures()
    yield
    query_rewrite.reset_failures()


def _stub(monkeypatch, answer: str | None = None, error: Exception | None = None):
    """Replace the model call: either an answer, or a provider failure."""
    calls = {"n": 0}

    async def fake(schema, *, system, user, offline, agent="agent"):
        calls["n"] += 1
        if error is not None:
            raise error
        return StructuredResult(
            output=schema(query=answer), usage=TokenUsage(calls=1), duration_ms=1
        )

    monkeypatch.setattr("app.core.llm.call_structured", fake)
    return calls


async def test_fake_provider_leaves_the_question_alone(cache):
    assert await query_rewrite.rewrite_query(QUESTION, cache=cache) == QUESTION


async def test_a_blank_question_is_never_sent_to_the_model(monkeypatch, cache):
    calls = _stub(monkeypatch, REWRITE)
    assert await query_rewrite.rewrite_query("   ", cache=cache) == "   "
    assert calls["n"] == 0


async def test_the_setting_can_switch_it_off(monkeypatch, cache):
    monkeypatch.setattr(query_rewrite, "_enabled", lambda: False)
    calls = _stub(monkeypatch, REWRITE)
    assert await query_rewrite.rewrite_query(QUESTION, cache=cache) == QUESTION
    assert calls["n"] == 0


async def test_the_rewrite_is_used_and_cached(monkeypatch, cache):
    calls = _stub(monkeypatch, REWRITE)
    assert await query_rewrite.rewrite_query(QUESTION, cache=cache) == REWRITE
    assert await query_rewrite.rewrite_query(QUESTION, cache=cache) == REWRITE
    assert calls["n"] == 1


async def test_wrapping_quotes_are_stripped(monkeypatch, cache):
    _stub(monkeypatch, '"نقل الرقم"')
    assert await query_rewrite.rewrite_query(QUESTION, cache=cache) == "نقل الرقم"


async def test_a_provider_failure_returns_the_original_question(monkeypatch, cache):
    _stub(monkeypatch, error=RuntimeError("provider down"))
    assert await query_rewrite.rewrite_query(QUESTION, cache=cache) == QUESTION


async def test_it_stops_calling_a_provider_that_keeps_failing(monkeypatch, cache):
    calls = _stub(monkeypatch, error=RuntimeError("provider down"))
    for _ in range(query_rewrite.MAX_FAILURES + 3):
        assert await query_rewrite.rewrite_query(QUESTION, cache=cache) == QUESTION
    assert calls["n"] == query_rewrite.MAX_FAILURES
