"""/escalations, /agents, /audit and /settings: the routes behind the console pages."""

API = "/api/v1"


# ---- escalations ----
def _make_escalation(client, headers, number="CD-1011"):
    response = client.post(
        f"{API}/tickets/{number}/escalate", json={"reason": "needs a lead"}, headers=headers
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_escalations_need_a_token(client):
    assert client.get(f"{API}/escalations").status_code == 401


def test_escalations_list_and_filter(client, agent_headers, viewer_headers):
    created = _make_escalation(client, agent_headers)
    everything = client.get(f"{API}/escalations", headers=viewer_headers)
    assert everything.status_code == 200
    assert created["id"] in {e["id"] for e in everything.json()}
    only_open = client.get(
        f"{API}/escalations", params={"status": "open"}, headers=viewer_headers
    ).json()
    assert all(e["status"] == "open" for e in only_open)
    assert (
        client.get(
            f"{API}/escalations", params={"status": "bogus"}, headers=viewer_headers
        ).status_code
        == 422
    )


def test_escalation_status_can_change(client, agent_headers, viewer_headers):
    created = _make_escalation(client, agent_headers, "CD-1012")
    url = f"{API}/escalations/{created['id']}"
    response = client.patch(url, json={"status": "acknowledged"}, headers=agent_headers)
    assert response.status_code == 200 and response.json()["status"] == "acknowledged"
    closed = client.patch(url, json={"status": "closed"}, headers=agent_headers).json()
    assert closed["status"] == "closed"
    listed = client.get(
        f"{API}/escalations", params={"status": "closed"}, headers=viewer_headers
    ).json()
    assert created["id"] in {e["id"] for e in listed}


def test_escalation_update_rules(client, agent_headers, viewer_headers):
    created = _make_escalation(client, agent_headers, "CD-1013")
    url = f"{API}/escalations/{created['id']}"
    assert client.patch(url, json={"status": "closed"}, headers=viewer_headers).status_code == 403
    assert client.patch(url, json={"status": "nope"}, headers=agent_headers).status_code == 422
    missing = client.patch(
        f"{API}/escalations/does-not-exist", json={"status": "closed"}, headers=agent_headers
    )
    assert missing.status_code == 404


# ---- agents ----
def test_agents_overview(client, viewer_headers):
    assert client.get(f"{API}/agents").status_code == 401
    body = client.get(f"{API}/agents", headers=viewer_headers).json()
    assert len(body["agents"]) == 6
    assert {a["name"] for a in body["agents"]} >= {"Support Supervisor", "Escalation Agent"}
    node_ids = {n["id"] for n in body["graph"]["nodes"]}
    assert "risk_check" in node_ids and "human_approval" in node_ids
    assert all(e["source"] in node_ids for e in body["graph"]["edges"])
    assert set(body["stats"]) == {
        "runs_total",
        "runs_completed",
        "runs_failed",
        "avg_duration_ms",
        "total_tokens",
        "total_estimated_cost_usd",
    }


# ---- audit ----
def test_audit_is_admin_only(client, agent_headers, admin_headers):
    assert client.get(f"{API}/audit").status_code == 401
    assert client.get(f"{API}/audit", headers=agent_headers).status_code == 403
    assert client.get(f"{API}/audit", headers=admin_headers).status_code == 200


def test_audit_shows_state_changing_requests(client, agent_headers, admin_headers):
    _make_escalation(client, agent_headers, "CD-1009")
    body = client.get(f"{API}/audit", params={"page_size": 5}, headers=admin_headers).json()
    assert body["total"] >= 1 and body["page"] == 1 and body["page_size"] == 5
    first = body["items"][0]
    assert {"actor", "actor_type", "action", "resource_type", "resource_id", "request_id"} <= set(
        first
    )
    posts = client.get(f"{API}/audit", params={"action": "POST"}, headers=admin_headers).json()
    assert posts["items"] and all(i["action"].startswith("POST ") for i in posts["items"])
    escalate = client.get(
        f"{API}/audit", params={"action": "/escalate"}, headers=admin_headers
    ).json()
    assert any(
        i["resource_type"] == "tickets" and i["resource_id"] == "CD-1009" for i in escalate["items"]
    )


def test_audit_paging_validation(client, admin_headers):
    assert client.get(f"{API}/audit", params={"page": 0}, headers=admin_headers).status_code == 422
    assert (
        client.get(f"{API}/audit", params={"page_size": 1000}, headers=admin_headers).status_code
        == 422
    )


# ---- settings ----
def test_settings_admin_only_and_no_secrets(client, agent_headers, admin_headers):
    assert client.get(f"{API}/settings").status_code == 401
    assert client.get(f"{API}/settings", headers=agent_headers).status_code == 403
    response = client.get(f"{API}/settings", headers=admin_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["demo_mode"] is True
    assert body["llm"]["llm_provider"] == "fake" and body["llm"]["api_key_configured"] is False
    assert body["database"] == "sqlite" and body["redis"] == "fake"
    assert body["approval_policy"]["refunds_require_approval"] is True
    assert "create_refund_request" in body["approval_policy"]["approval_required_tools"]
    text = response.text.lower()
    assert "test-secret" not in text and "jwt" not in text
