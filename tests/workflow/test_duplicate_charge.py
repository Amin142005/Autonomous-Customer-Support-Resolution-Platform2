"""The duplicate-charge journey, end to end through the API (0037).

The customer says "you charged me twice". The run reads the charges from billing, finds the two
charges for the same bill, plans a refund of one of them, and stops: a person approves before any
money moves. When the records do not show a duplicate, no refund is planned and the ticket goes to
the billing team.
"""

from fastapi.testclient import TestClient

API = "/api/v1"
DOUBLE_CHARGE = "I was charged twice for this month's bill and I want the extra charge back."


def _customer_id(client: TestClient, agent_headers, search: str) -> str:
    page = client.get(f"{API}/customers", headers=agent_headers, params={"search": search})
    assert page.status_code == 200, page.text
    items = page.json()["items"]
    assert items, f"no seeded customer matching {search!r}"
    return items[0]["id"]


def _open_ticket(client: TestClient, agent_headers, customer_id: str) -> dict:
    created = client.post(
        f"{API}/tickets",
        headers=agent_headers,
        json={"customer_id": customer_id, "subject": "Charged twice", "body": DOUBLE_CHARGE},
    )
    assert created.status_code == 201, created.text
    return created.json()


def _run(client: TestClient, agent_headers, ticket_id: str) -> dict:
    run = client.post(f"{API}/tickets/{ticket_id}/run", headers=agent_headers)
    assert run.status_code == 202, run.text
    detail = client.get(f"{API}/tickets/{ticket_id}", headers=agent_headers)
    assert detail.status_code == 200, detail.text
    return detail.json()


def _pending_approval(client: TestClient, agent_headers, ticket_id: str) -> dict:
    response = client.get(f"{API}/approvals", headers=agent_headers, params={"status": "pending"})
    assert response.status_code == 200, response.text
    for approval in response.json():
        if approval["ticket_id"] == ticket_id:
            return approval
    raise AssertionError(f"no pending approval for ticket {ticket_id}")


def _refund_actions(detail: dict) -> list[dict]:
    return [a for a in detail["resolution_actions"] if a["tool"] == "create_refund_request"]


def test_a_double_charge_becomes_a_refund_a_person_must_approve(client: TestClient, agent_headers):
    """kestrel was charged 54.00 USD twice for November (sample_data/charges.json)."""
    customer_id = _customer_id(client, agent_headers, "kestrel")
    ticket = _open_ticket(client, agent_headers, customer_id)
    detail = _run(client, agent_headers, ticket["id"])

    refunds = _refund_actions(detail)
    assert len(refunds) == 1, detail["resolution_actions"]
    refund = refunds[0]
    assert refund["arguments"]["amount"] == 54.0
    assert "ch_ks_2611a" in refund["arguments"]["reason"]
    assert "ch_ks_2611b" in refund["arguments"]["reason"]
    assert refund["status"] == "awaiting_approval"
    assert detail["workflow"]["status"] == "waiting_for_approval"

    # Nothing has been promised to the customer and no money has moved: the run stopped here.
    assert [m["role"] for m in detail["messages"]] == ["customer"]


def test_approving_the_refund_actually_runs_it(client: TestClient, agent_headers):
    customer_id = _customer_id(client, agent_headers, "kestrel")
    ticket = _open_ticket(client, agent_headers, customer_id)
    _run(client, agent_headers, ticket["id"])
    approval = _pending_approval(client, agent_headers, ticket["id"])
    assert approval["actions"][0]["tool"] == "create_refund_request"
    assert approval["actions"][0]["arguments"]["amount"] == 54.0

    decided = client.post(f"{API}/approvals/{approval['id']}/approve", headers=agent_headers, json={})
    assert decided.status_code == 200, decided.text

    detail = client.get(f"{API}/tickets/{ticket['id']}", headers=agent_headers).json()
    refund = _refund_actions(detail)[0]
    assert refund["status"] == "executed"
    assert refund["result"]["amount"] == 54.0
    assert refund["result"]["refund_id"].startswith("re_mock_")
    # now the customer is told, because the action really ran
    assert "system" in [m["role"] for m in detail["messages"]]

    # 0045: and it says what actually happened. The reply was written before the pause, so its
    # refund sentence asked the customer to wait for a person who has now approved it.
    sent = [m for m in detail["messages"] if m["role"] == "system"][-1]["body"]
    assert "has been approved" in sent
    assert "A team member approves it before the money moves" not in sent
    assert "54.00" in sent and "ch_ks_2611a" in sent and "ch_ks_2611b" in sent


def test_a_claim_the_records_do_not_confirm_goes_to_the_billing_team(
    client: TestClient, agent_headers
):
    """lumen has one charge per month and no unused seats, so there is nothing to refund."""
    customer_id = _customer_id(client, agent_headers, "lumen")
    ticket = _open_ticket(client, agent_headers, customer_id)
    detail = _run(client, agent_headers, ticket["id"])

    assert not _refund_actions(detail)
    assert detail["escalation"] is not None
    assert detail["escalation"]["team"] == "billing_disputes"
    # the safe path needs no approval, so the run finished and the customer was answered
    assert detail["workflow"]["status"] == "completed"
