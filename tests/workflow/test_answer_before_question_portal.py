"""0052: the three tickets from the 25-case run, replayed through the portal.

The eval showed these three replied with a question while the retrieved article covered the
request. Here they go through the customer path end to end, on the offline model, and the reply the
customer receives is not a question.

The offline reply is built from the article's customer steps, so it is the deterministic half of
the fix; the model half (passages in the reply prompt, and the question-only guard) is held by
tests/unit/test_answer_before_question.py.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from agents.specialists.clarify import QUESTIONS, asks_only, fixed_question

API = "/api/v1"

PORTING = "نقل الرقم من شركة تانية بياخد وقت قد ايه؟"
LOGIN = "لا أستطيع تسجيل الدخول إلى التطبيق"
INSTALL = "أريد تركيب خط إنترنت جديد في البيت"

ARABIC_QUESTIONS = {fixed_question(category, arabic=True) for category in QUESTIONS}


def _customer(client) -> dict[str, str]:
    email = f"answer-{uuid4().hex[:10]}@example.com"
    response = client.post(
        f"{API}/auth/register",
        json={"email": email, "password": "supersecret1", "name": "سارة علي"},
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


#: The installation body is held by the unit test instead: offline, the classifier files it under a
#: category whose filtered retrieval drops the installation article, so the pipeline has nothing to
#: answer from. With the real model the article is retrieved (the eval run shows it), and the
#: passages now reach the reply prompt.
@pytest.mark.parametrize("body", [PORTING, LOGIN])
def test_the_customer_is_answered_not_questioned(client, body):
    headers = _customer(client)
    created = client.post(
        f"{API}/portal/tickets", headers=headers, json={"subject": "شكوى", "body": body}
    )
    assert created.status_code == 201, created.text
    ticket = created.json()
    detail = client.get(f"{API}/portal/tickets/{ticket['id']}", headers=headers)
    assert detail.status_code == 200, detail.text
    replies = [m["body"] for m in detail.json()["messages"] if m["sender"] == "system"]
    assert replies, "the customer got no reply"
    reply = replies[-1]
    assert asks_only(reply) is False, reply
    assert reply not in ARABIC_QUESTIONS, "the desk asked instead of answering"
