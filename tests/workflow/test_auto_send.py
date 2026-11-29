"""Auto-send: a completed low-risk run posts the AI reply to the customer (AUTO_SEND_REPLIES)."""

from fastapi.testclient import TestClient

API = "/api/v1"


def _messages(client: TestClient, headers, number):
    detail = client.get(f"{API}/tickets/{number}", headers=headers)
    assert detail.status_code == 200, detail.text
    return detail.json()


def test_low_risk_run_posts_the_ai_reply(client, agent_headers):
    run = client.post(f"{API}/tickets/CD-1010/run", headers=agent_headers)
    assert run.status_code == 202, run.text
    detail = _messages(client, agent_headers, "CD-1010")
    ai = [m for m in detail["messages"] if m["role"] == "system" or m["author_name"] == "CloudDesk AI"]
    assert ai, "expected the AI reply on the ticket"
    assert ai[-1]["body"].strip()
    assert detail["status"] == "waiting_on_customer"


def test_second_identical_run_does_not_double_post(client, agent_headers):
    client.post(f"{API}/tickets/CD-1010/run", headers=agent_headers)
    detail = _messages(client, agent_headers, "CD-1010")
    ai = [m for m in detail["messages"] if m["author_name"] == "CloudDesk AI"]
    assert len(ai) == 1, f"expected one AI reply, got {len(ai)}"


def test_portal_ticket_gets_the_ai_reply(client):
    register = client.post(
        f"{API}/auth/register",
        json={"email": "autosend@example.com", "password": "supersecret1", "name": "Auto Send"},
    )
    assert register.status_code == 201, register.text
    headers = {"Authorization": f"Bearer {register.json()['access_token']}"}
    created = client.post(
        f"{API}/portal/tickets",
        headers=headers,
        json={"subject": "No internet", "body": "Internet is down since morning."},
    )
    assert created.status_code == 201, created.text
    detail = client.get(f"{API}/portal/tickets/{created.json()['id']}", headers=headers)
    senders = [(m["sender"], m["sender_name"]) for m in detail.json()["messages"]]
    assert ("system", "CloudDesk AI") in senders
