"""``/auth`` routes. Demo login needs ``DEMO_MODE=true`` and a non-production environment."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_session
from app.core.security import AuthUser, SecretNotConfiguredError, get_current_user
from app.core.startup_checks import is_production
from app.repositories.people import CustomerRepository, ProfileRepository
from app.schemas.auth import DemoLoginRequest, LoginRequest, RegisterRequest, TokenResponse, User
from app.schemas.common import Role
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/demo-login", response_model=TokenResponse)
async def demo_login(
    body: DemoLoginRequest | None = None,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    if not get_settings().demo_mode or is_production(get_settings()):
        # Two conditions, both required: the demo path is a laptop convenience, never a server one.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    body = body or DemoLoginRequest()
    try:
        return await auth_service.demo_login(session, email=body.email, role=body.role)
    except auth_service.UnknownDemoUserError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown demo user") from exc
    except SecretNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Auth is not configured") from exc


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterRequest,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    """Customer self-registration. Works with or without DEMO_MODE."""
    try:
        return await auth_service.register_customer(
            session, email=body.email, password=body.password, name=body.name, company=body.company
        )
    except auth_service.EmailAlreadyRegisteredError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered") from exc


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    """Customer login with email + password."""
    try:
        return await auth_service.login_customer(session, email=body.email, password=body.password)
    except auth_service.InvalidCredentialsError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password") from exc


@router.get("/me", response_model=User)
async def me(
    caller: AuthUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> User:
    profile = await ProfileRepository(session).get(caller.id)
    if profile is not None:
        return auth_service.to_user(profile)
    if caller.role == Role.CUSTOMER.value:
        customer = await CustomerRepository(session).get(caller.id)
        if customer is not None:
            return auth_service.customer_to_user(customer)
    # Valid token for a user that is not in our tables (e.g. a Supabase user): trust the token.
    return User(id=caller.id, email=caller.email, full_name=caller.email, role=Role(caller.role))
