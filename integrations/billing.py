"""The billing adapter the agents read money from.

Charges are real rows in the project database (table ``charges``, patch 0054): the seed writes the
demo's history and registration writes a new account's first invoice. Nothing at runtime reads
``sample_data*/charges.json`` any more; that file is seed input.

Refund settlement is still a mock, and stays one on purpose: there is no payment gateway, so
``create_refund`` records a pending settlement and moves no money (CLAUDE.md non-goal). The gate in
front of it is real: nothing reaches this method until a person approved it.
"""

from typing import Any

from app.core import database
from app.repositories.billing import MAX_CHARGES, ChargeRepository

from integrations.mock.services import Recorder


def as_payload(charge: Any) -> dict[str, Any]:
    """One ledger row in the shape the money rules read: the same keys the JSON file carried."""
    return {
        "charge_id": charge.charge_id,
        "account": charge.account,
        "amount": charge.amount,
        "currency": charge.currency,
        "period": charge.period,
        "charged_at": charge.charged_at.isoformat(),
        "status": charge.status,
        "description": charge.description,
        "provider_ref": charge.provider_ref,
    }


class DatabaseBillingService(Recorder):
    """Billing backed by the ``charges`` table, with a mock settlement on the refund side."""

    async def list_charges(
        self, *, account: str, since: str | None = None, until: str | None = None
    ) -> list[dict[str, Any]]:
        # A read, so it is not recorded in ``calls``: that list is the proof of what was sent.
        async with database.session_scope() as session:
            rows = await ChargeRepository(session).for_account(
                account, since=since, until=until, limit=MAX_CHARGES
            )
            return [as_payload(row) for row in rows]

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
