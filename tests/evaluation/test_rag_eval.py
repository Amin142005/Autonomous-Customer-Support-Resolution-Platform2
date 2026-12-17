"""P15: the retrieval and chunking evaluation - the question set, the numbers, the report.

The scoring functions are pure, so most of this needs no index. One test runs the real retrieval
path over the NileTel corpus with the offline embeddings, which is the same path the script takes
with a real provider.
"""

import pathlib

import pytest
from app.services.seed_service import load_article_files

from rag.chunking import chunk_article
from rag.evaluation import (
    Metrics,
    Report,
    RetrievalScore,
    RunPass,
    SweepRow,
    load_questions,
    metrics,
    metrics_by_language,
    misses,
    profile_chunks,
    render_markdown,
    render_markdown_ar,
)
from rag.ingest import ingest_articles
from rag.retriever import retrieve
from rag.vector_store import InMemoryVectorStore

NILETEL = pathlib.Path(__file__).resolve().parents[2] / "sample_data_niletel"


@pytest.fixture(scope="module")
def niletel_articles() -> list[dict]:
    return load_article_files(NILETEL)


def _score(question_id: str, language: str, expected: str, slugs: tuple[str, ...]):
    return RetrievalScore(
        question_id=question_id,
        language=language,
        expected_slug=expected,
        ranked_slugs=slugs,
        chunk_ids=tuple(f"{slug}:0" for slug in slugs),
    )


# --------------------------------------------------------------------------------------------
# the question set
# --------------------------------------------------------------------------------------------
def test_every_question_names_an_article_that_exists(niletel_articles):
    slugs = {article["slug"] for article in niletel_articles}
    questions = load_questions()
    assert len(questions) >= 60
    for question in questions:
        assert question.expected_slug in slugs, question.id


def test_the_set_covers_all_three_languages_and_every_article(niletel_articles):
    questions = load_questions()
    counts = {language: sum(1 for q in questions if q.language == language) for language in ("en", "msa", "eg")}
    assert counts["en"] >= 20, counts
    assert counts["msa"] >= 15, counts
    assert counts["eg"] >= 20, counts
    covered = {question.expected_slug for question in questions}
    assert covered == {article["slug"] for article in niletel_articles}


def test_the_set_has_no_duplicate_ids_or_empty_questions():
    questions = load_questions()
    assert len({question.id for question in questions}) == len(questions)
    assert all(question.text.strip() for question in questions)


# --------------------------------------------------------------------------------------------
# the numbers
# --------------------------------------------------------------------------------------------
def test_the_rates_count_the_rank_of_the_expected_article():
    scores = [
        _score("a", "en", "right", ("right", "x", "y")),  # rank 1
        _score("b", "en", "right", ("x", "right", "y")),  # rank 2
        _score("c", "en", "right", ("x", "y", "right")),  # rank 3
        _score("d", "en", "right", ("x", "y", "z")),  # absent
    ]
    result = metrics("all", scores)
    assert result.total == 4
    assert result.hit_rate(1) == pytest.approx(0.25)
    assert result.hit_rate(3) == pytest.approx(0.75)
    assert result.hit_rate(5) == pytest.approx(0.75)
    assert result.mrr == pytest.approx((1 + 0.5 + 1 / 3) / 4)


def test_an_empty_run_scores_zero_instead_of_dividing_by_zero():
    empty = metrics("all", [])
    assert empty.total == 0
    assert empty.hit_rate(3) == 0.0
    assert empty.mrr == 0.0


def test_language_scores_stay_apart():
    scores = [
        _score("a", "en", "right", ("right",)),
        _score("b", "eg", "right", ("x", "y", "z")),
    ]
    by_language = metrics_by_language("all", scores)
    assert by_language["en"].hit_rate(1) == 1.0
    assert by_language["eg"].hit_rate(3) == 0.0
    assert "msa" not in by_language


def test_misses_are_the_questions_outside_the_cut():
    scores = [
        _score("a", "en", "right", ("right",)),
        _score("b", "en", "right", ("x", "y", "right")),
        _score("c", "en", "right", ("x", "y", "z")),
    ]
    assert [score.question_id for score in misses(scores)] == ["c"]
    assert [score.question_id for score in misses(scores, within=1)] == ["b", "c"]


# --------------------------------------------------------------------------------------------
# the chunking
# --------------------------------------------------------------------------------------------
LONG = {
    "id": "a1",
    "slug": "long",
    "title": "Long article",
    "category": "other",
    "body": "# Long article\n\n## Policy\n" + ("The line drops when the cable is loose. " * 12) + "\n",
}


def test_the_size_and_overlap_are_arguments():
    big = chunk_article(LONG)
    small = chunk_article(LONG, 200, 50)
    assert len(big) == 1
    assert len(small) > 1
    assert all(len(chunk.content) <= 200 for chunk in small)
    assert all(chunk.text.startswith("Long article - Policy") for chunk in small)
    assert [chunk.ordinal for chunk in small] == list(range(len(small)))


def test_a_small_size_cuts_sentences_and_repeats_text():
    small = profile_chunks([LONG], chunk_article(LONG, 200, 50), 200, 50)
    big = profile_chunks([LONG], chunk_article(LONG), 900, 150)
    assert small.chunks > big.chunks
    assert small.mid_sentence > 0, "a cut inside a sentence has to be counted"
    assert big.mid_sentence == 0, "one chunk holds the whole section"
    assert small.duplication > 1.0, "the overlap stores text twice"
    assert big.duplication == pytest.approx(1.0, abs=0.02)


def test_the_profile_counts_articles_and_arabic_chunks():
    article = {
        "id": "a2",
        "slug": "ar",
        "title": "عربي (Arabic)",
        "category": "other",
        "body": "# عربي\n\n## بالعربي\nالخط بيقطع كل شوية. اتصل بالدعم.\n",
    }
    profile = profile_chunks([article], chunk_article(article), 900, 150)
    assert profile.articles == 1 and profile.chunks == 1
    assert profile.arabic_chunks == 1
    assert profile.chunks_per_article == 1.0


# --------------------------------------------------------------------------------------------
# the report
# --------------------------------------------------------------------------------------------
def _report(profiles, sweep) -> Report:
    return Report(
        generated_at="2026-12-17 10:00",
        llm="openai / test-model",
        embeddings="openai / test-embedding",
        store="in-memory, built for this run (Qdrant not touched)",
        corpus_articles=28,
        corpus_chars=20_000,
        questions=68,
        questions_by_language={"en": 23, "msa": 18, "eg": 27},
        chosen_size=900,
        profiles=profiles,
        sweep=sweep,
        modes=[RunPass("hybrid", metrics("hybrid", [_score("a", "en", "right", ("right",))]),
                       {"en": Metrics("hybrid", (1,))})],
        pipeline=[
            RunPass("plain retrieval", metrics("plain retrieval", [_score("a", "en", "right", ("right",))]), {}),
            RunPass("as configured", metrics("as configured", [_score("a", "en", "right", ("x", "right"))]), {}),
        ],
        misses=[_score("b", "eg", "wanted", ("other", "another"))],
        notes=[("Retrieval only, not the reply.", "الـretrieval بس، مش الرد.")],
    )


def test_the_english_report_holds_the_tables_and_the_model_names():
    profiles = [profile_chunks([LONG], chunk_article(LONG, 200, 50), 200, 50)]
    sweep = [SweepRow(profile=profiles[0], pass_result=RunPass("size 200", Metrics("size 200", (1, None)), {}))]
    text = render_markdown(_report(profiles, sweep))
    assert "# Retrieval and chunking evaluation" in text
    assert "openai / test-model" in text
    assert "hit@3" in text and "MRR" in text
    assert "wanted" in text, "the misses are named, not just counted"
    assert "Retrieval only, not the reply." in text


def test_the_arabic_report_says_the_same_thing_in_arabic():
    profiles = [profile_chunks([LONG], chunk_article(LONG, 200, 50), 200, 50)]
    sweep = [SweepRow(profile=profiles[0], pass_result=RunPass("size 200", Metrics("size 200", (1, None)), {}))]
    text = render_markdown_ar(_report(profiles, sweep))
    assert "تقييم الـRetrieval والـChunking" in text
    assert "hit@3" in text
    assert "الـretrieval بس، مش الرد." in text


def test_a_fake_embedding_run_is_stamped_with_a_warning():
    profiles = [profile_chunks([LONG], chunk_article(LONG), 900, 150)]
    sweep = [SweepRow(profile=profiles[0], pass_result=RunPass("size 900", Metrics("size 900", (1,)), {}))]
    report = _report(profiles, sweep)
    report.fake_embeddings = True
    assert "offline fake embeddings" in render_markdown(report)
    assert "fake" in render_markdown_ar(report)


# --------------------------------------------------------------------------------------------
# the harness, on the real retrieval path and the offline embeddings
# --------------------------------------------------------------------------------------------
async def test_the_harness_scores_a_real_index(niletel_articles):
    store = InMemoryVectorStore()
    await ingest_articles(niletel_articles, store, cache=None, chunk_size=900, chunk_overlap=150)
    assert await store.count() > 50

    questions = [q for q in load_questions() if q.language in {"en", "eg"}][:4]
    scores = []
    for question in questions:
        evidence = await retrieve(
            question.text, store=store, top_k=5, use_cache=False, rewrite=False, rerank=False
        )
        slugs = tuple(item.source.split("#")[0].removeprefix("kb://") for item in evidence)
        scores.append(
            RetrievalScore(
                question_id=question.id,
                language=question.language,
                expected_slug=question.expected_slug,
                ranked_slugs=slugs,
                chunk_ids=tuple(item.id for item in evidence),
            )
        )

    result = metrics("offline", scores)
    assert result.total == len(questions)
    assert 0.0 <= result.hit_rate(3) <= 1.0
    assert 0.0 <= result.mrr <= 1.0
    assert any(score.ranked_slugs for score in scores), "the index returned articles"
