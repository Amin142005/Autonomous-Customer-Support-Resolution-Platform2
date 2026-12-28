"""The steps of a reply come from one article, in that article's own order (0069).

CD-3145, live. Ticket "الواي فاي ضعيف في أوضة النوم":

* turn 1, the weak-signal question, was answered with the router placement, then the channel
  change, then the cable speed test - three steps that are all written in the article, but
  reordered and cut: the article puts the cable test first (it tells a line fault from coverage)
  and its third step, the 5 GHz band for the far rooms, was dropped;
* turn 2, "نسيت كلمة سر الراوتر", was answered with the same three weak-signal steps, twice.

Three doors are shut here:

* the search asks the knowledge base about the message the customer just wrote, not about the
  ticket subject and the opening message as well;
* the diagnosis is not handed our own previous reply, or the steps an earlier run wrote to memory;
* the steps of the reply are read from the best article, in its order, and never from a second
  article.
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
    KnowledgeResult,
    ReplyDraft,
    TokenUsage,
)
from app.services.seed_service import load_article_files
from app.tools.read_only import _whole_best_article

from agents.nodes import investigate
from agents.specialists import escalation as escalation_module
from agents.specialists import resolution as resolution_module
from agents.specialists import troubleshooting as troubleshooting_module
from agents.specialists.base import AgentResult, steps_from_the_article
from agents.specialists.followup import continues_the_old_problem
from rag.ingest import ingest_articles
from rag.retriever import retrieve
from rag.vector_store import InMemoryVectorStore

ROOT = pathlib.Path(__file__).resolve().parents[2]
SUBJECT = "الواي فاي ضعيف في أوضة النوم"
OPENING = "الواي فاي ضعيف في أوضة النوم"
PASSWORD = "نسيت كلمة سر الراوتر"

#: The weak-signal article's own steps, in its own order, as the shipped article writes them.
WEAK_WIFI_STEPS = [
    "اعمل اختبار سرعة بالكابل عند الراوتر الأول. لو الخط مظبوط، المشكلة في الواي فاي.",
    "ارفع الراوتر وحطه في نص الشقة، بعيد عن الأرض وعن المعدن والمرايا والمطبخ.",
    "اتوصل بشبكة 5 جيجا جنب الراوتر، وسيب 2.4 جيجا للأوض البعيدة.",
    "غيّر قناة الواي فاي من إعدادات الراوتر واختبر تاني.",
    "لو الشقة كبيرة، وحدة Mesh بـ150 جنيه في الشهر على 12 شهر بتغطيها.",
]
#: The password article's own steps.
PASSWORD_STEPS = [
    "جرّب الاستيكر اللي تحت الراوتر الأول: اسم الشبكة وكلمة السر الافتراضية مطبوعين عليه.",
    "للتغيير، افتح صفحة الراوتر 192.168.1.1 من جهاز على الشبكة، أو من تطبيق NileTel.",
    "استخدم كلمة سر 10 حروف على الأقل.",
]
#: What the live reply gave for turn 1: three of the five, in the model's own order.
MODEL_STEPS = [WEAK_WIFI_STEPS[1], WEAK_WIFI_STEPS[3], WEAK_WIFI_STEPS[0]]
TEAM_STEPS = ["راجع حالة الخط على الـ OLT"]


def _articles() -> list[dict]:
    return load_article_files(ROOT / "sample_data_niletel")


def _slug(article_id: str) -> str:
    return next(a["slug"] for a in _articles() if a["id"] == article_id)


@pytest.fixture(scope="module")
async def store():
    private = InMemoryVectorStore()
    await ingest_articles(_articles(), private, cache=None)
    return private


async def _evidence(store, query: str) -> list[EvidenceItem]:
    hits = await retrieve(query, top_k=3, store=store, cache=None)
    return [EvidenceItem(**item.to_dict()) for item in await _whole_best_article(hits, store)]


def _customer() -> CustomerContext:
    return CustomerContext(
        customer={"id": "cus-1", "name": "أمين شريف", "email": "amin@example.com"}
    )


def _diagnosis(customer_steps: list[str]) -> Diagnosis:
    return Diagnosis(probable_causes=["مكان الراوتر"], steps=TEAM_STEPS, customer_steps=customer_steps)


async def _reply(monkeypatch, evidence, *, body: str, newest: str) -> tuple[str, str]:
    """Run the resolution agent on a fake model and return (reply, reply prompt)."""
    captured: dict = {}

    async def fake_call(schema, *, system, user, offline, agent):
        captured["user"] = user
        return StructuredResult(
            ReplyDraft(summary="s", customer_reply="أهلاً أمين،", internal_notes="n"),
            TokenUsage(),
            0,
        )

    monkeypatch.setattr(resolution_module, "call_structured", fake_call)
    result = await resolution_module.ResolutionAgent().run(
        ticket_id="ticket-1",
        subject=SUBJECT,
        body=body,
        classification=Classification(category=Category.OTHER, summary="واي فاي ضعيف"),
        severity=Severity.MEDIUM,
        context=_customer(),
        diagnosis=_diagnosis(MODEL_STEPS),
        evidence=evidence,
        newest_customer_text=newest,
        language_text=newest,
        latest_customer_text=newest,
    )
    return result.output.customer_reply, captured["user"]


# ---------------------------------------------------------------------------------------------
# (a) the steps are the article's own, in the article's order
# ---------------------------------------------------------------------------------------------


async def test_the_weak_signal_answer_keeps_the_article_order(store, monkeypatch):
    """The cable test comes first and the 5 GHz step is not dropped, because the article says so."""
    evidence = await _evidence(store, f"{SUBJECT} {OPENING}")
    assert _slug(evidence[0].article_id) == "problem-weak-wifi-in-far-room"

    reply, prompt = await _reply(monkeypatch, evidence, body=OPENING, newest=OPENING)

    # The article's steps, in the article's order: the cable test first.
    assert reply.index(WEAK_WIFI_STEPS[0]) < reply.index(WEAK_WIFI_STEPS[1])
    assert reply.index(WEAK_WIFI_STEPS[1]) < reply.index(WEAK_WIFI_STEPS[2])
    # The list stops at MAX_REPLY_STEPS, so the article's fourth and fifth steps are not sent.
    assert WEAK_WIFI_STEPS[3] not in reply
    assert WEAK_WIFI_STEPS[4] not in reply
    # The reply prompt carried the article's steps, not the model's reordered list.
    assert f"Steps: {WEAK_WIFI_STEPS[0]} | {WEAK_WIFI_STEPS[1]}" in prompt


async def test_the_steps_are_read_from_the_best_article_only(store):
    """A runner-up article's steps are never the reply's steps (CD-3145's second turn)."""
    password = await _evidence(store, PASSWORD)
    assert _slug(password[0].article_id) == "problem-wifi-password"
    weak = await _evidence(store, f"{SUBJECT} {OPENING}")
    # The password article first, a weak-signal section riding along behind it.
    evidence = [*password, weak[0]]

    steps = steps_from_the_article([item.model_dump() for item in evidence], arabic=True)

    assert steps[:3] == PASSWORD_STEPS
    assert not any(step in WEAK_WIFI_STEPS for step in steps)


async def test_the_password_follow_up_answers_from_the_password_article(store, monkeypatch):
    """The live ticket's second turn: the weak-signal steps are in neither the reply nor its prompt."""
    evidence = await _evidence(store, PASSWORD)

    reply, prompt = await _reply(
        monkeypatch,
        evidence,
        body=f"{OPENING}\n\n[Customer follow-up]\n{PASSWORD}",
        newest=PASSWORD,
    )

    assert PASSWORD_STEPS[0] in reply
    for step in WEAK_WIFI_STEPS:
        assert step not in reply
        assert step not in prompt


# ---------------------------------------------------------------------------------------------
# (b) the search asks about the message the customer just wrote
# ---------------------------------------------------------------------------------------------


def _stub_knowledge(monkeypatch) -> dict:
    captured: dict = {}

    class Stub:
        async def run(self, subject, body, category=None, registry=None):
            captured.update(subject=subject, body=body)
            return AgentResult(KnowledgeResult(evidence=[], previous_cases=[]))

    monkeypatch.setattr(investigate, "KnowledgeAgent", Stub)
    return captured


def _state(*follow_ups: str) -> dict:
    conversation = [
        {"sender": "system", "name": "NileTel AI", "body": "جرّب الخطوات دي:\n1. ارفع الراوتر"}
    ]
    conversation += [
        {"sender": "customer", "name": "أمين", "body": text} for text in follow_ups
    ]
    return {
        "workflow_id": "wf-1",
        "ticket_id": "ticket-1",
        "ticket_number": "CD-3145",
        "customer_id": "cus-1",
        "subject": SUBJECT,
        "body": OPENING,
        "classification": {"category": "other", "summary": "واي فاي ضعيف"},
        "conversation": conversation,
    }


async def test_a_new_problem_is_searched_on_its_own_words(monkeypatch):
    captured = _stub_knowledge(monkeypatch)
    await investigate.knowledge_retrieval(_state(PASSWORD))

    assert captured["body"] == PASSWORD
    assert captured["subject"] == ""
    assert SUBJECT not in f"{captured['subject']} {captured['body']}"


async def test_a_continuation_is_still_searched_with_the_ticket(monkeypatch):
    captured = _stub_knowledge(monkeypatch)
    await investigate.knowledge_retrieval(_state("لسه مش شغال"))

    assert captured["subject"] == SUBJECT
    assert OPENING in captured["body"]
    assert "لسه مش شغال" in captured["body"]


async def test_the_first_message_is_searched_with_the_ticket(monkeypatch):
    captured = _stub_knowledge(monkeypatch)
    await investigate.knowledge_retrieval(_state())

    assert captured["subject"] == SUBJECT
    assert OPENING in captured["body"]
    assert investigate.search_focus(_state()) == ""
    assert continues_the_old_problem("نفس المشكلة") is True
    assert continues_the_old_problem(PASSWORD) is False


# ---------------------------------------------------------------------------------------------
# (c) the diagnosis is not handed our own previous reply
# ---------------------------------------------------------------------------------------------


async def test_the_diagnosis_never_reads_our_previous_steps(monkeypatch):
    captured: dict = {}

    async def fake_call(schema, *, system, user, offline, agent):
        captured["user"] = user
        return StructuredResult(_diagnosis(MODEL_STEPS), TokenUsage(), 0)

    monkeypatch.setattr(troubleshooting_module, "call_structured", fake_call)
    context = CustomerContext(
        customer={"id": "cus-1", "name": "أمين شريف"},
        memory=[
            {"kind": "past_issue", "content": "واي فاي ضعيف", "ticket": "ticket-old"},
            {"kind": "troubleshooting", "content": WEAK_WIFI_STEPS[1], "ticket": "ticket-old"},
        ],
    )
    await troubleshooting_module.TroubleshootingAgent().run(
        SUBJECT,
        PASSWORD,
        Category.OTHER,
        context,
        latest=PASSWORD,
        best_article_only=True,
    )

    prompt = captured["user"]
    assert PASSWORD in prompt
    assert "واي فاي ضعيف" in prompt  # the past issue is still known
    assert WEAK_WIFI_STEPS[1] not in prompt  # the runbook note of the earlier run is not


# ---------------------------------------------------------------------------------------------
# (d) an article's escalation condition is only met when the customer's message says so
# ---------------------------------------------------------------------------------------------

FIVE_G = "I pay for 5G and I do not get it"
FIVE_G_CONDITION = "The area is covered by 5G and the phone supports the n78 band"


def _five_g_evidence(articles: list[dict]) -> list[EvidenceItem]:
    article = next(a for a in articles if a["slug"] == "problem-no-5g")
    return [
        EvidenceItem(
            id="ev-1",
            title=article["title"],
            source="kb://problem-no-5g#when-to-escalate",
            snippet=FIVE_G_CONDITION + ": the network team checks the coverage map and the phone.",
            score=0.9,
            url="/knowledge/problem-no-5g",
            article_id=article["id"],
            heading="When to escalate",
        )
    ]


async def _escalation(monkeypatch, decision) -> bool:
    async def fake_call(schema, *, system, user, offline, agent):
        return StructuredResult(decision, TokenUsage(), 0)

    monkeypatch.setattr(escalation_module, "call_structured", fake_call)
    result = await escalation_module.EscalationAgent().run(
        "I pay for 5G and I do not get it",
        FIVE_G,
        "Mobile Start",
        Severity.MEDIUM,
        evidence=_five_g_evidence(_articles()),
    )
    return result.output.escalation_required


async def test_an_unchecked_condition_does_not_escalate(monkeypatch):
    """CD-3146: nothing has checked the coverage or the band, so no person is handed the ticket."""
    from app.schemas.workflow import EscalationDecision

    required = await _escalation(
        monkeypatch,
        EscalationDecision(
            escalation_required=True,
            team="network_team",
            reason="The customer does not get 5G although they pay for it",
            confidence=0.9,
            matched_condition="",
            condition_confirmed=False,
        ),
    )

    assert required is False


async def test_a_confirmed_condition_still_escalates(monkeypatch):
    """0067 stays: the customer states the fact the condition needs, so a person takes it."""
    from app.schemas.workflow import EscalationDecision

    required = await _escalation(
        monkeypatch,
        EscalationDecision(
            escalation_required=True,
            team="network_team",
            reason="The customer's phone does not support the n78 band",
            confidence=0.9,
            matched_condition="the phone supports the n78 band",
            condition_confirmed=True,
        ),
    )

    assert required is True
