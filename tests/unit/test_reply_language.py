"""The customer reply speaks one language and carries its own steps (CD-3121).

Two defects seen live in the app, both in the reply composition path:

1. An English reply was followed by a "Steps to try:" list written in Arabic. The steps had come
   out of the article's Arabic section, and nothing tied the step list to the reply's language.
2. The reply told the customer to "check the article on intermittent connection drops". Naming one
   of our articles is staff-facing: the customer cannot open it, and the steps are what they need.

The tests pin the deterministic guarantees (a reply never mixes scripts, never points at an
article) and the two prompt sentences that keep the model out of both habits.
"""

from types import SimpleNamespace

import pytest
from app.schemas.common import Category, Severity
from app.schemas.workflow import (
    Classification,
    CustomerContext,
    Diagnosis,
    EvidenceItem,
    ReplyDraft,
)

from agents.prompts import DIAGNOSIS_PROMPT, REPLY_PROMPT
from agents.specialists import resolution as resolution_module
from agents.specialists.resolution import (
    ResolutionAgent,
    drop_article_references,
    steps_in_language,
)

ARABIC_STEP = "\u0627\u0639\u0645\u0644 \u0631\u064a\u0633\u062a\u0627\u0631\u062a \u0644\u0644\u0631\u0627\u0648\u062a\u0631"
ENGLISH_STEP = "Restart the router and keep it away from heat"
ARTICLE_SENTENCE = (
    "Check the article on intermittent connection drops to explore possible causes and solutions."
)
ENGLISH_REPLY = f"Hi Amin,\n\nSorry about the drops. {ARTICLE_SENTENCE}\n\nBest regards,\nCloudDesk"


def test_the_reply_language_picks_the_steps():
    assert steps_in_language([ENGLISH_STEP, ARABIC_STEP], "Hi Amin, sorry about that.") == [
        ENGLISH_STEP
    ]
    assert steps_in_language([ENGLISH_STEP, ARABIC_STEP], "أهلاً أمين، آسفين على القطع.") == [
        ARABIC_STEP
    ]


def test_arabic_steps_are_not_added_to_an_english_reply():
    reply = "Hi Amin,\n\nSorry about the drops."
    grounded = resolution_module._ground_response(reply, [ARABIC_STEP])
    assert grounded == reply, "a step in the other script must not be appended"
    assert resolution_module.STEP_HEADING_ENGLISH not in grounded


def test_english_steps_are_not_added_to_an_arabic_reply():
    reply = "أهلاً أمين، آسفين على القطع."
    grounded = resolution_module._ground_response(reply, [ENGLISH_STEP])
    assert grounded == reply
    assert resolution_module.STEP_HEADING_ARABIC not in grounded


def test_the_matching_steps_are_still_added():
    reply = "Hi Amin,\n\nSorry about the drops."
    grounded = resolution_module._ground_response(reply, [ARABIC_STEP, ENGLISH_STEP])
    assert ENGLISH_STEP in grounded
    assert ARABIC_STEP not in grounded
    assert resolution_module.STEP_HEADING_ENGLISH in grounded


def test_the_steps_go_above_the_sign_off():
    reply = "Hi Amin,\n\nSorry about the drops.\n\nBest regards,\nCloudDesk Support"
    grounded = resolution_module._ground_response(reply, [ENGLISH_STEP])
    assert grounded.index("Steps to try:") < grounded.index("Best regards,")
    assert grounded.rstrip().endswith("CloudDesk Support")


def test_the_steps_go_above_an_arabic_sign_off():
    reply = "أهلاً أمين،\n\nآسفين على القطع.\n\nمع تحياتنا،\nCloudDesk Support"
    grounded = resolution_module._ground_response(reply, [ARABIC_STEP])
    assert grounded.index(resolution_module.STEP_HEADING_ARABIC) < grounded.index("مع تحياتنا")


def test_a_reply_without_a_sign_off_still_gets_the_steps_at_the_end():
    reply = "Hi Amin, sorry about the drops."
    grounded = resolution_module._ground_response(reply, [ENGLISH_STEP])
    assert grounded.startswith(reply)
    assert ENGLISH_STEP in grounded


def test_a_sentence_that_sends_the_customer_to_an_article_is_dropped():
    cleaned = drop_article_references(ENGLISH_REPLY)
    assert ARTICLE_SENTENCE not in cleaned
    assert "Sorry about the drops." in cleaned
    assert cleaned.startswith("Hi Amin,")
    assert cleaned.rstrip().endswith("CloudDesk")


def test_an_arabic_article_reference_is_dropped():
    reply = "أهلاً أمين،\n\nراجع المقال بتاع القطع المتكرر.\n\nمع تحياتنا،\nCloudDesk"
    cleaned = drop_article_references(reply)
    assert "\u0627\u0644\u0645\u0642\u0627\u0644" not in cleaned
    assert cleaned.startswith("أهلاً أمين،")


def test_a_customer_sentence_about_their_own_article_is_kept():
    """The word alone is not a pointer: "article" can be the customer's own word for their work."""
    reply = "Hi Amin,\n\nThe article I published yesterday is still visible to the whole team."
    assert drop_article_references(reply) == reply


def test_a_reply_without_an_article_reference_is_untouched():
    reply = "Hi Amin,\n\n- Restart the router\n\nBest regards,\nCloudDesk"
    assert drop_article_references(reply) == reply


def test_prompts_keep_the_two_rules():
    assert "never mention an article" in REPLY_PROMPT
    assert "Cite knowledge articles by title only" not in REPLY_PROMPT
    assert "Every numbered step is in that same language" in REPLY_PROMPT
    assert "translate its steps into the ticket's language" in DIAGNOSIS_PROMPT


@pytest.fixture
def context():
    return CustomerContext(
        customer={"id": "cus-1", "name": "Amin Sherif", "email": "amin@example.com", "plan": "pro"}
    )


@pytest.fixture
def classification():
    return Classification(category=Category.OTHER, summary="Line keeps dropping")


@pytest.fixture
def diagnosis():
    """What the live run produced: the steps came back in the article's language, not the reply's.

    Both steps are things the customer can do (one of them just came back in the wrong language),
    so they belong to ``customer_steps``; ``steps`` holds the team's own procedure (0044).
    """
    return Diagnosis(
        probable_causes=["Line fault or a loose splitter"],
        steps=["Check the line status on the OLT"],
        customer_steps=[ARABIC_STEP, "Check the uptime counter on the router"],
    )


@pytest.fixture
def evidence():
    return [
        EvidenceItem(
            id="chunk-1",
            title="القطع المتكرر في الخط (Intermittent connection drops)",
            source="kb://intermittent-drops#policy",
            snippet="Intermittent drops are usually a line fault.",
            score=0.03,
            url="/knowledge/intermittent-drops",
            article_id="intermittent-drops",
        )
    ]


async def test_the_cd_3121_reply_is_english_only_and_carries_the_steps(
    monkeypatch, context, classification, diagnosis, evidence
):
    """The whole reply path: the draft names an article and the steps are in Arabic. Neither
    reaches the customer; the English step does."""

    async def fake_call(*args, **kwargs):
        draft = ReplyDraft(
            summary="line drops",
            customer_reply=ENGLISH_REPLY,
            internal_notes="Line fault suspected.",
        )
        return SimpleNamespace(output=draft, usage=None, duration_ms=0)

    monkeypatch.setattr(resolution_module, "call_structured", fake_call)
    plan = (
        await ResolutionAgent().run(
            ticket_id="CD-3121",
            subject="Internet keeps dropping every few minutes",
            body="My connection drops every few minutes and comes back on its own.",
            classification=classification,
            severity=Severity.MEDIUM,
            context=context,
            diagnosis=diagnosis,
            evidence=evidence,
        )
    ).output

    reply = plan.customer_reply
    assert "article" not in reply.lower(), "a customer reply never points at an article"
    assert not any("\u0600" <= char <= "\u06ff" for char in reply), "no Arabic in an English reply"
    assert "Check the uptime counter on the router" in reply
    assert reply.count("\n- ") <= resolution_module.MAX_REPLY_STEPS
    assert reply.index("Steps to try:") < reply.index("Best regards,")
    assert plan.citations == ["kb://intermittent-drops#policy"]


# ---- the reply language is a fact, not an inference (CD-3123) -----------------------------

ENGLISH_TICKET = ("Charged twice", "i was charged twice this month and i want my money back")
ARABIC_TICKET = ("اتخصمت مرتين", "اتخصمت مرتين الشهر ده وعايز فلوسي ترجع")


def _stub_reply(monkeypatch, reply: str, seen: dict | None = None) -> None:
    async def fake_call(*args, **kwargs):
        if seen is not None:
            seen["prompt"] = kwargs.get("user", "")
        return SimpleNamespace(
            output=ReplyDraft(summary="s", customer_reply=reply, internal_notes=""),
            usage=None,
            duration_ms=0,
        )

    monkeypatch.setattr(resolution_module, "call_structured", fake_call)


async def _run_agent(context, classification, diagnosis, evidence, ticket):
    subject, body = ticket
    return (
        await ResolutionAgent().run(
            ticket_id="CD-3123",
            subject=subject,
            body=body,
            classification=classification,
            severity=Severity.MEDIUM,
            context=context,
            diagnosis=diagnosis,
            evidence=evidence,
        )
    ).output


async def test_the_facts_tell_the_model_which_language_to_write_in(
    monkeypatch, context, classification, diagnosis, evidence
):
    seen: dict = {}
    _stub_reply(monkeypatch, "Hi Amin,\n\nSorry about that.", seen)
    await _run_agent(context, classification, diagnosis, evidence, ENGLISH_TICKET)
    assert "Reply language: English" in seen["prompt"]

    _stub_reply(monkeypatch, "أهلاً أمين،", seen)
    await _run_agent(context, classification, diagnosis, evidence, ARABIC_TICKET)
    assert "Reply language: Arabic" in seen["prompt"]


async def test_an_english_ticket_with_arabic_steps_still_gets_an_english_reply(
    monkeypatch, context, classification, diagnosis, evidence
):
    _stub_reply(monkeypatch, "Hi Amin,\n\nSorry about the duplicate charge.")
    plan = await _run_agent(context, classification, diagnosis, evidence, ENGLISH_TICKET)
    assert plan.customer_reply.startswith("Hi Amin,")
    assert not any("\u0600" <= char <= "\u06ff" for char in plan.customer_reply)


async def test_an_arabic_ticket_keeps_its_arabic_reply(
    monkeypatch, context, classification, diagnosis, evidence
):
    arabic_reply = "أهلاً أمين،\n\nآسفين على الخصم المكرر."
    _stub_reply(monkeypatch, arabic_reply)
    plan = await _run_agent(context, classification, diagnosis, evidence, ARABIC_TICKET)
    assert plan.customer_reply.startswith("أهلاً أمين،")


async def test_the_guard_replaces_an_arabic_reply_to_an_english_ticket(
    monkeypatch, context, classification, diagnosis, evidence
):
    """If the model still answers an English ticket in Arabic, the deterministic reply is sent."""
    _stub_reply(monkeypatch, "أهلاً أمين،\n\nآسفين على الخصم المكرر.")
    plan = await _run_agent(context, classification, diagnosis, evidence, ENGLISH_TICKET)
    assert plan.customer_reply.startswith("Hi Amin,")
    assert not any("\u0600" <= char <= "\u06ff" for char in plan.customer_reply)


def test_the_diagnosis_prompt_keeps_the_steps_in_the_ticket_language():
    assert "always in the language of the ticket" in DIAGNOSIS_PROMPT
    assert "translate its steps into the ticket's language" in DIAGNOSIS_PROMPT
