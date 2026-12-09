"""The money path: charges as evidence, a duplicate rule, and a refund a person approves.

Two things are pinned here. First, the refund amount comes from the billing records, never from the
ticket text or the model: the customer can write any number they like. Second, when the records do
not confirm the claim, no money is planned and the ticket goes to the billing team instead of
ending as a friendly reply with nothing behind it.
"""

from app.schemas.common import Category, Severity
from app.schemas.workflow import Classification, CustomerContext

from agents.money import (
    DUPLICATE_WINDOW_DAYS,
    duplicate_charge,
    duplicate_reason,
    same_bill_twice,
)
from agents.specialists.resolution import plan_actions

DOUBLE_CHARGE = "الفلوس اتخصمت من الكارت مرتين لنفس الفاتورة يوم ٣. عايز الفلوس الزيادة ترجع."
DOUBLE_CHARGE_EN = "I was charged twice for this month's bill and I want the extra charge back."


def _charge(charge_id, amount=500.0, period="2026-11", charged_at="2026-11-03", status="succeeded"):
    return {
        "charge_id": charge_id,
        "account": "yasmin.rashed34@example.com",
        "amount": amount,
        "currency": "EGP",
        "period": period,
        "charged_at": charged_at,
        "status": status,
        "description": "فاتورة شهر نوفمبر",
        "provider_ref": f"pay_{charge_id}",
    }


def _context(charges=None, **overrides) -> CustomerContext:
    base = {
        "customer": {"id": "cus-1", "name": "Yasmin Rashed", "plan": "pro"},
        "subscription": {
            "plan": "pro",
            "seats_purchased": 2,
            "seats_used": 2,
            "seat_price": 250,
            "currency": "EGP",
        },
        "charges": charges or [],
    }
    base.update(overrides)
    return CustomerContext(**base)


def _actions(text=DOUBLE_CHARGE, context=None, category=Category.BILLING):
    classification = Classification(category=category, summary="double charge", confidence=0.9)
    return plan_actions(
        ticket_id="ticket-1",
        text=text,
        classification=classification,
        severity=Severity.MEDIUM,
        context=context or _context(),
    )


# ------------------------------------------------------------------ the duplicate rule
def test_two_charges_for_the_same_bill_are_a_duplicate():
    duplicate = duplicate_charge([_charge("ch_a"), _charge("ch_b")])
    assert duplicate is not None
    assert sorted(duplicate["charge_ids"]) == ["ch_a", "ch_b"]
    assert duplicate["amount"] == 500.0
    assert duplicate["currency"] == "EGP"
    assert duplicate["period"] == "2026-11"


def test_one_charge_per_month_is_not_a_duplicate():
    charges = [_charge("ch_oct", period="2026-10", charged_at="2026-10-03"), _charge("ch_nov")]
    assert duplicate_charge(charges) is None


def test_different_amounts_are_not_a_duplicate():
    assert duplicate_charge([_charge("ch_a", 500.0), _charge("ch_b", 750.0)]) is None


def test_a_refunded_charge_cannot_be_charged_twice():
    charges = [_charge("ch_a", status="refunded"), _charge("ch_b")]
    assert duplicate_charge(charges) is None


def test_a_failed_charge_is_ignored():
    charges = [_charge("ch_a", status="failed"), _charge("ch_b")]
    assert duplicate_charge(charges) is None


def test_two_charges_days_apart_can_still_be_one_bill():
    close = [_charge("ch_a", charged_at="2026-11-03"), _charge("ch_b", charged_at="2026-11-05")]
    assert duplicate_charge(close) is not None


def test_two_charges_far_apart_are_two_bills():
    far = [
        _charge("ch_a", period="2026-11", charged_at="2026-11-03"),
        _charge("ch_b", period="2026-12", charged_at="2026-12-03"),
    ]
    assert duplicate_charge(far) is None


def test_the_window_is_three_days():
    assert DUPLICATE_WINDOW_DAYS == 3


def test_a_missing_amount_or_date_does_not_crash_the_rule():
    broken = [{"charge_id": "ch_a", "amount": "abc", "status": "succeeded"}, {"charge_id": "ch_b"}]
    assert duplicate_charge(broken) is None
    assert same_bill_twice({"charge_id": "x"}, {"charge_id": "y"}) is False


def test_no_charges_is_no_duplicate():
    assert duplicate_charge([]) is None
    assert duplicate_charge(None) is None


def test_the_reason_names_both_charges():
    duplicate = duplicate_charge([_charge("ch_a"), _charge("ch_b")])
    reason = duplicate_reason(duplicate)
    assert "ch_a" in reason and "ch_b" in reason
    assert "2026-11" in reason and "500.00" in reason


# ------------------------------------------------------------------ the refund that is planned
def test_a_duplicate_charge_plans_a_refund_a_person_must_approve():
    actions = _actions(context=_context([_charge("ch_a"), _charge("ch_b")]))
    refund = next(a for a in actions if a.tool == "create_refund_request")
    assert refund.args["amount"] == 500.0
    assert refund.args["customer_id"] == "cus-1"
    assert refund.args["ticket_id"] == "ticket-1"
    assert "ch_a" in refund.args["reason"] and "ch_b" in refund.args["reason"]
    assert refund.requires_approval is True


def test_the_refund_amount_ignores_numbers_in_the_ticket():
    """The customer can claim any amount. The refund is one charge from the records."""
    text = DOUBLE_CHARGE + " اتخصم مني 5000 جنيه ولو مش راجعين هسيب الموضوع"
    actions = _actions(text=text, context=_context([_charge("ch_a"), _charge("ch_b")]))
    refund = next(a for a in actions if a.tool == "create_refund_request")
    assert refund.args["amount"] == 500.0


def test_a_duplicate_wins_over_the_unused_seat_arithmetic():
    context = _context(
        [_charge("ch_a"), _charge("ch_b")],
        subscription={
            "plan": "pro",
            "seats_purchased": 8,
            "seats_used": 5,
            "seat_price": 250,
            "currency": "EGP",
        },
    )
    actions = _actions(context=context)
    refund = next(a for a in actions if a.tool == "create_refund_request")
    assert refund.args["amount"] == 500.0  # the duplicated charge, not 3 x 250
    assert "Duplicate charge" in refund.args["reason"]


def test_unused_seats_still_work_when_there_is_no_duplicate():
    context = _context(
        [_charge("ch_a")],
        subscription={
            "plan": "pro",
            "seats_purchased": 8,
            "seats_used": 5,
            "seat_price": 250,
            "currency": "EGP",
        },
    )
    actions = _actions(context=context)
    refund = next(a for a in actions if a.tool == "create_refund_request")
    assert refund.args["amount"] == 750.0
    assert "unused seat" in refund.args["reason"]


def test_a_money_claim_the_records_do_not_confirm_goes_to_a_person():
    actions = _actions(context=_context([_charge("ch_a")]))
    assert not any(a.tool == "create_refund_request" for a in actions)
    handover = next(a for a in actions if a.tool == "create_escalation")
    assert handover.args["team"] == "billing_disputes"
    assert handover.requires_approval is False  # the safe path never needs approval
    assert handover.args["ticket_id"] == "ticket-1"


def test_a_money_claim_with_no_billing_data_at_all_goes_to_a_person():
    actions = _actions(context=_context([]))
    assert not any(a.tool == "create_refund_request" for a in actions)
    assert any(a.tool == "create_escalation" for a in actions)


def test_english_works_the_same_way():
    actions = _actions(text=DOUBLE_CHARGE_EN, context=_context([_charge("ch_a"), _charge("ch_b")]))
    assert any(a.tool == "create_refund_request" for a in actions)


def test_a_policy_escalation_ticket_plans_no_money():
    """A fraud report goes to the security team: no refund is planned on it."""
    text = "حد كلمتيني وقال إنه من الشركة وطلب كود التحقق، واتخصم مني مرتين كمان"
    actions = _actions(text=text, context=_context([_charge("ch_a"), _charge("ch_b")]))
    assert [a.tool for a in actions] == ["update_ticket"]


def test_a_ticket_that_is_not_about_money_plans_no_money():
    actions = _actions(text="النت فاصل من الصبح", context=_context([_charge("ch_a"), _charge("ch_b")]))
    assert [a.tool for a in actions] == ["update_ticket"]
