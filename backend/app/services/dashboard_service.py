"""Dashboard numbers for ``GET /dashboard/summary``. Read-only counts over existing tables."""

from datetime import UTC, datetime

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import ApprovalRequest, Escalation, Ticket, WorkflowEvent
from app.schemas.common import ApprovalStatus, EscalationStatus, Severity, TicketStatus
from app.schemas.tickets import TicketSummary, WorkflowEventOut
from app.services import ticket_service

RECENT_TICKETS = 6
RECENT_ACTIVITY = 8
OPEN_STATUSES = [s.value for s in TicketStatus if s not in (TicketStatus.RESOLVED, TicketStatus.CLOSED)]


class DashboardSummary(BaseModel):
    open_tickets: int
    resolved_today: int
    pending_approvals: int
    escalations_open: int
    avg_resolution_minutes: float
    by_severity: dict[str, int]
    by_category: dict[str, int]
    recent_tickets: list[TicketSummary] = Field(default_factory=list)
    agent_activity: list[WorkflowEventOut] = Field(default_factory=list)


async def _count(session: AsyncSession, stmt) -> int:
    return int((await session.execute(stmt)).scalar_one() or 0)


async def summary(session: AsyncSession) -> DashboardSummary:
    open_tickets = await _count(
        session, select(func.count()).select_from(Ticket).where(Ticket.status.in_(OPEN_STATUSES))
    )
    start_of_day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    resolved_today = await _count(
        session,
        select(func.count()).select_from(Ticket).where(Ticket.resolved_at >= start_of_day),
    )
    pending = await _count(
        session,
        select(func.count())
        .select_from(ApprovalRequest)
        .where(ApprovalRequest.status == ApprovalStatus.PENDING.value),
    )
    escalations_open = await _count(
        session,
        select(func.count())
        .select_from(Escalation)
        .where(Escalation.status == EscalationStatus.OPEN.value),
    )

    by_severity = {s.value: 0 for s in Severity}
    for sev, n in (
        await session.execute(
            select(Ticket.severity, func.count()).where(Ticket.severity.is_not(None)).group_by(Ticket.severity)
        )
    ).all():
        by_severity[sev] = n
    by_category = {
        cat: n
        for cat, n in (
            await session.execute(
                select(Ticket.category, func.count())
                .where(Ticket.category.is_not(None))
                .group_by(Ticket.category)
            )
        ).all()
    }

    # Average time to resolve, over tickets that have a resolved_at.
    resolved = (
        await session.execute(
            select(Ticket.created_at, Ticket.resolved_at).where(Ticket.resolved_at.is_not(None))
        )
    ).all()
    minutes = [(r - c).total_seconds() / 60 for c, r in resolved if r and c]
    avg = round(sum(minutes) / len(minutes), 1) if minutes else 0.0

    recent = list(
        (await session.execute(select(Ticket).order_by(Ticket.updated_at.desc()).limit(RECENT_TICKETS)))
        .scalars()
        .all()
    )
    events = (
        (
            await session.execute(
                select(WorkflowEvent).order_by(WorkflowEvent.created_at.desc()).limit(RECENT_ACTIVITY)
            )
        )
        .scalars()
        .all()
    )
    return DashboardSummary(
        open_tickets=open_tickets,
        resolved_today=resolved_today,
        pending_approvals=pending,
        escalations_open=escalations_open,
        avg_resolution_minutes=avg,
        by_severity=by_severity,
        by_category=by_category,
        recent_tickets=await ticket_service.summaries(session, recent),
        agent_activity=[
            WorkflowEventOut(
                id=e.id,
                workflow_id=e.workflow_id,
                ticket_id=e.ticket_id,
                event_type=e.event_type,
                node=e.node,
                message=str((e.payload or {}).get("message", "")),
                duration_ms=e.duration_ms,
                payload=e.payload or {},
                created_at=e.created_at,
            )
            for e in events
        ],
    )
