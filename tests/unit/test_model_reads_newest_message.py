"""0042: the model reads the newest message, and the keyword rules only push it up.

He asked for the model to be the one that reads the customer's newest message and decides what it
is, with the lists demoted to a safety net. These tests hold the two halves of that:

* the model's reading decides, including for a complaint and for a question written in words no
  list contains;
* ``must_take_the_safe_path`` can only push a message INTO the pipeline (money, security, legal,
  the customer's own service, "still the same"), and never turns a message the model called a
  problem into small talk;
* with no model the keyword read of 0039 answers, as before.
"""

import pytest
from app.core.llm import LLMError, StructuredResult
from app.schemas.workflow import TokenUsage

from agents.specialists import followup as followup_module
from agents.specialists.followup import (
    KIND_COMPANY,
    KIND_IDENTITY,
    KIND_PROBLEM,
    KIND_QUESTION,
    KIND_THANKS,
    KIND_UNCLEAR,
    FollowUpRead,
    followup_kind,
    must_take_the_safe_path,
    read_newest_message,
)

#: A complaint written in words no keyword list here carries: "it has been a week and nobody
#: answered me". The 0039 rules called this ``unclear`` and asked the customer to explain.
UNLISTED_COMPLAINT = "الموضوع ده بقاله أسبوع ومحدش رد عليا خالص"
#: A question with no problem in it and no service noun: the 0039 rules called it ``unclear``.
UNLISTED_QUESTION = "بتقفلوا الساعة كام من فضلك"


@pytest.fixture
def model_says(monkeypatch):
    """Make the read see whatever kind the model would have answered."""

    def _install(kind: str):
        async def fake_call_structured(schema, *, system, user, offline, agent="agent"):
            return StructuredResult(FollowUpRead(kind=kind), TokenUsage(), 0)

        monkeypatch.setattr(followup_module, "call_structured", fake_call_structured)

    return _install


# ---- the model's reading decides -------------------------------------------------------------


async def test_a_complaint_the_lists_miss_is_read_as_a_problem(model_says):
    model_says(KIND_PROBLEM)
    assert followup_kind(UNLISTED_COMPLAINT) == KIND_UNCLEAR  # what 0039 did with it
    assert await read_newest_message(subject="My line", text=UNLISTED_COMPLAINT) == KIND_PROBLEM


async def test_a_question_the_lists_miss_is_answered_not_pipelined(model_says):
    model_says(KIND_QUESTION)
    assert followup_kind(UNLISTED_QUESTION) == KIND_UNCLEAR
    assert await read_newest_message(subject="My line", text=UNLISTED_QUESTION) == KIND_QUESTION


async def test_courtesy_and_identity_stay_short_answers(model_says):
    model_says(KIND_THANKS)
    assert await read_newest_message(subject="My line", text="شكراً على المساعدة") == KIND_THANKS
    model_says(KIND_IDENTITY)
    assert await read_newest_message(subject="My line", text="who are you") == KIND_IDENTITY
    model_says(KIND_COMPANY)
    assert (
        await read_newest_message(subject="My line", text="what is the name of this company")
        == KIND_COMPANY
    )


# ---- the safety net can only push up ---------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "النت فاصل من الصبح عندي، أعمل إيه؟",  # the customer's own service
        "عايز فلوسي ترجع من الفاتورة",  # money going back
        "حد دخل على حسابي وغير الباسورد",  # security
        "لسه زي ما هو",  # the old problem is not fixed
        "when does my plan renew?",  # service, in English
    ],
)
async def test_a_message_the_net_names_goes_into_the_pipeline_whatever_the_model_said(
    model_says, message
):
    model_says(KIND_QUESTION)  # the model would answer it
    assert await read_newest_message(subject="My line", text=message) == KIND_PROBLEM


async def test_a_problem_is_never_turned_into_small_talk(model_says):
    """The net points one way only: a message the model read as a problem stays a problem."""
    model_says(KIND_PROBLEM)
    assert await read_newest_message(subject="My line", text="شكراً") == KIND_PROBLEM
    assert must_take_the_safe_path("شكراً") is False  # the net itself says nothing about it


def test_the_net_stays_out_of_questions_that_are_not_about_the_service():
    for message in (
        "what is the name of this company",
        "when do you close?",
        "امتى بتقفلوا؟",
        "who are you",
        "شكراً",
    ):
        assert must_take_the_safe_path(message) is False, message


def test_a_question_about_the_customers_own_service_is_pushed_up():
    """The rule the 0039 sharh promised: anything about the customer's own service is not small
    talk. The code only did it for questions naming a fault; now it does it for the plan and the
    bill too."""
    assert must_take_the_safe_path("هل الباقة بتتجدد لوحدها؟") is True
    assert must_take_the_safe_path("امتى الفاتورة بتوصل؟") is True


# ---- no model: the 0039 keyword read answers, as before --------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "what is the name of this company",
        "when do you close?",
        "شكراً",
        "who are you",
        "النت فاصل من الصبح",
        "It is still slow this morning.",
    ],
)
async def test_without_a_model_the_keyword_read_answers_as_before(message):
    assert await read_newest_message(subject="My line", text=message) == followup_kind(message)


async def test_a_model_that_cannot_read_the_message_falls_back_to_the_keywords(monkeypatch):
    async def boom(schema, *, system, user, offline, agent="agent"):
        raise LLMError("the provider is down")

    monkeypatch.setattr(followup_module, "call_structured", boom)
    assert (
        await read_newest_message(subject="My line", text="what is the name of this company")
        == KIND_COMPANY
    )


async def test_an_empty_message_is_unclear():
    assert await read_newest_message(subject="My line", text="   ") == KIND_UNCLEAR
