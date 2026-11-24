"""``GET /dashboard/summary``. HTTP, auth and RBAC only."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.security import AuthUser, require_role
from app.schemas.common import Role
from app.services import dashboard_service
from app.services.dashboard_service import DashboardSummary

router = APIRouter(prefix="/dashboard", tags=["dashboard"])
VIEWER = Depends(require_role(Role.VIEWER))


@router.get("/summary", response_model=DashboardSummary)
async def get_summary(
    _: AuthUser = VIEWER,
    session: AsyncSession = Depends(get_session),
) -> DashboardSummary:
    return await dashboard_service.summary(session)
