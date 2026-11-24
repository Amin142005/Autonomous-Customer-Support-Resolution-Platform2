"""``GET /audit``: who changed what. Admin only."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.security import AuthUser, require_role
from app.schemas.common import Role
from app.services import audit_service
from app.services.audit_service import AuditPage

router = APIRouter(prefix="/audit", tags=["audit"])
ADMIN = Depends(require_role(Role.ADMIN))


@router.get("", response_model=AuditPage)
async def list_audit(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    actor: str | None = Query(None, max_length=255),
    action: str | None = Query(None, max_length=200),
    _: AuthUser = ADMIN,
    session: AsyncSession = Depends(get_session),
) -> AuditPage:
    return await audit_service.list_logs(
        session, page=page, page_size=page_size, actor=actor, action=action
    )
