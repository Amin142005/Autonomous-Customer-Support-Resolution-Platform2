"""0045: the refund sentence in the reply has to match what actually happened to the money.

The reply is written before the human approval pause, and its refund sentence says a team member
approves before the money moves (0037). The approved run then sends that same reply, so a customer
who had just been refunded read "the refund is under way and a staff member approves it before the
transfer" - the real-model run on NT-3027 on 2026-12-12. ``refresh_refund_statement`` rewrites that
sentence from the charge rows and the status the refund provider returned.
"""

from __future__ import annotations

from agents.specialists.resolution import (
    refresh_refund_statement,
    refund_after_approval_statement,
    refund_statement,
)

DUPLICATE = {
    "amount": 500.0,
    "currency": "EGP",
    "period": "2026-11",
    "charge_ids": ["ch_yr_2611a", "ch_yr_2611b"],
}
SIGN_OFF_AR = "مع تحياتنا،\nفريق دعم NileTel"
SIGN_OFF_EN = "Best regards,\nNileTel Support"


def _reply_ar() -> str:
    return (
        "مرحباً ياسمين،\n\n"
        "نعتذر عن الخصم المزدوج.\n\n"
        f"{refund_statement(DUPLICATE, arabic=True)}\n\n"
        f"{SIGN_OFF_AR}"
    )


def test_the_pre_approval_sentence_is_the_one_we_are_replacing():
    """Guard on the wording below: if 0037's sentence changes, this test says so."""
    sentence = refund_statement(DUPLICATE, arabic=True)
    assert "بيوافق قبل ما الفلوس تتحرك" in sentence
    assert "ch_yr_2611a" in sentence and "ch_yr_2611b" in sentence


def test_an_approved_refund_no_longer_asks_the_customer_to_wait():
    refreshed = refresh_refund_statement(
        _reply_ar(), DUPLICATE, status="pending_settlement", approved=True
    )
    assert "تمت الموافقة" in refreshed
    assert "بيوافق" not in refreshed  # the "a person still has to approve" wording is gone
    assert "500.00" in refreshed
    assert refreshed.count("ch_yr_2611a") == 1 and refreshed.count("ch_yr_2611b") == 1
    assert refreshed.count("500.00") == 1
    assert refreshed.rstrip().endswith(SIGN_OFF_AR)


def test_the_reply_keeps_its_own_shape():
    refreshed = refresh_refund_statement(
        _reply_ar(), DUPLICATE, status="pending_settlement", approved=True
    )
    assert refreshed.splitlines()[0] == "مرحباً ياسمين،"
    assert "نعتذر عن الخصم المزدوج." in refreshed


def test_a_settled_refund_says_the_money_is_back():
    refreshed = refresh_refund_statement(_reply_ar(), DUPLICATE, status="settled", approved=True)
    assert "والمبلغ رجع لك" in refreshed
    assert "مرحلة التحويل" not in refreshed


def test_a_refund_that_ran_without_approval_is_not_described_as_approved():
    refreshed = refresh_refund_statement(
        _reply_ar(), DUPLICATE, status="pending_settlement", approved=False
    )
    assert "تم تنفيذ استرداد" in refreshed
    assert "تمت الموافقة" not in refreshed


def test_the_model_wording_of_the_live_run_is_replaced_in_place():
    """The real reply on NT-3027 carried the model's own sentence, not ours."""
    model_sentence = (
        "لاحظي أن استرداد مبلغ 500.00 جنيه مصري بخصوص الخصمين ch_yr_2611a و ch_yr_2611b جارٍ "
        "والموافقة عليه من قِبل أحد الموظفين قبل تحويل المبلغ."
    )
    reply = f"مرحباً ياسمين،\n\nنعتذر عن الخصم المزدوج.\n\n{model_sentence}\n\n{SIGN_OFF_AR}"
    refreshed = refresh_refund_statement(
        reply, DUPLICATE, status="pending_settlement", approved=True
    )
    assert "جارٍ والموافقة عليه" not in refreshed
    assert "تمت الموافقة على استرداد 500.00 EGP" in refreshed
    assert refreshed.count("ch_yr_2611a") == 1


def test_a_reply_without_the_refund_gets_it_above_the_sign_off():
    reply = f"مرحباً ياسمين،\n\nنعتذر عن الخصم المزدوج.\n\n{SIGN_OFF_AR}"
    refreshed = refresh_refund_statement(
        reply, DUPLICATE, status="pending_settlement", approved=True
    )
    assert "تمت الموافقة على استرداد 500.00 EGP" in refreshed
    assert refreshed.rstrip().endswith(SIGN_OFF_AR)
    assert refreshed.index("تمت الموافقة") < refreshed.index("مع تحياتنا")


def test_an_english_reply_gets_english_wording():
    reply = f"Hi Yasmin,\n\n{refund_statement(DUPLICATE)}\n\n{SIGN_OFF_EN}"
    refreshed = refresh_refund_statement(
        reply, DUPLICATE, status="pending_settlement", approved=True
    )
    assert "has been approved" in refreshed
    assert "a team member approves it" not in refreshed
    assert "تمت الموافقة" not in refreshed


def test_no_duplicate_means_no_change():
    assert refresh_refund_statement(_reply_ar(), None) == _reply_ar()


def test_the_statement_names_both_charges_and_the_amount_in_every_state():
    for status in ("", "pending_settlement", "settled"):
        for approved in (True, False):
            text = refund_after_approval_statement(
                DUPLICATE, status=status, approved=approved, arabic=True
            )
            assert "500.00" in text and "ch_yr_2611a" in text and "ch_yr_2611b" in text


def test_an_english_reply_that_quotes_arabic_words_keeps_english_wording():
    """The offline reply is English and quotes the customer's Arabic subject: the majority decides."""
    reply = f"Hi Yasmin,\n\nThanks for getting in touch about: اتخصم مني مرتين\n\n{SIGN_OFF_EN}"
    refreshed = refresh_refund_statement(
        reply, DUPLICATE, status="pending_settlement", approved=True
    )
    assert "has been approved" in refreshed
    assert "تمت الموافقة" not in refreshed
