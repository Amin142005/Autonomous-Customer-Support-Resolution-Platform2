"""The billing ledger: one row per charge, read by the account that was billed.

Nothing here decides anything about money. It stores what a provider charged and hands the rows
back newest first; ``agents/money.py`` owns the rule for what counts as one bill charged twice.
"""

from datetime import date

from sqlalchemy import select

from app.models.entities import Charge
from app.repositories.base import BaseRepository

#: Charges returned by one lookup. A real provider pages; the demo needs a few months.
MAX_CHARGES = 24


def as_date(value: str | None) -> date | None:
    """``"2026-11-03"`` (or an ISO timestamp) as a date. Anything unreadable is no filter."""
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


class ChargeRepository(BaseRepository[Charge]):
    model = Charge

    async def for_account(
        self,
        account: str,
        *,
        since: str | None = None,
        until: str | None = None,
        limit: int = MAX_CHARGES,
    ) -> list[Charge]:
        """The charges billed to one account, newest first."""
        stmt = select(Charge).where(Charge.account == account)
        start, end = as_date(since), as_date(until)
        if start is not None:
            stmt = stmt.where(Charge.charged_at >= start)
        if end is not None:
            stmt = stmt.where(Charge.charged_at <= end)
        stmt = stmt.order_by(Charge.charged_at.desc(), Charge.charge_id).limit(limit)
        return list((await self.session.execute(stmt)).scalars())

    async def periods_for(self, account: str) -> set[str]:
        """The billing periods this account already has a charge for."""
        stmt = select(Charge.period).where(Charge.account == account)
        return set((await self.session.execute(stmt)).scalars())

    async def charge_ids_like(self, prefix: str) -> set[str]:
        """Every charge id that starts with ``prefix``.

        Charge ids are unique across the whole ledger, not per account, so a new one is checked
        against the ids that share its stem (``ch_sf_2612``, ``ch_sf_2612b``, ...).
        """
        stmt = select(Charge.charge_id).where(Charge.charge_id.like(f"{prefix}%"))
        return set((await self.session.execute(stmt)).scalars())

    async def get_by_charge_id(self, charge_id: str) -> Charge | None:
        stmt = select(Charge).where(Charge.charge_id == charge_id)
        return (await self.session.execute(stmt)).scalar_one_or_none()
