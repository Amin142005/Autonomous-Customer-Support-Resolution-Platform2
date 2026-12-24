"""Offline harness. Env vars are set BEFORE the app is imported (CLAUDE.md section 13)."""

import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="clouddesk-tests-"))

_OFFLINE_ENV = {
    "DEMO_MODE": "true",
    "LLM_PROVIDER": "fake",
    "EMBEDDING_PROVIDER": "fake",
    "VECTOR_STORE": "memory",
    "USE_FAKE_REDIS": "true",
    "REDIS_URL": "",
    "DATABASE_URL": f"sqlite+aiosqlite:///{(_TMP / 'support.db').as_posix()}",
    "CHECKPOINT_DB_PATH": ":memory:",
    "JWT_SECRET": "test-secret-not-for-production-use-only-32b",
    "SUPABASE_JWT_SECRET": "",
    "LLM_API_KEY": "",
    "RATE_LIMIT_PER_MINUTE": "100000",  # rate-limit tests build their own limiter
    # The suite asserts against the repo's own demo data (ticket CD-1002, customer kestrel).
    # Pin it here so a developer's .env (for example SAMPLE_DATA_DIR=sample_data_niletel for the
    # NileTel demo) can never decide what the tests see.
    "SAMPLE_DATA_DIR": "sample_data",
    "EMAIL_BACKEND": "mock",
    # The retrieval tests assert that the rewrite and the rerank happen. Say so here rather than
    # inherit it: QUERY_REWRITE_ENABLED=false in a .env (the state after the December tuning)
    # turns both into no-ops and every one of those tests fails for a reason it cannot see.
    "QUERY_REWRITE_ENABLED": "true",
    "RETRIEVAL_RERANK_ENABLED": "true",
}
os.environ.update(_OFFLINE_ENV)

import pytest
from app.core.config import Settings, get_settings
from fastapi.testclient import TestClient

# The environment above is the suite's whole configuration, so the app must not read a developer's
# .env on top of it. `Settings` loads that file whenever it exists, and a variable that a test
# leaves unset or empties then falls back to whatever the machine is set up for: the NileTel demo's
# SAMPLE_DATA_DIR and COMPANY_NAME, its JWT_SECRET=change-me, QUERY_REWRITE_ENABLED=false. A suite
# that is green in CI then fails on the developer's own laptop, in tests that never mention .env.
# Dropping the dotenv source before the first Settings() is built keeps every test on the values it
# states: tests/unit/test_config_logging.py already builds its settings with _env_file=None, and
# this makes that the rule for the whole suite instead of one file's habit.
Settings.model_config["env_file"] = None


@pytest.fixture(scope="session")
def client() -> TestClient:
    get_settings.cache_clear()
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


def _headers_for(client: TestClient, role: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/demo-login", json={"role": role})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture(scope="session")
def agent_headers(client: TestClient) -> dict[str, str]:
    return _headers_for(client, "agent")


@pytest.fixture(scope="session")
def admin_headers(client: TestClient) -> dict[str, str]:
    return _headers_for(client, "admin")


@pytest.fixture(scope="session")
def viewer_headers(client: TestClient) -> dict[str, str]:
    return _headers_for(client, "viewer")
