"""What the newest message wants now, decided before anything runs (0039).

A follow-up used to be one of two things: a message the small-talk list recognised, answered with
a short line, or anything else, which started the whole workflow again. Every step of that
workflow is built from the ticket's opening message, so a question inside a ticket was answered
with the original problem (CD-3027: "what is the name of this company" got the outage diagnosis
back a second time).

``followup_kind`` reads the newest message on its own and says what it is:

* ``problem`` - it describes a fault, a money or account request, or says the old problem is still
  there. The workflow runs, exactly as before: the ticket and the conversation are read, so the
  same problem continues and a different one is diagnosed fresh.
* ``identity`` / ``company`` / ``thanks`` / ``greeting`` / ``closing`` - answered on the spot, in
  the message's own language, with no run and no model call.
* ``question`` - a question that describes no problem. ``QuestionAgent`` answers it from the
  ticket's own facts in one call, without the pipeline.
* ``unclear`` - no problem, no question, nothing recognisable. The customer is asked to say more
  rather than being sent the old diagnosis again.

The lists here are not the fix on their own: the rule that matters is that a message which
describes no problem never reaches the pipeline.
"""

from __future__ import annotations

import re

from app.core.config import get_settings
from app.core.llm import LLMError, call_structured
from pydantic import BaseModel, Field

from agents import rules
from agents.prompts import build_system, build_user
from agents.specialists.resolution import shorten_reply
from agents.specialists.small_talk import (
    mentions_a_fault,
    mentions_a_problem,
    small_talk_kind,
    small_talk_reply,
)
from rag.text import has_arabic

KIND_PROBLEM = "problem"
KIND_QUESTION = "question"
KIND_COMPANY = "company"
KIND_IDENTITY = "identity"
KIND_THANKS = "thanks"
KIND_GREETING = "greeting"
KIND_CLOSING = "closing"
KIND_UNCLEAR = "unclear"

#: Kinds answered on the spot, with no run.
CANNED_KINDS = frozenset(
    {KIND_IDENTITY, KIND_COMPANY, KIND_THANKS, KIND_GREETING, KIND_CLOSING, KIND_UNCLEAR}
)

#: "still", "again", "same problem": the old problem is not fixed. A follow-up that says this is a
#: problem even when it names no fault of its own.
_CONTINUATION = re.compile(
    r"\b(?:still|again|same (?:problem|issue|thing)|no change|not fixed|not solved"
    r"|doesn'?t work|tried (?:everything|it))\b"
    r"|لسه|لسة|تاني|تانى|نفس المشكله|نفس المشكلة|مفيش تغيير|مجرب|جربت|زي ما هو|مش اتصلح|مش اتحل",
    re.IGNORECASE,
)

#: The customer is asking about the company itself, not about their service.
_COMPANY_NOUN = re.compile(
    r"\bcompan(?:y|ies)\b|\bbusiness\b|\bbrand\b|\borgani[sz]ation\b|\bprovider\b"
    r"|شرك|مؤسس|مؤسسه|المؤسسة",
    re.IGNORECASE,
)

#: A word that names the company without describing anything else: "the name", "اسم".
_NAME_NOUN = re.compile(r"\bnames?\b|\bcalled\b|اسم", re.IGNORECASE)

_QUESTION_START = re.compile(
    r"^(?:what|why|how|when|where|who|which|whose|can|could|do|does|did|is|are|was|were|will"
    r"|would|should|may|have|has)\b"
    r"|^(?:ايه|إيه|ليه|ازاي|إزاي|امتى|إمتى|فين|مين|هل|كام|يعني|ممكن|بتشتغلوا|بتفتحوا|عندكم)",
    re.IGNORECASE,
)

_QUESTION_MARK = re.compile(r"[?؟]")

_COMPANY_REPLY = (
    "{company} support here. I'm the assistant that reads your ticket and suggests the steps that "
    "usually fix it. Anything that moves money is checked by a person."
)
_COMPANY_REPLY_AR = (
    "ده دعم {company}. أنا المساعد اللي بيقرا تيكتك وبقترح الخطوات اللي عادةً بتحل المشكلة، "
    "وأي حاجة بتصرف فلوس بتراجعها موظف بشري قبل ما تحصل."
)
_UNCLEAR_REPLY = (
    "I'm not sure I follow. If it's the same problem, tell me what's still happening; if it's "
    "something new, describe it and I'll take it from there."
)
_UNCLEAR_REPLY_AR = (
    "مش متأكد إني فهمت قصدك. لو دي نفس المشكلة، اكتب لي إيه اللي لسه بيحصل، "
    "ولو حاجة جديدة اشرحها وأنا أتابعها."
)
_NO_ANSWER = (
    "Thanks for the question. I don't want to guess, so I've passed it to a person on the team "
    "who will answer you here."
)
_NO_ANSWER_AR = (
    "شكراً على سؤالك. مش عايز أخمّن، فحوّلت السؤال لموظف من الفريق وهيرد عليك هنا."
)

FOLLOWUP_PROMPT = (
    "Task: answer the customer's newest message in a ticket. The ticket's original problem is "
    "already being handled; the customer is asking something else. Use only the facts given and "
    "the conversation; never invent a price, a date, a name, a policy or an outcome. One to three "
    "short sentences, in the customer's own language. Do not mention articles, internal teams, "
    "approvals or refunds, and do not promise that anything will happen by a certain time. If the "
    "facts do not answer the question, say that a person on the team will follow up, and stop."
)


class FollowUpAnswer(BaseModel):
    """The model's answer to a follow-up question."""

    reply: str = Field(description="One to three sentences, in the customer's language")


def asks_something(text: str) -> bool:
    """True when the message is shaped like a question: a question mark or a question word."""
    clean = " ".join((text or "").split()).strip()
    return bool(_QUESTION_MARK.search(clean) or _QUESTION_START.search(clean))


def asks_about_the_company(text: str) -> bool:
    """True for "what is the name of this company", not for "my company has a problem"."""
    clean = " ".join((text or "").split()).strip()
    if not _COMPANY_NOUN.search(clean):
        return False
    return asks_something(clean) or bool(_NAME_NOUN.search(clean))


def describes_a_problem(text: str) -> bool:
    """A fault, a money or account request, a known category, or "it is still broken".

    A question is held to a stricter test than a statement: "is the internet down?" names a fault
    and is a problem, while "when do you close?" or "does my plan renew by itself?" is a question
    about us, and answering it with the ticket's original diagnosis is the bug this closes.
    """
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return False
    if _CONTINUATION.search(clean):
        return True
    if asks_something(clean):
        return mentions_a_fault(clean)
    return mentions_a_problem(clean) or rules.rule_category(clean) is not None


def followup_kind(text: str) -> str:
    """What the newest message is. ``problem`` keeps the old behaviour; the rest are answered."""
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return KIND_UNCLEAR
    kind = small_talk_kind(clean)
    if kind is not None:  # identity, thanks, greeting, closing - and never a problem message
        return kind
    if describes_a_problem(clean):
        return KIND_PROBLEM
    if asks_about_the_company(clean):
        return KIND_COMPANY
    if asks_something(clean):
        return KIND_QUESTION
    return KIND_UNCLEAR


def canned_reply(
    kind: str, *, text: str, first_name: str | None = None, company: str | None = None
) -> str | None:
    """The short answer for a kind that needs no model, or ``None`` when the workflow must run."""
    if kind == KIND_COMPANY:
        name = (company or get_settings().company_name).strip() or get_settings().company_name
        template = _COMPANY_REPLY_AR if has_arabic(text) else _COMPANY_REPLY
        return template.format(company=name)
    if kind == KIND_UNCLEAR:
        return _UNCLEAR_REPLY_AR if has_arabic(text) else _UNCLEAR_REPLY
    if kind in CANNED_KINDS:
        return small_talk_reply(text, first_name)
    return None


class QuestionAgent:
    """Answers a follow-up question from the ticket's own facts, without running the pipeline."""

    async def answer(
        self,
        *,
        subject: str,
        question: str,
        first_name: str | None = None,
        plan: str | None = None,
        conversation: str = "",
    ) -> str:
        company = get_settings().company_name
        who = f"The support desk is {company}."
        if first_name:
            who += f" Customer first name: {first_name}."
        if plan:
            who += f" Their plan: {plan}."
        facts = f"{who}\nThe ticket's original subject: {subject}."
        offline_reply = _NO_ANSWER_AR if has_arabic(question) else _NO_ANSWER

        def offline() -> FollowUpAnswer:
            return FollowUpAnswer(reply=offline_reply)

        try:
            result = await call_structured(
                FollowUpAnswer,
                system=build_system(FOLLOWUP_PROMPT),
                user=build_user(subject, question, facts, history=conversation),
                offline=offline,
                agent="followup",
            )
        except LLMError:  # a model that cannot answer must not become a 500 for the customer
            return offline_reply
        return shorten_reply(result.output.reply.strip()) or offline_reply
