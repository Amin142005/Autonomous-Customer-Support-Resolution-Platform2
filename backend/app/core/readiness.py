"""Checks behind ``/health/ready``.

The database check is a real probe: SQLite counts as ready (it is a local file), and a Postgres
URL is asked for ``SELECT 1`` with a two second timeout, so a wrong password, a stopped server or
a missing database shows up as ``error`` instead of "not probed yet".

Redis, Qdrant and the LLM stay configuration checks and say so in their detail. No detail ever
carries a URL, host, user, password or API key.
"""

import asyncio

from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.core.config import Settings, get_settings
from app.core.database import get_engine, normalize_database_url
from app.schemas.health import ComponentCheck, ReadinessChecks, ReadyResponse

PROBE_TIMEOUT_SECONDS = 2.0


async def readiness(settings: Settings | None = None) -> ReadyResponse:
    """Return ready when every configured backend can run without a remote service."""
    current = settings if settings is not None else get_settings()
    checks = ReadinessChecks(
        database=await _database(current),
        redis=_redis(current),
        vector_store=_vector_store(current),
        llm=_llm(current),
    )
    ok = all(
        check.status == "ok"
        for check in (checks.database, checks.redis, checks.vector_store, checks.llm)
    )
    return ReadyResponse(status="ready" if ok else "degraded", checks=checks)


async def _database(settings: Settings) -> ComponentCheck:
    url = settings.database_url.strip()
    if not url:
        return ComponentCheck(status="error", detail="database url is empty")
    try:
        normalized = normalize_database_url(url)
        make_url(normalized)
    except Exception:  # noqa: BLE001 - a malformed URL is a configuration error, not a crash
        return ComponentCheck(status="error", detail="database url is not a valid sqlalchemy url")
    if normalized.split(":", 1)[0].lower().startswith("sqlite"):
        return ComponentCheck(status="ok")
    try:
        async with asyncio.timeout(PROBE_TIMEOUT_SECONDS):
            async with get_engine(normalized).connect() as connection:
                await connection.execute(text("SELECT 1"))
    except TimeoutError:
        return ComponentCheck(
            status="error", detail=f"database did not answer within {PROBE_TIMEOUT_SECONDS:.0f}s"
        )
    except Exception as exc:  # noqa: BLE001 - the class name is the whole message, never the text
        return ComponentCheck(
            status="error", detail=f"database connection failed: {type(exc).__name__}"
        )
    return ComponentCheck(status="ok", detail="connected")


def _redis(settings: Settings) -> ComponentCheck:
    if settings.uses_fake_redis:
        return ComponentCheck(status="ok")
    return ComponentCheck(status="error", detail="redis connectivity is not probed yet")


def _vector_store(settings: Settings) -> ComponentCheck:
    if settings.vector_store == "memory":
        return ComponentCheck(status="ok")
    return ComponentCheck(status="error", detail="vector store connectivity is not probed yet")


def _llm(settings: Settings) -> ComponentCheck:
    if settings.llm_provider == "fake":
        return ComponentCheck(status="ok")
    # A configured real provider is ready to serve; connectivity is proven by the first run
    # (or by scripts/check_llm.py --call). The detail never includes the key or a URL.
    from app.services.llm_status import llm_status

    status = llm_status(settings)
    if status["ready"]:
        return ComponentCheck(
            status="ok", detail=f"configured: {settings.llm_provider}, not probed"
        )
    return ComponentCheck(status="error", detail="incomplete: " + ", ".join(status["missing"]))
