"""0048: when the ticket does not say enough to act on, ask one question instead of guessing.

A billing ticket that said only "عندي مشكلة في الفلوس" was answered with a declined card; the same
shape applies to a one-line complaint in any category. The gate is: no refund planned from the
records, no policy escalation, and the message says nothing we can act on. Then the reply is one
question, in the customer's language, with no cause and no steps.
"""

from __future__ import annotations

import json
import pathlib

import pytest
from app.schemas.common import Category, Severity
from app.schemas.workflow import Classification, CustomerContext, Diagnosis

from agents import rules
from agents.specialists.clarify import (
    NETWORK_QUESTION,
    QUESTIONS,
    fixed_question,
    question_for,
    read_detail,
    usable_question,
)
from agents.specialists.resolution import ResolutionAgent

ROOT = pathlib.Path(__file__).resolve().parents[2]
TICKETS = json.loads((ROOT / "sample_data_niletel" / "tickets.json").read_text("utf-8"))

VAGUE = [
    "عندي مشكلة في الفلوس",
    "I have a money problem",
    "النت وحش",
    "my internet is bad",
    "فيه مشكلة في حسابي",
    "عندي مشكلة",
    "something is wrong",
    "I have a problem with my bill",
    "I have an internet problem",
    "عندي مشكلة في الفاتورة",
    "عندي مشكلة في النت",
]
#: Question-shaped, but the only thing in them is the topic plus a request for help: there is
#: nothing to answer, so they are the vague complaint they are.
HELP_ONLY = [
    "Can you help me with my bill?",
    "can you help me with my internet",
    "ممكن تساعدني في الفاتورة؟",
    "ممكن تساعدوني في النت",
]
CONCRETE = [
    "اتخصم مني مرتين",
    "I was charged twice",
    "النت فاصل من الصبح عندي",
    "my line keeps dropping every 10 minutes",
    "باسوردي مرفوض لما بدخل",
    "the invoice amount is wrong",
]


@pytest.mark.parametrize("text", VAGUE)
def test_a_message_that_only_names_the_topic_has_no_symptom(text):
    assert rules.names_a_symptom(text) is False


@pytest.mark.parametrize("text", CONCRETE)
def test_a_message_that_says_what_happened_has_a_symptom(text):
    assert rules.names_a_symptom(text) is True


@pytest.mark.parametrize(
    "text",
    ["مواعيد التركيب إمتى؟", "What are your opening hours?", "Is my bill correct?"],
)
def test_a_question_is_answered_rather_than_questioned(text):
    assert rules.asks_an_answerable_question(text) is True


@pytest.mark.parametrize("text", HELP_ONLY)
def test_a_question_mark_and_a_topic_are_not_an_answerable_question(text):
    """A help request with a topic in it is a vague complaint, not a question we can answer."""
    assert rules.asks_an_answerable_question(text) is False
    assert rules.names_a_symptom(text) is False


@pytest.mark.parametrize(
    "text", ["I have a money problem", "my internet is bad", "اتخصم مني مرتين"]
)
def test_a_statement_is_not_read_as_a_question(text):
    assert rules.asks_an_answerable_question(text) is False


def test_no_sample_ticket_is_asked_to_explain_itself():
    """The gate must not touch a single case in the demo data."""
    asked = [
        ticket["number"]
        for ticket in TICKETS
        if rules.rule_escalation(f"{ticket['subject']}\n{ticket['body']}") is None
        and not rules.asks_an_answerable_question(f"{ticket['subject']}\n{ticket['body']}")
        and not rules.names_a_symptom(f"{ticket['subject']}\n{ticket['body']}")
    ]
    assert asked == []


def test_every_category_has_a_question_in_both_languages():
    """Security is the one category with no question: it is escalated, not questioned."""
    assert Category.SECURITY not in QUESTIONS
    for category in QUESTIONS:
        english, arabic = QUESTIONS[category]
        assert english.strip() and arabic.strip()
        assert english.rstrip().endswith("?")


def test_a_question_of_ours_names_no_cause_and_promises_nothing():
    banned = ("فريق", "موظف", "تصعيد", "محفظة", "طريقة تانية", "فوري", "الكارت", "الرصيد")
    english_banned = ("team", "colleague", "escalat", "wallet", "fawry", "another way")
    for category in QUESTIONS:
        english, arabic = fixed_question(category), fixed_question(category, arabic=True)
        for word in banned:
            assert word not in arabic, (category, word)
        for word in english_banned:
            assert word not in english.lower(), (category, word)


def test_a_model_question_that_promises_a_hand_over_is_not_used():
    assert usable_question("I've passed this to the team, they will call you") == ""
    assert usable_question("Can you confirm your card number and CVV?") == ""
    assert usable_question("Was the payment declined, or were you charged twice?") != ""


async def test_a_short_message_is_asked_about_without_naming_a_cause():
    enough, question = await read_detail(
        subject="مشكلة", text="عندي مشكلة في الفلوس", category=Category.BILLING
    )
    assert enough is False
    assert question == fixed_question(Category.BILLING, arabic=True)


async def test_a_detailed_message_is_not_asked_about():
    enough, question = await read_detail(
        subject="مشكلة", text="اتخصم مني مرتين على نفس الفاتورة", category=Category.BILLING
    )
    assert enough is True
    assert question == ""


async def test_a_question_is_never_questioned_back():
    enough, question = await read_detail(
        subject="مواعيد", text="مواعيد التركيب إمتى؟", category=Category.OTHER
    )
    assert enough is True and question == ""


async def test_a_security_case_is_never_questioned():
    enough, question = await read_detail(
        subject="حد دخل على حسابي",
        text="حد دخل على حسابي وغير الباسورد",
        category=Category.SECURITY,
    )
    assert enough is True and question == ""


async def _run(text: str, *, category: Category, policy_escalation: bool = False):
    context = CustomerContext(
        customer={"name": "سارة علي", "plan": "Home 200", "email": "sara@example.com"}
    )
    return await ResolutionAgent().run(
        ticket_id="t1",
        subject="مشكلة",
        body=text,
        classification=Classification(category=category, summary="مشكلة", confidence=0.9),
        severity=Severity.MEDIUM,
        context=context,
        diagnosis=Diagnosis(probable_causes=["x"], steps=["y"], customer_steps=["z"]),
        evidence=[],
        policy_escalation=policy_escalation,
    )


@pytest.mark.asyncio
async def test_a_short_billing_ticket_gets_the_question_without_a_model_call():
    result = await _run("عندي مشكلة في الفلوس", category=Category.BILLING)
    assert result.output.customer_reply == fixed_question(Category.BILLING, arabic=True)
    assert result.usage.calls == 0


@pytest.mark.asyncio
async def test_a_policy_case_is_never_asked():
    result = await _run("عندي مشكلة في الفلوس", category=Category.BILLING, policy_escalation=True)
    assert result.output.customer_reply != fixed_question(Category.BILLING, arabic=True)


# --------------------------------------------------------------------------------------------
# The model cannot wave a vague message through, and it cannot put a cause in the question.
# --------------------------------------------------------------------------------------------


def _stub_model(monkeypatch, *, enough: bool, question: str = "") -> None:
    from agents.specialists import clarify

    async def fake(schema, *, system, user, offline, agent="agent"):
        from app.core.llm import StructuredResult
        from app.schemas.workflow import TokenUsage

        return StructuredResult(
            output=clarify.DetailRead(enough_detail=enough, question=question),
            usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            duration_ms=1,
        )

    monkeypatch.setattr(clarify, "call_structured", fake)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["I have a problem with my bill", "عندي مشكلة في الفاتورة"])
async def test_a_model_that_waves_a_vague_message_through_still_gets_the_question(
    monkeypatch, text
):
    """The floor decides: a message with no symptom is asked about whatever the model says."""
    _stub_model(monkeypatch, enough=True)
    enough, question = await read_detail(subject="problem", text=text, category=Category.BILLING)
    assert enough is False
    assert question == fixed_question(Category.BILLING, arabic="مشكلة" in text)


async def test_a_model_question_that_names_a_cause_is_replaced(monkeypatch):
    _stub_model(
        monkeypatch,
        enough=False,
        question="Your card was declined, so try another payment method or Fawry.",
    )
    enough, question = await read_detail(
        subject="bill", text="I have a problem with my bill", category=Category.BILLING
    )
    assert enough is False
    assert question == fixed_question(Category.BILLING)


async def test_the_model_can_still_ask_about_a_message_that_has_detail(monkeypatch):
    """The model may push toward asking; that is the safe direction, so it wins."""
    _stub_model(
        monkeypatch, enough=False, question="Which two charges do you see, and on what dates?"
    )
    enough, question = await read_detail(
        subject="bill", text="I was charged twice", category=Category.BILLING
    )
    assert enough is False
    assert question == "Which two charges do you see, and on what dates?"


async def test_a_model_failure_leaves_the_floor_deciding(monkeypatch):
    from agents.specialists import clarify

    async def broken(schema, *, system, user, offline, agent="agent"):
        raise clarify.LLMError("provider down")

    monkeypatch.setattr(clarify, "call_structured", broken)
    vague = await read_detail(
        subject="bill", text="I have a problem with my bill", category=Category.BILLING
    )
    concrete = await read_detail(
        subject="bill", text="I was charged twice", category=Category.BILLING
    )
    assert vague == (False, fixed_question(Category.BILLING))
    assert concrete == (True, "")


async def test_the_question_follows_the_newest_message_not_the_subject():
    """An Arabic subject with an English message gets an English question (0046's rule)."""
    enough, question = await read_detail(
        subject="شكوى", text="I have a problem with my bill", category=Category.BILLING
    )
    assert (enough, question) == (False, fixed_question(Category.BILLING))
    enough, question = await read_detail(
        subject="Complaint", text="عندي مشكلة في الفاتورة", category=Category.BILLING
    )
    assert (enough, question) == (False, fixed_question(Category.BILLING, arabic=True))


@pytest.mark.parametrize(
    "text,category,expected",
    [
        ("I have a problem with my bill", Category.OTHER, QUESTIONS[Category.BILLING][0]),
        ("I have an internet problem", Category.OTHER, NETWORK_QUESTION[0]),
        ("عندي مشكلة في الفاتورة", Category.OTHER, QUESTIONS[Category.BILLING][0]),
        ("عندي مشكلة في النت", Category.OTHER, NETWORK_QUESTION[0]),
        ("عندي مشكلة", Category.OTHER, QUESTIONS[Category.OTHER][0]),
        ("something is wrong", Category.OTHER, QUESTIONS[Category.OTHER][0]),
        # A firm category from the classifier wins over the topic words.
        ("I have a problem with my bill", Category.LOGIN_ISSUE, QUESTIONS[Category.LOGIN_ISSUE][0]),
    ],
)
def test_the_question_fits_the_topic_when_the_category_is_other(text, category, expected):
    assert question_for(category, text, arabic=False) == expected


def test_the_question_follows_the_language_for_a_topic_question():
    assert question_for(Category.OTHER, "عندي مشكلة في النت", arabic=True) == NETWORK_QUESTION[1]
    assert (
        question_for(Category.OTHER, "I have an internet problem", arabic=True)
        == (NETWORK_QUESTION[1])
    )
