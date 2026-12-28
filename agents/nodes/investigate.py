"""Investigate nodes: customer_context, knowledge_retrieval, troubleshooting (F4-F7)."""

from __future__ import annotations

from typing import Any

from agents.nodes.common import (
    cases_of,
    category_of,
    context_of,
    customer_text,
    dump,
    evidence_of,
    finish,
    latest_customer_message,
    ticket_body,
    tracer_for,
)
from agents.specialists import CustomerAgent, KnowledgeAgent, TroubleshootingAgent
from agents.specialists.followup import continues_the_old_problem
from agents.state import SupportState

CONTEXT = "customer_context"
KNOWLEDGE = "knowledge_retrieval"
TROUBLESHOOTING = "troubleshooting"


async def customer_context(state: SupportState) -> dict[str, Any]:
    tracer = tracer_for(state)
    async with tracer.node(CONTEXT):
        result = await CustomerAgent().run(state["customer_id"], state["ticket_id"])
        await tracer.tool_calls(CONTEXT, result.tool_calls)
    return finish(CONTEXT, {"customer_context": dump(result.output)})


def search_focus(state: SupportState) -> str:
    """The customer's newest message when it brings a problem of its own, else "".

    0069: the search reads one subject, not two. The query used to be the ticket subject, the
    newest message and the opening message glued together, so the words of the old problem
    outvoted the new one: on a ticket titled "الواي فاي ضعيف في أوضة النوم", the follow-up
    "نسيت كلمة سر الراوتر" was still searched as a weak-signal ticket and the password article was
    a runner-up at best. The customer's newest subject is what the knowledge base is asked about.

    "" means the ticket itself is the subject, and that is the case in two situations: the customer
    has not written since the ticket was opened, or the message is a continuation ("لسه مش شغال",
    "نفس المشكلة") that names no subject of its own. A continuation searched on its own words finds
    the voicemail or the static-IP article, not the one the customer is still waiting on.
    """
    newest = latest_customer_message(state)
    if not newest or continues_the_old_problem(newest):
        return ""
    return newest


async def knowledge_retrieval(state: SupportState) -> dict[str, Any]:
    tracer = tracer_for(state)
    async with tracer.node(KNOWLEDGE):
        # 0068: the article is the one for the message the customer just wrote. Searching the whole
        # thread let the opening message decide the article, so a follow-up ("the cable speed is
        # below 70%") was answered from the article the ticket opened with - and its escalation
        # policy was the wrong article's too.
        # 0069: and it is searched on that message alone. The subject was still prepended by the
        # Knowledge Agent, so the old problem came back in through the query itself.
        focus = search_focus(state)
        result = await KnowledgeAgent().run(
            "" if focus else state["subject"],
            focus or ticket_body(state),
            category_of(state).value,
        )
        await tracer.tool_calls(KNOWLEDGE, result.tool_calls)
    return finish(
        KNOWLEDGE,
        {
            "evidence": [dump(e) for e in result.output.evidence],
            "previous_cases": [dump(c) for c in result.output.previous_cases],
        },
    )


async def troubleshooting(state: SupportState) -> dict[str, Any]:
    tracer = tracer_for(state)
    async with tracer.node(TROUBLESHOOTING):
        # 0069: the diagnosis reads the customer's own words, never our own reply. The thread it
        # used to read carried the previous reply with its numbered steps, so a follow-up was
        # diagnosed with the steps we had just sent - and they came back to the customer a second
        # time. The steps of a reply come from one article: when the customer's newest message is
        # the subject, only the article that message matched is handed over.
        result = await TroubleshootingAgent().run(
            state["subject"],
            customer_text(state),
            category_of(state),
            context_of(state),
            evidence_of(state),
            cases_of(state),
            latest=latest_customer_message(state),
            best_article_only=bool(search_focus(state)),
        )
        await tracer.tool_calls(TROUBLESHOOTING, result.tool_calls)
        await tracer.llm(TROUBLESHOOTING, result.usage, result.duration_ms, "diagnosis")
    return finish(TROUBLESHOOTING, {"diagnosis": dump(result.output)}, result.usage)
