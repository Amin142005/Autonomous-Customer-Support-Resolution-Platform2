"""The follow-up gate: what the newest message wants, before anything runs (0039).

A follow-up used to be either a message the small-talk list recognised or a full workflow run, and
that run answers the ticket's opening problem. So "what is the name of this company" inside an
outage ticket came back as the outage diagnosis a second time (CD-3027). These tests pin down the
rule that closes it: a message that describes no problem is never a run.
"""

import pytest
from app.core.llm import LLMError
from app.schemas.workflow import TokenUsage

from agents.specialists import followup as followup_module
from agents.specialists.followup import (
    KIND_COMPANY,
    KIND_IDENTITY,
    KIND_PROBLEM,
    KIND_QUESTION,
    KIND_UNCLEAR,
    QuestionAgent,
    canned_reply,
    followup_kind,
)
from agents.specialists.small_talk import small_talk_kind

HIS_SENTENCE = "what is the name of this company"


# --------------------------------------------------------------- what the message is
def test_his_sentence_is_a_company_question_not_a_problem():
    assert followup_kind(HIS_SENTENCE) == KIND_COMPANY
    assert followup_kind("what's the company name") == KIND_COMPANY
    assert followup_kind("which company is this") == KIND_COMPANY


def test_the_same_question_in_arabic_is_a_company_question():
    for message in ("اسم الشركة ايه", "ما هو اسم الشركة", "اسم الشركه ايه؟", "إنتوا شركة إيه؟"):
        assert followup_kind(message) == KIND_COMPANY, message


def test_who_am_i_talking_to_is_identity():
    assert followup_kind("who am i talking to") == KIND_IDENTITY
    assert followup_kind("من بتكلم") == KIND_IDENTITY
    assert followup_kind("who are you") == KIND_IDENTITY


def test_a_question_about_us_is_a_question_not_the_old_problem():
    """These used to run the whole workflow and answer the ticket's opening problem again."""
    for message in ("امتى بتقفلوا؟", "هل الباقة بتتجدد لوحدها؟", "when do you close?"):
        assert followup_kind(message) == KIND_QUESTION, message


def test_a_message_that_describes_a_problem_still_runs():
    for message in (
        "النت لسه فاصل عندي",
        "لسه زي ما هو",
        "شكراً، بس النت لسه فاصل",
        "the internet is down again",
        "it is also slow this morning",
        "عايز ألغي الخط",
        "هل النت فاصل عندكم؟",  # a question that names a fault is still a problem
        "الراوتر بيفصل كل شوية",
    ):
        assert followup_kind(message) == KIND_PROBLEM, message


def test_small_talk_keeps_its_own_kinds():
    assert followup_kind("شكراً") == "thanks"
    assert followup_kind("hello") == "greeting"
    assert followup_kind("تمام") == "closing"
    # the old matcher is unchanged for the messages it already handled
    assert small_talk_kind("انت اسمك ايه") == "identity"


def test_nothing_recognisable_is_unclear_rather_than_a_run():
    assert followup_kind("") == KIND_UNCLEAR
    assert followup_kind("   ") == KIND_UNCLEAR
    assert followup_kind("بلاش كلام") == KIND_UNCLEAR


# --------------------------------------------------------------- what the customer reads
def test_the_company_answer_names_the_company_not_the_assistant():
    english = canned_reply(KIND_COMPANY, text=HIS_SENTENCE, company="NileTel")
    assert "NileTel" in english
    assert "support assistant" not in english

    arabic = canned_reply(KIND_COMPANY, text="اسم الشركة ايه", company="NileTel")
    assert "NileTel" in arabic and "دعم" in arabic


def test_the_company_name_comes_from_the_settings(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "company_name", "NileTel", raising=False)
    assert "NileTel" in canned_reply(KIND_COMPANY, text=HIS_SENTENCE)


def test_a_problem_gets_no_canned_reply_so_the_workflow_runs():
    assert canned_reply(KIND_PROBLEM, text="النت فاصل") is None
    assert canned_reply(KIND_QUESTION, text="when do you close?") is None


def test_an_unclear_message_asks_for_more_instead_of_answering_the_old_problem():
    assert "not sure" in canned_reply(KIND_UNCLEAR, text="blah").lower()
    assert "مش متأكد" in canned_reply(KIND_UNCLEAR, text="بلاش كلام")


# --------------------------------------------------------------- the question agent
@pytest.mark.asyncio
async def test_a_question_is_answered_from_the_facts_in_one_call(monkeypatch):
    from app.core.llm import StructuredResult

    captured = {}

    async def fake_call(schema, *, system, user, offline, agent):
        captured["user"] = user
        captured["agent"] = agent
        reply = "بنقفل الساعة ١٠ بالليل، وخدمة العملاء موجودة على ١١١ طول اليوم."
        # 0043 added the answered flag: the model says whether it really answered.
        return StructuredResult(schema(answered=True, reply=reply), TokenUsage(), 0)

    monkeypatch.setattr(followup_module, "call_structured", fake_call)
    answer = await QuestionAgent().answer(
        subject="النت فاصل",
        question="امتى بتقفلوا؟",
        first_name="أمين",
        plan="pro",
        conversation="أمين: النت فاصل من الصبح",
    )
    assert answer.startswith("بنقفل")
    assert captured["agent"] == "followup"
    assert "النت فاصل" in captured["user"]  # the ticket's own context reaches the answer
    assert "أمين" in captured["user"]


@pytest.mark.asyncio
async def test_a_model_that_fails_gets_the_honest_line_not_an_error(monkeypatch):
    async def boom(*args, **kwargs):
        raise LLMError("provider down")

    monkeypatch.setattr(followup_module, "call_structured", boom)
    answer = await QuestionAgent().answer(subject="s", question="امتى بتقفلوا؟")
    assert "موظف من الفريق" in answer
