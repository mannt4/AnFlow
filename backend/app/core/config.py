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
    cors_allow_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    cors_allow_origin_regex: str | None = None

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
    llm_onboarding_extractor_model: str | None = None
    llm_onboarding_planner_model: str | None = None
    llm_request_timeout_seconds: int = Field(default=45, ge=5, le=300)
    llm_max_retries: int = Field(default=2, ge=0, le=5)

    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    ollama_api_base: str | None = None

    # Pillar 1 declarative template lifecycle
    template_shadow_required_passes: int = Field(default=2, ge=1, le=10)

    # Pillar 2 & 3 Intelligence / HITL thresholds
    hitl_confidence_threshold: float = Field(default=0.80, ge=0.0, le=1.0)
    fx_transfer_tolerance_pct: float = Field(default=0.05, ge=0.001, le=0.25)
    resolution_mode: Literal["hybrid", "llm_first"] = "hybrid"

    # Multi-Currency FX Provider
    fx_provider_url: str = "https://open.er-api.com/v6/latest"
    fx_allow_live_fetch: bool = False

    # Pillar 4 Safe SQL & Agent guardrails
    copilot_engine: Literal["v1", "v2"] = "v2"
    copilot_v2_max_steps: int = Field(default=5, ge=2, le=10)
    safe_sql_statement_timeout_ms: int = Field(default=3000, ge=100, le=30000)
    safe_sql_max_limit: int = Field(default=100, ge=1, le=100)
    safe_sql_max_repair_attempts: int = Field(default=2, ge=0, le=5)

    # Proactive Background Worker
    enable_background_worker: bool = False
    worker_poll_interval_seconds: int = Field(default=15, ge=1, le=3600)

    # Auth & JWT / Google OAuth
    jwt_secret_key: str = "dev-change-me-jwt-secret-key-32bytes-min"
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = Field(default=60 * 24 * 7, ge=5, le=60 * 24 * 30)
    google_oauth_client_id: str | None = None
    allow_dev_header_auth: bool = True

    # Guest onboarding & AI profiler abuse guards (bypassed in APP_ENV=test unless overridden)
    guest_rate_limit_per_hour: int = Field(default=10, ge=1, le=1000)
    onboarding_analyze_rate_limit_per_guest: int = Field(default=5, ge=1, le=100)
    rate_limit_enabled: bool | None = None

    # Observability (Langfuse — gracefully no-ops when unset)
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    @property
    def effective_rate_limit_enabled(self) -> bool:
        if self.rate_limit_enabled is not None:
            return self.rate_limit_enabled
        return self.app_env != "test"

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allow_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear settings cache (useful in tests when env vars change)."""
    get_settings.cache_clear()
