"""Demo login: pick one of the seeded profiles and sign an 8-hour token for it."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.passwords import hash_password, verify_password
from app.core.security import DEMO_TOKEN_TTL, create_access_token
from app.models.entities import Customer, Profile
from app.repositories.people import CustomerRepository, ProfileRepository
from app.schemas.auth import TokenResponse, User
from app.schemas.common import Role
from app.services import billing_service

DEFAULT_DEMO_ROLE = Role.AGENT


class UnknownDemoUserError(LookupError):
    """No seeded profile matches the requested email or role."""


def to_user(profile: Profile) -> User:
    return User(
        id=profile.id,
        email=profile.email,
        full_name=profile.full_name,
        role=Role(profile.role),
    )


async def demo_login(
    session: AsyncSession, *, email: str | None = None, role: Role | None = None
) -> TokenResponse:
    """Email wins over role; with neither, sign in as the demo agent."""
    profiles = ProfileRepository(session)
    if email:
        profile = await profiles.get_by_email(email)
    else:
        profile = await profiles.first_with_role((role or DEFAULT_DEMO_ROLE).value)
    if profile is None:
        raise UnknownDemoUserError(email or (role or DEFAULT_DEMO_ROLE).value)
    token = create_access_token(user_id=profile.id, email=profile.email, role=profile.role)
    return TokenResponse(
        access_token=token,
        expires_in=int(DEMO_TOKEN_TTL.total_seconds()),
        user=to_user(profile),
    )


class EmailAlreadyRegisteredError(ValueError):
    """A customer with this email already exists."""


class InvalidCredentialsError(ValueError):
    """Email unknown, password wrong, or the account has no password yet."""


def customer_to_user(customer: Customer) -> User:
    return User(
        id=customer.id,
        email=customer.email,
        full_name=customer.name,
        role=Role.CUSTOMER,
    )


def _customer_token(customer: Customer) -> TokenResponse:
    token = create_access_token(user_id=customer.id, email=customer.email, role=Role.CUSTOMER)
    return TokenResponse(
        access_token=token,
        expires_in=int(DEMO_TOKEN_TTL.total_seconds()),
        user=customer_to_user(customer),
    )


async def register_customer(
    session: AsyncSession, *, email: str, password: str, name: str, company: str = ""
) -> TokenResponse:
    """Create a customer account with a password and sign it in."""
    customers = CustomerRepository(session)
    if await customers.get_by_email(email) is not None:
        raise EmailAlreadyRegisteredError(email)
    customer = Customer(
        id=str(uuid.uuid4()),
        email=email,
        name=name,
        company=company,
        password_hash=hash_password(password),
    )
    session.add(customer)
    await session.flush()
    # 0056: a new account starts on the entry plan, so it has a plan before it has a question and
    # change_plan has a row to move. 0054 then bills that plan for this month.
    await billing_service.open_subscription(session, customer)
    await billing_service.open_account(session, customer)
    await session.commit()
    return _customer_token(customer)


async def login_customer(session: AsyncSession, *, email: str, password: str) -> TokenResponse:
    """Verify email + password and sign the customer in."""
    customer = await CustomerRepository(session).get_by_email(email)
    if customer is None or customer.password_hash is None:
        raise InvalidCredentialsError(email)
    if not verify_password(password, customer.password_hash):
        raise InvalidCredentialsError(email)
    return _customer_token(customer)
