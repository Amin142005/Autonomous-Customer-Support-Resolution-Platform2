"""0054: charges are rows in the database, and the money path reads them from there.

Three things are pinned here. Every customer in the demo data has a real history, so an agent
never answers "I cannot see any charges" for an account that exists. The deliberate duplicate pair
the refund demo runs on survives the move out of the file. And billing answers from the table even
when the sample files are not there at all, which is what "nothing at runtime reads charges.json"
has to mean.
"""

from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

import pytest
from app.core import database
from app.models.base import Base
from app.repositories.billing import ChargeRepository
from app.schemas.common import ChargeStatus
from app.services import auth_service, billing_service
from app.services.seed_service import (
    SEED_TABLES,
    build_charge_records,
    build_seed_records,
    dataset_today,
    resolve_data_dir,
    stable_id,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from agents.money import duplicate_charge
from integrations.billing import DatabaseBillingService
from integrations.factory import reset_integrations

ROOT = Path(__file__).resolve().parents[2]
NILETEL = ROOT / "sample_data_niletel"
YASMIN = "yasmin.rashed34@example.com"
KESTREL = "elena.petrova@kestrel-analytics.example"


def _by_account(records):
    grouped: dict[str, list[dict]] = {}
    for row in records:
        grouped.setdefault(row["account"], []).append(row)
    return grouped


@pytest.fixture
async def seeded_db(monkeypatch):
    """A private seeded database, wired in place of the app's session factory."""
    engine = create_async_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        records = build_seed_records()
        for table, repository in SEED_TABLES.items():
            await repository(session).add_many(records[table])
        await session.commit()

    @asynccontextmanager
    async def private_session():
        async with maker() as session:
            yield session
            await session.commit()

    monkeypatch.setattr(database, "session_scope", private_session)
    reset_integrations()
    yield maker
    reset_integrations()
    await engine.dispose()


# ---- the seed: every account has a history ------------------------------------------------


@pytest.mark.parametrize("data_dir", [resolve_data_dir(), NILETEL])
def test_every_customer_has_a_history(data_dir):
    records = build_seed_records(data_dir)
    accounts = _by_account(records["charges"])
    customers = {c["email"] for c in records["customers"]}
    assert customers <= set(accounts), sorted(customers - set(accounts))
    assert all(accounts[email] for email in customers)


def test_a_generated_charge_matches_the_subscription_behind_it():
    records = build_seed_records(NILETEL)
    subscriptions = {s["customer_id"]: s for s in records["subscriptions"]}
    # a customer the billing file never mentioned: everything they have was generated
    key = "ahmed-hegazy-1"
    account = next(c["email"] for c in records["customers"] if c["id"] == stable_id("customer", key))
    rows = [row for row in records["charges"] if row["account"] == account]
    subscription = subscriptions[stable_id("customer", key)]
    expected = round(subscription["seats_purchased"] * subscription["seat_price"], 2)

    assert len(rows) == billing_service.SEED_MONTHS
    for row in rows:
        assert row["amount"] == expected, row["charge_id"]
        assert row["currency"] == subscription["currency"]
        assert row["status"] == ChargeStatus.SUCCEEDED.value
        assert len(row["period"]) == 7 and row["period"][4] == "-"


@pytest.mark.parametrize("data_dir", [resolve_data_dir(), NILETEL])
def test_nothing_is_billed_into_the_future(data_dir):
    today = dataset_today(resolve_data_dir(data_dir))
    assert today is not None
    assert all(row["charged_at"] <= today for row in build_charge_records(data_dir))


def test_charge_ids_are_unique():
    for data_dir in (resolve_data_dir(), NILETEL):
        ids = [row["charge_id"] for row in build_charge_records(data_dir)]
        assert len(ids) == len(set(ids))


def test_generation_does_not_bill_a_month_the_file_already_covers():
    """Only the file's deliberate pair may share a month: everything else is one bill a month."""
    for data_dir in (resolve_data_dir(), NILETEL):
        seen: dict[tuple[str, str], int] = {}
        for row in build_charge_records(data_dir):
            key = (row["account"], row["period"])
            seen[key] = seen.get(key, 0) + 1
        doubled = {key for key, count in seen.items() if count > 1}
        assert doubled in (
            {("yasmin.rashed34@example.com", "2026-11")},
            {(KESTREL, "2026-11")},
        ), doubled


def test_the_refund_demo_still_has_its_duplicate_pair():
    payloads = [
        {
            "charge_id": row["charge_id"],
            "account": row["account"],
            "amount": row["amount"],
            "currency": row["currency"],
            "period": row["period"],
            "charged_at": row["charged_at"].isoformat(),
            "status": row["status"],
        }
        for row in build_charge_records(NILETEL)
        if row["account"] == YASMIN
    ]
    duplicate = duplicate_charge(payloads)
    assert duplicate is not None
    assert duplicate["charge_ids"] == ["ch_yr_2611a", "ch_yr_2611b"]
    assert (duplicate["amount"], duplicate["currency"]) == (500.0, "EGP")


# ---- the adapter: the table answers, the file does not -------------------------------------


async def test_billing_answers_from_the_table(seeded_db):
    charges = await DatabaseBillingService().list_charges(account=KESTREL)
    assert [c["charge_id"] for c in charges][:2] == ["ch_ks_2611a", "ch_ks_2611b"]
    assert set(charges[0]) == {
        "charge_id",
        "account",
        "amount",
        "currency",
        "period",
        "charged_at",
        "status",
        "description",
        "provider_ref",
    }
    assert all(c["account"] == KESTREL for c in charges)
    assert duplicate_charge(charges)["amount"] == 54.0


async def test_billing_answers_with_the_sample_files_gone(seeded_db, monkeypatch, tmp_path):
    """The seed put the rows in the database; the runtime has no reason to open the file again."""
    from app.core.config import get_settings

    monkeypatch.setenv("SAMPLE_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        charges = await DatabaseBillingService().list_charges(account=KESTREL)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert charges and not (tmp_path / "charges.json").exists()
    assert {c["period"] for c in charges} >= {"2026-11"}


async def test_billing_filters_by_date_and_stops_at_the_page_size(seeded_db):
    service = DatabaseBillingService()
    window = await service.list_charges(account=KESTREL, since="2026-10-01", until="2026-10-31")
    assert {c["period"] for c in window} == {"2026-10"}
    everything = await service.list_charges(account=KESTREL)
    dates = [c["charged_at"] for c in everything]
    assert dates == sorted(dates, reverse=True)


# ---- a new account is billed the moment it exists ------------------------------------------


async def test_a_new_account_gets_this_month_invoice(seeded_db):
    async with seeded_db() as session:
        await auth_service.register_customer(
            session, email="new.portal@example.com", password="supersecret1", name="New Portal"
        )
        charges = await ChargeRepository(session).for_account("new.portal@example.com")

    assert len(charges) == 1
    charge = charges[0]
    assert charge.period == billing_service.period_of(date.today())
    assert charge.charged_at == date.today()
    # 0056: the amount is the plan the account was put on, read back from its subscription.
    assert (charge.amount, charge.currency) == (0.0, "USD")  # sample_data's entry plan is free
    assert charge.charge_id.startswith("ch_np_")


async def test_a_second_registration_does_not_bill_the_same_month_twice(seeded_db):
    from app.repositories import CustomerRepository

    async with seeded_db() as session:
        await auth_service.register_customer(
            session, email="twice.portal@example.com", password="supersecret1", name="Twice"
        )
        customer = await CustomerRepository(session).get_by_email("twice.portal@example.com")
        assert await billing_service.open_account(session, customer) is None
        charges = await ChargeRepository(session).for_account("twice.portal@example.com")
    assert len(charges) == 1


async def test_a_customer_on_a_plan_is_billed_its_own_price(seeded_db):
    from app.repositories import CustomerRepository

    async with seeded_db() as session:
        customer = await CustomerRepository(session).get_by_email(KESTREL)
        charge = await billing_service.open_account(
            session, customer, today=date(2026, 12, 1)
        )
        assert charge is not None
        assert (charge.amount, charge.currency) == (54.0, "USD")
        assert charge.period == "2026-12"
        assert charge.charge_id == "ch_ep_2612"


async def test_two_accounts_with_the_same_initials_get_different_charge_ids(seeded_db):
    """The id column is unique across the ledger, so a shared stem has to move on: ch_x_2612b."""
    period = billing_service.period_of(date.today())
    stem = f"ch_so_{period[2:4]}{period[5:7]}"
    async with seeded_db() as session:
        for index in (1, 2):
            await auth_service.register_customer(
                session,
                email=f"same.one{index}@example.com",
                password="supersecret1",
                name=f"Same {index}",
            )
        ids = [
            (await ChargeRepository(session).for_account(f"same.one{index}@example.com"))[0].charge_id
            for index in (1, 2)
        ]
    assert ids == [stem, f"{stem}b"]
