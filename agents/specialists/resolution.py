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
    REPLY_PROMPT,
    build_system,
    build_user,
    memory_facts,
    ticket_history,
)
from agents.specialists.base import AgentResult, elapsed_ms
from rag.text import has_arabic

STEP_HEADING_ENGLISH = "Steps to try:"
STEP_HEADING_ARABIC = (
    "\u0627\u0644\u062e\u0637\u0648\u0627\u062a \u0627\u0644\u0645\u0642\u062a\u0631\u062d\u0629:"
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


_ESCALATION_ACK_EN = (
    "Thanks for getting in touch about: {summary}. We have passed this to a specialist team, "
    "who will look into it and contact you."
)
_ESCALATION_ACK_AR = (
    "شكراً لتواصلك بخصوص: {summary}. حوّلنا الحالة لفريق متخصص، وهيراجعها ويتواصل معاك."
)


def escalation_acknowledgement(
    *, first_name: str | None, summary: str, arabic: bool = False
) -> str:
    """What the customer hears when a run hands the ticket to a person.

    An escalated run does not send the drafted reply: the reply prompt keeps our hand-over out of
    it, and the draft can answer a problem the ticket is no longer about. Sending nothing at all
    left a customer who reported an account takeover with silence, so this sentence is written
    here from our own fields, and it promises nothing beyond a call back.
    """
    company = get_settings().company_name
    topic = (summary or "your request").strip().rstrip(".")
    greeting = f"Hi {first_name}," if first_name else "Hi,"
    if arabic:
        body = _ESCALATION_ACK_AR.format(summary=topic)
        closing = f"مع تحياتنا،\nفريق دعم {company}"
    else:
        body = _ESCALATION_ACK_EN.format(summary=topic)
        closing = f"Best regards,\n{company} Support"
    return f"{greeting}\n\n{body}\n\n{closing}"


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
    sentence = refund_statement(duplicate, arabic=has_arabic(reply))
    sign_off = _SIGN_OFF.search(reply)
    if sign_off is None:
        return f"{reply.rstrip()}\n\n{sentence}"
    body, closing = reply[: sign_off.start()].rstrip(), reply[sign_off.start() :].strip()
    return f"{body}\n\n{sentence}\n\n{closing}"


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

        def offline() -> ReplyDraft:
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
            steps = steps_in_language(customer_safe_steps(diagnosis.customer_steps), "\n".join(lines))[
                :MAX_REPLY_STEPS
            ]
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
        reply_arabic = has_arabic(f"{subject}\n{body}")
        language = "Arabic" if reply_arabic else "English"
        known = memory_facts(context)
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
        steps = f"Steps: {' | '.join(customer_safe_steps(diagnosis.customer_steps))}."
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
        facts = "\n".join(part for part in (who, steps, known, money_fact, language_rule) if part)
        result = await call_structured(
            ReplyDraft,
            system=build_system(REPLY_PROMPT),
            user=build_user(subject, body, facts, history=ticket_history(context)),
            offline=offline,
            agent="resolution",
        )
        draft = result.output
        if not reply_arabic and has_arabic(draft.customer_reply):
            # An English ticket answered in Arabic is not sent: the deterministic reply is in the
            # right language, and a customer reading a language they did not write in is worse
            # than a plainer answer. The other direction is left to the model: offline() is English.
            draft = offline()
        # The customer's own steps only (0044). ``customer_safe_steps`` stays in front as a second
        # filter: the list is the model's, and a team step in it must still not reach the reply.
        intended = customer_safe_steps(diagnosis.customer_steps)
        reply = shorten_reply(
            _ground_response(drop_article_references(draft.customer_reply), intended)
        )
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
