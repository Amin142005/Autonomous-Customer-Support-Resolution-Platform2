"""0034: the rule and the model decide the category together, and money is read in Arabic too.

Before this, ``category=rule_category or model.category`` let one supporting word ("card", "share")
throw away a classification the model had read the whole ticket for, and the Arabic ticket that
says "اتخصم مني مرتين" (charged twice) reached the supervisor as ``other``.
"""

from types import SimpleNamespace

import pytest
from app.schemas.common import Category, Severity
from app.schemas.workflow import Classification, CustomerContext

from agents.specialists import supervisor as supervisor_module
from agents.specialists.resolution import plan_actions
from agents.specialists.supervisor import SupervisorAgent

ARABIC_DOUBLE_CHARGE = "اتخصم مني مرتين"
ARABIC_DOUBLE_CHARGE_BODY = (
    "الفلوس اتخصمت من الكارت مرتين لنفس الفاتورة يوم ٣. عايز الفلوس الزيادة ترجع."
)
ARABIC_REFUND = "عايز أسترجع فلوسي من الفاتورة الشهرية"


@pytest.fixture
def model_says(monkeypatch):
    """Make the supervisor see whatever category the model would have answered."""

    def _install(category: Category, confidence: float = 0.8):
        async def fake_call_structured(schema, *, system, user, offline, agent="agent"):
            answer = Classification(category=category, summary="Model summary", confidence=confidence)
            return SimpleNamespace(output=answer, usage=None, duration_ms=0)

        monkeypatch.setattr(supervisor_module, "call_structured", fake_call_structured)

    return _install


COOPERATION_CASES = [
    # (ticket, what the model answered, category we expect, who decided)
    (ARABIC_DOUBLE_CHARGE, Category.OTHER, Category.BILLING, "rules"),
    (ARABIC_DOUBLE_CHARGE, Category.BILLING, Category.BILLING, "rules+model"),
    (ARABIC_REFUND, Category.API_FAILURE, Category.BILLING, "rules"),
    # One supporting English word ("card") no longer outvotes a model that read the ticket.
    (
        "Our card reader stopped scanning badges at the door",
        Category.LOGIN_ISSUE,
        Category.LOGIN_ISSUE,
        "model",
    ),
    # ... but a rule hit still beats a model with no opinion of its own.
    ("Our card reader stopped scanning badges at the door", Category.OTHER, Category.BILLING, "rules"),
    # No rule at all: the model decides, unchanged.
    ("The dashboard feels slow today", Category.API_FAILURE, Category.API_FAILURE, "model"),
]


@pytest.mark.parametrize("ticket, model_category, expected, source", COOPERATION_CASES)
async def test_rule_and_model_decide_together(model_says, ticket, model_category, expected, source):
    model_says(model_category)
    result = await SupervisorAgent().understand(ticket, "")
    assert result.output.category is expected
    assert result.output.source == source


async def test_two_readings_agreeing_raise_the_confidence(model_says):
    model_says(Category.BILLING, confidence=0.6)
    agreed = await SupervisorAgent().understand(ARABIC_DOUBLE_CHARGE, "")
    model_says(Category.API_FAILURE, confidence=0.6)
    alone = await SupervisorAgent().understand("The dashboard feels slow today", "")
    assert agreed.output.confidence >= 0.9
    assert alone.output.confidence == pytest.approx(0.6)


async def test_offline_supervisor_reads_the_arabic_ticket():
    """No model at all (fake provider): the rules alone must still see a double charge."""
    result = await SupervisorAgent().understand(ARABIC_DOUBLE_CHARGE, ARABIC_DOUBLE_CHARGE_BODY)
    assert result.output.category is Category.BILLING
    assert result.output.source == "rules+model"
    assert result.output.confidence >= 0.9


def _billing_context() -> CustomerContext:
    return CustomerContext(
        customer={"id": "cus-1", "plan": "pro"},
        subscription={"seats_purchased": 10, "seats_used": 4, "seat_price": 15.0},
    )


def _refund_actions(text: str):
    actions = plan_actions(
        ticket_id="t-1",
        text=text,
        classification=Classification(category=Category.BILLING, summary="double charge"),
        severity=Severity.MEDIUM,
        context=_billing_context(),
    )
    return [a for a in actions if a.tool == "create_refund_request"]


def test_arabic_refund_request_reaches_the_refund_action():
    refunds = _refund_actions(ARABIC_DOUBLE_CHARGE_BODY)
    assert len(refunds) == 1
    assert refunds[0].args["amount"] == 90.0  # 6 unused seats x 15
    assert refunds[0].requires_approval is True  # money always needs a person


def test_english_refund_request_still_reaches_the_refund_action():
    assert len(_refund_actions("I want a refund for the unused seats")) == 1


def test_billing_complaint_without_a_refund_plans_no_money_action():
    assert _refund_actions("الفاتورة جت أعلى من المعتاد وأنا بدفع ٥٥٠ كل شهر") == []
