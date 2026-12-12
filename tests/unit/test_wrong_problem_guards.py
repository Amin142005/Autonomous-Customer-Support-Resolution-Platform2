"""0041: the reply is built from the problem the customer has now, and only from what they said.

Five defects the four-scenario run exposed, each one here as a test:

* the model was handed the playbook's staff-only steps ("Submit any refund for human approval") as
  material for a customer reply, although the reply prompt forbids our own work in it;
* our own reply was read back as if the customer had written it, so the English refund sentence
  planned the same 500 EGP refund again on the next run of the ticket;
* a follow-up about a new problem was classified by a keyword in the message the ticket was opened
  with, so a network question inside a money ticket was answered as a money problem;
* the Arabic account-takeover sentence escalated to the security team but its category stayed
  ``other``, so the reply was built from unrelated articles;
* an escalated run sent the customer nothing at all.
"""

from types import SimpleNamespace

import pytest
from app.core.llm import StructuredResult
from app.schemas.common import Category, Severity
from app.schemas.workflow import Classification, CustomerContext, Diagnosis, ReplyDraft, TokenUsage

from agents import rules
from agents.nodes.common import customer_text, latest_customer_message
from agents.specialists import ResolutionAgent
from agents.specialists import resolution as resolution_module
from agents.specialists import supervisor as supervisor_module
from agents.specialists.supervisor import SupervisorAgent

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

MONEY_TICKET = "اتخصمت مني 500 جنيه مرتين على نفس الفاتورة، وعايز فلوسي ترجع"
MONEY_BODY = "الفلوس اتخصمت من الكارت مرتين لنفس الفاتورة يوم ٣. عايز الفلوس الزيادة ترجع."
NETWORK_QUESTION = "النت فاصل من الصبح عندي، أعمل إيه؟"
NO_SIGNAL_FOLLOW_UP = "لسه زي ما هو"
SECURITY_COMPLAINT = "حد دخل على حسابي وغير الباسورد"


def _context(charges=None) -> CustomerContext:
    return CustomerContext(
        customer={
            "id": "customer-1",
            "name": "Yasmin Rashed",
            "email": "yasmin.rashed34@example.com",
            "plan": "pro",
        },
        charges=charges or [],
    )


@pytest.fixture
def model_says(monkeypatch):
    """Make the supervisor see whatever the model would have answered."""

    def _install(category: Category, confidence: float = 0.8):
        async def fake_call_structured(schema, *, system, user, offline, agent="agent"):
            answer = Classification(
                category=category, summary="Model summary", confidence=confidence
            )
            return SimpleNamespace(output=answer, usage=None, duration_ms=0)

        monkeypatch.setattr(supervisor_module, "call_structured", fake_call_structured)

    return _install


@pytest.fixture
def capture_reply_prompt(monkeypatch):
    """Capture the user message the resolution agent hands the model, and answer with a draft."""

    def _install(
        reply: str = "Hi Yasmin,\n\nThanks for getting in touch.\n\nBest regards,\nSupport",
    ):
        captured: dict[str, str] = {}

        async def fake_call(schema, *, system, user, offline, agent):
            captured["user"] = user
            return StructuredResult(
                ReplyDraft(summary="summary", customer_reply=reply, internal_notes="notes"),
                TokenUsage(),
                0,
            )

        monkeypatch.setattr(resolution_module, "call_structured", fake_call)
        return captured

    return _install


# ---- 1. our own steps never reach the model as reply material -------------------------------


async def test_the_model_is_not_handed_the_staff_only_steps(capture_reply_prompt):
    """0041 filtered the team's steps by keyword; 0044 stopped handing them over at all."""
    captured = capture_reply_prompt()
    await ResolutionAgent().run(
        ticket_id="ticket-1",
        subject="النت فاصل",
        body="النت فاصل من الصبح.",
        classification=Classification(category=Category.API_FAILURE, summary="internet down"),
        severity=Severity.MEDIUM,
        context=_context(),
        diagnosis=Diagnosis(
            probable_causes=["The router is offline"],
            steps=[
                "Check the LOS/PON lights on the line",
                "Submit any refund for human approval",
                "Hand over to the security team",
            ],
            customer_steps=["Restart the router and wait two minutes"],
        ),
        evidence=[],
    )
    assert "Restart the router and wait two minutes" in captured["user"]
    assert "Check the LOS/PON lights on the line" not in captured["user"]
    assert "Submit any refund for human approval" not in captured["user"]
    assert "Hand over to the security team" not in captured["user"]


# ---- 2. our own reply is not a new refund request --------------------------------------------


def _plan_tools(text: str) -> list[str]:
    return [
        action.tool
        for action in resolution_module.plan_actions(
            ticket_id="ticket-1",
            text=text,
            classification=Classification(category=Category.BILLING, summary="charged twice"),
            severity=Severity.MEDIUM,
            context=_context(CHARGES),
        )
    ]


def test_our_own_refund_sentence_reads_as_a_new_request_when_the_rules_see_it():
    """The defect, kept as a test: this is what the conversation did before the fix."""
    conversation = f"{MONEY_BODY}\n\n[Our reply]\n{resolution_module.refund_statement(DUPLICATE)}"
    assert "create_refund_request" in _plan_tools(conversation)


def test_our_own_reply_alone_reads_as_a_money_request_when_the_rules_see_it():
    assert rules.rule_money_intent(resolution_module.refund_statement(DUPLICATE)) is True
    # With the customer's own words the agent now reads, a follow-up that says nothing about money
    # asks for no refund.
    assert rules.rule_money_intent(NETWORK_QUESTION) is False


async def test_a_follow_up_after_the_refund_reply_plans_no_second_refund(capture_reply_prompt):
    capture_reply_prompt()
    our_reply = resolution_module.refund_statement(DUPLICATE)
    plan = (
        await ResolutionAgent().run(
            ticket_id="ticket-1",
            subject="اتخصم مني مرتين",
            body=f"{MONEY_BODY}\n\n[Our reply]\n{our_reply}\n\n[Customer follow-up]\n{NETWORK_QUESTION}",
            classification=Classification(category=Category.BILLING, summary="charged twice"),
            severity=Severity.MEDIUM,
            context=_context(CHARGES),
            diagnosis=Diagnosis(
                probable_causes=["The same bill was charged twice"], steps=["Check the invoice"]
            ),
            evidence=[],
            rule_text=f"اتخصم مني مرتين\n{MONEY_BODY}\n\n{NETWORK_QUESTION}",
            refund_already_requested=True,
        )
    ).output
    # The customer asked for the money back once, in the message the ticket was opened with, and
    # that refund is already on the ticket: the follow-up plans no second refund, and a person
    # checks what happened to the first one.
    assert [action.tool for action in plan.actions] == ["update_ticket", "create_escalation"]


def test_a_ticket_that_already_carries_a_refund_never_plans_a_second_one():
    tools = [
        action.tool
        for action in resolution_module.plan_actions(
            ticket_id="ticket-1",
            text=MONEY_BODY,
            classification=Classification(category=Category.BILLING, summary="charged twice"),
            severity=Severity.MEDIUM,
            context=_context(CHARGES),
            refund_already_requested=True,
        )
    ]
    assert "create_refund_request" not in tools
    assert "create_escalation" in tools


# ---- 3. the newest customer message leads the category --------------------------------------


async def test_a_network_follow_up_is_not_classified_by_the_money_message(model_says):
    model_says(Category.API_FAILURE)
    result = await SupervisorAgent().understand(
        MONEY_TICKET,
        f"{MONEY_TICKET}\n\n[Customer follow-up]\n{NETWORK_QUESTION}",
        focus=NETWORK_QUESTION,
    )
    assert result.output.category is Category.API_FAILURE
    assert result.output.source == "model"


async def test_without_the_newest_message_the_money_keyword_wins(model_says):
    """The defect, kept as a test: the whole conversation is still read this way when it must be."""
    model_says(Category.API_FAILURE)
    result = await SupervisorAgent().understand(
        MONEY_TICKET, f"{MONEY_TICKET}\n\n[Customer follow-up]\n{NETWORK_QUESTION}"
    )
    assert result.output.category is Category.BILLING
    assert result.output.source == "rules"


async def test_a_follow_up_with_no_signal_of_its_own_is_left_to_the_model(model_says):
    """ "Still the same" carries no keyword of its own: the model reads the thread."""
    model_says(Category.BILLING)
    result = await SupervisorAgent().understand(
        MONEY_TICKET,
        f"{MONEY_TICKET}\n\n[Customer follow-up]\n{NO_SIGNAL_FOLLOW_UP}",
        focus=NO_SIGNAL_FOLLOW_UP,
    )
    assert result.output.category is Category.BILLING
    assert result.output.source == "model"


async def test_without_a_model_the_summary_is_the_newest_message():
    """DEMO_MODE: no model, so the reply's one line must not name the problem the ticket opened
    with when the customer has moved on."""
    result = await SupervisorAgent().understand(
        MONEY_TICKET,
        f"{MONEY_TICKET}\n\n[Customer follow-up]\n{NETWORK_QUESTION}",
        focus=NETWORK_QUESTION,
    )
    assert "النت" in result.output.summary
    assert "اتخصمت" not in result.output.summary


# ---- 4. an Arabic account takeover is a security ticket -------------------------------------


def test_the_arabic_account_takeover_sentence_is_a_security_category():
    assert rules.rule_category(SECURITY_COMPLAINT) is Category.SECURITY


async def test_a_security_complaint_is_classified_and_not_left_as_other(model_says):
    model_says(Category.OTHER)
    result = await SupervisorAgent().understand(SECURITY_COMPLAINT, SECURITY_COMPLAINT)
    assert result.output.category is Category.SECURITY
    assert result.output.source == "rules"


# ---- 5. the customer's words, separated from ours -------------------------------------------


def test_customer_text_and_the_newest_message():
    state = {
        "body": MONEY_BODY,
        "conversation": [
            {"sender": "system", "name": "CloudDesk AI", "body": "We have asked for a refund."},
            {"sender": "customer", "name": "Yasmin", "body": NETWORK_QUESTION},
        ],
    }
    assert latest_customer_message(state) == NETWORK_QUESTION
    assert customer_text(state) == f"{MONEY_BODY}\n\n{NETWORK_QUESTION}"
    assert "refund" not in customer_text(state)
    # The opening message is the ticket itself, not a follow-up.
    assert latest_customer_message({"body": MONEY_BODY}) == ""
    assert customer_text({"body": MONEY_BODY}) == MONEY_BODY


# ---- 6. an escalated run says one thing, and it is our sentence ------------------------------


def test_the_escalation_acknowledgement_is_written_by_us_in_the_reply_language(monkeypatch):
    monkeypatch.setattr(
        resolution_module, "get_settings", lambda: SimpleNamespace(company_name="NileTel")
    )
    english = resolution_module.escalation_acknowledgement(
        first_name="Yasmin", summary="charged twice", arabic=False
    )
    assert english.startswith("Hi Yasmin,")
    assert "specialist team" in english and "charged twice" in english
    assert english.rstrip().endswith("NileTel Support")

    arabic = resolution_module.escalation_acknowledgement(
        first_name="سارة", summary="حد دخل على حسابي", arabic=True
    )
    assert "فريق متخصص" in arabic and "NileTel" in arabic


async def test_the_offline_reply_signs_with_the_company_this_deployment_speaks_for(monkeypatch):
    monkeypatch.setattr(
        resolution_module, "get_settings", lambda: SimpleNamespace(company_name="NileTel")
    )
    plan = (
        await ResolutionAgent().run(
            ticket_id="ticket-1",
            subject="النت فاصل",
            body="النت فاصل من الصبح.",
            classification=Classification(category=Category.API_FAILURE, summary="internet down"),
            severity=Severity.MEDIUM,
            context=_context(),
            diagnosis=Diagnosis(
                probable_causes=["The router is offline"], steps=["Restart the router"]
            ),
            evidence=[],
        )
    ).output
    assert plan.customer_reply.rstrip().endswith("NileTel Support")
