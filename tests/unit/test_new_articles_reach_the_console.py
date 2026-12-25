"""0061: the new knowledge articles reach a database that was seeded before they existed.

The console's knowledge screen reads the ``support_articles`` table, and the bootstrap leaves a
non-empty database alone. So the articles added in this patch are topped up the same way 0054
filled an empty billing ledger: insert the rows this database does not have, leave everything else
exactly as it is, and a second start adds nothing.
"""

from pathlib import Path

import pytest
from app.core.database import enable_sqlite_foreign_keys
from app.models.base import Base
from app.repositories import SupportArticleRepository
from app.services.seed_service import (
    SEED_TABLES,
    _top_up_support_articles,
    build_seed_records,
    load_article_files,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[2]
NILETEL = ROOT / "sample_data_niletel"

#: The ten problem articles this patch adds: symptom, causes, steps, escalation.
NEW_SLUGS = {
    "problem-no-internet",
    "problem-red-light-on-router",
    "problem-slow-internet-evening",
    "problem-sim-not-working",
    "problem-payment-not-credited",
    "problem-weak-wifi-in-far-room",
    "problem-roaming-not-working",
    "problem-number-not-ported",
    "problem-charged-twice",
    "problem-someone-signed-in",
}


@pytest.fixture
async def session():
    """A database seeded the way Amin's was: every article except the ten new ones."""
    from app.models import entities  # noqa: F401

    engine = create_async_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    enable_sqlite_foreign_keys(engine)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    records = build_seed_records(NILETEL)
    async with factory() as db:
        for table, repo_class in SEED_TABLES.items():
            rows = records[table]
            if table == "support_articles":
                rows = [a for a in rows if a["slug"] not in NEW_SLUGS]
            await repo_class(db).add_many(rows)
        await db.commit()
    async with factory() as db:
        yield db
    await engine.dispose()


def test_the_ten_problem_articles_are_in_the_dataset():
    slugs = {article["slug"] for article in load_article_files(NILETEL)}
    assert NEW_SLUGS <= slugs
    assert len(slugs) == 44


async def test_a_seeded_database_gains_the_new_articles_once(session):
    articles = SupportArticleRepository(session)
    before = await articles.count()

    assert await _top_up_support_articles(session, NILETEL) == {"support_articles": 10}
    assert await articles.count() == before + 10

    # ... and the next start adds nothing.
    assert await _top_up_support_articles(session, NILETEL) == {}
    assert await articles.count() == before + 10


async def test_an_article_that_is_already_there_is_left_alone(session):
    articles = SupportArticleRepository(session)
    existing = [a for a in await articles.list_all(limit=200) if a.slug == "billing-and-invoices"]
    assert existing, "the old articles have to be in the database"
    before = existing[0].body

    await _top_up_support_articles(session, NILETEL)

    after = await articles.get(existing[0].id)
    assert after.body == before


async def test_the_new_articles_are_searchable_in_the_console(session):
    """The knowledge screen searches this table, so a topped-up article has to be found there."""
    await _top_up_support_articles(session, NILETEL)
    rows = await SupportArticleRepository(session).search("الباقات", None)
    assert rows, "the plans article has to come back from the knowledge search"
