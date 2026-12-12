"""0048: through the portal, a one-line complaint is asked about, then answered when it is clear.

Every step here is the customer's own path: open a ticket, read the answer, reply, read the next
answer. The gate must not swallow a question, must not delay an escalation, and must not stand in
front of a refund the records support.
"""

from uuid import uuid4

import pytest

from agents.specialists.clarify import NETWORK_QUESTION, QUESTIONS, fixed_question

API = "/api/v1"

BILLING_VAGUE_AR = "عندي مشكلة في الفلوس"
BILLING_VAGUE_EN = "I have a money problem"
NETWORK_VAGUE_AR = "النت وحش"
BILLING_DETAIL_AR = "اتخصم مني مرتين على نفس الفاتورة، 500 جنيه"
BILLING_QUESTION_AR = "الفاتورة بتصدر امتى؟"
SECURITY_AR = "حد دخل على حسابي وغيّر الباسورد من غير إذني"
ASK_AR = "عايز أظبط الموضوع صح"


def _customer(client, name: str) -> dict[str, str]:
    email = f"short-{uuid4().hex[:10]}@example.com"
    response = client.post(
        f"{API}/auth/register",
        json={"email": email, "password": "demo-password-123", "name": name},
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _open(client, customer, subject: str, body: str) -> dict:
    created = client.post(
        f"{API}/portal/tickets", headers=customer, json={"subject": subject, "body": body}
    )
    assert created.status_code == 201, created.text
    return created.json()


def _answers(client, customer, ticket_id: str) -> list[str]:
    messages = client.get(f"{API}/portal/tickets/{ticket_id}", headers=customer).json()["messages"]
    return [m["body"] for m in messages if m["sender"] == "system"]


def _last(client, customer, ticket_id: str) -> str:
    answers = _answers(client, customer, ticket_id)
    assert answers, "the customer got no answer"
    return answers[-1]


def _detail(client, agent_headers, ticket_id: str) -> dict:
    return client.get(f"{API}/tickets/{ticket_id}", headers=agent_headers).json()


def _follow_up(client, customer, ticket_id: str, body: str) -> None:
    sent = client.post(
        f"{API}/portal/tickets/{ticket_id}/messages", headers=customer, json={"body": body}
    )
    assert sent.status_code == 201, sent.text


def test_a_vague_money_ticket_is_asked_about_and_then_answered(client, agent_headers):
    customer = _customer(client, "سارة علي")
    ticket = _open(client, customer, "مشكلة", BILLING_VAGUE_AR)

    first = _last(client, customer, ticket["id"])
    assert first.startswith(ASK_AR), first
    for banned in ("الكارت", "الرصيد", "محفظة", "فوري"):
        assert banned not in first
    detail = _detail(client, agent_headers, ticket["id"])
    assert detail["status"] == "waiting_on_customer"
    assert detail["approval_status"] == "not_required"

    _follow_up(client, customer, ticket["id"], BILLING_DETAIL_AR)
    second = _last(client, customer, ticket["id"])
    assert not second.startswith(ASK_AR), second
    assert len(_answers(client, customer, ticket["id"])) == 2


def test_a_vague_network_ticket_is_asked_about_in_arabic(client, agent_headers):
    customer = _customer(client, "سارة علي")
    ticket = _open(client, customer, "النت", NETWORK_VAGUE_AR)

    answer = _last(client, customer, ticket["id"])
    assert answer.startswith("قول لي الخط بيعمل إيه"), answer
    assert "فاصل" not in answer or "مفيش خدمة" in answer


def test_a_vague_english_ticket_never_gets_a_guessed_cause(client, agent_headers):
    customer = _customer(client, "Sara Ali")
    ticket = _open(client, customer, "money", BILLING_VAGUE_EN)

    answer = _last(client, customer, ticket["id"])
    for banned in ("insufficient", "wallet", "Fawry", "another way", "expired"):
        assert banned not in answer


def test_a_question_is_answered_not_questioned(client, agent_headers):
    customer = _customer(client, "سارة علي")
    ticket = _open(client, customer, "استفسار", BILLING_QUESTION_AR)

    answer = _last(client, customer, ticket["id"])
    assert not answer.startswith(ASK_AR), answer


def test_a_security_ticket_is_escalated_without_a_question(client, agent_headers):
    customer = _customer(client, "محمود علي")
    ticket = _open(client, customer, "حد دخل على حسابي", SECURITY_AR)

    detail = _detail(client, agent_headers, ticket["id"])
    assert detail["status"] == "escalated"
    assert detail["escalation"]["team"] == "security_response"
    assert not _last(client, customer, ticket["id"]).startswith(ASK_AR)


# --------------------------------------------------------------------------------------------
# The examples the customer actually reported: a topic, or a topic inside a question.
# --------------------------------------------------------------------------------------------

EN_QUESTIONS = {fixed_question(category) for category in QUESTIONS} | {NETWORK_QUESTION[0]}
AR_QUESTIONS = {fixed_question(category, arabic=True) for category in QUESTIONS} | {
    NETWORK_QUESTION[1]
}


@pytest.mark.parametrize(
    "body",
    [
        "I have a problem with my bill",
        "I have an internet problem",
        "Can you help me with my bill?",
        "can you help me with my internet",
    ],
)
def test_an_english_topic_or_help_question_asks_for_detail(client, agent_headers, body):
    customer = _customer(client, "Sara Ali")
    # An Arabic subject with an English message: the question must still be English.
    ticket = _open(client, customer, "شكوى", body)

    answer = _last(client, customer, ticket["id"])
    assert answer in EN_QUESTIONS, answer
    assert answer.endswith("?")
    # "was a payment declined?" is an option offered, not a cause claimed. A cause, a payment
    # method or a device it cannot know about is the thing to keep out.
    for banned in ("insufficient", "wallet", "Fawry", "another way", "router"):
        assert banned not in answer
    detail = _detail(client, agent_headers, ticket["id"])
    assert detail["status"] == "waiting_on_customer"
    assert detail["approval_status"] == "not_required"


@pytest.mark.parametrize(
    "body", ["عندي مشكلة في الفاتورة", "عندي مشكلة في النت", "ممكن تساعدني في الفاتورة؟"]
)
def test_an_arabic_topic_or_help_question_asks_for_detail(client, agent_headers, body):
    customer = _customer(client, "سارة علي")
    ticket = _open(client, customer, "مساعدة", body)

    answer = _last(client, customer, ticket["id"])
    assert answer in AR_QUESTIONS, answer
    # The question may offer options ("was the payment declined? was more charged?"), which is not
    # a cause. A payment method or a device it cannot know about is the thing to keep out.
    for banned in ("المحفظة", "فوري", "الراوتر", "كارت"):
        assert banned not in answer
    assert _detail(client, agent_headers, ticket["id"])["status"] == "waiting_on_customer"


def test_a_concrete_complaint_is_answered_without_the_question(client):
    customer = _customer(client, "Sara Ali")
    ticket = _open(
        client, customer, "internet", "my internet keeps dropping every 10 minutes since yesterday"
    )

    answer = _last(client, customer, ticket["id"])
    assert answer not in EN_QUESTIONS, answer
