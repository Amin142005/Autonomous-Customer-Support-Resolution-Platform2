"""P5-3: modes, RRF, rerank, filters, one-hit-per-article, cache."""

import fakeredis
import pytest

from rag.chunking import Chunk
from rag.retriever import (
    BM25,
    CACHE_PREFIX,
    MIN_RESULTS,
    _prefer_arabic_overlap,
    cache_key,
    heuristic_rerank,
    invalidate_cache,
    reciprocal_rank_fusion,
    retrieve,
)

MFA_QUERY = "Locked out after too many MFA attempts wrong code old authenticator"


async def _slugs(store, query, **kwargs):
    kwargs.setdefault("use_cache", False)
    return [
        e.source.split("#")[0].removeprefix("kb://")
        for e in await retrieve(query, store=store, **kwargs)
    ]


@pytest.mark.parametrize("mode", ["hybrid", "semantic", "keyword"])
async def test_every_mode_finds_the_mfa_article(store, mode):
    assert "mfa-recovery" in (await _slugs(store, MFA_QUERY, mode=mode, top_k=3))


async def test_unknown_mode_and_bad_top_k_are_rejected(store):
    with pytest.raises(ValueError):
        await retrieve("x", mode="vibes", store=store, use_cache=False)
    with pytest.raises(ValueError):
        await retrieve("x", top_k=0, store=store, use_cache=False)


async def test_blank_query_returns_nothing(store):
    assert await retrieve("   ", store=store, use_cache=False) == []


async def test_one_hit_per_article_and_evidence_shape(store):
    results = await retrieve(
        "refund seats billing proration", top_k=10, store=store, use_cache=False
    )
    article_ids = [e.article_id for e in results]
    assert len(article_ids) == len(set(article_ids))
    first = results[0]
    assert first.source.startswith("kb://") and "#" in first.source
    assert first.url == f"/knowledge/{first.article_id}"
    assert first.snippet and isinstance(first.score, float)
    assert [e.score for e in results] == sorted((e.score for e in results), reverse=True)


async def test_category_filter_is_hard(store):
    results = await retrieve("refund", top_k=10, category="billing", store=store, use_cache=False)
    assert results
    chunks = {c.id: c for c in await store.list_chunks()}
    assert {chunks[e.id].category for e in results} == {"billing"}


def test_rrf_rewards_agreement_between_lists():
    fused = reciprocal_rank_fusion([["a", "b", "c"], ["b", "a", "d"]], k=60)
    assert fused["a"] == pytest.approx(1 / 61 + 1 / 62)
    assert fused["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert fused["a"] > fused["c"] and fused["d"] < fused["a"]
    assert reciprocal_rank_fusion([]) == {}


def test_rerank_boosts_category_and_title_overlap():
    def chunk(cid, title, category):
        return Chunk(cid, "art-" + cid, cid, title, category, "h", "body", 0)

    chunks = {"x": chunk("x", "Refund policy", "billing"), "y": chunk("y", "Dark mode", "other")}
    scores = {"x": 0.016, "y": 0.0165}
    plain = heuristic_rerank("refund please", scores, chunks)
    hinted = heuristic_rerank("refund please", scores, chunks, category_hint="billing")
    assert plain["x"] > plain["y"]  # title overlap alone flips the order
    assert hinted["x"] > plain["x"]


def test_bm25_prefers_the_chunk_with_the_rare_term():
    def chunk(cid, text):
        return Chunk(cid, cid, cid, "T", "other", "H", text, 0)

    bm25 = BM25(
        [chunk("a", "invoice seat proration"), chunk("b", "dark mode theme"), chunk("c", "seat")]
    )
    top = bm25.search("proration seat", 3)
    assert top[0][0].id == "a"
    assert bm25.search("zzzz", 3) == []


async def test_results_are_cached_then_served_without_searching(store):
    cache = fakeredis.FakeAsyncRedis(decode_responses=True)

    class Spy:
        calls = 0

        async def search(self, *a, **k):
            Spy.calls += 1
            return await store.search(*a, **k)

        async def list_chunks(self, *a, **k):
            return await store.list_chunks(*a, **k)

    first = await retrieve(MFA_QUERY, store=Spy(), cache=cache, top_k=3)
    assert Spy.calls == 1
    assert await cache.ttl(cache_key("hybrid", None, 3, MFA_QUERY)) in range(1, 301)
    second = await retrieve(MFA_QUERY, store=Spy(), cache=cache, top_k=3)
    assert Spy.calls == 1 and second == first

    assert await invalidate_cache(cache) == 1
    assert not [k async for k in cache.scan_iter(match=f"{CACHE_PREFIX}*")]


async def test_broken_cache_falls_back_to_live_search(store):
    class Broken:
        async def get(self, *_):
            raise ConnectionError("redis down")

        set = get

    assert await retrieve(MFA_QUERY, store=store, cache=Broken(), top_k=3)


async def test_llm_rerank_hook_can_reorder(store):
    async def reverse(_query, results):
        return list(reversed(results))

    plain = await retrieve(MFA_QUERY, store=store, top_k=3, use_cache=False)
    flipped = await retrieve(MFA_QUERY, store=store, top_k=3, use_cache=False, reranker=reverse)
    assert flipped[0].article_id != plain[0].article_id


def _chunk(cid: str, text: str) -> Chunk:
    return Chunk(cid, cid, cid, "T", "other", "H", text, 0)


def test_the_arabic_filter_prefers_overlap_and_pads_back_to_a_usable_list():
    """One shared word must not leave a single-article answer: that hides the miss."""
    chunks = {
        "a": _chunk("a", "إلغاء الخط بعد التحقق من الهوية"),
        "b": _chunk("b", "الفاتورة الشهرية"),
        "c": _chunk("c", "تجوال دولي"),
        "d": _chunk("d", "استبدال الشريحة"),
        "e": _chunk("e", "سرعة الإنترنت"),
        "f": _chunk("f", "الراوتر"),
    }
    ordered = [(cid, 1.0 - i / 10) for i, cid in enumerate("abcdef")]
    result = _prefer_arabic_overlap(ordered, "إلغاء الخط", chunks)
    assert [cid for cid, _ in result] == ["a", "b", "c", "d", "e"]
    assert len(result) == MIN_RESULTS


def test_the_arabic_filter_drops_the_noise_when_enough_results_survive():
    chunks = {cid: _chunk(cid, "الخط والفاتورة") for cid in "abcdef"}
    chunks["g"] = _chunk("g", "لا شيء")
    ordered = [(cid, 1.0 - i / 10) for i, cid in enumerate("abcdefg")]
    result = _prefer_arabic_overlap(ordered, "الخط", chunks)
    assert "g" not in [cid for cid, _ in result]
    assert len(result) == 6


async def test_the_fake_provider_keeps_retrieval_unchanged(store):
    """Rewrite and rerank are no-ops offline, so switching them off changes nothing."""
    query = "refund seats billing proration"
    on = await retrieve(query, top_k=5, store=store, use_cache=False)
    off = await retrieve(query, top_k=5, store=store, use_cache=False, rewrite=False, rerank=False)
    assert [item.id for item in on] == [item.id for item in off]


async def test_the_rewrite_is_what_the_store_searches_for(store, monkeypatch):
    """The plumbing, not just the module: retrieve() must send the rewritten question."""
    from app.core.llm import StructuredResult
    from app.schemas.workflow import TokenUsage

    seen: list[str] = []

    class Spy:
        async def search(self, query, *a, **k):
            seen.append(query)
            return await store.search(query, *a, **k)

        async def list_chunks(self, *a, **k):
            return await store.list_chunks(*a, **k)

    async def fake(schema, *, system, user, offline, agent="agent"):
        return StructuredResult(
            output=schema(query="refund proration billing"),
            usage=TokenUsage(calls=1),
            duration_ms=1,
        )

    monkeypatch.setattr("app.core.llm.call_structured", fake)
    await retrieve(
        "فلوسي رجعت ولا لأ يا باشا", store=Spy(), use_cache=False, rewrite=True, rerank=False
    )
    assert seen == ["refund proration billing"]


async def test_the_rerank_moves_the_chosen_article_to_the_front(store, monkeypatch):
    from app.core.llm import StructuredResult
    from app.schemas.workflow import TokenUsage

    query = "refund seats billing proration"
    fused = await retrieve(
        query, top_k=5, store=store, use_cache=False, rewrite=False, rerank=False
    )
    assert len(fused) >= 2

    async def fake(schema, *, system, user, offline, agent="agent"):
        return StructuredResult(output=schema(index=2), usage=TokenUsage(calls=1), duration_ms=1)

    monkeypatch.setattr("app.core.llm.call_structured", fake)
    reranked = await retrieve(
        query, top_k=5, store=store, use_cache=False, rewrite=False, rerank=True
    )
    assert reranked[0].id == fused[1].id
    assert {item.id for item in reranked} == {item.id for item in fused}


async def test_the_rerank_judges_the_customer_question_not_the_rewrite(store, monkeypatch):
    """The rewrite is a search aid; the rerank must see what the customer actually asked."""
    from app.core.llm import StructuredResult
    from app.schemas.workflow import TokenUsage

    seen: dict[str, str] = {}

    class Spy:
        async def search(self, query, *a, **k):
            seen["search"] = query
            return await store.search(query, *a, **k)

        async def list_chunks(self, *a, **k):
            return await store.list_chunks(*a, **k)

    async def fake_llm(schema, *, system, user, offline, agent="agent"):
        return StructuredResult(
            output=schema(query="refund proration billing"),
            usage=TokenUsage(calls=1),
            duration_ms=1,
        )

    async def fake_rerank(query, results, **kwargs):
        seen["rerank"] = query
        return results

    monkeypatch.setattr("app.core.llm.call_structured", fake_llm)
    monkeypatch.setattr("rag.retriever.model_rerank", fake_rerank)

    question = "أنا عايز أعرف الفلوس رجعت ولا لسه يا فندم"
    await retrieve(question, store=Spy(), use_cache=False, rewrite=True, rerank=True)
    assert seen["search"] == "refund proration billing"
    assert seen["rerank"] == question


async def test_an_english_question_rewritten_into_arabic_stays_english(store, monkeypatch):
    """A rewrite must not flip the language the Arabic post-filter thinks the question is in."""
    from app.core.llm import StructuredResult
    from app.schemas.workflow import TokenUsage

    called: list[str] = []

    async def fake_llm(schema, *, system, user, offline, agent="agent"):
        return StructuredResult(
            output=schema(query="إلغاء الخط"), usage=TokenUsage(calls=1), duration_ms=1
        )

    def spy_filter(ordered, query, chunks):
        called.append(query)
        return ordered

    monkeypatch.setattr("app.core.llm.call_structured", fake_llm)
    monkeypatch.setattr("rag.retriever._prefer_arabic_overlap", spy_filter)

    await retrieve(
        "how do I cancel my line", store=store, use_cache=False, rewrite=True, rerank=False
    )
    assert called == []
