"""The steps block belongs to a fault, it is written to the customer, and we never guess.

CD-3131, live: "انتو بتقدمو باقات ايه؟" (a question about the plans) came back as a plain answer
with a "الخطوات المقترحة:" list under it, lifted out of the articles. The list was not the support
team's runbook (0044 closed that path), but the heading was the phrase the console uses for the
team's own procedure, and a question needs no steps at all.

Three doors are shut here:

* a reply to a question carries no steps block, and the model is handed none either;
* the heading is written to the customer, not the team;
* our runbook notes stay out of the reply prompt, and memory records the customer's steps instead
  of the team's, so the runbook cannot come back to a customer through memory;
* a question nothing answers gets the same "I don't want to guess" sentence the portal's question
  route gives, instead of a reply written from the model's own knowledge.
"""

from contextlib import asynccontextmanager

from app.core.llm import StructuredResult
from app.schemas.common import Category, Severity
from app.schemas.workflow import (
    Classification,
    CustomerContext,
    Diagnosis,
    EvidenceItem,
    ReplyDraft,
    TokenUsage,
)

from agents.nodes import resolution as resolution_node
from agents.prompts import NO_ANSWER_AR, NO_ANSWER_EN, memory_facts
from agents.specialists import resolution as resolution_module
from agents.specialists.resolution import (
    STEP_HEADING_ARABIC,
    ResolutionAgent,
    wants_steps,
)

#: The live ticket: a question about the plans, and the article text the reply carried.
QUESTION = "انتو بتقدمو باقات ايه ؟"
QUESTION_REPLY = (
    "مرحباً أمين، نقدم باقات متنوعة تشمل باقات البيت والأعمال، مع باقة IP ثابتة شهرية "
    "وتخصصات مختلفة مثل التجوال الدولي. تفاصيل كل باقة موجودة في التطبيق."
)
FAULT = "النت مش شغال عندي من الصبح ومحتاج حل."
FAULT_REPLY = "مرحباً أمين، آسفين على الانقطاع. الخط فيه مشكلة في منطقتك وهنشرحلك اللي تعمله."
CUSTOMER_STEPS = [
    "راجع الكوتة المتبقية لديك في التطبيق لمعرفة حالة استهلاكك.",
    "افصل الراوتر ٣٠ ثانية وشغله تاني.",
]
TEAM_STEPS = ["راجع الأعطال النشطة في منطقة العميل", "احجز فني لو الخط فيه عطل"]
MEMORY = [
    {"kind": "past_issue", "content": "النت قاطع", "ticket": "CD-3129"},
    {"kind": "troubleshooting", "content": "راجع حالة الخط على الـ OLT", "ticket": "CD-3129"},
    {"kind": "note", "content": "Resolution: فني اتبعت", "ticket": "CD-3129"},
]
EVIDENCE = [
    EvidenceItem(
        id="ev-1",
        title="الباقات",
        source="kb://plan-upgrades-and-downgrades#الباقات",
        snippet="الباقات المتاحة وأسعارها",
        score=0.8,
        url="",
        article_id="plan-upgrades-and-downgrades",
    )
]


def _context(memory: list[dict] | None = None) -> CustomerContext:
    return CustomerContext(
        customer={
            "id": "cus-1",
            "name": "Amin Sherif",
            "email": "amin@example.com",
            "plan": "free",
        },
        memory=MEMORY if memory is None else memory,
        memory_notes=[
            f"{note['kind']}: {note['content']}" for note in (MEMORY if memory is None else memory)
        ],
    )


def _capture(monkeypatch, reply: str) -> dict:
    captured: dict = {}

    async def fake_call(schema, *, system, user, offline, agent):
        captured["user"] = user
        captured["offline"] = offline
        return StructuredResult(
            ReplyDraft(summary="s", customer_reply=reply, internal_notes="n"), TokenUsage(), 0
        )

    monkeypatch.setattr(resolution_module, "call_structured", fake_call)
    return captured


def _diagnosis() -> Diagnosis:
    return Diagnosis(
        probable_causes=["Not enough detail yet to name a cause"],
        steps=TEAM_STEPS,
        customer_steps=CUSTOMER_STEPS,
    )


async def _run(*, subject, body, category, evidence=None, newest=None):
    return (
        await ResolutionAgent().run(
            ticket_id="ticket-1",
            subject=subject,
            body=body,
            classification=Classification(category=category, summary="plans"),
            severity=Severity.MEDIUM,
            context=_context(),
            diagnosis=_diagnosis(),
            evidence=EVIDENCE if evidence is None else evidence,
            newest_customer_text=newest,
        )
    ).output


async def test_a_question_gets_no_steps_block(monkeypatch):
    """The live defect: an answer to a question, with a list under it."""
    captured = _capture(monkeypatch, QUESTION_REPLY)
    plan = await _run(subject=QUESTION, body=QUESTION, category=Category.OTHER)

    assert plan.customer_reply.startswith("مرحباً أمين")
    assert STEP_HEADING_ARABIC not in plan.customer_reply
    assert "الخطوات المقترحة" not in plan.customer_reply
    for step in CUSTOMER_STEPS:
        assert step not in plan.customer_reply
    # ... and the model was never handed them, so it cannot write them itself.
    assert "Steps:" not in captured["user"]


async def test_a_fault_keeps_its_steps(monkeypatch):
    _capture(monkeypatch, FAULT_REPLY)
    plan = await _run(subject="النت مش شغال", body=FAULT, category=Category.OTHER)

    assert STEP_HEADING_ARABIC in plan.customer_reply
    for step in CUSTOMER_STEPS:
        assert step in plan.customer_reply
    for step in TEAM_STEPS:
        assert step not in plan.customer_reply


async def test_the_heading_speaks_to_the_customer():
    """The old phrase is the one the console used for the team's own procedure."""
    assert "الخطوات المقترحة" not in STEP_HEADING_ARABIC
    assert "الخطوات" in STEP_HEADING_ARABIC


def test_the_rule_reads_the_category_and_the_words():
    # A category that says what is wrong keeps its steps, even when it is phrased as a question.
    assert wants_steps(Category.BILLING, "الفاتورة اتخصمت مرتين، أعمل ايه؟")
    assert wants_steps(Category.FEATURE_REQUEST, "Any chance you could add a dark mode?")
    # A question that asks for one fact gets the answer and no list, whatever its category
    # (CD-3132: "How much is extra data?" came back with a payment walkthrough).
    assert not wants_steps(Category.BILLING, "عايز أعرف فاتورتي كام")
    # OTHER is the bucket for "we could not name it": there the words decide.
    assert wants_steps(Category.OTHER, "النت قاطع من الصبح")
    assert wants_steps(Category.OTHER, "الشبكة مش شغالة عندي")
    assert wants_steps(Category.OTHER, "ليه النت فاصل؟")
    assert not wants_steps(Category.OTHER, QUESTION)


async def test_the_offline_reply_has_no_steps_for_a_question(monkeypatch):
    """Demo mode and the tests run on the offline reply, so the rule holds there too."""
    captured: dict = {}

    async def fake_call(schema, *, system, user, offline, agent):
        captured["offline"] = offline
        return StructuredResult(offline(), TokenUsage(), 0)

    monkeypatch.setattr(resolution_module, "call_structured", fake_call)
    plan = await _run(subject=QUESTION, body=QUESTION, category=Category.OTHER)

    assert "Here is what we suggest" not in plan.customer_reply
    assert STEP_HEADING_ARABIC not in plan.customer_reply


async def test_a_question_nothing_answers_is_never_guessed(monkeypatch):
    """No article, nothing broken: the same sentence the portal's question route gives."""
    captured = _capture(monkeypatch, "باقة IP ثابتة سعرها ٢٠٠ جنيه في الشهر.")
    plan = await _run(subject=QUESTION, body=QUESTION, category=Category.OTHER, evidence=[])

    assert plan.customer_reply == NO_ANSWER_AR
    assert "user" not in captured, "the model was asked to write a reply it had nothing for"
    assert NO_ANSWER_EN != NO_ANSWER_AR


def test_our_runbook_notes_stay_out_of_the_reply_facts():
    context = _context()
    everything = memory_facts(context)
    assert "troubleshooting" in everything

    without = memory_facts(context, skip_kinds=("troubleshooting",))
    assert "راجع حالة الخط على الـ OLT" not in without
    assert "النت قاطع" in without
    assert "Resolution: فني اتبعت" in without


async def test_memory_records_the_customers_steps_not_the_teams(monkeypatch):
    captured: dict = {}

    class FakeMemory:
        def __init__(self, session):
            self.session = session

        async def record_resolution(
            self,
            customer_id,
            ticket_id,
            *,
            issue_summary,
            troubleshooting_steps,
            resolution_summary,
        ):
            captured["steps"] = list(troubleshooting_steps)

    class FakeScope:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *exc):
            return False

    class FakeTracer:
        @asynccontextmanager
        async def node(self, name):
            yield

    monkeypatch.setattr(resolution_node, "MemoryService", FakeMemory)
    monkeypatch.setattr(resolution_node.database, "session_scope", lambda: FakeScope())
    monkeypatch.setattr(resolution_node, "tracer_for", lambda state: FakeTracer())

    state = {
        "workflow_id": "wf-1",
        "ticket_id": "ticket-1",
        "customer_id": "cus-1",
        "classification": {"category": "other", "summary": "plans", "severity": "medium"},
        "diagnosis": _diagnosis().model_dump(mode="json"),
        "resolution_plan": {
            "summary": "answered",
            "customer_reply": "مرحباً",
            "internal_notes": "",
            "actions": [],
        },
    }
    await resolution_node.memory_update(state)

    assert captured["steps"] == CUSTOMER_STEPS


def test_the_prompts_forbid_guessing():
    """The live porting ticket: an invented "Porting Code" and steps the article never names."""
    from agents.prompts import DIAGNOSIS_PROMPT, REPLY_PROMPT

    assert "do not fill the gap from your own knowledge" in REPLY_PROMPT
    assert "a person from the team will follow up" in REPLY_PROMPT
    assert "Never name a code, a fee, a price" in DIAGNOSIS_PROMPT


def test_the_two_routes_use_the_same_wording():
    """followup.py keeps its own copy of the sentence (this patch does not touch that file), so
    the two copies are checked here: a hand-over that reads two ways is two promises."""
    from agents.prompts import NO_ANSWER_AR, NO_ANSWER_EN
    from agents.specialists import followup

    assert followup._NO_ANSWER == NO_ANSWER_EN
    assert followup._NO_ANSWER_AR == NO_ANSWER_AR
