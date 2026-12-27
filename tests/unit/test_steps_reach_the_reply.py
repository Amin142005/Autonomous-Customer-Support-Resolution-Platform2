"""The steps of a troubleshooting article reach the reply prompt.

Live ticket: "انقل الرقم اتوقف ومحدثش فاتح لي". The article for it,
``problem-move-to-a-new-home``, keeps its fix in its own section, "### خطوات الحل بالترتيب", with
five numbered steps. The reply said "لا تتوفر لدينا تفاصيل محددة" - the steps existed and never
reached the prompt.

Two reasons, both shut here:

* retrieval returns one chunk per article and a chunk is one section, so the ranked chunk was the
  problem statement and the steps section was never a candidate;
* the reply read a fixed number of passages, so even a sibling section could be dropped.

The fix: the best article travels whole (all its sections, in the question's language), and the
reply reads that article only when it carries steps.
"""

import pathlib

import pytest
from app.core.llm import StructuredResult
from app.schemas.common import Category, Severity
from app.schemas.workflow import (
    Classification,
    CustomerContext,
    Diagnosis,
    EvidenceItem,
    ReplyDraft,
    TokenUsage,
)
from app.services.seed_service import load_article_files

from agents.specialists import resolution as resolution_module
from agents.specialists.base import excerpt_facts
from rag.ingest import ingest_articles
from rag.retriever import retrieve
from rag.vector_store import InMemoryVectorStore

ROOT = pathlib.Path(__file__).resolve().parents[2]
SLUG = "problem-move-to-a-new-home"
QUESTION = "انقل الرقم اتوقف ومحدثش فاتح لي"
#: The five steps, exactly as the shipped article writes them.
STEPS = [
    "احجز النقل قبل يوم الانتقال، مش بعده.",
    "ادّي العنوان الجديد الأول: بيتأكد من توفر البورت هناك.",
    "النقل بـ150 جنيه وبياخد 3 أيام عمل.",
    "العقد بيكمّل زي ما هو: نفس الباقة ونفس الشروط ونفس الرقم.",
    "الراوتر بيروح معاك، والفني بيعيد توصيل الخط في المكان الجديد.",
]


def _article() -> dict:
    articles = load_article_files(ROOT / "sample_data_niletel")
    return next(article for article in articles if article["slug"] == SLUG)


@pytest.fixture(scope="module")
async def article_store():
    """A store holding this one article, so the best article is the one under test."""
    store = InMemoryVectorStore()
    await ingest_articles([_article()], store, cache=None)
    return store


async def test_retrieval_returns_one_section_per_article(article_store):
    """The premise: a chunk is one section, so the fix cannot ride along with the problem."""
    hits = await retrieve(QUESTION, store=article_store, cache=None, top_k=3)
    assert hits, "the article was not retrieved at all"
    assert len(hits) == 1, "one chunk per article is what retrieval returns"


async def test_the_best_article_travels_whole(article_store):
    from app.tools.read_only import _whole_best_article

    hits = await retrieve(QUESTION, store=article_store, cache=None, top_k=3)
    expanded = await _whole_best_article(hits, article_store)

    assert len(expanded) > 1
    assert all(item.article_id == _article()["id"] for item in expanded)
    # An Arabic question gets the Arabic sections, not both scripts.
    assert all(item.snippet for item in expanded)
    joined = "\n".join(item.snippet for item in expanded)
    for step in STEPS:
        assert step in joined


async def test_the_reply_prompt_carries_the_steps(monkeypatch, article_store):
    """The ticket: the reply must be able to use the five steps, not say it has no details."""
    from app.tools.read_only import _whole_best_article

    evidence = [
        EvidenceItem(**item.to_dict())
        for item in await _whole_best_article(
            await retrieve(QUESTION, store=article_store, cache=None, top_k=3), article_store
        )
    ]
    captured: dict = {}

    async def fake_call(schema, *, system, user, offline, agent):
        captured["user"] = user
        return StructuredResult(
            ReplyDraft(summary="s", customer_reply="تمام", internal_notes="n"),
            TokenUsage(),
            0,
        )

    monkeypatch.setattr(resolution_module, "call_structured", fake_call)
    await resolution_module.ResolutionAgent().run(
        ticket_id="ticket-1",
        subject="نقل الخدمة",
        body=QUESTION,
        classification=Classification(category=Category.OTHER, summary="نقل خدمة"),
        severity=Severity.MEDIUM,
        context=CustomerContext(
            customer={"id": "cus-1", "name": "Amin Sherif", "email": "amin@example.com"}
        ),
        diagnosis=Diagnosis(
            probable_causes=["الشريحة ما اتفعلتش"],
            steps=["راجع حالة الخط"],
            customer_steps=STEPS,
        ),
        evidence=evidence,
        newest_customer_text=QUESTION,
    )

    prompt = captured["user"]
    for step in STEPS:
        assert step in prompt
    assert "best match" in prompt
    assert "Steps:" in prompt


async def test_a_price_question_still_reads_one_passage(article_store):
    """0061's behaviour stays: a question with no steps does not get the article's other sections."""
    from app.tools.read_only import _whole_best_article

    evidence = await _whole_best_article(
        await retrieve(QUESTION, store=article_store, cache=None, top_k=3), article_store
    )
    items = [item.to_dict() for item in evidence]

    price = excerpt_facts(items, mark_best=True, same_article=False, limit=1)
    assert len(price) == 1
    assert "best match" in price[0]
