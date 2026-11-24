"""``GET /agents`` counts real workflow runs. Named to sort last so other workflow tests keep their tickets."""

API = "/api/v1"


def test_agents_page_counts_runs(client, agent_headers, viewer_headers):
    if client.get(f"{API}/agents", headers=viewer_headers).json()["stats"]["runs_total"] == 0:
        assert client.post(f"{API}/tickets/CD-1012/run", headers=agent_headers).status_code == 202
    body = client.get(f"{API}/agents", headers=viewer_headers).json()
    assert body["stats"]["runs_total"] >= 1
    assert sum(a["runs"] for a in body["agents"]) >= 1
    assert any(a["last_run_at"] for a in body["agents"])
