"""Troubleshooting Agent (F7): probable causes and numbered steps, grounded in facts we hold."""

from __future__ import annotations

import time

from app.core.llm import call_structured
from app.schemas.common import Category
from app.schemas.workflow import (
    CustomerContext,
    Diagnosis,
    EvidenceItem,
    PreviousCase,
    ToolCallRecord,
)
from app.tools import ToolRegistry

from agents.prompts import (
    DIAGNOSIS_PROMPT,
    build_system,
    build_user,
    memory_facts,
    ticket_history,
)
from agents.specialists.base import AgentResult, elapsed_ms, run_tool

MAX_STEPS = 6

#: Which service to check for an active incident, per category. No entry = nothing to check.
SERVICE_FOR_CATEGORY: dict[Category, str] = {
    Category.LOGIN_ISSUE: "sso",
    Category.API_FAILURE: "api",
    Category.STORAGE_QUOTA: "storage",
    Category.INTEGRATION: "integrations",
}

#: (probable causes, steps) per category. Deterministic and easy to review.
#:
#: This is the OFFLINE fallback: with no model the steps come from here, so every step has to work
#: for any deployment. Product-specific steps ("seats purchased", "file recovery and version
#: history", "static IP") used to be here, and on a telecom ticket they read as invented
#: (the reply-quality eval). The retrieved article sections supply the specifics; a step below may only assume
#: what any support agent knows: the ticket, the plan and the customer's own numbers.
PLAYBOOKS: dict[Category, tuple[list[str], list[str]]] = {
    Category.LOGIN_ISSUE: (
        [
            "The sign-in method or the credentials are the problem",
            "The account is locked or waiting on a verification step",
        ],
        [
            "Check whether there is an active sign-in incident",
            "Confirm which sign-in method the customer uses",
            "Ask the customer to retry in a private window after clearing cookies",
            "If the account is locked, follow the account recovery process",
        ],
    ),
    Category.BILLING: (
        [
            "The amount charged does not match the plan",
            "The charge comes from a renewal or an add-on",
        ],
        [
            "Compare what the customer was charged with their plan and the latest invoice",
            "Check the billing cycle for a duplicate charge",
            "Send any refund or adjustment for human approval",
            "Confirm the outcome to the customer",
        ],
    ),
    Category.API_FAILURE: (
        [
            "Requests are above the plan's rate limit",
            "The credentials used are invalid or expired",
        ],
        [
            "Check the plan's rate limit against the call volume",
            "Read the Retry-After header on the 429 response",
            "Add exponential backoff and spread calls over a longer window",
        ],
    ),
    Category.WORKSPACE_PERMISSIONS: (
        ["Sharing is restricted by the plan or by the sharing setting"],
        [
            "Check the plan and the sharing setting",
            "Explain what the plan allows",
            "Offer a view-only link or an upgrade if sharing is required",
        ],
    ),
    Category.STORAGE_QUOTA: (
        ["Storage used is at or near the plan limit"],
        [
            "Compare storage used with the plan limit",
            "Suggest removing data the customer no longer needs",
            "Explain the storage add-on or a plan upgrade",
        ],
    ),
    Category.INTEGRATION: (
        ["The connection or the destination it points at changed"],
        [
            "Open the connection settings and check the connection",
            "Reconnect and re-select the destination",
            "Send a test message",
        ],
    ),
    Category.FEATURE_REQUEST: (
        ["Not a fault: a request for new behaviour"],
        [
            "Thank the customer",
            "Log the request on the roadmap",
            "Share the public voting page",
        ],
    ),
    Category.ACCOUNT: (
        ["Account or data change that needs the privacy team"],
        [
            "Verify the requester is an owner or admin of the account",
            "Explain the retention and erasure process",
            "Hand over to the privacy team before any deletion",
        ],
    ),
    Category.SECURITY: (
        ["Possible unauthorised access to an account"],
        [
            "Ask the customer to reset passwords and sign out all sessions",
            "Require MFA for the affected accounts",
            "Hand over to the security team to review the sign-in logs",
        ],
    ),
    Category.OTHER: (
        ["Not enough detail yet to name a cause"],
        [
            "Ask the customer for the exact error message and when it started",
            "Check the status page for active incidents",
            "Ask which device and connection the customer is using",
            "Hand over to the right team once the detail points to a known fault",
        ],
    ),
}


#: What the customer can do themselves, per category. The OFFLINE counterpart of
#: ``PLAYBOOKS``: those steps are our team's procedure, and since 0044 the reply is only ever
#: given the customer list. Every line here has to be something the customer does, never our work.
CUSTOMER_PLAYBOOKS: dict[Category, list[str]] = {
    Category.LOGIN_ISSUE: [
        "Try signing in again in a private window after clearing your cookies",
        "Use the same sign-in method you used before",
        "If your password is rejected, use the account recovery link",
    ],
    Category.BILLING: [
        "Compare the amount on your latest invoice with your plan",
        "Send us the invoice date and the amount you expected to pay",
    ],
    Category.API_FAILURE: [
        "Check the error code in the response you received",
        "Slow the requests down and retry after a short wait",
    ],
    Category.WORKSPACE_PERMISSIONS: [
        "Check who owns the workspace and what your plan allows",
        "Ask an owner to turn sharing on if you need it",
    ],
    Category.STORAGE_QUOTA: [
        "Check how much storage you are using against your plan",
        "Remove what you no longer need, or ask us about an add-on",
    ],
    Category.INTEGRATION: [
        "Open the connection settings and re-select the destination",
        "Send a test message to confirm it works",
    ],
    Category.FEATURE_REQUEST: [
        "Tell us what you would use it for, so we can pass it on",
        "Vote for it on the public voting page if you would like it sooner",
    ],
    Category.ACCOUNT: [
        "Confirm you are the account owner or an admin",
        "Tell us exactly what you want removed or changed",
    ],
    Category.SECURITY: [
        "Change your password and sign out of all sessions",
        "Turn on two-factor authentication if you have not already",
        "Send us the time you noticed the change",
    ],
    Category.OTHER: [
        "Send us the exact message or error you see",
        "Tell us when it started and which device you were using",
    ],
}


def _excerpts(evidence: list[EvidenceItem] | None, *, best_article_only: bool = False) -> str:
    """The retrieved article sections themselves, titled and cited.

    Only the titles used to be passed, so the steps were written from a title and a playbook
    rather than from the article (CD-3121, CD-3123). The snippet is the section text, and the
    citation says which section it came from. The first section is the best match (the evidence
    arrives ranked) and is marked as such: handed three unmarked sections, the model answered from
    whichever one it liked and blended the rest in (CD-3132).

    ``best_article_only`` keeps the sections of the best-ranked article and drops the runners-up.
    It is on when the customer's newest message is the subject: then the article for that message
    is the one the steps come from, and a second article's steps are how a password question was
    answered with the weak-signal steps (CD-3145). A continuation ("still down") keeps all of them,
    because the article the customer is still waiting on can be the second one.
    """
    items = list(evidence or [])
    if best_article_only and items:
        best_article = items[0].article_id
        items = [item for item in items if item.article_id == best_article]
    if not items:
        return "Knowledge base excerpts: none."
    blocks = [f"Knowledge base excerpts ({len(items)}), the retrieved article sections:"]
    for index, item in enumerate(items, start=1):
        mark = (
            " (best match - the causes and both step lists come from this one)"
            if index == 1
            else " (context only - never a source of steps)"
        )
        blocks.append(f"[{index}]{mark} {item.title} ({item.source})\n{item.snippet}")
    return "\n".join(blocks)


def _facts_causes(
    category: Category, context: CustomerContext, status: dict | None
) -> tuple[list[str], list[str]]:
    """Causes and steps that come from the customer's own numbers and any active incident."""
    causes: list[str] = []
    steps: list[str] = []
    if status and status.get("incidents"):
        causes.append(f"Active incident: {status['incidents'][0]['title']}")
        steps.append("Share the incident status with the customer and promise an update")
    sub = context.subscription or {}
    if category is Category.STORAGE_QUOTA and sub.get("storage_limit_gb"):
        used, limit = sub.get("storage_used_gb", 0), sub["storage_limit_gb"]
        if used >= 0.9 * limit:
            causes.append(f"Storage is {used:g} GB of {limit} GB, above 90% of the plan limit")
    if category is Category.BILLING:
        bought, in_use = sub.get("seats_purchased", 0), sub.get("seats_used", 0)
        if bought > in_use:
            causes.append(f"{bought} seats are billed but {in_use} are in use")
    if category is Category.API_FAILURE and sub.get("api_rate_limit_per_minute"):
        causes.append(f"Plan limit is {sub['api_rate_limit_per_minute']} requests per minute")
    return causes, steps


class TroubleshootingAgent:
    async def run(
        self,
        subject: str,
        body: str,
        category: Category,
        context: CustomerContext,
        evidence: list[EvidenceItem] | None = None,
        previous_cases: list[PreviousCase] | None = None,
        registry: ToolRegistry | None = None,
        *,
        latest: str = "",
        best_article_only: bool = False,
    ) -> AgentResult[Diagnosis]:
        started = time.perf_counter()
        calls: list[ToolCallRecord] = []

        status: dict | None = None
        service = SERVICE_FOR_CATEGORY.get(category)
        if service:
            check = await run_tool(registry, "check_service_status", {"service": service}, calls)
            status = check.data if check.ok else None

        fact_causes, fact_steps = _facts_causes(category, context, status)
        base_causes, base_steps = PLAYBOOKS.get(category, PLAYBOOKS[Category.OTHER])
        case_steps = next(
            (c.steps for c in (previous_cases or []) if c.category == category.value), []
        )

        customer_steps = CUSTOMER_PLAYBOOKS.get(category, CUSTOMER_PLAYBOOKS[Category.OTHER])

        def offline() -> Diagnosis:
            steps = list(dict.fromkeys([*fact_steps, *base_steps, *case_steps]))[:MAX_STEPS]
            return Diagnosis(
                probable_causes=[*fact_causes, *base_causes],
                steps=steps,
                customer_steps=list(customer_steps),
                service_status=status,
                confidence=0.8 if fact_causes else 0.6,
            )

        # 0069: the runbook steps an earlier run of this ticket wrote to memory stay out of the
        # diagnosis prompt, exactly as they already stayed out of the reply prompt (0044). Handed
        # back as "what we already know", they were the previous reply's steps, and the diagnosis
        # gave them to the customer a second time for a message they did not answer.
        known = memory_facts(context, skip_kinds=("troubleshooting",))
        facts = (
            f"Category: {category.value}. "
            f"Active incidents: {len((status or {}).get('incidents', []))}.\n"
            f"{_excerpts(evidence, best_article_only=best_article_only)}"
            + (f"\n{known}" if known else "")
        )
        result = await call_structured(
            Diagnosis,
            system=build_system(DIAGNOSIS_PROMPT),
            user=build_user(subject, body, facts, history=ticket_history(context), latest=latest),
            offline=offline,
            agent="troubleshooting",
        )
        diagnosis = result.output.model_copy(update={"service_status": status})
        diagnosis.steps = diagnosis.steps[:MAX_STEPS]
        # A model that named no customer steps is not allowed to borrow the team's procedure: the
        # customer list then comes from the playbook, which is written for customers.
        diagnosis.customer_steps = (
            diagnosis.customer_steps[:MAX_STEPS] or list(customer_steps)
        )
        return AgentResult(diagnosis, result.usage, elapsed_ms(started), calls)
