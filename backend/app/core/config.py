"""Process settings loaded from the environment and an optional ``.env`` file.

``get_settings()`` is cached for the life of the process. Restart the server
after a ``.env`` change. Secret fields and URL passwords are omitted from
``repr`` and redacted in ``model_dump()``. Read ``database_url`` and
``redis_url`` from the object when opening a connection.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, SecretStr, field_serializer, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# config.py -> core -> app -> backend -> repository root
_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"

_SECRET_FIELDS = (
    "jwt_secret",
    "supabase_jwt_secret",
    "llm_api_key",
    "embedding_api_key",
    "qdrant_api_key",
    "langchain_api_key",
    "smtp_password",
)


def _redact_url(url: str) -> str:
    """Hide userinfo in a URL. SQLite paths and empty values stay unchanged."""
    if "://" not in url or "@" not in url:
        return url
    parts = urlsplit(url)
    if parts.username is None and parts.password is None:
        return url
    host = parts.hostname or ""
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, f"***@{host}", parts.path, parts.query, parts.fragment))


class Settings(BaseSettings):
    """Environment contract from ``CLAUDE.md`` section 10.1."""

    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE) if _ENV_FILE.is_file() else None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    demo_mode: bool = True
    # Post the AI's drafted reply to the customer when a run finishes without a human gate
    # (low risk, or approved by a human). Paused and escalated runs never auto-send.
    auto_send_replies: bool = True
    # The name the desk gives when a customer asks which company this is (the NileTel demo sets
    # COMPANY_NAME=NileTel). Never invented from the customer's own data.
    company_name: str = "CloudDesk"
    environment: str = "development"
    cors_origins: str = "http://localhost:3000"

    jwt_secret: SecretStr = Field(default=SecretStr(""), repr=False)
    supabase_jwt_secret: SecretStr = Field(default=SecretStr(""), repr=False)

    database_url: str = Field(
        default="sqlite+aiosqlite:///./data/support.db",
        repr=False,
    )
    checkpoint_db_path: str = "./data/checkpoints.db"

    redis_url: str = Field(default="", repr=False)
    use_fake_redis: bool = False

    llm_provider: str = "fake"
    llm_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    llm_model: str = ""
    # Optional. Only used when LLM_PROVIDER=openai: point it at any OpenAI-compatible endpoint
    # (OpenRouter, Groq, ...). Empty means the provider default (api.openai.com).
    openai_base_url: str = ""

    embedding_provider: str = "fake"
    embedding_model: str = ""
    # Fake embeddings only. A real model reports its own size (see embedding_output_dimensions),
    # and the vector store creates the collection with that size.
    embedding_dimensions: int = 384
    # Optional, only used when EMBEDDING_PROVIDER=openai. Empty means LLM_API_KEY / OPENAI_BASE_URL,
    # so one Google AI Studio key and base URL can serve both the chat model and the embeddings.
    embedding_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    embedding_base_url: str = ""
    # 0 = whatever the model returns by default (3072 for gemini-embedding-2). 768 or 1536 shrink
    # the vectors. Google returns unnormalised vectors below 3072 with gemini-embedding-001, so
    # leave this at 0 unless you have checked the model's normalisation rules.
    embedding_output_dimensions: int = 0
    # Vectors kept on disk between runs, keyed by model and text, so a restart does not spend the
    # provider's quota again. The in-memory store is rebuilt on every boot; this makes it instant.
    # Empty disables the cache.
    embedding_cache_path: str = "data/embedding_cache.jsonl"

    vector_store: Literal["memory", "qdrant"] = "memory"
    qdrant_url: str = ""
    qdrant_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    qdrant_collection: str = "clouddesk_knowledge"
    # A Qdrant Cloud cluster sits in one region, and one upsert of the whole knowledge base is
    # the request that times out: httpx defaults to 5 seconds, too short across regions.
    qdrant_timeout_seconds: int = 120

    # P5-5: the customer's words rarely match the knowledge base vocabulary. Rewrite the question
    # into it before searching, and let the model choose among the fused candidates. Both are
    # no-ops with LLM_PROVIDER=fake, so the offline demo and the tests keep the old behaviour.
    query_rewrite_enabled: bool = True
    retrieval_rerank_enabled: bool = True
    retrieval_rerank_candidates: int = 10

    approval_required_for_refunds: bool = True
    max_refund_without_approval: float = 0
    tool_timeout_seconds: float = 30

    rate_limit_per_minute: int = 120
    sample_data_dir: str = "sample_data"

    # Customer emails. "mock" only records calls (CLAUDE.md non-goal: no real emails in tests),
    # "file" writes each email as an .eml file under email_outbox_dir (the demo's local mail
    # capture), "smtp" sends real mail through an SMTP server.
    email_backend: Literal["mock", "file", "smtp"] = "mock"
    email_from: str = "CloudDesk Support <support@clouddesk.demo>"
    email_outbox_dir: str = "./data/outbox"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = Field(default=SecretStr(""), repr=False)
    smtp_use_tls: bool = True

    langchain_tracing_v2: bool = False
    langchain_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    langchain_project: str = "clouddesk-support"

    @field_validator("llm_provider", "embedding_provider", "vector_store", "environment", mode="before")
    @classmethod
    def _normalize_token(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_serializer(*_SECRET_FIELDS)
    def _serialize_secret(self, value: SecretStr) -> str:
        if value.get_secret_value():
            return "**********"
        return ""

    @field_serializer("database_url", "redis_url")
    def _serialize_url(self, value: str) -> str:
        return _redact_url(value)

    @property
    def effective_jwt_secret(self) -> str:
        """Supabase JWT secret when set, otherwise ``JWT_SECRET``."""
        supabase = self.supabase_jwt_secret.get_secret_value()
        if supabase:
            return supabase
        return self.jwt_secret.get_secret_value()

    def embedding_endpoint(self) -> str:
        """Where the embeddings are requested: EMBEDDING_BASE_URL, else OPENAI_BASE_URL."""
        return self.embedding_base_url or self.openai_base_url

    def embedding_key(self) -> str:
        """The embeddings key: EMBEDDING_API_KEY, else LLM_API_KEY."""
        return self.embedding_api_key.get_secret_value() or self.llm_api_key.get_secret_value()

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def uses_fake_redis(self) -> bool:
        """Fakeredis when ``USE_FAKE_REDIS`` is set or ``REDIS_URL`` is empty."""
        return self.use_fake_redis or self.redis_url.strip() == ""


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process settings. Cached until restart; tests call ``cache_clear()``."""
    return Settings()
