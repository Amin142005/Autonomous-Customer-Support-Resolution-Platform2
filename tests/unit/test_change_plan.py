"""0055: a plan change is a real action behind the approval gate.

A customer who asks to move up gets words today. This pins the action: the registry refuses to run
it without a person's approval, the subscription really changes, the price comes from the catalogue
rather than from the caller, and the three numbers a person needs (where they are, where they are
going, the difference) are computed from the data.
"""

from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

import pytest
from app.core import database
from app.models.base import Base
from app.repositories import ChargeRepository, CustomerRepository, SubscriptionRepository
from app.services import billing_service
from app.services.plan_catalogue import SKU_TIERS, UnknownPlanError, resolve_plan
from app.services.seed_service import SEED_TABLES, build_seed_records
from app.tools import build_default_registry
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from integrations.factory import reset_integrations

ROOT = Path(__file__).resolve().parents[2]
NILETEL = ROOT / "sample_data_niletel"
KESTREL = "elena.petrova@kestrel-analytics.example"  # sample_data, pro, 6 seats x 9.00 USD


@pytest.fixture
async def maker(monkeypatch):
    engine = create_async_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        records = build_seed_records()
        for table, repository in SEED_TABLES.items():
            await repository(session).add_many(records[table])
        await session.commit()

    @asynccontextmanager
    async def private_session():
        async with factory() as session:
            yield session
            await session.commit()

    monkeypatch.setattr(database, "session_scope", private_session)
    reset_integrations()
    yield factory
    reset_integrations()
    await engine.dispose()


@pytest.fixture
def registry():
    return build_default_registry()


async def _customer_id(maker, email: str = KESTREL) -> str:
    async with maker() as session:
        customer = await CustomerRepository(session).get_by_email(email)
        return customer.id


# ---- the catalogue: one mapping, prices only from the data ---------------------------------


def test_a_tier_and_a_tariff_both_resolve_to_the_same_plan():
    from app.models.entities import Product

    products = [Product(sku=sku, name=sku, kind="plan", monthly_price=price)
                for sku, price in
                [("plan-mobile-start", 120), ("plan-mobile-plus", 250), ("plan-fiber-100", 550)]]
    by_tier = resolve_plan("pro", products)
    by_sku = resolve_plan("plan-mobile-plus", products)
    assert by_tier[0].value == by_sku[0].value == "pro"
    assert by_tier[1].monthly_price == by_sku[1].monthly_price == 250


def test_a_plain_plan_sku_resolves_from_its_own_name():
    from app.models.entities import Product

    products = [Product(sku="plan-business", name="Business", kind="plan", monthly_price=15)]
    tier, product = resolve_plan("plan-business", products)
    assert tier.value == "business" and product.monthly_price == 15


def test_an_unknown_plan_is_refused_with_the_accepted_names():
    from app.models.entities import Product

    products = [Product(sku="plan-mobile-plus", name="Plus", kind="plan", monthly_price=250)]
    with pytest.raises(UnknownPlanError) as raised:
        resolve_plan("gold", products)
    assert "plan-mobile-plus" in str(raised.value)


def test_the_niletel_tariffs_are_mapped_to_tiers():
    assert SKU_TIERS["plan-fiber-100"].value == "business"
    assert SKU_TIERS["plan-business-pro"].value == "enterprise"


# ---- the gate ------------------------------------------------------------------------------


async def test_the_registry_refuses_to_change_a_plan_without_approval(maker, registry):
    customer_id = await _customer_id(maker)
    result = await registry.execute("change_plan", {"customer_id": customer_id, "plan": "business"})

    assert (result.ok, result.status, result.executed) == (False, "approval_required", False)
    async with maker() as session:
        subscription = await SubscriptionRepository(session).get_for_customer(customer_id)
    assert subscription.plan == "pro" and subscription.seat_price == 9.0


async def test_an_unknown_customer_is_refused(maker, registry):
    result = await registry.execute(
        "change_plan", {"customer_id": "nobody@example.com", "plan": "business"}, approved=True
    )
    assert result.ok is False and "customer not found" in result.error


async def test_an_unknown_plan_is_refused(maker, registry):
    customer_id = await _customer_id(maker)
    result = await registry.execute(
        "change_plan", {"customer_id": customer_id, "plan": "platinum"}, approved=True
    )
    assert result.ok is False and "unknown plan" in result.error
    async with maker() as session:
        assert (await SubscriptionRepository(session).get_for_customer(customer_id)).plan == "pro"


# ---- the action ----------------------------------------------------------------------------


async def test_an_approved_change_updates_the_subscription_and_reports_the_three_numbers(
    maker, registry
):
    customer_id = await _customer_id(maker)
    result = await registry.execute(
        "change_plan", {"customer_id": customer_id, "plan": "business"}, approved=True
    )

    assert result.ok and result.executed
    data = result.data
    assert (data["from_plan"], data["to_plan"]) == ("pro", "business")
    assert (data["from_monthly"], data["to_monthly"]) == (54.0, 90.0)
    assert data["difference"] == 36.0 and data["currency"] == "USD"
    assert data["summary"].count("USD") >= 2 and "pro" in data["summary"] and "business" in data["summary"]

    async with maker() as session:
        subscription = await SubscriptionRepository(session).get_for_customer(customer_id)
    assert subscription.plan == "business" and subscription.seat_price == 15.0


async def test_a_tariff_sku_is_accepted_as_the_target(maker, registry):
    customer_id = await _customer_id(maker)
    result = await registry.execute(
        "change_plan", {"customer_id": customer_id, "plan": "plan-enterprise"}, approved=True
    )
    assert result.ok and result.data["to_plan"] == "enterprise"
    assert result.data["to_monthly"] == 6 * 28.0


async def test_moving_to_the_plan_they_are_already_on_is_refused(maker, registry):
    customer_id = await _customer_id(maker)
    result = await registry.execute(
        "change_plan", {"customer_id": customer_id, "plan": "pro"}, approved=True
    )
    assert result.ok is False and "already on" in result.error


# ---- the invoice ---------------------------------------------------------------------------


async def test_the_next_invoice_is_written_at_the_new_price(maker, registry):
    customer_id = await _customer_id(maker)
    await registry.execute(
        "change_plan", {"customer_id": customer_id, "plan": "business"}, approved=True
    )

    async with maker() as session:
        customer = await CustomerRepository(session).get(customer_id)
        charge = await billing_service.open_account(session, customer, today=date(2027, 1, 12))
        assert charge is not None and charge.amount == 90.0

        # the months already billed keep the price that was really charged
        history = await ChargeRepository(session).for_account(KESTREL)
        assert {row.amount for row in history if row.period < "2027-01"} == {54.0}
