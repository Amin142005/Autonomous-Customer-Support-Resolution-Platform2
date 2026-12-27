"""The escalation decision gates the send: it is not an advisory agent.

The review point: resolution writes the reply before escalation runs, which is fine as long as the
reply is not sent. On a match the customer must get the hand-over and nothing else, whatever the
resolution agent drafted.

Three things are held here:

* ``outbound_customer_message`` is the one place that decides what may leave, and a match replaces
  the draft with the acknowledgement;
* the escalation node does not park the draft in ``final_response`` for another path to send;
* the article the decision reads is the one for the customer's newest message, not the one the
  ticket opened with.
"""

import pathlib

import pytest
from app.services import workflow_service
from app.services.workflow_service import outbound_customer_message

from agents.nodes import approval as approval_node
from agents.nodes import investigate as investigate_node

DRAFT = "بص على الكابل، وجرب تفصل الراوتر ٣٠ ثانية، وابعتلنا السرعة اللي بتطلع."


def _state(**overrides) -> dict:
    state = {
        "ticket_id": "ticket-1",
        "subject": "بطء",
        "body": "النت بطيء من يومين",
        "conversation": [],
        "customer_context": {"customer": {"name": "Amin Sherif"}},
        "classification": {"category": "other", "summary": "بطء", "severity": "medium"},
        "severity": "medium",
        "escalation_required": False,
        "approval_status": "not_required",
        "final_response": DRAFT,
    }
    state.update(overrides)
    return state


def test_a_normal_run_sends_the_draft():
    assert outbound_customer_message(_state()) == DRAFT


def test_an_escalation_replaces_the_draft_with_the_hand_over():
    message = outbound_customer_message(_state(escalation_required=True, escalation_team="network_team"))

    assert message != DRAFT
    assert DRAFT not in message
    assert "فريق" in message or "team" in message.lower()


def test_a_run_waiting_on_a_human_sends_nothing():
    assert outbound_customer_message(_state(approval_status="pending")) == ""


async def test_the_send_path_posts_the_hand_over_and_not_the_draft(monkeypatch):
    posted: list[str] = []

    async def fake_post(ticket_id: str, body: str) -> bool:
        posted.append(body)
        return True

    monkeypatch.setattr(workflow_service, "post_ai_message", fake_post)
    monkeypatch.setattr(
        workflow_service, "get_settings", lambda: type("S", (), {"auto_send_replies": True})()
    )

    await workflow_service._auto_send_reply(_state(escalation_required=True))

    assert posted
    assert posted[0] != DRAFT
    assert DRAFT not in posted[0]


def test_the_escalation_node_does_not_park_the_draft():
    """A guard on the node itself: the draft must not be copied into final_response anywhere."""
    source = (pathlib.Path(__file__).resolve().parents[2] / "agents" / "nodes" / "approval.py").read_text(
        encoding="utf-8"
    )
    assert "plan_of(state).customer_reply" not in source
    assert "_escalation_acknowledgement_for(state)" in source


async def test_retrieval_reads_the_newest_customer_message(monkeypatch):
    captured: dict = {}

    class FakeKnowledge:
        async def run(self, subject, body, category=None, registry=None):
            captured["body"] = body
            return type("R", (), {"output": type("O", (), {"evidence": [], "previous_cases": []})(), "tool_calls": []})()

    monkeypatch.setattr(investigate_node, "KnowledgeAgent", FakeKnowledge)
    monkeypatch.setattr(investigate_node, "tracer_for", lambda s: _NullTracer())

    state = _state(
        body="النت بطيء من يومين",
        conversation=[
            {"sender": "customer", "body": "لسه بطيء"},
            {"sender": "customer", "body": "السرعة بالكابل أقل من 70% من الباقة"},
        ],
    )
    await investigate_node.knowledge_retrieval(state)

    # The newest message leads, and the opening message is only context behind it.
    assert captured["body"].startswith("السرعة بالكابل أقل من 70% من الباقة")


class _NullTracer:
    def node(self, name):
        return _NullContext()

    async def tool_calls(self, *args, **kwargs):
        return None

    async def llm(self, *args, **kwargs):
        return None


class _NullContext:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


async def _noop(*args, **kwargs):
    return None


def _decision():
    from app.schemas.common import Severity
    from app.schemas.workflow import EscalationDecision

    return EscalationDecision(
        escalation_required=True,
        team="network_team",
        reason="article condition",
        severity=Severity.HIGH,
        policy_matched=True,
    )


async def _fake_file(self, decision, ticket_id, workflow_id=None, registry=None):
    return type("R", (), {"output": {"escalation_id": "esc-1"}, "tool_calls": []})()
