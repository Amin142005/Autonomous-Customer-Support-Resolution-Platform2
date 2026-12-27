"""Starting and running the support workflow (CLAUDE.md 4.1 steps 2-4). Knows nothing about HTTP.

``create_run`` records the run and commits, so the background task can see it. ``start_workflow``
streams the graph and saves the state after EVERY node, so the console can poll progress. When the
graph pauses at ``human_approval`` the run becomes ``waiting_on_approval`` and an approval request
is recorded; ``resume_workflow`` continues it with the human decision (CLAUDE.md 4.1 steps 5-8).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import database
from app.core.config import get_settings
from app.core.observability import WorkflowTracer
from app.models.entities import WorkflowRun
from app.repositories import (
    ApprovalRepository,
    CustomerRepository,
    ResolutionActionRepository,
    TicketMessageRepository,
    TicketRepository,
    WorkflowRunRepository,
)
from app.schemas.common import (
    ActionStatus,
    ApprovalStatus,
    EventType,
    RunStatus,
    SenderType,
    TicketStatus,
)
from app.services import customer_emails, ticket_service, workflow_view

logger = logging.getLogger("clouddesk.workflow")

ACTIVE_RUN = (RunStatus.PENDING.value, RunStatus.RUNNING.value)

#: How much of the conversation a run reads: the last few messages, each cut to this many chars.
MAX_CONVERSATION_MESSAGES = 6
MAX_CONVERSATION_CHARS = 600


class WorkflowConflictError(RuntimeError):
    """The ticket is waiting on a person or already has a run in progress (HTTP 409)."""


class NoWorkflowError(LookupError):
    """The ticket has never been run."""


async def create_run(session: AsyncSession, ticket_ref: str) -> WorkflowRun:
    """Record a new run for the ticket and commit it. Raises ``WorkflowConflictError`` on a clash."""
    ticket = await ticket_service.find_ticket(session, ticket_ref)
    if ticket.status == TicketStatus.WAITING_ON_APPROVAL.value:
        raise WorkflowConflictError("Ticket is waiting on approval")
    runs = WorkflowRunRepository(session)
    latest = await runs.latest_for_ticket(ticket.id)
    if latest is not None and latest.status in ACTIVE_RUN:
        raise WorkflowConflictError("A workflow is already running for this ticket")
    run = await runs.add(
        ticket_id=ticket.id,
        thread_id=str(uuid.uuid4()),
        status=RunStatus.RUNNING.value,
        state={},
    )
    await session.commit()  # the background task opens its own session and must see this row
    return run


def conversation_of(messages: list[Any], opening: str) -> list[dict[str, Any]]:
    """The messages sent on the ticket after it was opened, oldest first, the last few only.

    The opening message is stored twice, on the ticket and as its first message, and the run
    already has it as ``body``: the first customer message that repeats it is dropped, so the
    agents do not read the same paragraph twice.
    """
    later: list[dict[str, Any]] = []
    opening_seen = False
    for message in messages:
        if message.is_internal:
            continue
        body = message.body or ""
        if not opening_seen and message.sender_type == SenderType.CUSTOMER.value:
            opening_seen = True
            if body.strip() == (opening or "").strip():
                continue
        later.append(
            {
                "sender": message.sender_type,
                "name": message.sender_name,
                "body": body[:MAX_CONVERSATION_CHARS],
            }
        )
    return later[-MAX_CONVERSATION_MESSAGES:]


async def _initial_state(run_id: str) -> dict[str, Any]:
    async with database.session_scope() as session:
        run = await WorkflowRunRepository(session).get(run_id)
        ticket = await TicketRepository(session).get(run.ticket_id)
        customer = await CustomerRepository(session).get(ticket.customer_id)
        messages = await TicketMessageRepository(session).list_for_ticket(ticket.id)
        return {
            "workflow_id": run.id,
            "ticket_id": ticket.id,
            "ticket_number": ticket.number,
            "customer_id": ticket.customer_id,
            "plan_name": customer.plan if customer else None,
            "subject": ticket.subject,
            "body": ticket.body,
            # The conversation the ticket turned into. Without this a run only ever sees the
            # message the ticket was opened with, so a follow-up got the first answer again.
            "conversation": conversation_of(messages, ticket.body),
            "approval_status": "not_required",
            "thread_id": run.thread_id,
        }


async def _save(run_id: str, state: dict[str, Any]) -> None:
    async with database.session_scope() as session:
        repo = WorkflowRunRepository(session)
        run = await repo.get(run_id)
        await repo.save_state(run, _jsonable(state), current_node=state.get("current_node"))


def _jsonable(state: dict[str, Any]) -> dict[str, Any]:
    state = dict(state)
    state.pop("thread_id", None)
    return state


def _config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}}


async def _drive(run_id: str, graph_input: Any, thread_id: str, tracer: WorkflowTracer) -> None:
    """Stream the graph, saving the state after EVERY node, then complete the run or record the pause."""
    from agents.graph import get_graph

    graph = await get_graph()
    config = _config(thread_id)
    state: dict[str, Any] = {}
    async for chunk in graph.astream(graph_input, config, stream_mode="values"):
        if "__interrupt__" in chunk:  # LangGraph reports a pause as an extra chunk
            chunk = {k: v for k, v in chunk.items() if k != "__interrupt__"}
            if not chunk:
                continue
        state = chunk
        await _save(run_id, state)
    snapshot = await graph.aget_state(config)
    if snapshot.next:  # the graph stopped before END: it is waiting for a person
        await _handle_interrupt(run_id, state, tracer)
        return
    async with database.session_scope() as session:
        repo = WorkflowRunRepository(session)
        await repo.set_status(await repo.get(run_id), RunStatus.COMPLETED)
    await _auto_send_reply(state)
    usage = state.get("token_usage", {})
    await tracer.emit(
        EventType.WORKFLOW_COMPLETED,
        message="workflow completed",
        payload={"completed_nodes": len(state.get("completed_nodes", []))},
    )
    logger.info("workflow completed", extra={"workflow_id": run_id, "tokens": usage.get("total_tokens", 0)})


async def _handle_interrupt(run_id: str, state: dict[str, Any], tracer: WorkflowTracer) -> None:
    """The graph paused at ``human_approval``: record the request, hold the ticket, tell the console.

    Idempotent: a second call for the same run reuses the pending request.
    """
    plan = state.get("resolution_plan") or {}
    pending = [
        {
            "tool": a["tool"],
            "arguments": a.get("args", {}),
            "requires_approval": True,
            "description": a.get("reason", ""),
        }
        for a in plan.get("actions", [])
        if a.get("requires_approval")
    ]
    risk = state.get("risk") or {}
    async with database.session_scope() as session:
        runs = WorkflowRunRepository(session)
        run = await runs.get(run_id)
        approvals = ApprovalRepository(session)
        approval = await approvals.latest_for_workflow(run_id)
        if approval is None or approval.status != ApprovalStatus.PENDING.value:
            names = ", ".join(a["tool"] for a in pending) or "an action"
            approval = await approvals.add(
                workflow_id=run_id,
                ticket_id=run.ticket_id,
                summary=f"Approve {names}: {plan.get('summary', '')}".strip(),
                status=ApprovalStatus.PENDING.value,
                payload={
                    "action": pending[0] if pending else None,
                    "actions": pending,
                    "risk_level": risk.get("level", "high"),
                    "reason": "; ".join(risk.get("reasons", [])) or "Needs human approval",
                },
            )
        actions = ResolutionActionRepository(session)
        for item in pending:
            if await actions.for_workflow_tool(run_id, item["tool"]) is None:
                await actions.add(
                    workflow_id=run_id,
                    ticket_id=run.ticket_id,
                    approval_id=approval.id,
                    tool=item["tool"],
                    args=item["arguments"],
                    requires_approval=True,
                    status=ActionStatus.AWAITING_APPROVAL.value,
                )
        ticket = await TicketRepository(session).get(run.ticket_id)
        await TicketRepository(session).set_status(ticket, TicketStatus.WAITING_ON_APPROVAL)
        await runs.save_state(
            run,
            _jsonable({**state, "approval_status": "pending", "approval_request_id": approval.id}),
            current_node="human_approval",
        )
        await runs.set_status(run, RunStatus.WAITING_ON_APPROVAL)
        approval_id = approval.id
    await tracer.emit(
        EventType.APPROVAL_REQUESTED,
        node="human_approval",
        message="waiting for human approval",
        payload={"approval_id": approval_id, "tools": [a["tool"] for a in pending]},
    )
    logger.info("workflow paused for approval", extra={"workflow_id": run_id})


def ai_sender_name() -> str:
    """Who the customer sees as the sender: the company this deployment speaks for."""
    return f"{get_settings().company_name} AI"


_AUTO_SENDABLE_APPROVAL = {"not_required", "approved"}


def _escalation_acknowledgement(state: dict[str, Any]) -> str:
    """The one message an escalated run sends, built from our own fields (never the draft).

    0046: the language follows the customer's newest message, not the ticket's opening one. The
    hand-over used to read ``state["subject"]`` and ``state["body"]``, which are the ticket as it
    was opened, so an Arabic follow-up inside an English ticket got an English hand-over (portal
    test, 2026-12-12: the customer reported an account takeover in Arabic and was answered in
    English). ``latest_customer_message`` is the newest message the customer actually wrote; the
    opening message decides only when they have not written since.
    """
    from agents.nodes.common import latest_customer_message
    from agents.specialists.resolution import escalation_acknowledgement
    from rag.text import has_arabic

    customer = (state.get("customer_context") or {}).get("customer") or {}
    name = (customer.get("name") or "").strip()
    newest = (latest_customer_message(state) or "").strip() or (state.get("body") or "")
    return escalation_acknowledgement(
        first_name=name.split()[0] if name else None,
        arabic=has_arabic(newest),
    )


def outbound_customer_message(state: dict[str, Any]) -> str:
    """What the customer may actually receive. The escalation decision gates the draft.

    The escalation agent is not advisory: when it matches, whatever the resolution agent drafted is
    discarded here, and the only message that can leave is the hand-over acknowledgement. This is
    the one place that decides, so a second send path cannot bypass it (0068). Returns "" when
    nothing may be sent (a run still waiting on a human, or auto-send turned off).
    """
    if state.get("escalation_required"):
        return _escalation_acknowledgement(state)
    if state.get("approval_status") not in _AUTO_SENDABLE_APPROVAL:
        return ""
    return state.get("final_response") or ""


async def _auto_send_reply(state: dict[str, Any]) -> None:
    """Post the AI's reply to the customer when a run finished without a human gate.

    Low-risk runs post the drafted reply, and so do approval runs after a human approved. An
    escalated run posts the fixed acknowledgement instead: the customer reported a problem and a
    person is taking it, so they hear that much and nothing more. Rejected approvals land here too.
    """
    if not get_settings().auto_send_replies:
        return
    await post_ai_message(state.get("ticket_id") or "", outbound_customer_message(state))


async def post_ai_message(ticket_id: str, body: str) -> bool:
    """Post a reply from the assistant on the ticket, and hold the ticket for the customer.

    The one place that writes an assistant message, so a short conversational answer and a
    finished workflow reach the customer the same way (same sender, same status, same email).
    Re-posting is safe: an identical assistant message on the ticket is not added twice. Returns
    True when a message was posted.
    """
    body = (body or "").strip()
    if not body or not ticket_id:
        return False
    async with database.session_scope() as session:
        messages = await TicketMessageRepository(session).list_for_ticket(ticket_id)
        if any(m.sender_type == SenderType.SYSTEM.value and m.body == body for m in messages):
            return False
        await TicketMessageRepository(session).add(
            ticket_id=ticket_id,
            sender_type=SenderType.SYSTEM.value,
            sender_name=ai_sender_name(),
            body=body,
        )
        tickets = TicketRepository(session)
        ticket = await tickets.get(ticket_id)
        if ticket.status in (TicketStatus.NEW.value, TicketStatus.IN_PROGRESS.value):
            await tickets.set_status(ticket, TicketStatus.WAITING_ON_CUSTOMER)
        await customer_emails.send_ticket_reply_email(
            session, ticket, sender_name=ai_sender_name(), body=body
        )
    return True


async def _fail(run_id: str, exc: Exception) -> None:
    logger.exception("workflow failed: %s", type(exc).__name__, extra={"workflow_id": run_id})
    try:
        async with database.session_scope() as session:
            repo = WorkflowRunRepository(session)
            run = await repo.get(run_id)
            if run is not None:
                await repo.set_status(run, RunStatus.FAILED, error=f"{type(exc).__name__}")
    except Exception:
        logger.exception("could not record workflow failure")


async def start_workflow(run_id: str) -> None:
    """Run the graph for ``run_id`` until it ends or pauses. Never raises: a failure becomes ``failed``."""
    try:
        initial = await _initial_state(run_id)
        thread_id = initial.pop("thread_id")
        tracer = WorkflowTracer(initial["workflow_id"], initial["ticket_id"])
        await _drive(run_id, initial, thread_id, tracer)
    except Exception as exc:  # noqa: BLE001 - a background run must never raise
        await _fail(run_id, exc)


async def resume_workflow(run_id: str, *, approved: bool, note: str | None = None) -> None:
    """Continue a paused run with the human decision (``Command(resume=...)``). Never raises."""
    from langgraph.types import Command

    try:
        async with database.session_scope() as session:
            run = await WorkflowRunRepository(session).get(run_id)
            thread_id, ticket_id = run.thread_id, run.ticket_id
        tracer = WorkflowTracer(run_id, ticket_id)
        await _drive(run_id, Command(resume={"approved": approved, "note": note}), thread_id, tracer)
    except Exception as exc:  # noqa: BLE001 - a background run must never raise
        await _fail(run_id, exc)


async def get_workflow(session: AsyncSession, ticket_ref: str) -> dict[str, Any]:
    ticket = await ticket_service.find_ticket(session, ticket_ref)
    view = await workflow_view.latest_view(session, ticket.id)
    if view is None:
        raise NoWorkflowError(ticket.number)
    return view
