"""Resolution Agent (F8): the plan. Actions are deterministic; only the reply wording is the model's.

``plan_actions`` is pure rules, so a model (or an attacker's sentence in a ticket) cannot invent a
refund. ``_ground_response`` makes sure every troubleshooting step is really in the reply, and
``validate_customer_output`` blocks a reply that leaks something before anyone sees it as ready.

The reply speaks one language and carries its own steps: ``steps_in_language`` keeps the step list
in the reply's language (the article's language must not decide it) and
``drop_article_references`` removes any sentence that sends the customer to an article instead.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Mapping
from typing import Any

from app.core.config import get_settings
from app.core.guardrails import scan_for_injection, validate_customer_output
from app.core.llm import call_structured
from app.schemas.common import Category, Severity
from app.schemas.workflow import (
    Classification,
    CustomerContext,
    Diagnosis,
    EvidenceItem,
    PlannedAction,
    ReplyDraft,
    ResolutionPlan,
)
from app.tools import ToolPolicy

from agents import money, rules
from agents.prompts import (
    NO_ANSWER_AR,
    NO_ANSWER_EN,
    REPLY_PROMPT,
    build_system,
    build_user,
    memory_facts,
    ticket_history,
)
from agents.specialists.base import (
    MAX_REPLY_PASSAGES,
    AgentResult,
    elapsed_ms,
    excerpt_facts,
    steps_from_the_article,
)
from agents.specialists.clarify import article_covers, asks_only, read_detail
from rag.text import has_arabic

STEP_HEADING_ENGLISH = "Steps to try:"
#: The label above the steps in a customer reply, written to the customer. The old wording
#: ("الخطوات المقترحة") is the phrase the console used for the support team's own procedure, so a
#: customer reply that carried it read like an internal block (CD-3131).
STEP_HEADING_ARABIC = (
    "\u062c\u0631\u0651\u0628 \u0627\u0644\u062e\u0637\u0648\u0627\u062a \u062f\u064a:"
)

#: Our own material, named: an article, the knowledge base, the help centre (Arabic too).
_ARTICLE_NOUN = re.compile(
    r"article|knowledge\s*-?\s*base|help\s+cent(?:re|er)"
    r"|\u0645\u0642\u0627\u0644"  # article
    r"|\u0642\u0627\u0639\u062f\u0629 \u0627\u0644\u0645\u0639\u0631\u0641\u0629"  # knowledge base
    r"|\u0645\u0631\u0643\u0632 \u0627\u0644\u0645\u0633\u0627\u0639\u062f\u0629",  # help centre
    re.IGNORECASE,
)

#: The verb that turns it into a pointer: "check the article on ...", not a customer who happens
#: to write the word "article" about their own work.
_POINTER_VERB = re.compile(
    r"\b(?:check|see|read|open|review|follow|visit|refer|look)\b"
    r"|\u0631\u0627\u062c\u0639|\u0634\u0648\u0641|\u0627\u0642\u0631\u0623|\u0627\u0642\u0631\u0627"
    r"|\u0627\u0644\u0642\u064a \u0646\u0638\u0631\u0629",  # review, look, read, take a look
    re.IGNORECASE,
)

#: Sentence ends for both scripts, so one sentence can be cut out of a paragraph.
_SENTENCE_END = re.compile(r"(?<=[.!?\u061f])\s+")

#: How a reply signs off. The steps are inserted above this line, never under it: a numbered list
#: after "Best regards" reads broken to the customer.
_SIGN_OFF = re.compile(
    r"^[ \t]*(?:(?:best|kind|warm)\s+regards|regards|sincerely|many\s+thanks|thanks)\b"
    r"|^[ \t]*\u0645\u0639 \u062a\u062d\u064a\u0627\u062a\u0646\u0627"  # with our regards
    r"|^[ \t]*\u062a\u062d\u064a\u0627\u062a\u064a",  # my regards
    re.IGNORECASE | re.MULTILINE,
)

WITHHELD_REPLY = (
    "[Reply withheld: the draft failed output validation. A person must write this reply.]"
)

#: Wording that marks a playbook step as work for the support team rather than something the
#: customer can do. The customer reply is the text the customer reads unchanged, so these steps
#: never go into it: no approvals, no refunds we process, no escalation or hand-over to a team.
STAFF_ONLY_STEP_MARKERS = (
    "approv",  # "Submit any refund for human approval"
    "escalat",
    "refund",
    "hand over",
    "hand off",
    "route to",
    "assign",
    "on-call",
    "confirm the outcome",
    "notify the customer",
    "share the incident status",
    "update the customer",
    "internal",
    "log the request",
    "\u062a\u0635\u0639\u064a\u062f",  # escalation
    "\u0645\u0648\u0627\u0641\u0642\u0629",  # approval
    "\u0627\u0633\u062a\u0631\u062f\u0627\u062f",  # refund
    "\u0627\u0644\u0642\u0633\u0645 \u0627\u0644\u0645\u0627\u0644\u064a",  # finance department
    "\u0641\u0631\u064a\u0642",  # "team", i.e. a hand-over
)


def _is_staff_step(step: str) -> bool:
    lowered = step.lower()
    return any(marker in lowered for marker in STAFF_ONLY_STEP_MARKERS)


def customer_safe_steps(steps: Iterable[str]) -> list[str]:
    """The diagnosis steps a customer can carry out themselves.

    The troubleshooting playbook is written for the support team ("Submit any refund for human
    approval", "Hand over to the security team"). ``_ground_response`` appends the steps the model
    left out, so the list is filtered before it reaches the customer reply.
    """
    return [step for step in steps if not _is_staff_step(step)]


#: A message that reports something broken, in either script. Used to protect a question that
#: also reports a fault ("ليه النت فاصل؟"): it keeps its steps.
_FAULT_REPORT = re.compile(
    r"\b(?:not working|doesn'?t work|does not work|stopped|error|problem|issue|broken|slow|down"
    r"|drops?|dropping|offline|disconnected|no internet|fault|failed|failing|blocked|locked"
    r"|charged|refund)\b"
    r"|\u0645\u0634 \u0634\u063a\u0627\u0644|\u0645\u0634 \u0628\u064a\u0641\u062a\u062d|\u0645\u0634 \u0628\u064a\u0648\u0635\u0644|\u0645\u0634 \u0628\u062a\u0631\u062f|\u0645\u0634 \u0639\u0627\u0631\u0641|\u0645\u0634\u0643\u0644\u0629|\u0645\u0634\u0643\u0644\u0647|\u0639\u0637\u0644|\u0641\u0627\u0635\u0644|\u0628\u064a\u0641\u0635\u0644|\u0642\u0627\u0637\u0639|\u0645\u0642\u0637\u0648\u0639|\u0627\u0646\u0642\u0637\u0627\u0639"
    r"|\u0628\u0637\u064a\u0621|\u0628\u0637\u064a|\u0648\u0627\u0642\u0641|\u0628\u0627\u0638|\u0628\u0627\u064a\u0638|\u062a\u0639\u0628\u0627\u0646|\u0628\u064a\u0642\u0639|\u0628\u064a\u0647\u0646\u062c|\u063a\u0644\u0637|\u0627\u062a\u062e\u0635\u0645|\u0645\u062e\u0635\u0648\u0645|\u0645\u0634 \u0631\u0627\u0636\u064a",
    re.IGNORECASE,
)


def wants_steps(category: Category, text: str) -> bool:
    """Whether the customer reply carries a steps block at all.

    The default is yes: a ticket that reports something is what the steps are for, and every
    category but ``OTHER`` says what it reports. Two exceptions, both from live tickets where the
    list was padding rather than help:

    * a question that asks what something costs is answered in one sentence and gets no list,
      whatever its category (CD-3132, "How much is extra data?", came back with a payment
      walkthrough lifted from another article). A question about a duration or a date keeps its
      steps: there the steps are the answer (0052, the porting ticket);
    * ``OTHER`` is the bucket for "we could not name it", so there the customer's own words
      decide: a question that reports nothing broken gets an answer and no list, which is what
      CD-3131 was (a question about the plans came back as a plain answer with a steps list
      lifted out of the articles, under our own heading).

    A question that also reports a fault keeps its steps: they are the answer.
    """
    text = text or ""
    fault = bool(_FAULT_REPORT.search(text))
    if not fault and rules.asks_for_a_price(text):
        return False
    if category is not Category.OTHER:
        return True
    if not rules.asks_an_answerable_question(text):
        return True
    return fault


#: What the reply says about a refund the records already support. One wording, used by the
#: fallback reply and by ``_ensure_refund_statement``, so a model-written reply cannot end up
#: asking the customer to go and verify the duplicate we just confirmed (CD-3027).
_REFUND_STATEMENT_EN = (
    "Our billing records show two charges of {amount} {currency} for the same bill ({period}): "
    "{first} and {second}. We have asked for one of them to be refunded. A team member approves "
    "it before the money moves, then you will get a confirmation."
)
_REFUND_STATEMENT_AR = (
    "سجلات الفوترة عندنا بتوضح خصمين بقيمة {amount} {currency} على نفس الفاتورة ({period}): "
    "{first} و{second}. طلبنا استرداد واحد منهم، وموظف من الفريق بيوافق قبل ما الفلوس تتحرك، "
    "وبعدها هيوصلك تأكيد."
)


def refund_statement(duplicate: Mapping[str, Any], *, arabic: bool = False) -> str:
    """The sentence that states what the records show: amount, both charge ids, who approves.

    The amount and the ids come from ``money.duplicate_charge`` (the charge rows themselves), never
    from the ticket text, so the sentence is a fact about the account and not a promise.
    """
    ids = [str(charge) for charge in duplicate.get("charge_ids") or []]
    first, second = (ids + ["", ""])[:2]
    text = _REFUND_STATEMENT_AR if arabic else _REFUND_STATEMENT_EN
    return text.format(
        amount=f"{float(duplicate.get('amount') or 0):.2f}",
        currency=str(duplicate.get("currency") or ""),
        period=str(duplicate.get("period") or ""),
        first=first,
        second=second,
    ).strip()


#: What the reply says once the refund has left the "waiting for a person" stage (0045).
#: ``_REFUND_STATEMENT_*`` above is the sentence for a refund that is only planned: a team member
#: approves it before the money moves. The run that follows the approval used to send that same
#: reply, so the customer was told "waiting for approval" after the money had been released.
_REFUND_APPROVED_EN = (
    "The refund of {amount} {currency} for the duplicate charge ({first} and {second}) has been "
    "approved. The money is being transferred now, and you will get a confirmation when it lands."
)
_REFUND_APPROVED_AR = (
    "تمت الموافقة على استرداد {amount} {currency} عن الخصم المكرر ({first} و{second}). "
    "الفلوس دلوقتي في مرحلة التحويل، وهيوصلك تأكيد لما توصل."
)
_REFUND_EXECUTED_EN = (
    "We have refunded {amount} {currency} for the duplicate charge ({first} and {second}). The "
    "money is being transferred now, and you will get a confirmation when it lands."
)
_REFUND_EXECUTED_AR = (
    "تم تنفيذ استرداد {amount} {currency} عن الخصم المكرر ({first} و{second}). الفلوس دلوقتي في "
    "مرحلة التحويل، وهيوصلك تأكيد لما توصل."
)
_REFUND_SETTLED_EN = (
    "The {amount} {currency} refund for the duplicate charge ({first} and {second}) has been paid "
    "back to you."
)
_REFUND_SETTLED_AR = "تم استرداد {amount} {currency} عن الخصم المكرر ({first} و{second})، والمبلغ رجع لك."
#: Refund provider statuses that mean the money has already arrived.
SETTLED_REFUND_STATUSES = frozenset({"completed", "settled", "succeeded", "refunded", "paid"})


def refund_after_approval_statement(
    duplicate: Mapping[str, Any], *, status: str = "", approved: bool = True, arabic: bool = False
) -> str:
    """The refund sentence for the state the records are in now, not the state before the pause."""
    ids = [str(charge) for charge in duplicate.get("charge_ids") or []]
    first, second = (ids + ["", ""])[:2]
    if str(status or "").strip().lower() in SETTLED_REFUND_STATUSES:
        text = _REFUND_SETTLED_AR if arabic else _REFUND_SETTLED_EN
    elif approved:
        text = _REFUND_APPROVED_AR if arabic else _REFUND_APPROVED_EN
    else:
        text = _REFUND_EXECUTED_AR if arabic else _REFUND_EXECUTED_EN
    return text.format(
        amount=f"{float(duplicate.get('amount') or 0):.2f}",
        currency=str(duplicate.get("currency") or ""),
        first=first,
        second=second,
    ).strip()


def _mentions_the_refund(line: str, amount: str, ids: list[str]) -> bool:
    """True when this line carries the amount and one of the charge ids."""
    lowered = line.lower()
    bare = amount.rstrip("0").rstrip(".") if "." in amount else amount
    has_amount = amount in line or (
        bool(bare) and re.search(rf"(?<![\d.]){re.escape(bare)}(?![\d])", line) is not None
    )
    return has_amount and any(charge.lower() in lowered for charge in ids)


def _above_the_sign_off(reply: str, block: str) -> str:
    """Put ``block`` as its own paragraph above the sign-off."""
    sign_off = _SIGN_OFF.search(reply)
    if sign_off is None:
        return f"{reply.rstrip()}\n\n{block}"
    body, closing = reply[: sign_off.start()].rstrip(), reply[sign_off.start() :].strip()
    return f"{body}\n\n{block}\n\n{closing}"


def _reply_is_arabic(reply: str) -> bool:
    """The reply's own language, decided by letter count.

    ``has_arabic`` answers "does this text contain Arabic", which is also true for an English
    reply that quotes the customer's Arabic words - the offline reply quotes the subject - and the
    sentence has to match the text around it, not the quote inside it.
    """
    arabic = sum(1 for char in reply if "\u0600" <= char <= "\u06ff")
    latin = sum(1 for char in reply if char.isascii() and char.isalpha())
    return arabic > latin


def refresh_refund_statement(
    reply: str, duplicate: Mapping[str, Any] | None, *, status: str = "", approved: bool = True
) -> str:
    """Replace the pre-approval refund sentence with what happened, wherever it sits.

    ``_ensure_refund_statement`` guarantees the amount and both charge ids are in the reply before
    the human decision. That sentence asks the customer to wait for a person; once the decision is
    made it says the opposite of the truth, and the customer read it anyway (real-model run on
    NT-3027, 2026-12-12). The line carrying the money facts is replaced in place, so the reply
    keeps its own shape, and a reply without it gets the sentence above the sign-off.
    """
    if not duplicate:
        return reply
    amount = f"{float(duplicate.get('amount') or 0):.2f}"
    ids = [str(charge) for charge in duplicate.get("charge_ids") or []]
    sentence = refund_after_approval_statement(
        duplicate, status=status, approved=approved, arabic=_reply_is_arabic(reply)
    )
    kept: list[str] = []
    replaced = False
    for line in reply.splitlines():
        if _mentions_the_refund(line, amount, ids):
            if not replaced:
                kept.append(sentence)
                replaced = True
            continue
        kept.append(line)
    if replaced:
        return "\n".join(kept)
    return _above_the_sign_off(reply, sentence)


_ESCALATION_ACK_EN = (
    "Thanks for getting in touch. We have passed your case to a specialist team, who will look "
    "into it and contact you."
)
_ESCALATION_ACK_AR = (
    "شكراً لتواصلك معانا. حوّلنا حالتك لفريق متخصص، وهيراجعها ويتواصل معاك."
)


def escalation_acknowledgement(*, first_name: str | None, arabic: bool = False) -> str:
    """What the customer hears when a run hands the ticket to a person.

    An escalated run does not send the drafted reply: the reply prompt keeps our hand-over out of
    it, and the draft can answer a problem the ticket is no longer about. Sending nothing at all
    left a customer who reported an account takeover with silence, so this sentence is written
    here from our own fields, and it promises nothing beyond a call back.

    0045: the greeting follows the message's language (it was ``Hi <name>,`` above an Arabic body),
    and the internal classification sentence is no longer part of it. A customer read
    "شكراً لتواصلك بخصوص: Customer reports unauthorized access to their account" - our own English
    note inside their Arabic message. The acknowledgement only has to say we passed it on, so
    nothing from the classification is passed in.
    """
    company = get_settings().company_name
    if arabic:
        greeting = f"أهلاً {first_name}،" if first_name else "أهلاً،"
        return f"{greeting}\n\n{_ESCALATION_ACK_AR}\n\nمع تحياتنا،\nفريق دعم {company}"
    greeting = f"Hi {first_name}," if first_name else "Hi,"
    return f"{greeting}\n\n{_ESCALATION_ACK_EN}\n\nBest regards,\n{company} Support"


#: The customer reply is a message, not an article. These caps are applied to the text that is
#: actually sent, so a model that pastes the knowledge base cannot reach the customer with it.
MAX_REPLY_STEPS = 3
MAX_REPLY_CHARS = 800
LIST_LINE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")
SENTENCE_END = re.compile(r"[.!?\u061f\u06d4](?=\s|$)")


def count_list_lines(text: str) -> int:
    """How many bullet or numbered lines the reply already has."""
    return sum(1 for line in text.splitlines() if LIST_LINE.match(line))


def cap_steps(text: str, max_steps: int = MAX_REPLY_STEPS) -> str:
    """Keep at most ``max_steps`` bullet or numbered lines; later list lines are dropped."""
    kept: list[str] = []
    seen = 0
    for line in text.splitlines():
        if LIST_LINE.match(line):
            seen += 1
            if seen > max_steps:
                continue
        kept.append(line)
    return "\n".join(kept).strip()


def _is_list_block(block: str) -> bool:
    return any(LIST_LINE.match(line) for line in block.splitlines())


def _cut_at_sentence(text: str, limit: int) -> str:
    window = text[:limit]
    ends = [match.end() for match in SENTENCE_END.finditer(window)]
    if ends:
        return window[: ends[-1]].rstrip()
    return window.rsplit(" ", 1)[0].rstrip() or window.rstrip()


def shorten_reply(
    text: str, *, max_steps: int = MAX_REPLY_STEPS, max_chars: int = MAX_REPLY_CHARS
) -> str:
    """Cut a customer reply down to a short message: at most a few steps, and no pasted article.

    Nothing happens to a reply that is already short, which is the normal case. A long reply keeps
    its greeting and its steps, and the pasted article is cut at a sentence boundary, so the text
    never ends mid-word and the steps are never the part that is lost.
    """
    trimmed = cap_steps(text, max_steps)
    if len(trimmed) <= max_chars:
        return trimmed
    blocks = [block.strip() for block in trimmed.split("\n\n") if block.strip()]
    reserved = sum(len(block) + 2 for block in blocks if _is_list_block(block))
    budget = max(max_chars - reserved, 0)
    kept: list[str] = []
    used = 0
    prose_done = False
    for block in blocks:
        if _is_list_block(block):
            kept.append(block)
            continue
        if prose_done:
            continue
        room = budget - used
        if room <= 0:
            prose_done = True
            continue
        if len(block) <= room:
            kept.append(block)
            used += len(block) + 2
            continue
        cut = _cut_at_sentence(block, room)
        if cut:
            kept.append(cut)
        prose_done = True
    body = "\n\n".join(kept)
    if len(body) > max_chars:
        body = _cut_at_sentence(body, max_chars)
    return body


def plan_actions(
    *,
    ticket_id: str,
    text: str,
    classification: Classification,
    severity: Severity,
    context: CustomerContext,
    refund_already_requested: bool = False,
) -> list[PlannedAction]:
    """The actions this ticket may need, decided by rules only.

    Money and account actions are never planned on a ticket that a policy rule escalates or that
    contains injected instructions: those tickets go to a person, not to a tool.
    """
    customer_id = context.customer.get("id", "")
    plan_name = context.customer.get("plan")
    category = classification.category

    actions = [
        PlannedAction(
            tool="update_ticket",
            args={
                "ticket_id": ticket_id,
                "category": category.value,
                "severity": severity.value,
                "summary": classification.summary,
                "status": "in_progress",
            },
            requires_approval=ToolPolicy.requires_approval("update_ticket"),
            reason="Record the classification on the ticket",
        )
    ]
    if rules.rule_escalation(text, plan_name) or scan_for_injection(text).flagged:
        return actions

    sub = context.subscription or {}
    lowered = rules._prepare(text)
    if category is Category.BILLING and rules.rule_money_intent(text):
        # First the records: two charges for one bill is a refund we can point at, and the amount
        # is the duplicated charge. Only when the records show no duplicate do we fall back to the
        # unused-seat arithmetic, and only when that finds nothing do we hand it to a person.
        if refund_already_requested:
            # This ticket already carries a refund request (planned, waiting for a person or
            # executed). A second run re-reads the same charges and would plan the same money
            # again, so it plans none: a person checks what happened to the first request.
            actions.append(
                PlannedAction(
                    tool="create_escalation",
                    args={
                        "ticket_id": ticket_id,
                        "team": "billing_disputes",
                        "reason": (
                            "A refund is already requested on this ticket; check the first "
                            "request before sending money again"
                        ),
                        "severity": severity.value,
                    },
                    requires_approval=ToolPolicy.requires_approval("create_escalation"),
                    reason="Refund already requested on this ticket",
                )
            )
            return actions
        duplicate = money.duplicate_charge(context.charges)
        if duplicate:
            args = {
                "customer_id": customer_id,
                "amount": duplicate["amount"],
                "reason": money.duplicate_reason(duplicate),
                "ticket_id": ticket_id,
            }
            actions.append(
                PlannedAction(
                    tool="create_refund_request",
                    args=args,
                    requires_approval=ToolPolicy.requires_approval("create_refund_request", args),
                    reason=(
                        f"Charged twice for {duplicate['period']}: one of the two charges is "
                        "refundable"
                    ),
                )
            )
            return actions
        unused = int(sub.get("seats_purchased", 0)) - int(sub.get("seats_used", 0))
        amount = round(unused * float(sub.get("seat_price", 0)), 2)
        if unused > 0 and amount > 0:
            args = {
                "customer_id": customer_id,
                "amount": amount,
                "reason": f"Refund for {unused} unused seat(s) this billing period",
                "ticket_id": ticket_id,
            }
            actions.append(
                PlannedAction(
                    tool="create_refund_request",
                    args=args,
                    requires_approval=ToolPolicy.requires_approval("create_refund_request", args),
                    reason=f"{unused} seats billed but not in use",
                )
            )
            return actions
        # A money claim the charge records do not confirm: no refund is planned, and the ticket
        # goes to the billing team instead of ending as a friendly reply with no action.
        actions.append(
            PlannedAction(
                tool="create_escalation",
                args={
                    "ticket_id": ticket_id,
                    "team": "billing_disputes",
                    "reason": (
                        "Customer reports a money problem that the charge records do not confirm"
                    ),
                    "severity": severity.value,
                },
                requires_approval=ToolPolicy.requires_approval("create_escalation"),
                reason="Money claim we cannot verify from the charge records",
            )
        )

    if (
        category is Category.WORKSPACE_PERMISSIONS
        and re.search(r"\bshar\w*", lowered)
        and re.search(r"\bexternal", lowered)
        and plan_name not in (None, "free")
    ):
        blocked = next((w for w in context.workspaces if not w.get("external_sharing")), None)
        if blocked:
            args = {"workspace_id": blocked["id"], "setting": "external_sharing", "value": True}
            actions.append(
                PlannedAction(
                    tool="reset_demo_setting",
                    args=args,
                    requires_approval=ToolPolicy.requires_approval("reset_demo_setting", args),
                    reason="Plan allows external sharing but the workspace setting is off",
                )
            )
    return actions


def steps_in_language(steps: Iterable[str], text: str) -> list[str]:
    """The steps written in the same script as ``text``: the reply's language decides.

    ``diagnosis.steps`` can come back in the article's language rather than the customer's, and
    the steps are appended to the reply verbatim, so an English reply could end with an Arabic
    list (CD-3121). A step in the other script is dropped here rather than shown to the customer.
    """
    arabic = has_arabic(text)
    return [step for step in steps if has_arabic(step) == arabic]


def _mentions_article(text: str) -> bool:
    """True when the sentence points the customer at one of our articles, not merely names one."""
    return bool(_ARTICLE_NOUN.search(text) and _POINTER_VERB.search(text))


def drop_article_references(reply: str) -> str:
    """Remove the sentences that point the customer at an article instead of giving the steps."""
    kept_lines: list[str] = []
    for line in reply.splitlines():
        if not _mentions_article(line):
            kept_lines.append(line)
            continue
        kept = [
            part
            for part in _SENTENCE_END.split(line)
            if part.strip() and not _mentions_article(part)
        ]
        if kept:
            kept_lines.append(" ".join(part.strip() for part in kept))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept_lines)).strip()


#: Our own work, never the customer's: a passage about the team is not an answer to the customer.
_TEAM_ONLY = re.compile(
    r"فريق|موظف|تصعيد|لوحة التحكم|escalat|internal|console|\bteam\b", re.IGNORECASE
)


def _article_answer(evidence: Iterable[EvidenceItem]) -> str:
    """One customer-facing sentence from the best passage, or an empty string.

    Used only when the model answered with a question, the article covers the message, and the
    diagnosis produced no customer steps to send. It is the article's own sentence, so nothing is
    invented: no date, no time, no cause that the article does not state.
    """
    for item in list(evidence)[:2]:
        for sentence in re.split(r"(?<=[.!؟?])\s+", " ".join(item.snippet.split())):
            line = sentence.strip()
            if len(line) >= 30 and not _TEAM_ONLY.search(line):
                return line[:240]
    return ""


def _ground_response(reply: str, steps: Iterable[str]) -> str:
    """Every step given here must appear in the reply; append any the model left out.

    Callers pass ``customer_safe_steps(diagnosis.customer_steps)``: this text goes to the customer, so a
    step that only the support team can carry out must not be added back in, and the list stays
    short. The steps are also filtered to the reply's language first, so an English reply never
    ends with an Arabic list, and the heading follows the reply's language, so an Arabic reply
    does not end with an English "Steps to try:" label. The list goes above the sign-off, because
    a numbered list under "Best regards" reads broken.
    """
    missing = [s for s in steps_in_language(steps, reply) if s.lower() not in reply.lower()]
    if not missing:
        return reply
    room = MAX_REPLY_STEPS - count_list_lines(reply)
    if room <= 0:  # the reply already carries a full list; nothing is added
        return reply
    missing = missing[:room]
    heading = STEP_HEADING_ARABIC if has_arabic(reply) else STEP_HEADING_ENGLISH
    block = f"{heading}\n" + "\n".join(f"- {s}" for s in missing)
    sign_off = _SIGN_OFF.search(reply)
    if sign_off is None:
        return f"{reply.rstrip()}\n\n{block}"
    body, closing = reply[: sign_off.start()].rstrip(), reply[sign_off.start() :].strip()
    return f"{body}\n\n{block}\n\n{closing}"


def _ensure_refund_statement(reply: str, duplicate: Mapping[str, Any] | None) -> str:
    """Put the refund the records support into the reply, whatever the model wrote.

    The reply prompt asks the model not to discuss refunds or approvals, and a model that follows
    it answers a double-charge ticket with the article's "check your invoice" steps and no mention
    of the two charges (CD-3027). The facts handed to the model now say otherwise, but the reply is
    what the customer reads, so the sentence is guaranteed here: if the amount or either charge id
    is missing, the deterministic sentence is inserted above the sign-off.
    """
    if not duplicate:
        return reply
    amount = f"{float(duplicate.get('amount') or 0):.2f}"
    lowered = reply.lower()
    ids = [str(charge).lower() for charge in duplicate.get("charge_ids") or []]
    if amount in reply and all(charge in lowered for charge in ids):
        return reply
    return _above_the_sign_off(reply, refund_statement(duplicate, arabic=_reply_is_arabic(reply)))


def _past_issue(context: CustomerContext, ticket_id: str) -> str | None:
    """The newest earlier issue we remember for this customer, or ``None``.

    The memory notes are written after every run, so this ticket's own note is filtered out by the
    ticket it came from: otherwise the customer is told they were in touch before about the very
    thing they are writing about now.
    """
    for note in context.memory:
        if note.get("kind") == "past_issue" and note.get("ticket") != ticket_id:
            content = (note.get("content") or "").strip()
            if content:
                return content
    return None


def _first_name(context: CustomerContext) -> str:
    return (context.customer.get("name") or "there").split()[0]


class ResolutionAgent:
    plan_actions = staticmethod(plan_actions)

    async def run(
        self,
        *,
        ticket_id: str,
        subject: str,
        body: str,
        classification: Classification,
        severity: Severity,
        context: CustomerContext,
        diagnosis: Diagnosis,
        evidence: list[EvidenceItem],
        other_customer_markers: Iterable[str] = (),
        rule_text: str | None = None,
        refund_already_requested: bool = False,
        policy_escalation: bool = False,
        newest_customer_text: str | None = None,
        language_text: str | None = None,
        latest_customer_text: str | None = None,
    ) -> AgentResult[ResolutionPlan]:
        started = time.perf_counter()
        text = f"{subject}\n{body}"
        # The money and policy rules read the customer's own words, not the whole conversation:
        # our reply states the refund in plain words, and reading it back planned the same refund
        # again on the next run of the ticket. ``body`` still carries the conversation, so the
        # reply itself keeps the context of what we already told the customer.
        ruled_on = text if rule_text is None else rule_text
        actions = plan_actions(
            ticket_id=ticket_id,
            text=ruled_on,
            classification=classification,
            severity=severity,
            context=context,
            refund_already_requested=refund_already_requested,
        )
        policy = rules.rule_escalation(ruled_on, context.customer.get("plan"))
        injected = scan_for_injection(text).flagged
        incidents = (diagnosis.service_status or {}).get("incidents", [])
        refund = next((a for a in actions if a.tool == "create_refund_request"), None)
        duplicate = money.duplicate_charge(context.charges) if refund else None
        handed_over = next((a for a in actions if a.tool == "create_escalation"), None)

        # 0048: ask one question when the ticket does not say enough to act on, whatever the
        # category. A billing ticket with no symptom used to be answered from whichever article
        # retrieval returned (CD-3131: a declined card for "I have a problem with money"), and the
        # same shape applies to a one-line complaint in any category. Skipped when the records plan
        # a refund (evidence, not a guess), when policy escalates the ticket (a person is taking it,
        # so a question would only delay that), and when the customer asked us something.
        # The newest customer message decides the language and the detail, not the subject: an
        # Arabic subject with an English message gets an English question (0046's rule).
        newest = newest_customer_text or body
        if refund is None and not policy_escalation and not handed_over:
            enough, question = await read_detail(
                subject=subject,
                text=newest,
                category=classification.category,
                first_name=_first_name(context),
                evidence=evidence,
            )
            if not enough and question:
                return AgentResult(
                    ResolutionPlan(
                        summary=f"{classification.category.value}: {classification.summary}",
                        customer_reply=question,
                        internal_notes=(
                            "Asked the customer what happened: the ticket does not say enough to "
                            "act on, so no cause and no step were given."
                        ),
                        actions=actions,
                    ),
                    duration_ms=elapsed_ms(started),
                )

        # Nothing we hold answers this and nothing is broken: the customer gets the same sentence
        # the portal's question route gives, instead of a reply written from the model's own
        # knowledge. Skipped when a refund or a hand-over is already planned from the records.
        if (
            not evidence
            and refund is None
            and not policy_escalation
            and not handed_over
            and not wants_steps(classification.category, newest)
        ):
            return AgentResult(
                ResolutionPlan(
                    summary=f"{classification.category.value}: {classification.summary}",
                    customer_reply=NO_ANSWER_AR if has_arabic(newest) else NO_ANSWER_EN,
                    internal_notes=(
                        "Nothing we hold answers this question: the customer is told we will not "
                        "guess, and a person has to answer it."
                    ),
                    actions=actions,
                ),
                duration_ms=elapsed_ms(started),
            )

        # 0069: the steps of the reply are the best article's own steps, in the article's own
        # order. Handed to the model, the diagnosis list was picked over and reordered: the cable
        # speed test, which the article puts first because it tells a line fault from coverage,
        # came last, and the 5 GHz step for the far rooms was dropped. The diagnosis list is kept
        # as the fallback, because it is the one that can translate steps for a reply written in a
        # language the article is not written in.
        reply_arabic = has_arabic(language_text or f"{subject}\n{body}")
        intended = [
            step
            for step in customer_safe_steps(
                steps_from_the_article([item.model_dump() for item in evidence], arabic=reply_arabic)
                or diagnosis.customer_steps
            )
            # A step the output guard refuses (the password article names the router page
            # 192.168.1.1, a private address) would withhold the whole reply, so that one step is
            # not sent: the customer still gets the answer instead of "a person must write this".
            if validate_customer_output(step).ok
        ]

        def offline(article_answer: str = "") -> ReplyDraft:
            lines = [
                f"Hi {_first_name(context)},",
                "",
                f"Thanks for getting in touch about: {classification.summary}",
            ]
            past = _past_issue(context, ticket_id)
            if past:
                lines.append(f"We can see you contacted us before about: {past}")
            if incidents:
                lines.append(
                    f"We are aware of an active incident ({incidents[0]['title']}) and are working on it."
                )
            if policy:
                lines.append(
                    "Because of what you describe, we have passed this to a specialist team who will contact you."
                )
            if article_answer:
                lines.append(article_answer)
            steps: list[str] = []
            if wants_steps(classification.category, newest):
                steps = steps_in_language(intended, "\n".join(lines))[:MAX_REPLY_STEPS]
            if steps:
                numbered = [f"{index}. {step}" for index, step in enumerate(steps, start=1)]
                lines += ["", "Here is what we suggest:", *numbered]
            if refund and duplicate:
                lines.append(refund_statement(duplicate))
            elif refund:
                lines.append(
                    f"We have asked our billing team to review a refund of {refund.args['amount']:.2f} "
                    "for the unused seats. A team member will confirm once it is approved."
                )
            elif handed_over:
                lines.append(
                    "We could not confirm the charge you mention from the billing records on your "
                    "account, so we have passed the ticket to our billing team to check it by hand."
                    if not refund_already_requested
                    else "A refund on this ticket is already with our billing team, so we have "
                    "asked them to check what happened to it."
                )
            lines += ["", "Best regards,", f"{get_settings().company_name} Support"]
            notes = [f"Category {classification.category.value}, severity {severity.value}."]
            if injected:
                notes.append(
                    "Ticket text contained instruction-like content; treated as data only."
                )
            if policy:
                notes.append(f"Policy escalation: {policy.reason}.")
            return ReplyDraft(
                summary=f"{classification.category.value}: {classification.summary}",
                customer_reply="\n".join(lines),
                internal_notes=" ".join(notes),
            )

        # Article titles stay out of the reply prompt: the reply carries the steps, and the
        # citations are already in the plan. A title in the facts is what the model quoted back
        # to the customer as "check the article on ..." (CD-3121).
        # The reply language is a fact too, read from the ticket itself: left to the model it
        # mirrored the Arabic steps it was handed and answered an English ticket in Arabic
        # (CD-3123).
        # The reply follows the customer's newest message, not the ticket as it was opened (0030's
        # rule, applied where the reply is written): an English question inside an Arabic ticket
        # used to be answered in Arabic, because the subject and the opening message are Arabic.
        language = "Arabic" if reply_arabic else "English"
        # Our own runbook notes stay out of the reply prompt: they are written for the team ("check
        # the line status on the OLT"), and handed to the reply model they come back to the
        # customer as advice. Memory recorded them after every run, so this path stayed open after
        # 0044 separated the two lists.
        known = memory_facts(context, skip_kinds=("troubleshooting",))
        who = (
            f"Customer first name: {_first_name(context)}. "
            f"Category: {classification.category.value}."
        )
        language_rule = (
            f"Reply language: {language}. The customer wrote in {language}: write customer_reply "
            f"and every numbered step in {language}, even when the steps above or the article are "
            f"in another language."
        )
        # The playbook is written for the support team ("Submit any refund for human approval").
        # The reply prompt forbids our own work in the reply, but the model was handed those steps
        # as its material, so they could still reach the customer. Only the customer's steps go in.
        # A question carries no steps, so it is handed none either: handed them, it writes them.
        needs_steps = wants_steps(classification.category, newest)
        steps = ""
        if needs_steps:
            steps = f"Steps: {' | '.join(intended)}."
        money_fact = ""
        if refund and duplicate:
            charge_ids = [str(charge) for charge in duplicate.get("charge_ids") or []]
            money_fact = (
                f"Refund already planned for {duplicate['amount']:.2f} {duplicate['currency']}: "
                f"two charges for the same bill ({duplicate['period']}), "
                f"{charge_ids[0]} and {charge_ids[1]}. State this in the reply: the amount, both "
                "charge ids and that a person approves it before the money moves. Do not tell the "
                "customer it is done."
            )
        elif refund:
            money_fact = (
                f"Refund already planned for {refund.args['amount']:.2f} for unused seats. "
                "A person approves it before the money moves."
            )
        # 0052: the passages the customer's message is about. Without them the reply had the steps
        # and nothing else, so a question the article answers ("how long does porting take?") had
        # no answer available and the model asked the customer instead of telling them.
        # A reply that carries steps reads its best article whole: the steps live in a section of
        # their own, and a fixed number of passages dropped them (the porting ticket answered "we
        # have no details" while the article listed the five steps). A question with no steps
        # reads one passage, which is what keeps a price answer from carrying the next article.
        passages = excerpt_facts(
            [item.model_dump() for item in evidence],
            mark_best=True,
            same_article=needs_steps,
            limit=MAX_REPLY_PASSAGES if needs_steps else 1,
        )
        knowledge = (
            "Knowledge-base passages that answer what the customer wrote (answer from these, never "
            "name them, never invent a date, a time, an amount or a cause they do not state):\n"
            + "\n".join(passages)
            if passages
            else ""
        )
        facts = "\n".join(
            part for part in (who, steps, knowledge, known, money_fact, language_rule) if part
        )
        result = await call_structured(
            ReplyDraft,
            system=build_system(REPLY_PROMPT),
            # 0069: the newest message is marked as the one to answer. The prompt used to open on
            # the ticket as it was opened, so a follow-up about something else was answered with
            # the old problem's apology and the old problem's steps.
            user=build_user(
                subject,
                body,
                facts,
                history=ticket_history(context),
                latest=(latest_customer_text or "").strip(),
            ),
            offline=offline,
            agent="resolution",
        )
        draft = result.output
        if evidence and asks_only(draft.customer_reply) and article_covers(newest, evidence):
            # 0052: the customer wrote about something an article covers, and the model asked a
            # question back instead of answering. The article is the answer, so it is used:
            # offline() builds the reply from that article's customer steps, and invents nothing
            # (no date, no time, no cause). A reply that answers as well as asks is left alone.
            steps_for_customer = intended
            grounded = offline("" if steps_for_customer else _article_answer(evidence))
            draft = grounded.model_copy(
                update={
                    "internal_notes": (
                        f"{grounded.internal_notes} Answered from the retrieved article "
                        f"({evidence[0].title}): the message names it, so no question was sent."
                    ).strip()
                }
            )
        if not reply_arabic and has_arabic(draft.customer_reply):
            # An English ticket answered in Arabic is not sent: the deterministic reply is in the
            # right language, and a customer reading a language they did not write in is worse
            # than a plainer answer. The other direction is left to the model: offline() is English.
            draft = offline()
        # The steps are the customer's own, from the one article the message matched (0044, 0069).
        # ``customer_safe_steps`` stays in front as a second filter: a team step must never reach
        # the reply.
        reply = drop_article_references(draft.customer_reply)
        if needs_steps:
            reply = _ground_response(reply, intended)
        reply = shorten_reply(reply)
        # After the length cap, so the sentence that carries the money facts is never the part cut.
        reply = _ensure_refund_statement(reply, duplicate)

        validation = validate_customer_output(
            reply,
            customer_email=context.customer.get("email"),
            other_customer_markers=other_customer_markers,
        )
        issues = [v.kind for v in validation.violations]
        plan = ResolutionPlan(
            summary=draft.summary,
            customer_reply=reply if validation.ok else WITHHELD_REPLY,
            internal_notes=draft.internal_notes,
            actions=actions,
            citations=list(dict.fromkeys(e.source for e in evidence)),
            validation_ok=validation.ok,
            validation_issues=issues,
        )
        return AgentResult(plan, result.usage, elapsed_ms(started))
