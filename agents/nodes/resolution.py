"""Resolution nodes: resolution_planning, risk_check, execute_resolution, memory_update (F8-F11)."""

from __future__ import annotations

import logging
from typing import Any

from app.core import database
from app.repositories import ApprovalRepository, CustomerRepository, ResolutionActionRepository
from app.schemas.common import ActionStatus, ApprovalStatus
from app.schemas.workflow import EvidenceItem, ToolCallRecord
from app.tools import get_registry

from agents import rules
from agents.nodes.common import (
    classification_of,
    context_of,
    customer_text,
    diagnosis_of,
    dump,
    evidence_of,
    finish,
    latest_customer_message,
    plan_of,
    severity_of,
    ticket_body,
    tracer_for,
)
from agents.risk import assess_risk, choose_route
from agents.specialists import EscalationAgent, ResolutionAgent, run_tool
from agents.state import SupportState
from memory.memory_service import MemoryService

logger = logging.getLogger("clouddesk.nodes")

PLANNING = "resolution_planning"
RISK = "risk_check"
EXECUTE = "execute_resolution"
MEMORY = "memory_update"

REFUND_TOOL = "create_refund_request"
#: A refund that is planned, waiting for a person, or already executed: money is in flight.
REFUND_IN_FLIGHT = (
    ActionStatus.PLANNED.value,
    ActionStatus.AWAITING_APPROVAL.value,
    ActionStatus.EXECUTED.value,
)


async def _other_customer_markers(customer_id: str) -> list[str]:
    """Names and companies of OTHER customers, used only to block leaks. Never stored in state."""
    async with database.session_scope() as session:
        others = [c for c in await CustomerRepository(session).list_all() if c.id != customer_id]
    return [m for c in others for m in (c.name, c.company) if m]


async def _refund_already_requested(ticket_id: str) -> bool:
    """True when this ticket already carries a refund request, from any of its runs.

    A second run re-reads the same charges, and two charges stay one duplicate, so without this the
    follow-up run planned the same refund again.
    """
    async with database.session_scope() as session:
        rows = await ResolutionActionRepository(session).list_for_ticket(ticket_id)
    return any(row.tool == REFUND_TOOL and row.status in REFUND_IN_FLIGHT for row in rows)


async def resolution_planning(state: SupportState) -> dict[str, Any]:
    tracer = tracer_for(state)
    async with tracer.node(PLANNING):
        result = await ResolutionAgent().run(
            ticket_id=state["ticket_id"],
            subject=state["subject"],
            body=ticket_body(state),
            classification=classification_of(state),
            severity=severity_of(state),
            context=context_of(state),
            diagnosis=diagnosis_of(state),
            evidence=evidence_of(state),
            other_customer_markers=await _other_customer_markers(state["customer_id"]),
            rule_text=f"{state['subject']}\n{customer_text(state)}",
            refund_already_requested=await _refund_already_requested(state["ticket_id"]),
            policy_escalation=rules.rule_escalation(
                f"{state['subject']}\n{customer_text(state)}", state.get("plan_name")
            )
            is not None,
            newest_customer_text=customer_text(state),
            # The language of the reply is the language of the newest message (0046's rule): the
            # subject and the opening message are the ticket as it was opened, not what the
            # customer just wrote.
            language_text=latest_customer_message(state) or None,
            # 0069: the reply answers the newest message, so that message is marked as the one to
            # answer instead of leaving the ticket's opening problem as the only subject in view.
            latest_customer_text=latest_customer_message(state) or None,
        )
        await tracer.llm(PLANNING, result.usage, result.duration_ms, "resolution plan")
    return finish(PLANNING, {"resolution_plan": dump(result.output)}, result.usage)


async def risk_check(state: SupportState) -> dict[str, Any]:
    """Policy escalation (rules win) and the risk level. Picks the route the graph follows."""
    tracer = tracer_for(state)
    async with tracer.node(RISK):
        severity = severity_of(state)
        result = await EscalationAgent().run(
            state["subject"],
            ticket_body(state),
            state.get("plan_name"),
            severity,
            # 0067: the article's own escalation conditions go with the decision.
            evidence=[EvidenceItem(**item) for item in state.get("evidence") or []],
        )
        await tracer.llm(RISK, result.usage, result.duration_ms, "escalation judgement")
        decision = result.output
        plan = plan_of(state)
        level, reasons = assess_risk(
            plan,
            severity=severity,
            policy_escalation=decision.policy_matched,
            injection_suspected=bool(state.get("injection_suspected")),
        )
        route = choose_route(plan, escalation_required=decision.escalation_required)
    return finish(
        RISK,
        {
            "risk": {"level": level, "reasons": reasons},
            "route": route,
            "escalation_required": decision.escalation_required,
            "escalation_reason": decision.reason or None,
            "escalation_team": decision.team,
            "escalation_severity": decision.severity.value,
        },
        result.usage,
    )


FINISHED_ACTIONS = (
    ActionStatus.EXECUTED.value,
    ActionStatus.FAILED.value,
    ActionStatus.SKIPPED.value,
)


async def _approval_recorded(workflow_id: str) -> bool:
    """True only when the database holds an APPROVED request for this run.

    The database is the source of truth, not the graph state: an action that needs approval
    never runs on the word of a state field alone (CLAUDE.md 18.1).
    """
    async with database.session_scope() as session:
        approval = await ApprovalRepository(session).latest_for_workflow(workflow_id)
        return approval is not None and approval.status == ApprovalStatus.APPROVED.value


def _refund_that_ran(state: SupportState, reply: str, status: str) -> str:
    """The reply was written before the human decision; the refund sentence now has to say so (0045).

    ``execute_resolution`` is where an approved refund actually runs, and it puts the plan's reply
    back into ``final_response``. That reply was written in ``resolution_planning``, before the
    pause, and its refund sentence asks the customer to wait for a person: the real-model run on
    NT-3027 sent exactly that after the money had been released. The sentence is rewritten here
    from the charge rows and the status the refund provider returned.
    """
    from agents import money
    from agents.specialists.resolution import refresh_refund_statement

    duplicate = money.duplicate_charge(context_of(state).charges)
    if not duplicate:
        return reply
    return refresh_refund_statement(
        reply,
        duplicate,
        status=status,
        approved=state.get("approval_status") == ApprovalStatus.APPROVED.value,
    )


async def execute_resolution(state: SupportState) -> dict[str, Any]:
    """Run the planned actions through ``ToolRegistry``: the one path for auto and approved actions.

    An action that needs approval runs only when an approved request is recorded for this run, and
    then the registry is told so with ``approved=True``. Otherwise it stays ``awaiting_approval``.
    Re-running is safe: an action that already finished for this run is not run again.
    """
    tracer = tracer_for(state)
    outcomes: list[dict[str, Any]] = []
    refund_status: str | None = None
    async with tracer.node(EXECUTE):
        plan = plan_of(state)
        registry = get_registry()
        approved = await _approval_recorded(state["workflow_id"])
        calls: list[ToolCallRecord] = []
        for action in plan.actions:
            async with database.session_scope() as session:
                repo = ResolutionActionRepository(session)
                row = await repo.for_workflow_tool(state["workflow_id"], action.tool)
                if row is None:
                    row = await repo.add(
                        workflow_id=state["workflow_id"],
                        ticket_id=state["ticket_id"],
                        tool=action.tool,
                        args=action.args,
                        requires_approval=action.requires_approval,
                        status=(
                            ActionStatus.AWAITING_APPROVAL.value
                            if action.requires_approval
                            else ActionStatus.PLANNED.value
                        ),
                    )
                row_id, row_status = row.id, row.status
            if row_status in FINISHED_ACTIONS:
                outcomes.append({"id": row_id, "tool": action.tool, "status": row_status})
                continue
            if action.requires_approval and not approved:
                outcomes.append(
                    {"id": row_id, "tool": action.tool, "status": ActionStatus.AWAITING_APPROVAL.value}
                )
                continue
            result = await run_tool(
                registry, action.tool, action.args, calls, approved=action.requires_approval
            )
            status = ActionStatus.EXECUTED if result.ok else ActionStatus.FAILED
            async with database.session_scope() as session:
                row = await ResolutionActionRepository(session).get(row_id)
                row.status = status.value
                row.result = result.data if result.ok else {"error": result.error}
            outcomes.append({"id": row_id, "tool": action.tool, "status": status.value})
            if result.ok and action.tool == REFUND_TOOL:
                refund_status = str((result.data or {}).get("status") or "")
        await tracer.tool_calls(EXECUTE, calls)
    reply = plan.customer_reply
    if refund_status is not None:
        reply = _refund_that_ran(state, reply, refund_status)
    return finish(EXECUTE, {"actions": outcomes, "final_response": reply})


async def memory_update(state: SupportState) -> dict[str, Any]:
    """Remember the issue and resolution (F11). Best effort: a failure is recorded, not fatal."""
    tracer = tracer_for(state)
    errors: list[str] = []
    async with tracer.node(MEMORY):
        try:
            async with database.session_scope() as session:
                await MemoryService(session).record_resolution(
                    state["customer_id"],
                    state["ticket_id"],
                    issue_summary=classification_of(state).summary,
                    # The customer's steps, not the team's: these notes are read back to the reply
                    # model as "what we know about this customer", and the team's runbook has no
                    # business in a customer reply (0044 closed the direct path, not this one).
                    troubleshooting_steps=diagnosis_of(state).customer_steps,
                    resolution_summary=plan_of(state).summary,
                )
        except Exception as exc:
            logger.warning("memory update failed", exc_info=True)
            errors.append(f"memory_update: {type(exc).__name__}")
    update: dict[str, Any] = {"errors": errors} if errors else {}
    return finish(MEMORY, update)
