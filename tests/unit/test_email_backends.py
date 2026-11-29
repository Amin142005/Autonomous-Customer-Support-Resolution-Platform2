"""Email backends: the file capture writes real .eml files, and the factory follows EMAIL_BACKEND."""

from email import policy
from email.parser import Parser

import pytest
from app.core.config import get_settings

from integrations.email_backends import FileEmailService
from integrations.factory import get_email, reset_integrations
from integrations.mock.services import MockEmailService


@pytest.fixture
def _clean_caches():
    get_settings.cache_clear()
    reset_integrations()
    yield
    get_settings.cache_clear()
    reset_integrations()


async def test_file_backend_writes_a_parseable_eml(tmp_path):
    service = FileEmailService(str(tmp_path), "CloudDesk Support <support@clouddesk.demo>")
    result = await service.send_email(to="amin@example.com", subject="[CD-1] Re: Internet", body="Hi Amin")
    assert result["status"] == "saved_to_outbox"
    files = list(tmp_path.glob("*.eml"))
    assert len(files) == 1
    parsed = Parser(policy=policy.default).parsestr(files[0].read_text(encoding="utf-8"))
    assert parsed["To"] == "amin@example.com"
    assert parsed["Subject"] == "[CD-1] Re: Internet"
    assert "support@clouddesk.demo" in parsed["From"]
    assert "Hi Amin" in parsed.get_content()


def test_factory_defaults_to_the_mock(_clean_caches):
    assert isinstance(get_email(), MockEmailService)


def test_factory_file_backend(monkeypatch, tmp_path, _clean_caches):
    monkeypatch.setenv("EMAIL_BACKEND", "file")
    monkeypatch.setenv("EMAIL_OUTBOX_DIR", str(tmp_path))
    get_settings.cache_clear()
    reset_integrations()
    service = get_email()
    assert isinstance(service, FileEmailService)


def test_factory_smtp_backend(monkeypatch, _clean_caches):
    monkeypatch.setenv("EMAIL_BACKEND", "smtp")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    get_settings.cache_clear()
    reset_integrations()
    from integrations.email_backends import SmtpEmailService

    assert isinstance(get_email(), SmtpEmailService)
