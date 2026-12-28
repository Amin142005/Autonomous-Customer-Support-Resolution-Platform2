"""The conversation and the customer's memory reach a real run (0036).

These go through the API, so they cover the wiring the unit tests cannot see: what the run loads
when it starts, what the agents are actually sent, and what the customer gets back.
"""

from types import SimpleNamespace

import pytest
from app.schemas.workflow import Diagnosis, ReplyDraft, TokenUsage
from fastapi.testclient import TestClient

from agents.specialists import resolution as resolution_module
from agents.specialists import troubleshooting as troubleshooting_module

API = "/api/v1"
OUTAGE_SUBJECT = "النت فاصل من الصبح"
OUTAGE_BODY = "النت فاصل عندي من الصبح ومش بيرجع."
FOLLOW_UP = "المشكلة لسه موجودة والراوتر بيفصل كل شوية"
BILLING_FOLLOW_UP = "اتخصم مني مرتين من الفيزا الشهر ده"
QUESTION = "انت اسمك ايه"


def _register(client: TestClient, email: str, name: str) -> dict[str, str]:
    response = client.post(
        f"{API}/auth/register",
        json={"email": email, "password": "supersecret1", "name": name},
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _open_ticket(client, headers, subject=OUTAGE_SUBJECT, body=OUTAGE_BODY) -> dict:
    response = client.post(
        f"{API}/portal/tickets", headers=headers, json={"subject": subject, "body": body}
    )
    assert response.status_code == 201, response.text
    return response.json()


def _say(client, headers, ticket_id: str, body: str) -> None:
    response = client.post(
        f"{API}/portal/tickets/{ticket_id}/messages", headers=headers, json={"body": body}
    )
    assert response.status_code == 201, response.text


def _replies(client, headers, ticket_id: str) -> list[str]:
    detail = client.get(f"{API}/portal/tickets/{ticket_id}", headers=headers)
    assert detail.status_code == 200, detail.text
    return [m["body"] for m in detail.json()["messages"] if m["sender"] == "system"]


def _staff_view(client, agent_headers, number: str) -> dict:
    detail = client.get(f"{API}/tickets/{number}", headers=agent_headers)
    assert detail.status_code == 200, detail.text
    return detail.json()


@pytest.fixture
def prompts(monkeypatch) -> list[str]:
    """Capture the user message every diagnosis and reply call is given."""
    captured: list[str] = []

    def _output(schema):
        if schema is Diagnosis:
            return Diagnosis(probable_causes=["خط فصل"], steps=["فصل الراوتر ٣٠ ثانية"])
        return ReplyDraft(summary="انقطاع في الخط", customer_reply="الرد")

    async def fake_call(schema, **kwargs):
        captured.append(kwargs.get("user", ""))
        return SimpleNamespace(
            output=_output(schema), usage=TokenUsage(calls=1, total_tokens=10), duration_ms=0
        )

    monkeypatch.setattr(troubleshooting_module, "call_structured", fake_call)
    monkeypatch.setattr(resolution_module, "call_structured", fake_call)
    return captured


def test_the_follow_up_reaches_the_agents_that_answer(client: TestClient, prompts):
    """The customer's new message is in the prompt, marked as the newest one, as untrusted data."""
    headers = _register(client, "conversation@example.com", "أمين شريف")
    ticket = _open_ticket(client, headers)
    assert prompts, "the opening message should have been diagnosed"
    assert all(FOLLOW_UP not in prompt for prompt in prompts)

    prompts.clear()
    _say(client, headers, ticket["id"], FOLLOW_UP)

    assert prompts, "the follow-up should have been diagnosed too"
    diagnosis_prompt = prompts[0]
    assert FOLLOW_UP in diagnosis_prompt
    # 0069: the diagnosis reads the customer's own words, and the newest message has its own block.
    # Our own reply is no longer handed over: its numbered steps came back to the customer a second
    # time on the next message, which is what CD-3145 was.
    assert "Newest message from the customer" in diagnosis_prompt
    assert "[Our reply]" not in diagnosis_prompt
    assert OUTAGE_BODY in diagnosis_prompt  # the opening message is still there
    # it is the customer's words: inside the untrusted block, never mixed into our own facts
    untrusted_start = diagnosis_prompt.index('<untrusted_content source="ticket"')
    assert diagnosis_prompt.index(FOLLOW_UP) > untrusted_start
    assert diagnosis_prompt.index(FOLLOW_UP) < diagnosis_prompt.index("</untrusted_content>")


def test_the_follow_up_can_change_what_the_ticket_is_about(client: TestClient, agent_headers):
    """A billing follow-up on an outage ticket: the ticket is re-read as billing, not as the outage."""
    headers = _register(client, "followup-billing@example.com", "Mona Adel")
    ticket = _open_ticket(client, headers)
    before = _staff_view(client, agent_headers, ticket["ticket_number"])
    assert before["workflow"]["classification"]["category"] == "other"

    _say(client, headers, ticket["id"], BILLING_FOLLOW_UP)

    after = _staff_view(client, agent_headers, ticket["ticket_number"])
    assert after["workflow"]["classification"]["category"] == "billing"


def test_a_plain_question_is_answered_without_running_the_whole_ticket(
    client: TestClient, agent_headers, prompts
):
    """Main's case: "انت اسمك ايه" on an open outage ticket.

    Before 0036 the message was stored and never read, so the customer got the outage reply again.
    Now it is recognised as a question, answered in Arabic, and the outage is not re-diagnosed: no
    run, no article, no model call.
    """
    headers = _register(client, "identity-question@example.com", "أمين شريف")
    ticket = _open_ticket(client, headers)
    before = _staff_view(client, agent_headers, ticket["ticket_number"])
    first_reply = _replies(client, headers, ticket["id"])[-1]

    prompts.clear()
    _say(client, headers, ticket["id"], QUESTION)

    replies = _replies(client, headers, ticket["id"])
    assert len(replies) == 2, replies
    answer = replies[-1]

    assert answer != first_reply  # not the outage reply again
    assert "مساعد الدعم" in answer  # answers the question, in Arabic
    assert "أمين" not in answer  # no invented name, and not the customer's either
    assert len(answer) <= 200  # short
    assert "مقال" not in answer and "kb://" not in answer

    assert prompts == [], "a question must not start a diagnosis or a reply draft"
    after = _staff_view(client, agent_headers, ticket["ticket_number"])
    assert after["workflow"]["workflow_id"] == before["workflow"]["workflow_id"]
    assert after["workflow"]["classification"]["category"] == "other"  # not re-classified


def test_what_we_remember_reaches_the_next_ticket(client: TestClient):
    """The notes written after the first ticket are read and used in the second one."""
    headers = _register(client, "memory-carry@example.com", "Sara Fathy")
    first = _open_ticket(client, headers)
    assert _replies(client, headers, first["id"]), "the first ticket should have been answered"

    second = _open_ticket(client, headers, subject="الراوتر بيفصل", body="الراوتر بيفصل كل شوية.")
    reply = _replies(client, headers, second["id"])[-1]
    assert "We can see you contacted us before about" in reply
