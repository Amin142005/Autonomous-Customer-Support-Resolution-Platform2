"""The customer reply is what the customer reads, so the support team's own steps stay out of it.

The troubleshooting playbook is written for staff ("Submit any refund for human approval",
"Hand over to the security team"). ``_ground_response`` appends the steps the model left out, so
the filter runs first.
"""

import pytest

from agents.specialists import resolution as resolution_module
from agents.specialists.resolution import customer_safe_steps


@pytest.mark.parametrize(
    "step",
    [
        "Submit any refund for human approval",
        "Confirm the outcome to the customer",
        "Share the incident status with the customer",
        "Hand over to the privacy team before any deletion",
        "Hand over to the security team to review the sign-in logs",
        "Escalate to the billing team",
        "Assign the ticket to an on-call engineer",
    ],
)
def test_staff_steps_are_dropped(step):
    assert customer_safe_steps([step]) == []


@pytest.mark.parametrize(
    "step",
    [
        "Ask the user to retry in a private window after clearing cookies",
        "Add exponential backoff and spread calls over a longer window",
        "Suggest removing data the customer no longer needs",
        "Reconnect and re-select the destination",
    ],
)
def test_customer_steps_are_kept(step):
    assert customer_safe_steps([step]) == [step]


def test_arabic_staff_and_customer_steps():
    staff = "\u064a\u062a\u0645 \u062a\u0635\u0639\u064a\u062f \u0627\u0644\u062a\u0630\u0643\u0631\u0629"
    staff += " \u0644\u0644\u0642\u0633\u0645 \u0627\u0644\u0645\u0627\u0644\u064a"
    customer = "\u0627\u0639\u0645\u0644 \u0631\u064a\u0633\u062a\u0627\u0631\u062a \u0644\u0644\u0631\u0627\u0648\u062a\u0631"
    assert customer_safe_steps([staff]) == []
    assert customer_safe_steps([customer]) == [customer]


def test_the_filter_ignores_case():
    assert customer_safe_steps(["SUBMIT ANY REFUND FOR HUMAN APPROVAL"]) == []


def test_a_reply_is_untouched_when_no_safe_step_is_missing():
    reply = "Hi Ahmed,\n\n- Power cycle the router for 30 seconds"
    assert resolution_module._ground_response(reply, []) == reply
    assert resolution_module._ground_response(reply, ["Power cycle the router"]) == reply


def test_only_the_safe_steps_are_appended():
    reply = "Hi Ahmed, we are on it."
    steps = [
        "Power cycle the router for 30 seconds",
        "Submit any refund for human approval",
    ]
    grounded = resolution_module._ground_response(reply, customer_safe_steps(steps))
    assert "Power cycle the router for 30 seconds" in grounded
    assert "human approval" not in grounded
    assert grounded.startswith(reply)
