"""Application settings loaded from environment variables and `.env`."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central strongly-typed configuration for AnFlow backend."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Environment & logging
    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"

    # PostgreSQL connection strings (admin for migrations, app & readonly enforce RLS)
    database_admin_url: str = (
        "postgresql+asyncpg://anflow:anflow_dev_password@localhost:5433/anflow"
    )
    database_app_url: str = "postgresql+asyncpg://anflow_app:anflow_app_dev@localhost:5433/anflow"
    database_readonly_url: str = (
        "postgresql+asyncpg://readonly_agent:readonly_agent_dev@localhost:5433/anflow"
    )

    # Inbound email webhook security
    webhook_hmac_secret: str = "dev-change-me-hmac-secret-32chars-min"
    webhook_max_skew_seconds: int = Field(default=300, ge=10, le=3600)
    ingest_email_domain: str = "ingest.anflow.app"
    gmail_verify_ttl_hours: int = Field(default=24, ge=1, le=168)

    # LLM Gateway (LiteLLM)
    llm_mode: Literal["mock", "live"] = "mock"
    llm_tier1_model: str = "gemini/gemini-2.5-flash"
    llm_tier2_model: str = "gemini/gemini-2.5-pro"
    llm_fallback_tier1_model: str = "openai/gpt-4o-mini"
    llm_fallback_tier2_model: str = "openai/gpt-4o"
    llm_embedding_model: str = "gemini/gemini-embedding-001"
    llm_request_timeout_seconds: int = Field(default=45, ge=5, le=300)
    llm_max_retries: int = Field(default=2, ge=0, le=5)

    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    ollama_api_base: str | None = None

    # Pillar 1 declarative template lifecycle
    template_shadow_required_passes: int = Field(default=2, ge=1, le=10)

    # Observability (Langfuse — gracefully no-ops when unset)
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear settings cache (useful in tests when env vars change)."""
    get_settings.cache_clear()
