"""0052: answer from the article first, ask only when the article does not cover it.

The full 25-case run on the real model showed three tickets where the customer described a problem
and the reply was a question back, while the retrieved article covered it:

* "نقل الرقم من شركة تانية ..." -> "هل تريد معرفة الإجراءات، مدة الانتقال، أم التكلفة؟"
* "لا أستطيع تسجيل الدخول إلى التطبيق" -> our own login question
* "أريد تركيب خط إنترنت جديد ..." -> "هل تقصد موعد تركيب خط الإنترنت، الهاتف، أم خدمة أخرى؟"

The tests hold the two halves of the fix: a message whose own words match a retrieved article is
answered from it (never questioned), and a reply that is nothing but a question is replaced by the
article's customer steps when that article covers the message. The vague complaint that 0048 was
built for is still asked about: two words that name a topic match no article.
"""

from __future__ import annotations

import pathlib
import re
from types import SimpleNamespace

import pytest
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

from agents import rules
from agents.specialists import resolution as resolution_module
from agents.specialists.clarify import (
    article_covers,
    asks_only,
    fixed_question,
    read_detail,
)
from agents.specialists.resolution import ResolutionAgent
from rag.ingest import ingest_articles
from rag.retriever import retrieve
from rag.vector_store import InMemoryVectorStore

ROOT = pathlib.Path(__file__).resolve().parents[2]
PORTING = "نقل الرقم من شركة تانية بياخد وقت قد ايه؟"
LOGIN = "لا أستطيع تسجيل الدخول إلى التطبيق"
INSTALL = "أريد تركيب خط إنترنت جديد في البيت"
VAGUE = ["عندي مشكلة في الفلوس", "النت وحش", "فيه مشكلة في حسابي", "عندي مشكلة"]

QUESTION_REPLY = "هل تريد معرفة الإجراءات، مدة الانتقال، أم التكلفة؟"
INSTALL_QUESTION = "هل تقصد موعد تركيب خط الإنترنت، الهاتف، أم خدمة أخرى؟"
STEPS = ["املأ طلب نقل الرقم من الفرع أو من التطبيق", "الانتقال بياخد من ٣ لـ٥ أيام عمل"]
INSTALL_STEPS = [
    "احجز ميعاد التركيب من التطبيق أو من الفرع",
    "الفني بيتواصل معاك لتأكيد الميعاد",
]


@pytest.fixture(scope="module")
async def store():
    """The NileTel articles by path, so the test reads the same data whatever SAMPLE_DATA_DIR is."""
    private = InMemoryVectorStore()
    await ingest_articles(load_article_files(ROOT / "sample_data_niletel"), private, cache=None)
    return private


async def _evidence(store, text: str) -> list[EvidenceItem]:
    found = await retrieve(text, store=store, cache=None, top_k=3)
    return [EvidenceItem(**item.to_dict()) for item in found]


@pytest.mark.parametrize("text", [PORTING, LOGIN, INSTALL])
async def test_a_message_about_an_article_is_covered(store, text):
    assert article_covers(text, await _evidence(store, text)) is True


@pytest.mark.parametrize("text", VAGUE)
async def test_a_two_word_complaint_is_not_covered(store, text):
    """Two words name a topic, not an article, so 0048's question still stands."""
    assert article_covers(text, await _evidence(store, text)) is False


@pytest.mark.parametrize("text", [PORTING, LOGIN, INSTALL])
async def test_a_covered_message_is_answered_not_questioned(store, text):
    enough, question = await read_detail(
        subject="شكوى", text=text, category=Category.OTHER, evidence=await _evidence(store, text)
    )
    assert (enough, question) == (True, "")


@pytest.mark.parametrize("text", VAGUE)
async def test_a_vague_message_is_still_questioned(store, text):
    enough, question = await read_detail(
        subject="شكوى", text=text, category=Category.OTHER, evidence=await _evidence(store, text)
    )
    assert enough is False
    assert question.endswith("؟")


@pytest.mark.parametrize(
    "reply,expected",
    [
        (QUESTION_REPLY, True),
        (INSTALL_QUESTION, True),
        (
            "Thanks for getting in touch about: billing.\n\n" + INSTALL_QUESTION
            + "\n\nBest regards,\nCloudDesk Support",
            True,
        ),
        ("أهلاً أمين،\n\nممكن توضح المشكلة؟\n\nمع تحياتنا،\nفريق CloudDesk", True),
        ("Hi Amin,\n\n1. Restart the router.\n\nBest regards,\nCloudDesk Support", False),
        ("Hi Amin,\n\nSorry about that. The bill was issued on the 1st.", False),
    ],
)
def test_a_reply_that_is_only_a_question_is_recognised(reply, expected):
    assert asks_only(reply) is expected


@pytest.mark.parametrize(
    "text", ["لا أستطيع تسجيل الدخول إلى التطبيق", "لم أستطع الدخول", "الخط انقطع من امبارح"]
)
def test_a_standard_arabic_failure_is_a_symptom(text):
    assert rules.names_a_symptom(text) is True


def _context() -> CustomerContext:
    return CustomerContext(
        customer={"id": "cus-1", "name": "Amin Sherif", "email": "amin@example.com", "plan": "pro"}
    )


def _classification(category: Category = Category.ACCOUNT) -> Classification:
    return Classification(category=category, summary="طلب نقل الرقم")


def _diagnosis(steps: list[str]) -> Diagnosis:
    return Diagnosis(
        probable_causes=["The article covers this request"],
        steps=["Check the porting status in the console"],
        customer_steps=steps,
    )


def _stub(monkeypatch, reply: str) -> None:
    async def fake_call(*args, **kwargs):
        return SimpleNamespace(
            output=ReplyDraft(summary="porting", customer_reply=reply, internal_notes="draft"),
            usage=TokenUsage(),
            duration_ms=0,
        )

    monkeypatch.setattr(resolution_module, "call_structured", fake_call)



async def _run(*, subject, body, evidence, steps, category=Category.ACCOUNT):
    return (
        await ResolutionAgent().run(
            ticket_id="NT-5001",
            subject=subject,
            body=body,
            classification=_classification(category),
            severity=Severity.LOW,
            context=_context(),
            diagnosis=_diagnosis(steps),
            evidence=evidence,
        )
    ).output


async def test_a_question_only_reply_is_replaced_by_the_article(monkeypatch, store):
    _stub(monkeypatch, QUESTION_REPLY)
    plan = await _run(
        subject="نقل الرقم", body=PORTING, evidence=await _evidence(store, PORTING), steps=STEPS
    )
    assert QUESTION_REPLY not in plan.customer_reply
    assert STEPS[0] in plan.customer_reply
    assert "article" in plan.internal_notes.lower()


async def test_an_installation_question_is_replaced_without_inventing_a_date(monkeypatch, store):
    _stub(monkeypatch, INSTALL_QUESTION)
    plan = await _run(
        subject="تركيب خط", body=INSTALL, evidence=await _evidence(store, INSTALL), steps=INSTALL_STEPS
    )
    reply = plan.customer_reply
    assert INSTALL_QUESTION not in reply
    assert INSTALL_STEPS[0] in reply
    # Nothing invented: any time the reply carries is a time the article stated.
    article = " ".join(item.snippet for item in await _evidence(store, INSTALL))
    # The numbered list is ours, not a claim: strip the markers before looking for invented numbers.
    body = re.sub(r"(?m)^\s*\d+[.)]\s*", "", reply)
    assert all(number in article for number in re.findall(r"\d+", body))


async def test_a_question_stays_when_no_article_covers_the_message(monkeypatch, store):
    """0048 is not undone: a vague complaint still gets the question."""
    _stub(monkeypatch, fixed_question(Category.BILLING, arabic=True))
    plan = await _run(
        subject="شكوى",
        body="عندي مشكلة في الفلوس",
        evidence=await _evidence(store, "عندي مشكلة في الفلوس"),
        steps=STEPS,
        category=Category.BILLING,
    )
    assert plan.customer_reply == fixed_question(Category.BILLING, arabic=True)


async def test_a_question_stays_when_there_is_no_evidence(monkeypatch):
    """No article, no answer to give: the question is sent (grounding still adds the steps)."""
    _stub(monkeypatch, QUESTION_REPLY)
    plan = await _run(subject="نقل الرقم", body=PORTING, evidence=[], steps=STEPS)
    assert plan.customer_reply.startswith(QUESTION_REPLY)
    assert "article" not in plan.internal_notes.lower()


async def test_a_reply_that_answers_and_asks_is_left_alone(monkeypatch, store):
    reply = "Hi Amin,\n\n1. Fill the form.\n\nWhich branch is nearest to you?\n\nBest regards,\nCloudDesk"
    _stub(monkeypatch, reply)
    plan = await _run(
        subject="نقل الرقم", body=PORTING, evidence=await _evidence(store, PORTING), steps=STEPS
    )
    assert "Which branch is nearest to you?" in plan.customer_reply
