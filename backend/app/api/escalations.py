"""``/escalations`` routes. HTTP, auth and RBAC only; ``escalation_service`` does the work."""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.security import AuthUser, require_role
from app.schemas.common import EscalationStatus, Role
from app.schemas.records import EscalationOut
from app.services import escalation_service

router = APIRouter(prefix="/escalations", tags=["escalations"])
VIEWER = Depends(require_role(Role.VIEWER))
AGENT = Depends(require_role(Role.AGENT))
STATUS_QUERY = Query(None, alias="status")


class EscalationUpdate(BaseModel):
    status: EscalationStatus


@router.get("", response_model=list[EscalationOut])
async def list_escalations(
    status_: EscalationStatus | None = STATUS_QUERY,
    _: AuthUser = VIEWER,
    session: AsyncSession = Depends(get_session),
) -> list[EscalationOut]:
    return await escalation_service.list_escalations(session, status_)


@router.patch("/{escalation_id}", response_model=EscalationOut)
async def update_escalation(
    escalation_id: str,
    body: EscalationUpdate,
    _: AuthUser = AGENT,
    session: AsyncSession = Depends(get_session),
) -> EscalationOut:
    try:
        return await escalation_service.set_status(session, escalation_id, body.status)
    except escalation_service.EscalationNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Escalation not found") from exc
