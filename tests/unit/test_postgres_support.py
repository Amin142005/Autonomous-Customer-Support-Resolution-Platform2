"""Postgres support: URL rewriting, the asyncpg driver, and the readiness probe.

No server is needed here. The probe is exercised against a closed port (connection refused) and a
malformed URL; a real Postgres runs only when ``CLOUDDESK_TEST_POSTGRES_URL`` is set.
"""

import json
import os
import time

import pytest
from app.core.config import Settings, get_settings
from app.core.database import dispose_engine, get_engine, normalize_database_url
from app.core.readiness import readiness

REAL_POSTGRES = os.environ.get("CLOUDDESK_TEST_POSTGRES_URL", "")


@pytest.fixture(autouse=True)
async def _fresh_engines():
    get_settings.cache_clear()
    yield
    await dispose_engine()
    get_settings.cache_clear()


def test_plain_postgres_urls_get_the_async_driver():
    assert (
        normalize_database_url("postgresql://u:p@localhost:5432/db")
        == "postgresql+asyncpg://u:p@localhost:5432/db"
    )
    assert (
        normalize_database_url("postgres://u:p@localhost:5432/db")
        == "postgresql+asyncpg://u:p@localhost:5432/db"
    )
    assert (
        normalize_database_url("postgresql+asyncpg://u:p@localhost:5432/db")
        == "postgresql+asyncpg://u:p@localhost:5432/db"
    )


def test_sqlite_and_empty_urls_are_left_alone():
    assert normalize_database_url("sqlite+aiosqlite:///./data/support.db") == (
        "sqlite+aiosqlite:///./data/support.db"
    )
    assert normalize_database_url("  ") == ""


def test_the_engine_uses_asyncpg_without_connecting(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@127.0.0.1:55432/clouddesk")
    get_settings.cache_clear()
    engine = get_engine()
    assert engine.dialect.name == "postgresql"
    assert engine.dialect.driver == "asyncpg"


async def test_readiness_reports_a_dead_postgres_without_leaking_it(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://probeuser:s3cret@127.0.0.1:1/clouddesk")
    get_settings.cache_clear()
    started = time.perf_counter()
    body = (await readiness()).model_dump()
    elapsed = time.perf_counter() - started

    assert body["checks"]["database"]["status"] == "error"
    encoded = json.dumps(body)
    for secret in ("s3cret", "probeuser", "127.0.0.1"):
        assert secret not in encoded
    assert elapsed < 5, "the probe must not hang a health check"


async def test_readiness_flags_an_empty_database_url():
    body = (await readiness(Settings(_env_file=None, database_url=""))).model_dump()
    assert body["checks"]["database"]["status"] == "error"
    assert "empty" in (body["checks"]["database"]["detail"] or "")


async def test_readiness_flags_a_malformed_url():
    body = (await readiness(Settings(_env_file=None, database_url="not a url"))).model_dump()
    assert body["checks"]["database"]["status"] == "error"
    assert "valid" in (body["checks"]["database"]["detail"] or "")


@pytest.mark.skipif(not REAL_POSTGRES, reason="set CLOUDDESK_TEST_POSTGRES_URL for a real Postgres")
async def test_a_real_postgres_is_ready():
    body = (await readiness(Settings(_env_file=None, database_url=REAL_POSTGRES))).model_dump()
    assert body["checks"]["database"] == {"status": "ok", "detail": "connected"}
