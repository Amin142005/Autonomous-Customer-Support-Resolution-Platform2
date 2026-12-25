"""The retrieval gate: an article that is not about the customer's message is not evidence.

CD-3131, live: "انتو بتقدمو باقات ايه؟" was answered with steps out of the sign-in article ("انتظر
60 ثانية واطلب رمز التحقق"). The search returned something "close", and every specialist downstream
read it as proof: the diagnosis wrote its steps, and the reply carried them.

The gate asks the question twice, cheapest first: word overlap with the article's title and snippet,
then - only when that says nothing - one small model call over the top passages. Nothing survives
both checks unless it is about the customer's subject, and then the existing "no evidence" path
answers "I don't want to guess" instead of inventing.
"""

from app.core.llm import StructuredResult
from app.schemas.workflow import TokenUsage
from app.tools import read_only

from rag.relevance import Relevant, covers, keep_relevant, kept_indexes
from rag.retriever import Evidence

PLANS_QUESTION = "انتو بتقدمو باقات ايه ؟"
#: The same subject in words the article itself uses, so the free test alone decides.
ON_TOPIC_PLANS = "عايز أعرف الباقات المتاحة"
LOGIN_ARTICLE = (
    "تسجيل الدخول للحساب",
    "لو الكود مش واصل، انتظر 60 ثانية واطلب رمز التحقق تاني، واتأكد إن رقم الموبايل صح.",
)
PLANS_ARTICLE = (
    "ترقية وتخفيض الباقة (Plan upgrades and downgrades)",
    "تقدر ترقي الباقة أو تخفضها من التطبيق. الباقات المتاحة وأسعارها ظاهرة في شاشة الباقات.",
)
OUTAGE_ARTICLE = (
    "أول خطوات فحص انقطاع النت (Internet outage first checks)",
    "راجع الأعطال النشطة في منطقتك، وافصل الراوتر 30 ثانية وشغله تاني.",
)


def _item(article, index: int = 1) -> dict:
    title, snippet = article
    return {
        "id": f"chunk-{index}",
        "title": title,
        "source": f"kb://{index}#s",
        "snippet": snippet,
        "score": 0.03,
        "url": "",
        "article_id": f"article-{index}",
    }


def _evidence(article, index: int = 1) -> Evidence:
    return Evidence(**_item(article, index))


def _evidence_item(article, index: int = 1):
    from app.schemas.workflow import EvidenceItem

    return EvidenceItem(**_item(article, index))


def _fake_llm(monkeypatch, indexes):
    async def fake_call(schema, *, system, user, offline, agent):
        assert schema is Relevant
        return StructuredResult(Relevant(indexes=indexes), TokenUsage(), 0)

    monkeypatch.setattr("app.core.llm.call_structured", fake_call)


def _broken_llm(monkeypatch):
    async def fake_call(*args, **kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr("app.core.llm.call_structured", fake_call)


def test_words_decide_when_they_can():
    """Free and deterministic: two shared content words, and a third of the customer's own words."""
    assert not covers(PLANS_QUESTION, *LOGIN_ARTICLE)
    assert covers(ON_TOPIC_PLANS, *PLANS_ARTICLE)
    assert not covers(ON_TOPIC_PLANS, *LOGIN_ARTICLE)
    assert kept_indexes(ON_TOPIC_PLANS, [_item(LOGIN_ARTICLE), _item(PLANS_ARTICLE, 2)]) == [2]


async def test_the_model_drops_what_the_words_could_not_judge(monkeypatch):
    """The live case: the sign-in article is the only hit, and it is about something else."""
    _fake_llm(monkeypatch, indexes=[])
    kept = await keep_relevant(PLANS_QUESTION, [_item(LOGIN_ARTICLE)])
    assert kept == []


async def test_a_short_arabic_complaint_is_not_lost(monkeypatch):
    """"النت قاطع" shares one word with the outage article, so the model gets the last word."""
    _fake_llm(monkeypatch, indexes=[1])
    kept = await keep_relevant("النت قاطع", [_item(OUTAGE_ARTICLE)])
    assert kept == [_item(OUTAGE_ARTICLE)]


async def test_the_model_can_keep_only_some(monkeypatch):
    _fake_llm(monkeypatch, indexes=[2])
    items = [_item(LOGIN_ARTICLE, 1), _item(OUTAGE_ARTICLE, 2)]
    kept = await keep_relevant(PLANS_QUESTION, items)
    assert kept == [items[1]]


async def test_a_provider_that_is_down_keeps_the_evidence(monkeypatch):
    """This gate drops evidence we know is wrong; it never empties a search because of an outage."""
    _broken_llm(monkeypatch)
    items = [_item(LOGIN_ARTICLE)]
    assert await keep_relevant(PLANS_QUESTION, items) == items


async def test_nothing_retrieved_is_nothing_to_check(monkeypatch):
    _broken_llm(monkeypatch)
    assert await keep_relevant(PLANS_QUESTION, []) == []


async def test_search_docs_returns_no_evidence_for_an_unrelated_article(monkeypatch):
    """The tool every consumer uses: the knowledge agent and the question route both see []."""
    _fake_llm(monkeypatch, indexes=[])

    async def fake_retrieve(query, **kwargs):
        return [_evidence(LOGIN_ARTICLE)]

    monkeypatch.setattr(read_only, "retrieve", fake_retrieve)
    result = await read_only.search_docs.ainvoke({"query": PLANS_QUESTION, "top_k": 3})
    assert result == {"evidence": []}


async def test_search_docs_keeps_an_article_that_is_on_the_subject(monkeypatch):
    _fake_llm(monkeypatch, indexes=[])

    async def fake_retrieve(query, **kwargs):
        return [_evidence(PLANS_ARTICLE)]

    monkeypatch.setattr(read_only, "retrieve", fake_retrieve)
    result = await read_only.search_docs.ainvoke({"query": ON_TOPIC_PLANS, "top_k": 3})
    assert [item["title"] for item in result["evidence"]] == [PLANS_ARTICLE[0]]


async def test_the_reply_language_follows_the_newest_message(monkeypatch):
    """An English question inside an Arabic ticket is answered in English (0030's rule)."""
    from app.schemas.common import Category, Severity
    from app.schemas.workflow import Classification, CustomerContext, Diagnosis, ReplyDraft

    from agents.specialists import resolution as resolution_module
    from agents.specialists.resolution import ResolutionAgent

    captured: dict = {}

    async def fake_call(schema, *, system, user, offline, agent):
        captured["user"] = user
        return StructuredResult(
            ReplyDraft(
                summary="plans",
                customer_reply="Hi Amin, we offer home and business plans with a fixed monthly IP.",
                internal_notes="",
            ),
            TokenUsage(),
            0,
        )

    monkeypatch.setattr(resolution_module, "call_structured", fake_call)
    plan = (
        await ResolutionAgent().run(
            ticket_id="ticket-1",
            subject="استفسار عن الباقات",
            body="عندي سؤال عن الخدمة",
            classification=Classification(category=Category.OTHER, summary="plans"),
            severity=Severity.LOW,
            context=CustomerContext(
                customer={"id": "cus-1", "name": "Amin Sherif", "email": "a@b.c", "plan": "free"}
            ),
            diagnosis=Diagnosis(
                probable_causes=["Not enough detail yet to name a cause"],
                steps=["راجع الأعطال النشطة"],
                customer_steps=["راجع الكوتة المتبقية"],
            ),
            evidence=[_evidence_item(PLANS_ARTICLE)],
            newest_customer_text="عندي سؤال عن الخدمة\n\nwhat plans do you offer?",
            language_text="what plans do you offer?",
        )
    ).output

    assert "Reply language: English" in captured["user"]
    assert plan.customer_reply.startswith("Hi Amin")


async def test_an_arabic_follow_up_inside_an_english_ticket_gets_an_arabic_reply(monkeypatch):
    from app.schemas.common import Category, Severity
    from app.schemas.workflow import Classification, CustomerContext, Diagnosis, ReplyDraft

    from agents.specialists import resolution as resolution_module
    from agents.specialists.resolution import ResolutionAgent

    captured: dict = {}

    async def fake_call(schema, *, system, user, offline, agent):
        captured["user"] = user
        return StructuredResult(
            ReplyDraft(summary="plans", customer_reply="أهلاً أمين، عندنا باقات بيت وأعمال.", internal_notes=""),
            TokenUsage(),
            0,
        )

    monkeypatch.setattr(resolution_module, "call_structured", fake_call)
    await ResolutionAgent().run(
        ticket_id="ticket-1",
        subject="Question about plans",
        body="what plans do you offer?",
        classification=Classification(category=Category.OTHER, summary="plans"),
        severity=Severity.LOW,
        context=CustomerContext(
            customer={"id": "cus-1", "name": "Amin Sherif", "email": "a@b.c", "plan": "free"}
        ),
        diagnosis=Diagnosis(
            probable_causes=["Not enough detail yet to name a cause"],
            steps=["Check the outage board"],
            customer_steps=["راجع الكوتة المتبقية"],
        ),
        evidence=[_evidence_item(PLANS_ARTICLE)],
        newest_customer_text="what plans do you offer?\n\nعايز أعرف الباقات المتاحة",
        language_text="عايز أعرف الباقات المتاحة",
    )

    assert "Reply language: Arabic" in captured["user"]
