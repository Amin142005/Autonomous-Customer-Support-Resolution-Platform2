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

0042 turns that around: the MODEL reads the newest message and says what it is, and the lists
here drop to a safety net. The net can only push a message UP into the pipeline (money, security,
legal, or anything about the customer's own service); it can never talk a message the model called
a problem out of it. ``read_newest_message`` is the one entry point the portal uses.

The rule that still holds either way: a message that describes no problem never reaches the
pipeline.
"""

from __future__ import annotations

import re
from typing import Literal

from app.core.config import get_settings
from app.core.llm import LLMError, call_structured
from app.schemas.workflow import ToolCallRecord
from app.tools import ToolRegistry
from pydantic import BaseModel, Field

from agents import rules
from agents.prompts import build_system, build_user
from agents.specialists.base import run_tool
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
    "already being handled; the customer is asking something else. Use only the facts given, the "
    "knowledge-base passages and the conversation; never invent a price, a date, a name, a policy "
    "or an outcome. One to three short sentences, in the language the facts name. Do not mention "
    "the passages, an article, the knowledge base, internal teams, approvals or refunds, and do not "
    "promise that anything will happen by a certain time. If the facts and the passages do not "
    "answer the question, set answered to false and leave reply empty: the customer is then sent a "
    "sentence we write, so do not write a fallback yourself."
)

#: How many knowledge-base passages a question gets, and how much of each. Enough to answer from,
#: short enough that the call stays small.
MAX_EXCERPTS = 3
MAX_EXCERPT_CHARS = 400


class FollowUpAnswer(BaseModel):
    """The model's answer to a follow-up question, and whether it really answered it."""

    answered: bool = Field(
        description=(
            "True only when the facts and the knowledge-base passages answer the question. "
            "False when they do not: the reply text is then replaced by our own sentence."
        )
    )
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


#: The customer's own service, as a noun: a plan, a bill, a line, a balance, an account, a card.
#: A message that names one of these is about the service the ticket is open on, whatever shape the
#: sentence has, so it is never answered as small talk. Question words are deliberately NOT here:
#: "when do you close?" and "what is the name of this company" are questions, not service problems.
_SERVICE = re.compile(
    r"\b(?:plans?|bills?|billing|invoices?|subscriptions?|lines?|data|balance|accounts?|cards?"
    r"|charges?|charged|refunds?|payments?|packages?|quota|usage|sim|passwords?|logins?"
    r"|internet|network|coverage|outage)\b"
    r"|باقة|باقه|الباقة|فاتورة|فاتوره|الفاتورة|خط|شريحة|شريحه|رصيد|حساب|حسابي|كارت|كرت|شحنة|شحنه"
    r"|اشتراك|استرجاع|استرداد|دفع|فلوس|مبلغ|الشبكة|النت|واي فاي|سرعة|مكالمات|رسايل|باسورد"
    r"|كلمة السر",
    re.IGNORECASE,
)


def must_take_the_safe_path(text: str) -> bool:
    """True when the keyword rules insist this message goes into the pipeline.

    The net exists for the cases where being wrong is expensive: money going back, a security,
    fraud or legal case, and anything that names the customer's own service or says the old problem
    is still there. It can only push a message UP; nothing here can turn a problem into a question.
    """
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return False
    if rules.rule_money_intent(clean):
        return True
    if rules.rule_escalation(clean) is not None:  # security, fraud, data loss, legal, dispute
        return True
    if _CONTINUATION.search(clean):
        return True
    return bool(_SERVICE.search(clean))


class FollowUpRead(BaseModel):
    """What the model says the customer's newest message is."""

    kind: Literal[
        "problem", "question", "identity", "thanks", "greeting", "closing", "company", "unclear"
    ] = Field(description="Exactly one kind, read from the newest message on its own")


NEWEST_MESSAGE_PROMPT = (
    "Task: say what the customer's newest message in an existing ticket is. Read that message on "
    "its own and choose exactly one kind. problem: it describes a fault, a money or account "
    "request, or says the problem is still there. question: it asks something and describes no "
    "problem of its own. company: it asks about the company itself, such as its name or who we "
    "are. identity: it asks who or what is answering. thanks, greeting, closing: pure courtesy "
    "with no request in it. unclear: none of these. Do not answer the message, do not diagnose "
    "the ticket, do not rate severity. Only say what the message is."
)


async def read_newest_message(
    *, subject: str, text: str, first_name: str | None = None
) -> str:
    """What the newest message is: the model first, the keyword rules as a safety net (0042).

    The model reads the message and names its kind, so a complaint written in words nobody put on a
    list is still read as a complaint. ``must_take_the_safe_path`` then has the last word in one
    direction only: money, security, legal, the customer's own service or "still the same" push the
    message into the pipeline whatever the model said, and a message the model called a problem is
    never turned into small talk by a keyword. With no model, the keyword read of 0039 answers,
    exactly as before.
    """
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return KIND_UNCLEAR
    facts = (
        f"The support desk is {get_settings().company_name}. "
        f"The ticket's subject, for context only: {subject}. "
        "The message below is the customer's newest one in that ticket."
    )
    if first_name:
        facts += f" Customer first name: {first_name}."

    def offline() -> FollowUpRead:
        return FollowUpRead(kind=followup_kind(clean))

    try:
        result = await call_structured(
            FollowUpRead,
            system=build_system(NEWEST_MESSAGE_PROMPT),
            user=build_user(subject, clean, facts),
            offline=offline,
            agent="followup.read",
        )
        kind = result.output.kind
    except LLMError:  # a model that cannot read the message must not become a 500
        kind = followup_kind(clean)
    if must_take_the_safe_path(clean):
        return KIND_PROBLEM
    return kind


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


def excerpt_facts(items: list[dict]) -> list[str]:
    """One line per passage: the article title and the start of the snippet, nothing else.

    The reply must never name the article, so the title is only there to tell the model which
    subject the passage is about; the snippet is what it can actually answer from.
    """
    lines: list[str] = []
    for item in items[:MAX_EXCERPTS]:
        snippet = " ".join((item.get("snippet") or "").split())
        if not snippet:
            continue
        title = " ".join((item.get("title") or "").split())
        text = snippet[:MAX_EXCERPT_CHARS]
        lines.append(f"- {title}: {text}" if title else f"- {text}")
    return lines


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
        arabic = has_arabic(question)
        language = "Arabic" if arabic else "English"
        # The one sentence for a question nothing answers. Ours, fixed, in the ticket's language:
        # a model that paraphrased it wrote it in English on an Arabic ticket (0043).
        no_answer = _NO_ANSWER_AR if arabic else _NO_ANSWER
        company = get_settings().company_name
        who = f"The support desk is {company}."
        if first_name:
            who += f" Customer first name: {first_name}."
        if plan:
            who += f" Their plan: {plan}."
        parts = [
            who,
            f"The ticket's original subject: {subject}.",
            # The same fact the ResolutionAgent uses (0031): the language is stated, not implied.
            (
                f"Reply language: {language}. The customer wrote in {language}: write the reply "
                f"in {language}."
            ),
        ]
        excerpts = await self.excerpts(question)
        if excerpts:
            parts.append(
                "Knowledge-base passages that may answer the question (do not name them in the "
                "reply):\n" + "\n".join(excerpts)
            )
        facts = "\n".join(parts)

        def offline() -> FollowUpAnswer:
            return FollowUpAnswer(answered=False, reply="")

        try:
            result = await call_structured(
                FollowUpAnswer,
                system=build_system(FOLLOWUP_PROMPT),
                user=build_user(subject, question, facts, history=conversation),
                offline=offline,
                agent="followup",
            )
        except LLMError:  # a model that cannot answer must not become a 500 for the customer
            return no_answer
        answer = result.output
        if not answer.answered:
            return no_answer
        return shorten_reply(answer.reply.strip()) or no_answer

    async def excerpts(self, question: str, registry: ToolRegistry | None = None) -> list[str]:
        """The knowledge-base passages that might answer this question, trimmed for a prompt.

        This path used to answer from four facts and nothing else (the company name, the customer's
        first name, their plan and the ticket subject), so a question like "امتى بتقفلوا؟" had no
        answer available anywhere and always ended in the fallback sentence. A search failure is
        not an error for the customer: the answer then falls back exactly as it did before.
        """
        calls: list[ToolCallRecord] = []
        try:
            result = await run_tool(
                registry, "search_docs", {"query": question, "top_k": MAX_EXCERPTS}, calls
            )
        except Exception:  # noqa: BLE001 - a broken index must not turn a question into a 500
            return []
        if not result.ok:
            return []
        return excerpt_facts((result.data or {}).get("evidence", []))
