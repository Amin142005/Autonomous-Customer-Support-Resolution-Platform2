"""0053: the demo login and the signing secret cannot reach production as they ship.

Two holes, closed here:

* ``DEMO_MODE`` signs a staff member in from an email address alone. It stays for the laptop demo
  and is refused in production, where the app stops with one line instead of starting insecurely.
* ``JWT_SECRET`` used to fall back to an empty value or the example placeholder, so a token could
  be forged by anyone who read the source. Production refuses both; development generates a
  random secret for the process and says so in the log, so the demo runs without editing ``.env``.

The last test here is the one that matters for the demo: with ``DEMO_MODE=true`` and
``ENVIRONMENT=development`` the staff sign-in and the customer portal still work end to end.
"""

import logging
import uuid
from contextlib import contextmanager

import pytest
from app.core.config import get_settings
from app.core.security import create_access_token, decode_token
from app.core.startup_checks import (
    MIN_SECRET_LENGTH,
    InsecureConfigurationError,
    is_placeholder_secret,
    prepare_startup,
)
from app.main import create_app
from fastapi.testclient import TestClient

# 64 random-looking characters: what a real deployment would hold.
STRONG_SECRET = "9f2c7a41d8e35b60c1a4f7d2e9b83c50a6d1f4e7b2c95a08d3e6f1b4c7a29d50"


@contextmanager
def settings_from(monkeypatch: pytest.MonkeyPatch, **values: str | None):
    """Apply env values, drop the cached settings, and put the previous state back afterwards."""
    with monkeypatch.context() as patch:
        for key, value in values.items():
            if value is None:
                patch.delenv(key, raising=False)
            else:
                patch.setenv(key, value)
        get_settings.cache_clear()
        yield get_settings()
    get_settings.cache_clear()  # the env is restored by now; never leave production cached


@contextmanager
def startup_log():
    """Collect what ``app.startup`` logs, whatever the root logger is doing."""
    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    logger = logging.getLogger("app.startup")
    handler = _Collect()
    level, propagate = logger.level, logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    logger.propagate = False
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
        logger.propagate = propagate


def _messages(records: list[logging.LogRecord]) -> str:
    return "\n".join(record.getMessage() for record in records)


def _customer_headers(client: TestClient, email: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "portal-pass-0053", "name": "Amin"},
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


# --------------------------------------------------------------- the demo keeps working


def test_demo_login_reaches_the_staff_console_and_the_portal(client):
    """DEMO_MODE=true and ENVIRONMENT=development: both sign-ins work end to end."""
    staff = client.post("/api/v1/auth/demo-login", json={"role": "agent"})
    assert staff.status_code == 200, staff.text
    staff_headers = {"Authorization": f"Bearer {staff.json()['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=staff_headers).json()["role"] == "agent"
    assert client.get("/api/v1/tickets", headers=staff_headers).status_code == 200

    customer = _customer_headers(client, f"0053-{uuid.uuid4().hex[:10]}@example.com")
    assert client.get("/api/v1/portal/tickets", headers=customer).status_code == 200


def test_development_without_a_secret_generates_one_and_still_signs_in(monkeypatch):
    """A fresh clone with no JWT_SECRET in .env: the demo runs, on a random per-process secret."""
    with settings_from(
        monkeypatch,
        JWT_SECRET=None,
        SUPABASE_JWT_SECRET="",
        ENVIRONMENT="development",
        DEMO_MODE="true",
    ) as settings:
        assert settings.effective_jwt_secret == ""
        with startup_log() as records:
            app = create_app()
        generated = get_settings().effective_jwt_secret
        assert len(generated) >= MIN_SECRET_LENGTH
        assert not is_placeholder_secret(generated)
        assert generated not in _messages(records)  # the line says it happened, never the value
        assert "generated a random secret" in _messages(records)
        assert (
            decode_token(create_access_token(user_id="u1", email="a@b.co", role="agent")).id == "u1"
        )
        with TestClient(app) as fresh:
            assert fresh.post("/api/v1/auth/demo-login", json={"role": "agent"}).status_code == 200


def test_the_generated_secret_is_kept_for_the_life_of_the_process(monkeypatch):
    """A second start-up in the same process must not throw away the tokens already issued."""
    with settings_from(monkeypatch, JWT_SECRET=None, ENVIRONMENT="development", DEMO_MODE="true"):
        create_app()
        first = get_settings().effective_jwt_secret
        token = create_access_token(user_id="u1", email="a@b.co", role="agent")
        create_app()
        assert get_settings().effective_jwt_secret == first
        assert decode_token(token).id == "u1"


def test_development_replaces_the_example_placeholder(monkeypatch):
    """JWT_SECRET=change-me from .env.example is not a secret; development does not use it."""
    with settings_from(
        monkeypatch, JWT_SECRET="change-me", ENVIRONMENT="development", DEMO_MODE="true"
    ) as settings:
        with startup_log() as records:
            create_app()
        assert settings.effective_jwt_secret != "change-me"
        assert len(settings.effective_jwt_secret) >= MIN_SECRET_LENGTH
        assert "generated a random secret" in _messages(records)


def test_a_real_secret_is_left_alone(monkeypatch):
    with settings_from(
        monkeypatch, JWT_SECRET=STRONG_SECRET, ENVIRONMENT="development", DEMO_MODE="true"
    ) as settings:
        with startup_log() as records:
            prepare_startup(settings)
        assert settings.effective_jwt_secret == STRONG_SECRET
        assert "generated a random secret" not in _messages(records)


# --------------------------------------------------------------- production refuses


def test_production_refuses_the_demo_login(monkeypatch):
    with (
        settings_from(
            monkeypatch, ENVIRONMENT="production", DEMO_MODE="true", JWT_SECRET=STRONG_SECRET
        ),
        pytest.raises(InsecureConfigurationError) as caught,
    ):
        create_app()
    message = str(caught.value)
    assert "DEMO_MODE=true" in message and "ENVIRONMENT=production" in message
    assert "\n" not in message  # one line for the operator, not a traceback to read


@pytest.mark.parametrize(
    "secret", ["", "change-me", "dev-only-secret-change-me-0123456789abcdef", "short-secret"]
)
def test_production_refuses_an_unusable_secret(monkeypatch, secret):
    with (
        settings_from(monkeypatch, ENVIRONMENT="production", DEMO_MODE="false", JWT_SECRET=secret),
        pytest.raises(InsecureConfigurationError) as caught,
    ):
        create_app()
    assert "JWT_SECRET" in str(caught.value)
    assert "\n" not in str(caught.value)


def test_production_refuses_a_placeholder_even_with_the_prod_spelling(monkeypatch):
    with (
        settings_from(monkeypatch, ENVIRONMENT="prod", DEMO_MODE="true", JWT_SECRET=STRONG_SECRET),
        pytest.raises(InsecureConfigurationError),
    ):
        create_app()


def test_production_starts_with_a_real_secret_and_hides_the_demo_login(monkeypatch):
    """The other half of the promise: a secure production config runs, without the demo door."""
    with settings_from(
        monkeypatch, ENVIRONMENT="production", DEMO_MODE="false", JWT_SECRET=STRONG_SECRET
    ):
        app = create_app()
        with TestClient(app) as secure:
            assert secure.post("/api/v1/auth/demo-login", json={"role": "agent"}).status_code == 404
            assert secure.get("/api/v1/dev/outbox").status_code == 404  # demo router is gone too
            customer = _customer_headers(secure, f"0053-prod-{uuid.uuid4().hex[:10]}@example.com")
            assert secure.get("/api/v1/portal/tickets", headers=customer).status_code == 200
