"""P5-5: the model rerank - offline no-op, reorder, and nonsense answers."""

import pytest
from app.core.llm import StructuredResult
from app.schemas.workflow import TokenUsage

from rag import rerank as rerank_module
from rag.retriever import Evidence


def _evidence(source: str) -> Evidence:
    return Evidence(
        id=f"{source}:0",
        title=f"Title {source}",
        source=f"kb://{source}#arabic",
        snippet="snippet",
        score=0.03,
        url=f"/knowledge/{source}",
        article_id=source,
    )


def _candidates() -> list[Evidence]:
    return [_evidence(slug) for slug in ("a", "b", "c", "d")]


@pytest.fixture(autouse=True)
def _forget_failures():
    rerank_module.reset_failures()
    yield
    rerank_module.reset_failures()


def _stub(monkeypatch, index: int | None = None, error: Exception | None = None):
    calls = {"n": 0}

    async def fake(schema, *, system, user, offline, agent="agent"):
        calls["n"] += 1
        if error is not None:
            raise error
        return StructuredResult(
            output=schema(index=index), usage=TokenUsage(calls=1), duration_ms=1
        )

    monkeypatch.setattr("app.core.llm.call_structured", fake)
    return calls


async def test_fake_provider_keeps_the_fused_order():
    candidates = _candidates()
    assert await rerank_module.rerank("q", candidates) == candidates


async def test_the_chosen_candidate_moves_to_the_front_and_nothing_is_dropped(monkeypatch):
    _stub(monkeypatch, index=3)
    result = await rerank_module.rerank("q", _candidates())
    assert [item.article_id for item in result] == ["c", "a", "b", "d"]


async def test_none_keeps_the_fused_order(monkeypatch):
    _stub(monkeypatch, index=-1)
    candidates = _candidates()
    assert await rerank_module.rerank("q", candidates) == candidates


async def test_an_out_of_range_number_is_ignored(monkeypatch):
    _stub(monkeypatch, index=9)
    candidates = _candidates()
    assert await rerank_module.rerank("q", candidates) == candidates


async def test_a_provider_failure_keeps_the_fused_order(monkeypatch):
    _stub(monkeypatch, error=RuntimeError("provider down"))
    candidates = _candidates()
    assert await rerank_module.rerank("q", candidates) == candidates


async def test_one_result_is_not_worth_a_model_call(monkeypatch):
    calls = _stub(monkeypatch, index=1)
    candidates = [_evidence("a")]
    assert await rerank_module.rerank("q", candidates) == candidates
    assert calls["n"] == 0


async def test_it_stops_calling_a_provider_that_keeps_failing(monkeypatch):
    calls = _stub(monkeypatch, error=RuntimeError("provider down"))
    for _ in range(rerank_module.MAX_FAILURES + 3):
        await rerank_module.rerank("q", _candidates())
    assert calls["n"] == rerank_module.MAX_FAILURES
