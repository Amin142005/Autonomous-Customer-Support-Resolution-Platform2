"""A safe, read-only view of the current settings for ``GET /settings``. Never returns secrets."""

from pydantic import BaseModel

from app.core.config import get_settings
from app.tools.registry import get_registry


class LlmView(BaseModel):
    llm_provider: str
    llm_model: str
    embedding_provider: str
    embedding_model: str
    api_key_configured: bool
    tracing: bool


class ApprovalPolicyView(BaseModel):
    refunds_require_approval: bool
    max_refund_without_approval: float
    approval_required_tools: list[str]


class SettingsView(BaseModel):
    demo_mode: bool
    environment: str
    llm: LlmView
    vector_store: str
    redis: str
    database: str
    approval_policy: ApprovalPolicyView


def current() -> SettingsView:
    s = get_settings()
    return SettingsView(
        demo_mode=s.demo_mode,
        environment=s.environment,
        llm=LlmView(
            llm_provider=s.llm_provider,
            llm_model=s.llm_model,
            embedding_provider=s.embedding_provider,
            embedding_model=s.embedding_model,
            api_key_configured=bool(s.llm_api_key.get_secret_value()),
            tracing=s.langchain_tracing_v2,
        ),
        vector_store=s.vector_store,
        redis="fake" if s.uses_fake_redis else "real",
        database="sqlite" if s.database_url.startswith("sqlite") else "postgres",
        approval_policy=ApprovalPolicyView(
            refunds_require_approval=s.approval_required_for_refunds,
            max_refund_without_approval=s.max_refund_without_approval,
            approval_required_tools=[
                t["name"] for t in get_registry().specs() if t["requires_approval"]
            ],
        ),
    )
