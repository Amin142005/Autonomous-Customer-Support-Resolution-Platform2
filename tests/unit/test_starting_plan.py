"""0056: an account that registers starts on a plan, not just on an invoice.

Before this, a portal registration created a customer and (0054) their first invoice, but no
subscription row: the account had money and no plan, so ``change_plan`` refused it with "no
subscription for customer". Now the entry plan of the catalogue is written at registration, the
first invoice is that plan's price, and a second call never adds a second row.
"""

from contextlib import asynccontextmanager
from datetime import date, datetime

import pytest
from app.core import database
from app.models.base import Base
from app.models.entities import Product
from app.repositories import ChargeRepository, CustomerRepository, SubscriptionRepository
from app.services import auth_service, billing_service
from app.services.plan_catalogue import entry_plan
from app.services.seed_service import SEED_TABLES, build_seed_records
from app.tools import build_default_registry
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from integrations.factory import reset_integrations

PORTAL = "starting.plan@example.com"


@pytest.fixture
async def seeded_db(monkeypatch):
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


async def _register(factory, email: str = PORTAL):
    async with factory() as session:
        return await auth_service.register_customer(
            session, email=email, password="supersecret1", name="Starting Plan"
        )


# ---- the entry plan comes from the catalogue -----------------------------------------------


def test_the_entry_plan_is_the_cheapest_tariff_in_the_catalogue():
    products = [
        Product(sku="plan-free", name="Free", kind="plan", monthly_price=0),
        Product(sku="plan-pro", name="Pro", kind="plan", monthly_price=9),
        Product(sku="addon-boost", name="Boost", kind="addon", monthly_price=1),
    ]
    tier, product = entry_plan(products)
    assert (tier.value, product.sku) == ("free", "plan-free")


def test_the_niletel_entry_plan_is_mobile_start():
    import json
    from pathlib import Path

    rows = json.loads((Path(__file__).resolve().parents[2] / "sample_data_niletel" / "products.json").read_text())
    products = [Product(sku=r["sku"], name=r["name"], kind=r["kind"], monthly_price=r["monthly_price"]) for r in rows]
    tier, product = entry_plan(products)
    assert (product.sku, product.monthly_price) == ("plan-mobile-start", 120)
    assert tier.value == "free"


def test_no_plan_tariff_means_no_entry_plan():
    assert entry_plan([Product(sku="addon-x", name="X", kind="addon", monthly_price=5)]) is None


# ---- a registration now has a plan ---------------------------------------------------------


async def test_a_fresh_registration_has_exactly_one_subscription(seeded_db):
    token = await _register(seeded_db)
    async with seeded_db() as session:
        customer = await CustomerRepository(session).get(token.user.id)
        subscription = await SubscriptionRepository(session).get_for_customer(customer.id)
        count = await SubscriptionRepository(session).count()

    assert subscription is not None
    assert subscription.plan == "free"  # sample_data's entry tariff
    assert subscription.seat_price == 0.0 and subscription.currency == "USD"
    assert (subscription.seats_purchased, subscription.seats_used) == (1, 0)
    assert subscription.status == "active" and subscription.billing_cycle == "monthly"
    assert subscription.renews_at is not None and subscription.renews_at.date() > date.today()
    assert count == 9  # the 8 seeded subscriptions plus this one


async def test_the_first_invoice_is_the_price_of_that_plan(seeded_db):
    await _register(seeded_db)
    async with seeded_db() as session:
        customer = await CustomerRepository(session).get_by_email(PORTAL)
        subscription = await SubscriptionRepository(session).get_for_customer(customer.id)
        charge = (await ChargeRepository(session).for_account(PORTAL))[0]

    expected = round(subscription.seat_price * subscription.seats_purchased, 2)
    assert charge.amount == expected
    assert charge.currency == subscription.currency


async def test_a_second_call_does_not_add_a_second_row(seeded_db):
    await _register(seeded_db)
    async with seeded_db() as session:
        customer = await CustomerRepository(session).get_by_email(PORTAL)
        first = await billing_service.open_subscription(session, customer)
        second = await billing_service.open_subscription(session, customer)
        rows = await SubscriptionRepository(session).count()
    assert first.id == second.id
    assert rows == 9


async def test_a_second_registration_leaves_the_first_account_alone(seeded_db):
    await _register(seeded_db)
    await _register(seeded_db, "starting.plan.two@example.com")
    async with seeded_db() as session:
        one = await CustomerRepository(session).get_by_email(PORTAL)
        two = await CustomerRepository(session).get_by_email("starting.plan.two@example.com")
        first = await SubscriptionRepository(session).get_for_customer(one.id)
        second = await SubscriptionRepository(session).get_for_customer(two.id)
        rows = await SubscriptionRepository(session).count()
    assert first.id != second.id and first.customer_id == one.id
    assert rows == 10


async def test_a_seeded_customer_keeps_the_subscription_it_had(seeded_db):
    async with seeded_db() as session:
        customer = await CustomerRepository(session).get_by_email("elena.petrova@kestrel-analytics.example")
        subscription = await SubscriptionRepository(session).get_for_customer(customer.id)
        assert subscription.plan == "pro" and subscription.seat_price == 9.0
        assert subscription.seats_purchased == 6


# ---- and a plan change now works for that account ------------------------------------------


async def test_change_plan_previews_and_applies_for_a_portal_account(seeded_db):
    await _register(seeded_db)
    registry = build_default_registry()
    async with seeded_db() as session:
        customer = await CustomerRepository(session).get_by_email(PORTAL)
        customer_id = customer.id

    blocked = await registry.execute("change_plan", {"customer_id": customer_id, "plan": "business"})
    assert (blocked.ok, blocked.status) == (False, "approval_required")

    result = await registry.execute(
        "change_plan", {"customer_id": customer_id, "plan": "business"}, approved=True
    )
    assert result.ok and result.executed
    assert (result.data["from_plan"], result.data["to_plan"]) == ("free", "business")
    assert result.data["to_monthly"] == 15.0 and result.data["difference"] == 15.0

    async with seeded_db() as session:
        subscription = await SubscriptionRepository(session).get_for_customer(customer_id)
        customer = await CustomerRepository(session).get(customer_id)
        # and the next invoice follows the plan
        charge = await billing_service.open_account(session, customer, today=date(2027, 2, 1))
    assert subscription.plan == "business" and subscription.seat_price == 15.0
    assert charge is not None and charge.amount == 15.0
    assert isinstance(subscription.renews_at, datetime)
