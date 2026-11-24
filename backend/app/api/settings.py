"""``GET /settings``: current configuration, read-only, no secrets. Admin only."""

from fastapi import APIRouter, Depends

from app.core.security import AuthUser, require_role
from app.schemas.common import Role
from app.services import settings_service
from app.services.settings_service import SettingsView

router = APIRouter(prefix="/settings", tags=["settings"])
ADMIN = Depends(require_role(Role.ADMIN))


@router.get("", response_model=SettingsView)
async def get_app_settings(_: AuthUser = ADMIN) -> SettingsView:
    return settings_service.current()
