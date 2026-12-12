"""0046: the hand-over speaks the language of the customer's newest message.

The portal test on 2026-12-12 sent an Arabic account-takeover follow-up inside a ticket that had
been opened in English, and the customer was answered in English. The escalation itself was real
(the record says team security_response), so only the language of the one message we send was
wrong. These tests go through the portal the way the customer does, and they also pin the routing
the portal screen cannot show.
"""

from uuid import uuid4

API = "/api/v1"
EN_OPENER = "My internet has been down since this morning, what should I do?"
AR_SECURITY = "حد دخل على حسابي وغيّر الباسورد من غير إذني. أعمل إيه؟"
AR_OPENER = "النت فاصل من الصبح عندي، أعمل إيه؟"
EN_SECURITY = "My account was hacked and someone changed my password, what should I do?"


def _customer(client, name: str) -> dict[str, str]:
    email = f"mixed-{uuid4().hex[:10]}@example.com"
    response = client.post(
        f"{API}/auth/register",
        json={"email": email, "password": "demo-password-123", "name": name},
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _open_ticket(client, customer, subject: str, body: str) -> dict:
    created = client.post(
        f"{API}/portal/tickets", headers=customer, json={"subject": subject, "body": body}
    )
    assert created.status_code == 201, created.text
    return created.json()


def _follow_up(client, customer, ticket_id: str, body: str) -> None:
    sent = client.post(
        f"{API}/portal/tickets/{ticket_id}/messages", headers=customer, json={"body": body}
    )
    assert sent.status_code == 201, sent.text


def _last_hand_over(client, agent_headers, ticket_id: str) -> tuple[str, dict]:
    detail = client.get(f"{API}/tickets/{ticket_id}", headers=agent_headers).json()
    messages = [m for m in detail["messages"] if m["role"] == "system"]
    assert messages, "no message reached the customer"
    return messages[-1]["body"], detail


def _arabic_letters(text: str) -> int:
    return sum(1 for char in text if "\u0600" <= char <= "\u06ff")


def _latin_letters(text: str) -> int:
    return sum(1 for char in text if char.isascii() and char.isalpha())


def test_an_arabic_follow_up_in_an_english_ticket_gets_an_arabic_hand_over(client, agent_headers):
    customer = _customer(client, "محمود علي")
    ticket = _open_ticket(client, customer, "Internet down", EN_OPENER)
    _follow_up(client, customer, ticket["id"], AR_SECURITY)

    hand_over, detail = _last_hand_over(client, agent_headers, ticket["id"])
    assert _arabic_letters(hand_over) > _latin_letters(hand_over), hand_over
    assert hand_over.startswith("أهلاً محمود،")
    assert "Thanks for getting in touch" not in hand_over
    # the routing the portal screen cannot show: the escalation record names the team
    assert detail["escalation"] is not None
    assert detail["escalation"]["team"] == "security_response"


def test_an_english_follow_up_in_an_arabic_ticket_gets_an_english_hand_over(client, agent_headers):
    customer = _customer(client, "Mona Ali")
    ticket = _open_ticket(client, customer, "النت فاصل", AR_OPENER)
    _follow_up(client, customer, ticket["id"], EN_SECURITY)

    hand_over, detail = _last_hand_over(client, agent_headers, ticket["id"])
    assert _latin_letters(hand_over) > _arabic_letters(hand_over), hand_over
    assert hand_over.startswith("Hi Mona,")
    assert detail["escalation"]["team"] == "security_response"
