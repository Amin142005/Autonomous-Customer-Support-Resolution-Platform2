"""Read the audit log for ``GET /audit``. Rows are written by ``AuditMiddleware``."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import AuditLog


class AuditLogOut(BaseModel):
    id: str
    actor: str
    actor_type: str
    action: str
    resource_type: str
    resource_id: str
    request_id: str
    status_code: int
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditLogOut]
    total: int
    page: int
    page_size: int


def _resource(path: str) -> tuple[str, str]:
    """``/api/v1/tickets/CD-1002/run`` -> ("tickets", "CD-1002")."""
    parts = [p for p in path.split("/") if p]
    if parts[:2] == ["api", "v1"]:
        parts = parts[2:]
    return (parts[0] if parts else "", parts[1] if len(parts) > 1 else "")


def to_out(row: AuditLog) -> AuditLogOut:
    resource_type, resource_id = _resource(row.path)
    return AuditLogOut(
        id=row.id,
        actor=row.actor_email or row.actor_id or "anonymous",
        actor_type="user" if (row.actor_email or row.actor_id) else "system",
        action=f"{row.method} {row.path}",
        resource_type=resource_type,
        resource_id=resource_id,
        request_id=row.request_id or "",
        status_code=row.status_code,
        details=row.detail or {},
        created_at=row.created_at,
    )


async def list_logs(
    session: AsyncSession,
    *,
    page: int = 1,
    page_size: int = 50,
    actor: str | None = None,
    action: str | None = None,
) -> AuditPage:
    stmt = select(AuditLog)
    if actor:
        stmt = stmt.where(AuditLog.actor_email.ilike(f"%{actor}%"))
    if action:
        # "POST" or "/tickets" both work: match the method or part of the path.
        stmt = stmt.where(AuditLog.method.ilike(action) | AuditLog.path.ilike(f"%{action}%"))
    total = int(
        (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    )
    rows = (
        (
            await session.execute(
                stmt.order_by(AuditLog.created_at.desc())
                .limit(page_size)
                .offset((page - 1) * page_size)
            )
        )
        .scalars()
        .all()
    )
    return AuditPage(items=[to_out(r) for r in rows], total=total, page=page, page_size=page_size)
