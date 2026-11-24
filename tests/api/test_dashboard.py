"""GET /dashboard/summary returns counts from the seeded demo data."""

API = "/api/v1"


def test_dashboard_requires_a_token(client):
    assert client.get(f"{API}/dashboard/summary").status_code == 401


def test_dashboard_counts_seeded_tickets(client, viewer_headers):
    body = client.get(f"{API}/dashboard/summary", headers=viewer_headers).json()
    assert body["open_tickets"] >= 13
    assert body["pending_approvals"] == 0
    assert set(body["by_severity"]) == {"low", "medium", "high", "critical"}
    assert 1 <= len(body["recent_tickets"]) <= 6
    assert body["avg_resolution_minutes"] >= 0
