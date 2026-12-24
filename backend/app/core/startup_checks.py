"""Startup safety: the two settings that must never reach a server as they ship.

``DEMO_MODE=true`` signs a staff member in from an email address alone, and a token signed with a
placeholder secret can be forged by anyone who has read the source. Both are fine on a laptop and
fatal on a server, so the app refuses to start when either one would reach production, and a
development run gets a random secret instead of a placeholder one.

``prepare_startup`` is called once from ``create_app``. Its refusal is a single line so
``app.main`` can stop the process with a readable sentence instead of a traceback.
"""

import logging
import secrets

from pydantic import SecretStr

from app.core.config import Settings

PRODUCTION_NAMES = frozenset({"production", "prod"})
MIN_SECRET_LENGTH = 32

# Values that ship in .env.example, docker-compose.yml or a tutorial. None may sign a real token.
PLACEHOLDER_SECRETS = frozenset(
    {
        "change-me",
        "change_me",
        "changeme",
        "change-me-please",
        "replace-me",
        "secret",
        "jwt-secret",
        "your-secret-key",
        "my-secret",
        "supersecret",
        "super-secret",
        "password",
        "test",
        "dev",
        "dev-secret",
        "development",
        "dev-only-secret-change-me-0123456789abcdef",
    }
)
_PLACEHOLDER_MARKERS = ("change-me", "change_me", "changeme", "replace-me", "your-secret")

_logger = logging.getLogger("app.startup")


class InsecureConfigurationError(RuntimeError):
    """The settings would run insecurely. The message is one line, written for the operator."""


def is_production(settings: Settings) -> bool:
    """True for ``ENVIRONMENT=production`` (and the ``prod`` spelling)."""
    return settings.environment.strip().lower() in PRODUCTION_NAMES


def is_placeholder_secret(value: str) -> bool:
    """True when the value is empty or one of the values we ship as an example."""
    normalized = value.strip().lower()
    if not normalized:
        return True
    if normalized in PLACEHOLDER_SECRETS:
        return True
    return any(marker in normalized for marker in _PLACEHOLDER_MARKERS)


def jwt_secret_problem(settings: Settings) -> str | None:
    """Why the signing secret is unusable in production, or ``None`` when it is fine.

    ``SUPABASE_JWT_SECRET`` signs the tokens when it is set (see ``Settings.effective_jwt_secret``),
    so a project on Supabase Auth does not need ``JWT_SECRET`` at all.
    """
    if settings.supabase_jwt_secret.get_secret_value().strip():
        return None
    secret = settings.jwt_secret.get_secret_value().strip()
    if not secret:
        return "JWT_SECRET is empty"
    if is_placeholder_secret(secret):
        return "JWT_SECRET is still an example placeholder"
    if len(secret) < MIN_SECRET_LENGTH:
        return f"JWT_SECRET is shorter than {MIN_SECRET_LENGTH} characters"
    return None


def enforce_production_safety(settings: Settings) -> None:
    """Refuse a production start that would sign tokens with a default or skip the password."""
    if not is_production(settings):
        return
    problems: list[str] = []
    fixes: list[str] = []
    if settings.demo_mode:
        problems.append("DEMO_MODE=true lets a staff member sign in with no password")
        fixes.append("DEMO_MODE=false")
    secret_problem = jwt_secret_problem(settings)
    if secret_problem:
        problems.append(secret_problem)
        fixes.append(f"a random JWT_SECRET of {MIN_SECRET_LENGTH}+ characters")
    if not problems:
        return
    raise InsecureConfigurationError(
        f"ENVIRONMENT={settings.environment}: "
        + "; ".join(problems)
        + ". Set "
        + " and ".join(fixes)
        + "."
    )


def ensure_development_secret(settings: Settings) -> bool:
    """Give a non-production run a random secret when it has none (or a placeholder one).

    Returns True when a secret was generated. The value lives on the settings object for the life
    of the process, so tokens issued before a restart stop working after it.
    """
    if settings.supabase_jwt_secret.get_secret_value().strip():
        return False  # Supabase signs those tokens; JWT_SECRET is not in the path.
    secret = settings.jwt_secret.get_secret_value().strip()
    if secret and not is_placeholder_secret(secret):
        return False
    settings.jwt_secret = SecretStr(secrets.token_urlsafe(48))
    return True


def prepare_startup(settings: Settings) -> None:
    """Refuse an insecure production start, then make a development run workable."""
    enforce_production_safety(settings)
    if ensure_development_secret(settings):
        _logger.warning(
            "JWT_SECRET is empty or a placeholder: generated a random secret for this process. "
            "Tokens stop working after a restart; set JWT_SECRET in .env to keep them."
        )
    if settings.demo_mode:
        _logger.warning(
            "DEMO_MODE is on: the staff sign-in accepts an email address with no password. "
            "Allowed here because ENVIRONMENT is not production; set DEMO_MODE=false before "
            "anything real."
        )
