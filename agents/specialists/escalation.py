"""Escalation Agent (F10): policy rules ALWAYS win; the model only judges grey areas.

    matched = rules.rule_escalation(...)            # policy
    result  = await call_structured(...)            # judgement
    if matched:  decision = policy decision
    elif the model wants to escalate and (severity is high or critical AND it is unsure): keep it
    else:        no escalation (a vague model escalation is distrusted)
"""

from __future__ import annotations

import re
import time

from app.core.llm import call_structured
from app.schemas.common import Severity
from app.schemas.workflow import EscalationDecision, EvidenceItem, ToolCallRecord
from app.tools import ToolRegistry

from agents import rules
from agents.prompts import ESCALATION_PROMPT, build_system, build_user
from agents.specialists.base import AgentResult, elapsed_ms, excerpt_facts, run_tool

LOW_CONFIDENCE = 0.5
DEFAULT_TEAM = "support_leads"
SERIOUS = (Severity.HIGH, Severity.CRITICAL)

#: How many passages the escalation decision reads. The article's own "when to contact support"
#: section is one of them, and it is the only place a condition such as "cable speed below 70% of
#: the plan is a line fault" is written down.
MAX_ESCALATION_PASSAGES = 6
#: How sure the model has to be to escalate on the article's own condition.
ARTICLE_CONFIDENCE = 0.6
_WORD = re.compile(r"\w+", re.UNICODE)

#: The heading an article uses for "when does this go to a person". Matched on the heading, not on
#: the body, so a new condition can be added to an article with no code change.
_ESCALATION_HEADING = re.compile(
    # Written as the folded heading spells it (ة -> ه, ى -> ي, أ إ -> ا), because the heading is
    # folded before it is matched: "إمتى يتصعّد لموظف" arrives as "امتي يتصعد لموظف".
    r"when to escalate|when to contact|contact support|escalat"
    r"|امتي بتتصل بالدعم|امتي يتصعد|امتي تصعد|امتي بنصعد|تصعيد|تصعد|بتتصل بالدعم",
    re.IGNORECASE,
)
_AR_DIACRITICS = re.compile(r"[\u064b-\u0652\u0670]")
_HEADING_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ّ": ""})


def _fold_heading(text: str) -> str:
    return _AR_DIACRITICS.sub("", (text or "")).translate(_HEADING_FOLD).lower()


def escalation_policy(evidence: list[EvidenceItem] | None) -> str:
    """The article's own escalation section, or "" when the evidence carries none.

    This is the mechanism: the conditions live in the article ("### امتى بتتصل بالدعم"), so a
    condition added to an article reaches the decision without touching this file. The rules in
    ``agents/rules.py`` are only the safety net for a model that says nothing at all.
    """
    sections = [
        item.snippet.strip()
        for item in evidence or []
        if _ESCALATION_HEADING.search(_fold_heading(item.heading)) and item.snippet.strip()
    ]
    return "\n".join(dict.fromkeys(sections))


#: The teams an article names in words. This maps a display name to the id the escalation record
#: uses; it is not a list of conditions, so a new condition needs no change here.
_TEAM_NAMES = {
    "فريق الشبكة": "network_team",
    "شبكة": "network_team",
    "network team": "network_team",
    "فريق الفواتير": "billing_disputes",
    "billing team": "billing_disputes",
    "فريق الأمن": "security_response",
    "security team": "security_response",
}


def team_id(name: str | None) -> str | None:
    """The team id for the name a passage or the model used, or the name unchanged."""
    if not name:
        return None
    cleaned = name.strip()
    return _TEAM_NAMES.get(cleaned) or _TEAM_NAMES.get(cleaned.lower()) or cleaned


def _quotes_the_condition(quote: str, policy: str) -> bool:
    """True when ``quote`` really is a phrase of the article's escalation section.

    A condition is quoted, not paraphrased: three consecutive words of the article's own text.
    Otherwise "the phone does not support 5G" would pass for a condition the article never wrote.
    """
    words = _WORD.findall((quote or "").lower())
    if len(words) < 3:
        return False
    haystack = " ".join(_WORD.findall((policy or "").lower()))
    return " ".join(words[:3]) in haystack


def _quotes_a_passage(reason: str, passages: list[str]) -> bool:
    """True when the model's reason repeats three consecutive words of a passage.

    Used when the evidence carries no escalation policy: the guard against a vague model
    escalation stays, and the model has to say which passage it is acting on.
    """
    words = _WORD.findall((reason or "").lower())
    if len(words) < 3:
        return False
    haystack = " ".join(" ".join(_WORD.findall(passage.lower())) for passage in passages)
    return any(" ".join(words[i : i + 3]) in haystack for i in range(len(words) - 2))


class EscalationAgent:
    async def run(
        self,
        subject: str,
        body: str,
        plan_name: str | None = None,
        severity: Severity = Severity.MEDIUM,
        evidence: list[EvidenceItem] | None = None,
    ) -> AgentResult[EscalationDecision]:
        started = time.perf_counter()
        policy = rules.rule_escalation(f"{subject}\n{body}", plan_name)
        passages = excerpt_facts(
            [item.model_dump() for item in evidence or []], limit=MAX_ESCALATION_PASSAGES
        )
        article_policy = escalation_policy(evidence)
        facts = f"Severity: {severity.value}. Plan: {plan_name}."
        if article_policy:
            facts += (
                "\nEscalation policy from the article the customer's message is about. Any "
                "situation below that matches the customer's message must be escalated to the "
                "team it names:\n" + article_policy
            )
        if passages:
            facts += (
                "\nKnowledge-base passages for this ticket:\n" + "\n".join(passages)
            )

        def offline() -> EscalationDecision:
            # Offline the model never volunteers an escalation: rules are the only trigger.
            return EscalationDecision(escalation_required=False, confidence=0.8)

        result = await call_structured(
            EscalationDecision,
            system=build_system(ESCALATION_PROMPT),
            user=build_user(subject, body, facts),
            offline=offline,
            agent="escalation",
        )
        model = result.output

        if policy:
            decision = EscalationDecision(
                escalation_required=True,
                team=team_id(policy.team) or policy.team,
                reason=policy.reason,
                severity=policy.severity,
                policy_matched=True,
                rule_ids=list(policy.rule_ids),
                confidence=1.0,
            )
        elif (
            model.escalation_required
            and article_policy
            and model.confidence >= ARTICLE_CONFIDENCE
            and model.condition_confirmed
            and _quotes_the_condition(model.matched_condition, article_policy)
        ):
            # 0067: the article states the condition and the model matched it. The conditions come
            # from the article, so a new one needs no code change; rules.py is only the safety net
            # for a model that says nothing.
            # 0069: matching the article's condition is not enough - the condition has to be met,
            # and only the customer's own message can say that. CD-3146 ("I pay for 5G and I do not
            # get it") matched "the area has no 5G coverage" and escalated, though nobody had
            # checked the coverage or whether the phone supports n78: the customer lost the six
            # steps the article gives and got a hand-over sentence instead. The decision now has to
            # name the condition and say the customer's message confirms it.
            decision = model.model_copy(
                update={
                    "team": team_id(model.team) or DEFAULT_TEAM,
                    "severity": severity,
                    "policy_matched": False,
                    "reason": model.reason
                    or "The article's escalation conditions cover this case",
                }
            )
        elif (
            model.escalation_required
            and passages
            and model.confidence >= ARTICLE_CONFIDENCE
            and _quotes_a_passage(model.reason, passages)
        ):
            decision = model.model_copy(
                update={
                    "team": team_id(model.team) or DEFAULT_TEAM,
                    "severity": severity,
                    "policy_matched": False,
                }
            )
        elif model.escalation_required and severity in SERIOUS and model.confidence < LOW_CONFIDENCE:
            decision = model.model_copy(
                update={"team": model.team or DEFAULT_TEAM, "severity": severity, "policy_matched": False}
            )
        else:
            decision = EscalationDecision(
                escalation_required=False,
                reason="No policy rule matched",
                severity=severity,
                confidence=model.confidence,
            )
        return AgentResult(decision, result.usage, elapsed_ms(started))

    async def file(
        self,
        decision: EscalationDecision,
        ticket_id: str,
        workflow_id: str | None = None,
        registry: ToolRegistry | None = None,
    ) -> AgentResult[dict]:
        """Record the escalation and notify the team, through ``ToolRegistry`` (the safe path)."""
        started = time.perf_counter()
        calls: list[ToolCallRecord] = []
        if not decision.escalation_required or not decision.team:
            return AgentResult({}, duration_ms=elapsed_ms(started))
        result = await run_tool(
            registry,
            "create_escalation",
            {
                "ticket_id": ticket_id,
                "team": decision.team,
                "reason": decision.reason,
                "severity": decision.severity.value,
                "workflow_id": workflow_id,
            },
            calls,
        )
        return AgentResult(result.data or {}, duration_ms=elapsed_ms(started), tool_calls=calls)
