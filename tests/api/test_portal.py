"""Customer portal API: self-service tickets with ownership isolation."""

import pytest
from fastapi.testclient import TestClient


def _register(client: TestClient, email: str, name: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "supersecret1", "name": name},
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture(scope="session")
def customer_headers(client: TestClient) -> dict[str, str]:
    return _register(client, "portal-amin@example.com", "Portal Amin")


@pytest.fixture(scope="session")
def other_customer_headers(client: TestClient) -> dict[str, str]:
    return _register(client, "portal-other@example.com", "Other Customer")


def test_create_ticket_starts_workflow(client: TestClient, customer_headers):
    response = client.post(
        "/api/v1/portal/tickets",
        headers=customer_headers,
        json={"subject": "Internet down", "body": "No internet since morning."},
    )
    assert response.status_code == 201, response.text
    ticket = response.json()
    assert ticket["subject"] == "Internet down"

    detail = client.get(f"/api/v1/portal/tickets/{ticket['id']}", headers=customer_headers)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["messages"][0]["body"] == "No internet since morning."
    assert body["messages"][0]["sender"] == "customer"


def test_customer_sees_only_own_tickets(
    client: TestClient, customer_headers, other_customer_headers
):
    mine = client.get("/api/v1/portal/tickets", headers=customer_headers).json()
    assert mine["total"] >= 1

    theirs = client.get("/api/v1/portal/tickets", headers=other_customer_headers)
    assert theirs.json()["total"] == 0

    my_id = mine["items"][0]["id"]
    stolen = client.get(f"/api/v1/portal/tickets/{my_id}", headers=other_customer_headers)
    assert stolen.status_code == 404


def test_staff_token_cannot_use_portal(client: TestClient, agent_headers):
    response = client.get("/api/v1/portal/tickets", headers=agent_headers)
    assert response.status_code == 403


def test_anonymous_cannot_use_portal(client: TestClient):
    assert client.get("/api/v1/portal/tickets").status_code == 401


def test_followup_message(client: TestClient, customer_headers):
    created = client.post(
        "/api/v1/portal/tickets",
        headers=customer_headers,
        json={"subject": "Slow speed", "body": "Very slow at night."},
    ).json()
    response = client.post(
        f"/api/v1/portal/tickets/{created['id']}/messages",
        headers=customer_headers,
        json={"body": "It is also slow this morning."},
    )
    assert response.status_code == 201, response.text
    detail = client.get(f"/api/v1/portal/tickets/{created['id']}", headers=customer_headers)
    bodies = [m["body"] for m in detail.json()["messages"]]
    assert "It is also slow this morning." in bodies


def test_internal_notes_never_leak(
    client: TestClient, customer_headers, agent_headers
):
    created = client.post(
        "/api/v1/portal/tickets",
        headers=customer_headers,
        json={"subject": "Billing", "body": "Charged twice."},
    ).json()
    staff = client.post(
        f"/api/v1/tickets/{created['id']}/reply",
        headers=agent_headers,
        json={"body": "internal note: suspect fraud flag", "internal": True},
    )
    assert staff.status_code in (200, 201), staff.text
    detail = client.get(f"/api/v1/portal/tickets/{created['id']}", headers=customer_headers)
    bodies = [m["body"] for m in detail.json()["messages"]]
    assert not any("suspect fraud" in b for b in bodies)


def _workflow_id(client: TestClient, ticket_id: str, headers: dict[str, str]) -> str | None:
    response = client.get(f"/api/v1/tickets/{ticket_id}/workflow", headers=headers)
    return response.json()["workflow_id"] if response.status_code == 200 else None


def test_a_company_question_is_answered_and_starts_no_new_run(
    client: TestClient, customer_headers, agent_headers
):
    """CD-3027: a question inside an outage ticket must not run the outage diagnosis again."""
    created = client.post(
        "/api/v1/portal/tickets",
        headers=customer_headers,
        json={"subject": "Internet down", "body": "No internet since morning."},
    ).json()
    before = _workflow_id(client, created["id"], agent_headers)
    assert before is not None  # opening the ticket runs the workflow

    response = client.post(
        f"/api/v1/portal/tickets/{created['id']}/messages",
        headers=customer_headers,
        json={"body": "what is the name of this company"},
    )
    assert response.status_code == 201, response.text

    assert _workflow_id(client, created["id"], agent_headers) == before  # nothing ran again
    detail = client.get(f"/api/v1/portal/tickets/{created['id']}", headers=customer_headers)
    bodies = [message["body"] for message in detail.json()["messages"]]
    assert any("support here" in body for body in bodies)


def test_a_question_with_no_problem_in_it_is_answered_without_a_rerun(
    client: TestClient, customer_headers, agent_headers
):
    created = client.post(
        "/api/v1/portal/tickets",
        headers=customer_headers,
        json={"subject": "Slow speed", "body": "Very slow at night."},
    ).json()
    before = _workflow_id(client, created["id"], agent_headers)

    response = client.post(
        f"/api/v1/portal/tickets/{created['id']}/messages",
        headers=customer_headers,
        json={"body": "when do you close?"},
    )
    assert response.status_code == 201, response.text

    assert _workflow_id(client, created["id"], agent_headers) == before
    detail = client.get(f"/api/v1/portal/tickets/{created['id']}", headers=customer_headers)
    bodies = [message["body"] for message in detail.json()["messages"]]
    assert any("passed it to a person" in body for body in bodies)


def test_a_new_problem_in_a_follow_up_still_runs(
    client: TestClient, customer_headers, agent_headers
):
    """The gate must not swallow a real problem: that still goes through the workflow."""
    created = client.post(
        "/api/v1/portal/tickets",
        headers=customer_headers,
        json={"subject": "Slow speed", "body": "Very slow at night."},
    ).json()
    before = _workflow_id(client, created["id"], agent_headers)

    response = client.post(
        f"/api/v1/portal/tickets/{created['id']}/messages",
        headers=customer_headers,
        json={"body": "It is still slow this morning."},
    )
    assert response.status_code == 201, response.text

    assert _workflow_id(client, created["id"], agent_headers) != before
