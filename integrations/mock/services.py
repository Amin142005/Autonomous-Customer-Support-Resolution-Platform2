"""Mock integrations (CLAUDE.md non-goal: no real emails, no real refunds).

Each mock keeps what it "sent" in a list so tests and demos can prove what did, and did not,
happen. Ids are sequential so output is deterministic.
"""

import json
from itertools import count
from pathlib import Path
from typing import Any

from app.core.config import get_settings

#: Charges returned by one lookup. A real provider pages; the demo needs a few months.
MAX_CHARGES = 24


def _charges_file() -> Path:
    return Path(get_settings().sample_data_dir) / "charges.json"


def charges_for(
    account: str, *, since: str | None = None, until: str | None = None
) -> list[dict[str, Any]]:
    """The charges billed to one account, newest first, from ``charges.json``.

    ``account`` is the billing account: the customer's email in this demo, a billing account id
    with a real provider. The file is the billing system's copy of what was really charged, so an
    agent can check a claim ("you charged me twice") against records instead of guessing. A
    missing file means no billing data, not an error: the agent then says it cannot confirm.
    """
    path = _charges_file()
    if not path.is_file():
        return []
    rows = json.loads(path.read_text(encoding="utf-8"))
    wanted = [row for row in rows if row.get("account") == account]
    if since:
        wanted = [row for row in wanted if str(row.get("charged_at") or "") >= since]
    if until:
        wanted = [row for row in wanted if str(row.get("charged_at") or "") <= until]
    wanted.sort(key=lambda row: str(row.get("charged_at") or ""), reverse=True)
    return wanted[:MAX_CHARGES]


class _Recorder:
    prefix = "mock"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._ids = count(1)

    def _next_id(self, kind: str) -> str:
        return f"{kind}_mock_{next(self._ids):04d}"

    def _record(self, **values: Any) -> dict[str, Any]:
        self.calls.append(values)
        return values


class MockBillingService(_Recorder):
    async def list_charges(
        self, *, account: str, since: str | None = None, until: str | None = None
    ) -> list[dict[str, Any]]:
        # A read, so it is not recorded in ``calls``: that list is the proof of what was sent.
        return charges_for(account, since=since, until=until)

    async def create_refund(
        self, *, customer_id: str, amount: float, currency: str, reason: str
    ) -> dict[str, Any]:
        return self._record(
            refund_id=self._next_id("re"),
            status="pending_settlement",
            customer_id=customer_id,
            amount=amount,
            currency=currency,
            reason=reason,
        )


class MockEmailService(_Recorder):
    async def send_email(self, *, to: str, subject: str, body: str) -> dict[str, Any]:
        return self._record(
            message_id=self._next_id("msg"), status="not_sent_mock", to=to, subject=subject
        )


class MockNotificationService(_Recorder):
    async def notify_team(self, *, team: str, message: str) -> dict[str, Any]:
        return self._record(
            notification_id=self._next_id("ntf"), status="queued_mock", team=team, message=message
        )


class MockWorkspaceAdminService(_Recorder):
    async def reset_setting(
        self, *, workspace_id: str, setting: str, value: bool
    ) -> dict[str, Any]:
        return self._record(
            change_id=self._next_id("chg"),
            status="applied_mock",
            workspace_id=workspace_id,
            setting=setting,
            value=value,
        )
