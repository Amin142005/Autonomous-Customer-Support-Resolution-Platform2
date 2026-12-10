"""0038: a double-charge reply states what the records show, even when the model leaves it out.

The reply prompt tells the model to keep our own work (approvals, refunds we process) out of the
reply, so a model-written reply for a double charge came back as the article's "check your invoice"
steps with no mention of the two charges or the amount (CD-3027, real model). The facts handed to
the model now carry the charge ids, and ``_ensure_refund_statement`` guarantees the sentence is in
the text the customer reads.
"""

import pytest
from app.core.llm import StructuredResult
from app.schemas.common import Category, Severity
from app.schemas.workflow import (
    Classification,
    CustomerContext,
    Diagnosis,
    ReplyDraft,
    TokenUsage,
)

from agents.specialists import ResolutionAgent
from agents.specialists import resolution as resolution_module

DUPLICATE = {
    "charge_ids": ["ch_yr_2611a", "ch_yr_2611b"],
    "amount": 500.0,
    "currency": "EGP",
    "period": "2026-11",
    "description": "فاتورة شهر نوفمبر",
}

CHARGES = [
    {
        "charge_id": "ch_yr_2611a",
        "account": "yasmin.rashed34@example.com",
        "amount": 500.0,
        "currency": "EGP",
        "period": "2026-11",
        "charged_at": "2026-11-03",
        "status": "succeeded",
    },
    {
        "charge_id": "ch_yr_2611b",
        "account": "yasmin.rashed34@example.com",
        "amount": 500.0,
        "currency": "EGP",
        "period": "2026-11",
        "charged_at": "2026-11-03",
        "status": "succeeded",
    },
]

#: What the real model wrote on CD-3027: steps only, no amount, no charge ids, no approval.
ARABIC_STEPS_ONLY = (
    "مرحبا ياسين، نعتذر عن المشكلة التي واجهتك بخصم مبلغ مرتين لنفس الفاتورة.\n"
    "1. راجعي الفاتورة الأخيرة وتأكدي من وجود خصم مزدوج لنفس المبلغ.\n"
    "مع تحياتنا،\nفريق الدعم"
)


def test_the_refund_sentence_is_inserted_in_the_reply_language():
    arabic = resolution_module._ensure_refund_statement(ARABIC_STEPS_ONLY, DUPLICATE)
    assert "ch_yr_2611a" in arabic and "ch_yr_2611b" in arabic and "500.00" in arabic
    assert "طلبنا استرداد" in arabic  # the sentence is the Arabic one
    assert arabic.index("ch_yr_2611a") < arabic.index("مع تحياتنا")  # above the sign-off

    english = resolution_module._ensure_refund_statement(
        "Sorry about that.\n\nBest regards,\nCloudDesk Support", DUPLICATE
    )
    assert "ch_yr_2611a" in english and "ch_yr_2611b" in english and "500.00" in english
    assert "approves" in english
    assert english.index("ch_yr_2611a") < english.index("Best regards")


def test_a_reply_that_already_states_the_charges_is_left_alone():
    reply = resolution_module.refund_statement(DUPLICATE)
    assert resolution_module._ensure_refund_statement(reply, DUPLICATE) == reply
    assert resolution_module._ensure_refund_statement("No money here", None) == "No money here"


@pytest.mark.asyncio
async def test_a_model_reply_without_the_money_facts_still_reaches_the_customer_with_them(
    monkeypatch,
):
    captured: dict[str, str] = {}

    async def fake_call(schema, *, system, user, offline, agent):
        captured["user"] = user
        return StructuredResult(
            ReplyDraft(
                summary="billing: charged twice for the same invoice",
                customer_reply=ARABIC_STEPS_ONLY,
                internal_notes="Refund 500.00 EGP for one of the two charges, needs approval.",
            ),
            TokenUsage(),
            0,
        )

    monkeypatch.setattr(resolution_module, "call_structured", fake_call)

    plan = (
        await ResolutionAgent().run(
            ticket_id="ticket-1",
            subject="اتخصم مني مرتين",
            body="الفلوس اتخصمت من الكارت مرتين لنفس الفاتورة يوم ٣. عايز الفلوس الزيادة ترجع.",
            classification=Classification(
                category=Category.BILLING, summary="charged twice for the same invoice"
            ),
            severity=Severity.MEDIUM,
            context=CustomerContext(
                customer={
                    "id": "customer-1",
                    "name": "Yasmin Rashed",
                    "email": "yasmin.rashed34@example.com",
                    "plan": "pro",
                },
                charges=CHARGES,
            ),
            diagnosis=Diagnosis(
                probable_causes=["The same bill was charged twice"],
                steps=[
                    "Verify the last invoice for a duplicate charge of the same amount",
                    "Check the bank transactions for the card used",
                    "Submit any refund for human approval",
                ],
            ),
            evidence=[],
        )
    ).output

    assert [action.tool for action in plan.actions] == ["update_ticket", "create_refund_request"]
    assert plan.actions[1].args["amount"] == 500.0
    # The customer reads the amount and both charge ids, in the language she wrote in.
    assert "500.00" in plan.customer_reply
    assert "ch_yr_2611a" in plan.customer_reply and "ch_yr_2611b" in plan.customer_reply
    assert "طلبنا استرداد" in plan.customer_reply
    assert plan.validation_ok
    # And the model was told the ids, so a reply that follows the prompt carries them too.
    assert "ch_yr_2611a" in captured["user"] and "ch_yr_2611b" in captured["user"]
