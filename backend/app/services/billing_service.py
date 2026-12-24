"""Billing use cases: the first invoice of a newly registered account.

The ledger itself is the ``charges`` table (``app/repositories/billing.py``). What needs a decision
lives here: what a new account is billed, and which id that charge gets. The ids follow the shape
the billing file used (``ch_yr_2611``), so a row generated today looks like a row that was always
there.
"""

from __future__ import annotations

import re
from calendar import monthrange
from datetime import UTC, date, datetime, time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Charge, Customer, Subscription
from app.repositories import ProductRepository
from app.repositories.billing import ChargeRepository
from app.repositories.people import CustomerRepository, SubscriptionRepository
from app.schemas.common import ChargeStatus
from app.services.plan_catalogue import entry_plan, resolve_plan

#: Mailboxes that belong to a company rather than a person; their ids come from the domain.
GENERIC_MAILBOXES = frozenset({"info", "support", "admin", "sales", "contact", "hello", "billing"})

#: How many monthly bills the demo seed generates per customer, before the next renewal.
SEED_MONTHS = 3


def period_of(day: date) -> str:
    """The billing period a charge belongs to: ``2026-11``."""
    return f"{day.year:04d}-{day.month:02d}"


def billing_date(today: date, months_back: int, billing_day: int) -> date:
    """The billing day in the month ``months_back`` months before ``today``'s month.

    A day the month does not have (31 in November) falls back to that month's last day, the way a
    provider bills the 30th when the month is shorter.
    """
    index = today.year * 12 + today.month - 1 - months_back
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(billing_day, monthrange(year, month)[1]))


def account_stem(account: str) -> str:
    """The two letters billing ids use: ``yasmin.rashed34@`` gives ``yr``, ``info@delta-pharmacy`` ``dp``."""
    local, _, domain = account.partition("@")
    words = [word for word in re.split(r"[._+-]", local) if word]
    if not words or words[0].lower() in GENERIC_MAILBOXES:
        words = [word for word in re.split(r"[._+-]", domain.split(".")[0]) if word]
    return ("".join(word[0] for word in words)[:2].lower()) or "ch"


def charge_stem(account: str, period: str) -> str:
    """The id a charge would get if nothing else had taken it: ``ch_yr_2611``."""
    return f"ch_{account_stem(account)}_{period[2:4]}{period[5:7]}"


def charge_id_for(account: str, period: str, taken: set[str]) -> str:
    """A charge id in the shape the billing file used: ``ch_yr_2611``, then ``ch_yr_2611b``.

    ``taken`` has to hold every id that shares this stem, not only this account's: the column is
    unique across the ledger, and two accounts with the same initials bill in the same month.
    """
    stem = charge_stem(account, period)
    if stem not in taken:
        return stem
    for suffix in "bcdefghijklmnopqrstuvwxyz":
        candidate = f"{stem}{suffix}"
        if candidate not in taken:
            return candidate
    raise ValueError(f"no free charge id left for {account} in {period}")


def monthly_amount(seats_purchased: int, seat_price: float) -> float:
    """What one subscription bills a month: its price times the seats it is paid for."""
    return round(float(seats_purchased) * float(seat_price), 2)


def charge_record(
    *,
    charge_id: str,
    account: str,
    amount: float,
    currency: str,
    period: str,
    charged_at: date,
    status: str = ChargeStatus.SUCCEEDED.value,
    description: str = "",
    provider_ref: str = "",
    row_id: str | None = None,
) -> dict[str, Any]:
    """One ledger row as a plain dict, so the seed and the API build it the same way."""
    record: dict[str, Any] = {
        "charge_id": charge_id,
        "account": account,
        "amount": amount,
        "currency": currency,
        "period": period,
        "charged_at": charged_at,
        "status": status,
        "description": description or f"Monthly bill {period}",
        "provider_ref": provider_ref,
    }
    if row_id is not None:
        record["id"] = row_id
    return record


async def open_subscription(
    session: AsyncSession, customer: Customer, *, today: date | None = None
) -> Subscription | None:
    """Put a newly registered account on the entry plan of the catalogue.

    Without this a portal account has an invoice and no plan, so nothing can move it: the money
    side knows the account, the plan side has no row. Nothing here invents a price or a currency -
    the entry plan is the cheapest tariff the catalogue sells, and the currency is the one the
    deployment's own subscriptions already use. Calling it twice returns the same row.
    """
    subscriptions = SubscriptionRepository(session)
    existing = await subscriptions.get_for_customer(customer.id)
    if existing is not None:
        return existing
    entry = entry_plan(await ProductRepository(session).list_all(limit=200))
    if entry is None:
        return None
    tier, product = entry
    day = today or date.today()
    renews_at = datetime.combine(billing_date(day, -1, day.day), time(0, 0), tzinfo=UTC)
    return await subscriptions.add(
        customer_id=customer.id,
        plan=tier.value,
        status="active",
        billing_cycle="monthly",
        seats_purchased=1,
        seats_used=0,
        seat_price=round(float(product.monthly_price), 2),
        currency=await subscriptions.currency_in_use(),
        storage_limit_gb=15,
        storage_used_gb=0.0,
        api_rate_limit_per_minute=60,
        renews_at=renews_at,
    )


async def open_account(
    session: AsyncSession, customer: Customer, *, today: date | None = None
) -> Charge | None:
    """Bill a freshly registered account for this month, so it has an invoice from the start.

    The amount comes from the customer's own subscription when they have one, otherwise from the
    entry tariff already in the catalogue: a first invoice is never a number invented here.
    ``None`` means there was nothing to bill (no catalogue to price it from), or this account
    already has a charge for the month.
    """
    day = today or date.today()
    period = period_of(day)
    charges = ChargeRepository(session)
    if period in await charges.periods_for(customer.email):
        return None
    subscription = await SubscriptionRepository(session).get_for_customer(customer.id)
    if subscription is not None:
        amount = monthly_amount(subscription.seats_purchased, subscription.seat_price)
        currency = subscription.currency
    else:
        tariff = await SubscriptionRepository(session).entry_tariff()
        if tariff is None:
            return None
        amount, currency = tariff
    return await charges.add(
        **charge_record(
            charge_id=charge_id_for(
                customer.email,
                period,
                await charges.charge_ids_like(charge_stem(customer.email, period)),
            ),
            account=customer.email,
            amount=amount,
            currency=currency,
            period=period,
            charged_at=day,
        )
    )


async def preview_plan_change(session: AsyncSession, customer_id: str, plan: str) -> dict[str, Any]:
    """What moving this customer to ``plan`` would cost, worked out from the data, not from a model.

    The three numbers a person needs before approving (where they are, where they are going, and the
    difference) are computed here so the tool result and the approval summary cannot disagree.
    """
    customer = await CustomerRepository(session).get(customer_id)
    if customer is None:
        customer = await CustomerRepository(session).get_by_email(customer_id)
    if customer is None:
        raise LookupError(f"customer not found: {customer_id}")
    subscription = await SubscriptionRepository(session).get_for_customer(customer.id)
    if subscription is None:
        raise LookupError(f"no subscription for customer: {customer_id}")
    products = await ProductRepository(session).list_all(limit=200)
    tier, product = resolve_plan(plan, products)

    seats = max(1, int(subscription.seats_purchased))
    from_price = round(float(subscription.seat_price), 2)
    to_price = round(float(product.monthly_price), 2)
    from_monthly = round(from_price * seats, 2)
    to_monthly = round(to_price * seats, 2)
    return {
        "customer_id": customer.id,
        "account": customer.email,
        "subscription_id": subscription.id,
        "seats": seats,
        "currency": subscription.currency,
        "from_plan": subscription.plan,
        "from_price": from_price,
        "from_monthly": from_monthly,
        "to_plan": tier.value,
        "to_price": to_price,
        "to_monthly": to_monthly,
        "to_product": product.sku,
        "to_product_name": product.name,
        "difference": round(to_monthly - from_monthly, 2),
        "unchanged": tier.value == subscription.plan and to_price == from_price,
    }


def plan_change_line(preview: dict[str, Any]) -> str:
    """One sentence with the three numbers, for the person approving it."""
    currency = preview["currency"]
    sign = "+" if preview["difference"] >= 0 else "-"
    return (
        f"Plan change for {preview['account']}: {preview['from_plan']} "
        f"({preview['from_monthly']:.2f} {currency}/month) -> {preview['to_plan']} "
        f"({preview['to_monthly']:.2f} {currency}/month), difference "
        f"{sign}{abs(preview['difference']):.2f} {currency}/month "
        f"for {preview['seats']} seat(s), tariff {preview['to_product']}"
    )
