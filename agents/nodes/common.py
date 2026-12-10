"""Helpers every node shares: the tracer for this run and typed views of the state."""

from __future__ import annotations

from typing import Any

from app.core.observability import WorkflowTracer
from app.schemas.common import Category, Severity
from app.schemas.workflow import (
    Classification,
    CustomerContext,
    Diagnosis,
    EvidenceItem,
    PreviousCase,
    ResolutionPlan,
    TokenUsage,
)

from agents.state import SupportState


def ticket_body(state: SupportState) -> str:
    """The ticket as the conversation stands now: the original message, then every follow-up.

    Every agent that reads the ticket reads this, not ``state["body"]`` alone: a customer who
    writes "still down" three hours later has moved the problem on, and a follow-up can even change
    what the ticket is about.
    """
    parts = [state["body"]]
    for message in state.get("conversation") or []:
        body = (message.get("body") or "").strip()
        if not body:
            continue
        who = "Customer follow-up" if message.get("sender") == "customer" else "Our reply"
        parts.append(f"[{who}]\n{body}")
    return "\n\n".join(part for part in parts if part)


def latest_customer_message(state: SupportState) -> str:
    """The customer's newest message since the ticket was opened, or "" when they have not written.

    The opening message is the ticket itself (``state["body"]``), not a follow-up: it is already
    the text every agent reads. A follow-up is what the ticket is about now, so it is read first
    and it decides the category when it says enough to decide.
    """
    for message in reversed(state.get("conversation") or []):
        if message.get("sender") == "customer":
            body = (message.get("body") or "").strip()
            if body:
                return body
    return ""


def customer_text(state: SupportState) -> str:
    """The customer's own words only: the opening message and their follow-ups, never our replies.

    The deterministic rules read this. Our own reply states the refund in plain words ("We have
    asked for one of them to be refunded"), so a later run that read the whole conversation took
    that sentence for a new request and planned the same refund a second time.
    """
    parts = [state.get("body") or ""]
    for message in state.get("conversation") or []:
        if message.get("sender") == "customer":
            body = (message.get("body") or "").strip()
            if body:
                parts.append(body)
    return "\n\n".join(part.strip() for part in parts if part.strip())


def tracer_for(state: SupportState) -> WorkflowTracer:
    return WorkflowTracer(state["workflow_id"], state["ticket_id"])


def dump(model: Any) -> dict[str, Any]:
    return model.model_dump(mode="json")


def classification_of(state: SupportState) -> Classification:
    return Classification(**state["classification"])


def category_of(state: SupportState) -> Category:
    return Category(state["classification"]["category"])


def severity_of(state: SupportState) -> Severity:
    return Severity(state["severity"])


def context_of(state: SupportState) -> CustomerContext:
    return CustomerContext(**state["customer_context"])


def evidence_of(state: SupportState) -> list[EvidenceItem]:
    return [EvidenceItem(**e) for e in state.get("evidence", [])]


def cases_of(state: SupportState) -> list[PreviousCase]:
    return [PreviousCase(**c) for c in state.get("previous_cases", [])]


def diagnosis_of(state: SupportState) -> Diagnosis:
    return Diagnosis(**state["diagnosis"])


def plan_of(state: SupportState) -> ResolutionPlan:
    return ResolutionPlan(**state["resolution_plan"])


def finish(node: str, update: dict[str, Any], usage: TokenUsage | None = None) -> dict[str, Any]:
    """The partial state every node returns: its outputs plus the reducer fields."""
    result = {**update, "completed_nodes": [node], "current_node": node}
    if usage is not None:
        result["token_usage"] = dump(usage)
    return result
