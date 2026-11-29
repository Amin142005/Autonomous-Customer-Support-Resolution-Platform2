"""Customer emails: posted replies are emailed to the customer, and the demo outbox lists them."""

import pytest
from app.core.config import get_settings
from fastapi.testclient import TestClient

from integrations.factory import get_email, reset_integrations

API = "/api/v1"


@pytest.fixture
def _clean_email():
    get_settings.cache_clear()
    reset_integrations()
    yield
    get_settings.cache_clear()
    reset_integrations()


def _register(client: TestClient, email: str) -> dict[str, str]:
    response = client.post(
        f"{API}/auth/register",
        json={"email": email, "password": "supersecret1", "name": "Mail Tester"},
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_agent_reply_and_auto_send_email_the_customer(client, agent_headers, _clean_email):
    mock = get_email()  # default backend: the recording mock
    headers = _register(client, "mail-wiring@example.com")
    created = client.post(
        f"{API}/portal/tickets",
        headers=headers,
        json={"subject": "Billing question", "body": "I was charged twice this month."},
    )
    assert created.status_code == 201, created.text
    number = created.json()["ticket_number"]
    auto = [c for c in mock.calls if c["to"] == "mail-wiring@example.com"]
    assert auto, "the auto-sent AI reply should have been emailed"
    assert "Re: Billing question" in auto[-1]["subject"]

    reply = client.post(
        f"{API}/tickets/{number}/reply",
        headers=agent_headers,
        json={"body": "We found the duplicate charge and refunded it."},
    )
    assert reply.status_code in (200, 201), reply.text
    agent_mail = [c for c in mock.calls if c["to"] == "mail-wiring@example.com"]
    assert len(agent_mail) == len(auto) + 1
    assert number in agent_mail[-1]["subject"]


def test_internal_notes_are_never_emailed(client, agent_headers, _clean_email):
    mock = get_email()
    headers = _register(client, "mail-internal@example.com")
    created = client.post(
        f"{API}/portal/tickets",
        headers=headers,
        json={"subject": "Login problem", "body": "I cannot log in."},
    )
    assert created.status_code == 201, created.text
    number = created.json()["ticket_number"]
    before = len(mock.calls)
    note = client.post(
        f"{API}/tickets/{number}/reply",
        headers=agent_headers,
        json={"body": "Internal: check the auth logs.", "internal": True},
    )
    assert note.status_code in (200, 201), note.text
    assert len(mock.calls) == before, "internal notes must not be emailed"


def test_dev_outbox_lists_captured_files(client, agent_headers, monkeypatch, tmp_path, _clean_email):
    monkeypatch.setenv("EMAIL_BACKEND", "file")
    monkeypatch.setenv("EMAIL_OUTBOX_DIR", str(tmp_path))
    get_settings.cache_clear()
    reset_integrations()

    headers = _register(client, "mail-outbox@example.com")
    created = client.post(
        f"{API}/portal/tickets",
        headers=headers,
        json={"subject": "Slow speeds", "body": "Downloads are very slow tonight."},
    )
    assert created.status_code == 201, created.text

    outbox = client.get(f"{API}/dev/outbox", headers=agent_headers)
    assert outbox.status_code == 200, outbox.text
    entries = [e for e in outbox.json() if e["to"] == "mail-outbox@example.com"]
    assert entries, f"expected a captured email, got {outbox.json()}"
    assert "Re: Slow speeds" in entries[-1]["subject"]
    assert (tmp_path / entries[-1]["file"]).is_file()
