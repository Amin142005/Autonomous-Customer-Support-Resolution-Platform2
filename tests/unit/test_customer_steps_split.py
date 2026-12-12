"""0044: the team's procedure and the customer's steps are two different lists.

A live run showed the failure this closes. A one-line complaint got a reply ending in a section
headed "الخطوات المقترحة" carrying the support team's own procedure (check the outage board, check
the LOS/PON lights, book a technician). The heading was ours, the steps were the diagnosis, and the
filter in front of the customer was a keyword blocklist that a team step walks straight through.

Now the diagnosis carries both lists, and only ``customer_steps`` is allowed near a reply.
"""

from types import SimpleNamespace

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

from agents.specialists import resolution as resolution_module
from agents.specialists import troubleshooting as troubleshooting_module
from agents.specialists.resolution import ResolutionAgent
from agents.specialists.troubleshooting import CUSTOMER_PLAYBOOKS, PLAYBOOKS, TroubleshootingAgent

#: The exact steps the live run leaked: the article's team procedure, in Arabic.
LIVE_TEAM_STEPS = [
    "راجع الأعطال النشطة في منطقة العميل",
    "راجع حالة الخط (شغال ولا موقوف)",
    "اعمل ريستارت وافحص لمبات LOS/PON",
    "احجز فني لو الخط فيه عطل",
]
LIVE_CUSTOMER_STEPS = [
    "افصل الراوتر ٣٠ ثانية وشغله تاني",
    "بص على لمبة LOS لو لسه حمراء ابعتلنا صورة",
]


def _context() -> CustomerContext:
    return CustomerContext(
        customer={"id": "cus-1", "name": "Amin Sherif", "email": "amin@example.com", "plan": "pro"}
    )


@pytest.fixture
def capture_reply_prompt(monkeypatch):
    def _install(
        reply: str = "أهلاً أمين،\n\nآسفين على المشكلة، وهنشرحلك الخطوات.\n\nمع تحياتنا،\nفريق دعم NileTel",
    ):
        captured: dict[str, str] = {}

        async def fake_call(schema, *, system, user, offline, agent):
            captured["user"] = user
            return StructuredResult(
                ReplyDraft(summary="s", customer_reply=reply, internal_notes="n"), TokenUsage(), 0
            )

        monkeypatch.setattr(resolution_module, "call_structured", fake_call)
        return captured

    return _install


def test_every_category_has_a_customer_list_written_for_customers():
    for category in PLAYBOOKS:
        steps = CUSTOMER_PLAYBOOKS.get(category)
        assert steps, f"{category} has no customer steps"
        for step in steps:
            assert not resolution_module._is_staff_step(step), f"team step in {category}: {step}"


async def test_the_offline_diagnosis_keeps_the_two_lists_apart():
    diagnosis = (
        await TroubleshootingAgent().run(
            subject="النت فاصل",
            body="النت فاصل من الصبح.",
            category=Category.OTHER,
            context=_context(),
        )
    ).output
    assert diagnosis.steps and diagnosis.customer_steps
    assert not set(diagnosis.steps) & set(diagnosis.customer_steps)
    for step in diagnosis.customer_steps:
        assert not resolution_module._is_staff_step(step), step


async def test_a_model_that_names_no_customer_steps_does_not_get_to_borrow_the_teams(monkeypatch):
    async def fake_call(schema, *, system, user, offline, agent):
        return StructuredResult(
            Diagnosis(
                probable_causes=["Line fault"],
                steps=["Check the line status on the OLT", "Book a technician"],
                customer_steps=[],
            ),
            TokenUsage(),
            0,
        )

    monkeypatch.setattr(troubleshooting_module, "call_structured", fake_call)
    diagnosis = (
        await TroubleshootingAgent().run(
            subject="النت فاصل",
            body="النت فاصل من الصبح.",
            category=Category.OTHER,
            context=_context(),
        )
    ).output
    assert diagnosis.steps == ["Check the line status on the OLT", "Book a technician"]
    assert diagnosis.customer_steps == CUSTOMER_PLAYBOOKS[Category.OTHER]


async def test_the_live_case_team_steps_never_reach_the_reply(capture_reply_prompt):
    """The exact live defect: a reply with no steps, and a diagnosis whose team steps used to be
    appended under our own "الخطوات المقترحة" heading."""
    captured = capture_reply_prompt()
    plan = (
        await ResolutionAgent().run(
            ticket_id="ticket-1",
            subject="النت فاصل",
            body="النت فاصل من الصبح.",
            classification=Classification(category=Category.OTHER, summary="internet down"),
            severity=Severity.MEDIUM,
            context=_context(),
            diagnosis=Diagnosis(
                probable_causes=["Not enough detail yet to name a cause"],
                steps=LIVE_TEAM_STEPS,
                customer_steps=LIVE_CUSTOMER_STEPS,
            ),
            evidence=[],
        )
    ).output
    for step in LIVE_CUSTOMER_STEPS:
        assert step in plan.customer_reply, f"a customer step went missing: {step}"
    for step in LIVE_TEAM_STEPS:
        assert step not in plan.customer_reply, f"a team step reached the customer: {step}"
    # ... and the model was never handed them either, so it cannot paraphrase them.
    for step in LIVE_TEAM_STEPS:
        assert step not in captured["user"]


async def test_a_customer_step_that_is_still_team_work_is_filtered_out(capture_reply_prompt):
    """The second filter stays: the customer list is the model's, and it can still be wrong."""
    capture_reply_prompt()
    plan = (
        await ResolutionAgent().run(
            ticket_id="ticket-1",
            subject="اتخصم مرتين",
            body="اتخصمت مرتين وعايز فلوسي ترجع.",
            classification=Classification(category=Category.BILLING, summary="charged twice"),
            severity=Severity.MEDIUM,
            context=_context(),
            diagnosis=Diagnosis(
                probable_causes=["The same bill was charged twice"],
                steps=["Check the billing cycle for a duplicate charge"],
                customer_steps=[
                    "قارن المبلغ اللي في الفاتورة بباقتك",
                    "Send any refund for human approval",
                ],
            ),
            evidence=[],
        )
    ).output
    assert "قارن المبلغ اللي في الفاتورة بباقتك" in plan.customer_reply
    assert "Send any refund for human approval" not in plan.customer_reply


async def test_the_offline_reply_uses_the_customer_list_only():
    """With no model the reply is English, so the steps are the English customer ones."""
    team_steps = ["Check the LOS/PON lights on the line", "Book a technician"]
    customer_steps = ["Unplug the router for 30 seconds and turn it back on"]
    plan = (
        await ResolutionAgent().run(
            ticket_id="ticket-1",
            subject="Internet down",
            body="No internet since morning.",
            classification=Classification(category=Category.OTHER, summary="internet down"),
            severity=Severity.MEDIUM,
            context=_context(),
            diagnosis=Diagnosis(
                probable_causes=["Not enough detail yet to name a cause"],
                steps=team_steps,
                customer_steps=customer_steps,
            ),
            evidence=[],
        )
    ).output
    for step in customer_steps:
        assert step in plan.customer_reply
    for step in team_steps:
        assert step not in plan.customer_reply


def test_a_diagnosis_without_customer_steps_is_still_valid():
    """States saved before 0044 carry no customer list; the model still validates."""
    old = Diagnosis(probable_causes=["Line fault"], steps=["Check the line status"])
    assert old.customer_steps == []
    assert old.customer_numbered() == []
    assert SimpleNamespace(**old.model_dump()).steps == ["Check the line status"]
