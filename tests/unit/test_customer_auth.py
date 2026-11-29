"""Customer self-registration and login (customer-auth patch)."""

import pytest
from app.core.passwords import hash_password, verify_password
from app.models.base import Base
from app.services import auth_service
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


def test_password_hash_roundtrip():
    stored = hash_password("correct horse")
    assert stored.startswith("pbkdf2$")
    assert verify_password("correct horse", stored)
    assert not verify_password("wrong", stored)
    assert not verify_password("correct horse", "garbage")


async def test_register_then_login(session):
    token = await auth_service.register_customer(
        session, email="amin@example.com", password="supersecret1", name="Amin Sherif"
    )
    assert token.user.role.value == "customer"
    assert token.user.email == "amin@example.com"

    again = await auth_service.login_customer(
        session, email="amin@example.com", password="supersecret1"
    )
    assert again.user.id == token.user.id


async def test_register_duplicate_rejected(session):
    await auth_service.register_customer(
        session, email="amin@example.com", password="supersecret1", name="Amin"
    )
    with pytest.raises(auth_service.EmailAlreadyRegisteredError):
        await auth_service.register_customer(
            session, email="amin@example.com", password="anotherpass1", name="Amin Two"
        )


async def test_login_wrong_password_rejected(session):
    await auth_service.register_customer(
        session, email="amin@example.com", password="supersecret1", name="Amin"
    )
    with pytest.raises(auth_service.InvalidCredentialsError):
        await auth_service.login_customer(session, email="amin@example.com", password="nope-nope")


async def test_login_unknown_email_rejected(session):
    with pytest.raises(auth_service.InvalidCredentialsError):
        await auth_service.login_customer(session, email="ghost@example.com", password="whatever1")


def test_customer_role_is_below_viewer():
    from app.core.security import ROLE_LEVEL, AuthUser
    from app.schemas.common import Role

    user = AuthUser(id="c1", email="amin@example.com", role=Role.CUSTOMER.value)
    assert ROLE_LEVEL[Role.CUSTOMER.value] == 0
    assert not user.has_role(Role.VIEWER)
    assert not user.has_role(Role.AGENT)
