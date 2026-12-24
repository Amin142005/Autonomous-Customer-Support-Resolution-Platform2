"""Mock integrations (CLAUDE.md non-goal: no real emails, no real notifications).

Each mock keeps what it "sent" in a list so tests and demos can prove what did, and did not,
happen. Ids are sequential so output is deterministic. Billing is not here: charges are real rows
in the project database (``integrations/billing.py``), and only the refund settlement is a mock.
"""

from itertools import count
from typing import Any


class Recorder:
    prefix = "mock"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._ids = count(1)

    def _next_id(self, kind: str) -> str:
        return f"{kind}_mock_{next(self._ids):04d}"

    def _record(self, **values: Any) -> dict[str, Any]:
        self.calls.append(values)
        return values


class MockEmailService(Recorder):
    async def send_email(self, *, to: str, subject: str, body: str) -> dict[str, Any]:
        return self._record(
            message_id=self._next_id("msg"), status="not_sent_mock", to=to, subject=subject
        )


class MockNotificationService(Recorder):
    async def notify_team(self, *, team: str, message: str) -> dict[str, Any]:
        return self._record(
            notification_id=self._next_id("ntf"), status="queued_mock", team=team, message=message
        )


class MockWorkspaceAdminService(Recorder):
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
