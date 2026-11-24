"""``GET /agents``: the six agents, the workflow graph and run statistics."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.security import AuthUser, require_role
from app.schemas.common import Role
from app.services import agent_service
from app.services.agent_service import AgentsResponse

router = APIRouter(prefix="/agents", tags=["agents"])
VIEWER = Depends(require_role(Role.VIEWER))


@router.get("", response_model=AgentsResponse)
async def get_agents(
    _: AuthUser = VIEWER,
    session: AsyncSession = Depends(get_session),
) -> AgentsResponse:
    return await agent_service.overview(session)
