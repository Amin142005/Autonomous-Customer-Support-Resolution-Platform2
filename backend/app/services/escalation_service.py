"""List escalations and change their status. Used by ``/escalations``."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Escalation
from app.repositories.workflows import EscalationRepository
from app.schemas.common import EscalationStatus
from app.schemas.records import EscalationOut


class EscalationNotFoundError(LookupError):
    pass


async def list_escalations(
    session: AsyncSession, status: EscalationStatus | None = None
) -> list[EscalationOut]:
    stmt = select(Escalation).order_by(Escalation.created_at.desc())
    if status is not None:
        stmt = stmt.where(Escalation.status == status.value)
    rows = (await session.execute(stmt)).scalars().all()
    return [EscalationOut.model_validate(r) for r in rows]


async def set_status(
    session: AsyncSession, escalation_id: str, status: EscalationStatus
) -> EscalationOut:
    escalation = await EscalationRepository(session).get(escalation_id)
    if escalation is None:
        raise EscalationNotFoundError(escalation_id)
    escalation.status = status.value
    await session.flush()
    return EscalationOut.model_validate(escalation)
