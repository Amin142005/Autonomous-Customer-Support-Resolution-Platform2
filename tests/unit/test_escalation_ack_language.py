"""0045: the message an escalated run sends is in the customer's language, and it is ours only.

An Arabic ticket whose run was handed to a person used to reach the customer as

    Hi محمود,

    شكراً لتواصلك بخصوص: Customer reports unauthorized access to their account and password
    change. حوّلنا الحالة لفريق متخصص، وهيراجعها ويتواصل معاك.

Two faults in one message: the greeting was hardcoded English above an Arabic body, and the
internal classification sentence was pasted into the customer's message. This is the one message an
escalated run sends, so it is the only thing that customer reads.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

from app.services import workflow_service

from agents.specialists import resolution as resolution_module

INTERNAL_SUMMARY = "Customer reports unauthorized access to their account and password change."


def _ack(**kwargs) -> str:
    return resolution_module.escalation_acknowledgement(**kwargs)


def test_the_arabic_acknowledgement_greets_in_arabic(monkeypatch):
    monkeypatch.setattr(
        resolution_module, "get_settings", lambda: SimpleNamespace(company_name="NileTel")
    )
    ack = _ack(first_name="محمود", arabic=True)
    assert ack.startswith("أهلاً محمود،")
    assert "Hi " not in ack


def test_the_arabic_acknowledgement_carries_no_english_sentence(monkeypatch):
    monkeypatch.setattr(
        resolution_module, "get_settings", lambda: SimpleNamespace(company_name="NileTel")
    )
    ack = _ack(first_name="محمود", arabic=True)
    without_brand = ack.replace("NileTel", "")
    assert re.search(r"[A-Za-z]{3,}", without_brand) is None, ack


def test_the_acknowledgement_cannot_take_the_internal_summary():
    """The signature has no ``summary``: the classification sentence cannot get in again."""
    try:
        _ack(first_name="محمود", summary=INTERNAL_SUMMARY, arabic=True)  # type: ignore[call-arg]
    except TypeError:
        return
    raise AssertionError("escalation_acknowledgement still accepts an internal summary")


def test_an_escalated_arabic_ticket_never_sends_the_internal_sentence(monkeypatch):
    monkeypatch.setattr(
        resolution_module, "get_settings", lambda: SimpleNamespace(company_name="NileTel")
    )
    state = {
        "subject": "حد دخل على حسابي",
        "body": "حد دخل على حسابي وغير الباسورد، وأنا مش عارف أعمل إيه",
        "customer_context": {"customer": {"name": "محمود علي"}},
        "classification": {"summary": INTERNAL_SUMMARY},
    }
    message = workflow_service._escalation_acknowledgement(state)
    assert message.startswith("أهلاً محمود،")
    assert "Customer reports" not in message
    assert "Hi " not in message
    assert "فريق متخصص" in message


def test_an_escalated_english_ticket_still_reads_naturally(monkeypatch):
    monkeypatch.setattr(
        resolution_module, "get_settings", lambda: SimpleNamespace(company_name="NileTel")
    )
    state = {
        "subject": "Someone changed my password",
        "body": "Someone got into my account and changed the password, what do I do",
        "customer_context": {"customer": {"name": "Yasmin Rashed"}},
        "classification": {"summary": INTERNAL_SUMMARY},
    }
    message = workflow_service._escalation_acknowledgement(state)
    assert message.startswith("Hi Yasmin,")
    assert "specialist team" in message
    assert INTERNAL_SUMMARY not in message


# ---- 0046: the language follows the newest message, not the ticket's opening one -------------

AR_SECURITY = "حد دخل على حسابي وغيّر الباسورد من غير إذني. أعمل إيه؟"
EN_OPENER = "My internet has been down since this morning, what should I do?"
EN_QUESTION = "What are your opening hours?"


def _mixed_state(*, subject: str, body: str, follow_ups: list[str], name: str) -> dict:
    conversation = [{"sender": "customer", "body": text} for text in follow_ups]
    return {
        "subject": subject,
        "body": body,
        "conversation": conversation,
        "customer_context": {"customer": {"name": name}},
        "classification": {"summary": INTERNAL_SUMMARY},
    }


def test_an_arabic_follow_up_in_an_english_ticket_gets_an_arabic_hand_over(monkeypatch):
    monkeypatch.setattr(
        resolution_module, "get_settings", lambda: SimpleNamespace(company_name="NileTel")
    )
    state = _mixed_state(
        subject="Internet down",
        body=EN_OPENER,
        follow_ups=[AR_SECURITY],
        name="محمود علي",
    )
    message = workflow_service._escalation_acknowledgement(state)
    assert message.startswith("أهلاً محمود،")
    assert "Thanks for getting in touch" not in message
    assert INTERNAL_SUMMARY not in message


def test_an_english_follow_up_in_an_arabic_ticket_gets_an_english_hand_over(monkeypatch):
    monkeypatch.setattr(
        resolution_module, "get_settings", lambda: SimpleNamespace(company_name="NileTel")
    )
    state = _mixed_state(
        subject="النت فاصل",
        body="النت فاصل من الصبح عندي، أعمل إيه؟",
        follow_ups=[EN_QUESTION],
        name="Mona Ali",
    )
    message = workflow_service._escalation_acknowledgement(state)
    assert message.startswith("Hi Mona,")
    assert "specialist team" in message
    assert "أهلاً" not in message


def test_without_a_follow_up_the_opening_message_decides(monkeypatch):
    monkeypatch.setattr(
        resolution_module, "get_settings", lambda: SimpleNamespace(company_name="NileTel")
    )
    arabic = workflow_service._escalation_acknowledgement(
        _mixed_state(subject="حد دخل على حسابي", body=AR_SECURITY, follow_ups=[], name="محمود علي")
    )
    assert arabic.startswith("أهلاً محمود،")

    english = workflow_service._escalation_acknowledgement(
        _mixed_state(
            subject="Account taken over", body=EN_OPENER, follow_ups=[], name="Yasmin Rashed"
        )
    )
    assert english.startswith("Hi Yasmin,")


def test_our_own_replies_do_not_decide_the_language(monkeypatch):
    """Only the customer's messages count: an Arabic reply of ours must not flip the language."""
    monkeypatch.setattr(
        resolution_module, "get_settings", lambda: SimpleNamespace(company_name="NileTel")
    )
    state = _mixed_state(
        subject="Internet down", body=EN_OPENER, follow_ups=[], name="Yasmin Rashed"
    )
    state["conversation"] = [{"sender": "system", "body": "أهلاً ياسمين،\n\nشكراً لتواصلك."}]
    message = workflow_service._escalation_acknowledgement(state)
    assert message.startswith("Hi Yasmin,")
