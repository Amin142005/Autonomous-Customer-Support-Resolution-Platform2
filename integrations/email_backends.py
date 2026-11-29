"""Email adapters beyond the mock: a local file capture for demos, and SMTP for real sending.

Both satisfy ``integrations.protocols.EmailService``, so ``integrations/factory.py`` can swap
them in without any caller changing. The file backend is the demo's stand-in mail server: every
customer email lands as a standard ``.eml`` file under the outbox directory, readable by any
mail client and listed by the demo-only ``GET /api/v1/dev/outbox`` endpoint.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
import uuid
from datetime import UTC, datetime
from email.message import EmailMessage
from itertools import count
from pathlib import Path
from typing import Any

logger = logging.getLogger("clouddesk.email")


def _message(to: str, subject: str, body: str, from_address: str, message_id: str) -> EmailMessage:
    email = EmailMessage()
    email["Message-ID"] = f"<{message_id}@clouddesk.demo>"
    email["From"] = from_address
    email["To"] = to
    email["Subject"] = subject
    email["Date"] = datetime.now(UTC).strftime("%a, %d %b %Y %H:%M:%S %z")
    email.set_content(body)
    return email


class FileEmailService:
    """Write each email as an ``.eml`` file instead of sending it. The demo's local mail capture."""

    def __init__(self, outbox_dir: str, from_address: str) -> None:
        self._dir = Path(outbox_dir)
        self._from = from_address
        self._ids = count(1)

    async def send_email(self, *, to: str, subject: str, body: str) -> dict[str, Any]:
        message_id = f"msg_file_{next(self._ids):04d}"
        email = _message(to, subject, body, self._from, message_id)
        self._dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        path = self._dir / f"{stamp}-{message_id}.eml"
        path.write_text(email.as_string(), encoding="utf-8")
        logger.info("email captured: %s (to %s)", path, to)
        return {"message_id": message_id, "status": "saved_to_outbox"}


class SmtpEmailService:
    """Send real mail through an SMTP server (Gmail, Outlook, a company relay, ...)."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str,
        password: str,
        use_tls: bool,
        from_address: str,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._use_tls = use_tls
        self._from = from_address

    async def send_email(self, *, to: str, subject: str, body: str) -> dict[str, Any]:
        message_id = uuid.uuid4().hex[:12]
        email = _message(to, subject, body, self._from, message_id)
        await asyncio.to_thread(self._send, email, to)
        logger.info("email sent via %s:%s (to %s)", self._host, self._port, to)
        return {"message_id": message_id, "status": "sent"}

    def _send(self, email: EmailMessage, to: str) -> None:
        with smtplib.SMTP(self._host, self._port, timeout=30) as smtp:
            if self._use_tls:
                smtp.starttls()
            if self._username:
                smtp.login(self._username, self._password)
            smtp.send_message(email, to_addrs=[to])
