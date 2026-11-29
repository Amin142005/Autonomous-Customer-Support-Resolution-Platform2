"""Emails to customers about their tickets.

Called whenever a customer-visible reply is posted (an agent's reply or info request, or the
AI's auto-sent reply). The adapter comes from ``integrations.factory.get_email`` and follows
``EMAIL_BACKEND`` — mock in tests, the local file capture in the demo, real SMTP in production.
An email failure never breaks the reply itself: it is logged and swallowed.
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Customer, Ticket
from integrations.factory import get_email

logger = logging.getLogger("clouddesk.email")


async def send_ticket_reply_email(
    session: AsyncSession, ticket: Ticket, *, sender_name: str, body: str
) -> None:
    """Email a posted reply to the ticket's customer. No-op when the customer has no email."""
    customer = await session.get(Customer, ticket.customer_id)
    if customer is None or not customer.email:
        return
    subject = f"[{ticket.number}] Re: {ticket.subject}"
    text = f"From: {sender_name}\n\n{body}"
    try:
        result = await get_email().send_email(to=customer.email, subject=subject, body=text)
        logger.info(
            "ticket reply emailed: %s to %s (%s)", ticket.number, customer.email, result.get("status")
        )
    except Exception:
        logger.exception("could not email the reply for %s", ticket.number)
