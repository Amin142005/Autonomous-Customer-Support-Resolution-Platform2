"""One place that decides which adapter is used.

Billing reads the ``charges`` table and keeps a mock settlement (CLAUDE.md non-goal: no payment
gateway); notifications and workspace admin return mocks; email follows ``EMAIL_BACKEND``: mock
(default), the local file capture, or real SMTP."""

from functools import lru_cache

from app.core.config import get_settings

from integrations.billing import DatabaseBillingService
from integrations.email_backends import FileEmailService, SmtpEmailService
from integrations.mock.services import (
    MockEmailService,
    MockNotificationService,
    MockWorkspaceAdminService,
)
from integrations.protocols import (
    BillingService,
    EmailService,
    NotificationService,
    WorkspaceAdminService,
)


@lru_cache(maxsize=1)
def get_billing() -> BillingService:
    return DatabaseBillingService()


@lru_cache(maxsize=1)
def get_email() -> EmailService:
    settings = get_settings()
    if settings.email_backend == "file":
        return FileEmailService(settings.email_outbox_dir, settings.email_from)
    if settings.email_backend == "smtp":
        return SmtpEmailService(
            host=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_username,
            password=settings.smtp_password.get_secret_value(),
            use_tls=settings.smtp_use_tls,
            from_address=settings.email_from,
        )
    return MockEmailService()


@lru_cache(maxsize=1)
def get_notifications() -> NotificationService:
    return MockNotificationService()


@lru_cache(maxsize=1)
def get_workspace_admin() -> WorkspaceAdminService:
    return MockWorkspaceAdminService()


def reset_integrations() -> None:
    """Forget the cached adapters (tests use this to start from empty call logs)."""
    for getter in (get_billing, get_email, get_notifications, get_workspace_admin):
        getter.cache_clear()
