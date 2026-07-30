"""
config/settings.py
==================
Centralised application settings loaded from environment variables via
Pydantic-Settings v2.  All settings are validated at startup; missing required
values raise an explicit error rather than silently defaulting.

Usage
-----
    from config.settings import get_settings

    settings = get_settings()          # cached singleton
    print(settings.app_name)
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import (
    AnyHttpUrl,
    EmailStr,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

# ── Application Environment ────────────────────────────────────────────────────

AppEnvironment = Literal["development", "staging", "production", "testing"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
LogFormat = Literal["json", "console"]
LLMProvider = Literal["groq", "anthropic", "google"]
StorageBackend = Literal["local", "s3", "gcs"]

_DEVELOPMENT_SECRET_KEY = "development-only-secret-key-change-before-production"
_DEVELOPMENT_DATABASE_PASSWORD = "career_agent_secret"


# ── Settings Model ─────────────────────────────────────────────────────────────

class Settings(BaseSettings):
    """
    Full application settings bound to environment variables.

    All fields map 1-to-1 to environment variables defined in .env.example.
    Pydantic-Settings automatically reads from the process environment and any
    .env file present in the working directory.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",               # silently drop unknown env vars
        validate_default=True,
    )

    # ── Core Application ──────────────────────────────────────────────────────

    app_env: AppEnvironment = Field(
        default="development",
        description="Runtime environment",
    )
    app_name: str = Field(
        default="AI Career Agent MVP",
        description="Human-readable application name",
    )
    app_version: str = Field(
        default="0.1.0",
        description="Semantic version string",
    )
    app_host: str = Field(default="0.0.0.0")
    app_port: int = Field(default=8000, ge=1, le=65535)
    app_workers: int = Field(default=1, ge=1, le=64)
    app_reload: bool = Field(default=True)
    app_debug: bool = Field(default=False)
    secret_key: SecretStr = Field(
        default=SecretStr(_DEVELOPMENT_SECRET_KEY),
        description="HMAC secret key — must be at least 32 chars in production",
    )

    # ── CORS ──────────────────────────────────────────────────────────────────

    allowed_origins: list[str] = Field(
        default=["http://localhost:3000", "http://localhost:8000"],
    )
    allowed_methods: list[str] = Field(
        default=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    allowed_headers: list[str] = Field(default=["*"])

    # ── Database (PostgreSQL) ─────────────────────────────────────────────────

    postgres_host: str = Field(default="localhost")
    postgres_port: int = Field(default=5432)
    postgres_db: str = Field(default="career_agent")
    postgres_user: str = Field(default="career_agent_user")
    postgres_password: SecretStr = Field(default=SecretStr("career_agent_secret"))
    database_url: str = Field(
        default="postgresql+asyncpg://career_agent_user:career_agent_secret@localhost:5432/career_agent",
    )
    database_pool_size: int = Field(default=10, ge=1, le=100)
    database_max_overflow: int = Field(default=20, ge=0, le=100)
    database_pool_timeout: int = Field(default=30, ge=5)
    database_pool_recycle: int = Field(default=3600, ge=60)
    database_echo: bool = Field(default=False)

    # ── Redis ─────────────────────────────────────────────────────────────────

    redis_host: str = Field(default="localhost")
    redis_port: int = Field(default=6379)
    redis_db: int = Field(default=0, ge=0, le=15)
    redis_password: SecretStr | None = Field(default=None)
    redis_url: str = Field(
        default="redis://localhost:6379/0",
    )
    redis_max_connections: int = Field(default=20, ge=1)
    cache_ttl_seconds: int = Field(default=3600, ge=60)

    # ── Celery ────────────────────────────────────────────────────────────────

    celery_broker_url: str = Field(default="redis://localhost:6379/1")
    celery_result_backend: str = Field(default="redis://localhost:6379/2")
    celery_task_serializer: str = Field(default="json")
    celery_result_serializer: str = Field(default="json")
    celery_timezone: str = Field(default="UTC")

    # ── Groq (OpenAI-compatible API) ─────────────────────────────────────────

    groq_api_key: SecretStr | None = Field(default=None)
    groq_model: str = Field(default="llama-3.3-70b-versatile")
    groq_base_url: str = Field(default="https://api.groq.com/openai/v1")
    groq_max_tokens: int = Field(default=4096, ge=1)
    groq_temperature: float = Field(default=0.3, gt=0.0, le=2.0)
    groq_request_timeout: int = Field(default=60, ge=5)

    # ── Anthropic ─────────────────────────────────────────────────────────────

    anthropic_api_key: SecretStr | None = Field(default=None)
    anthropic_model: str = Field(default="claude-3-5-sonnet-20241022")
    anthropic_max_tokens: int = Field(default=8192, ge=1)
    anthropic_temperature: float = Field(default=0.3, ge=0.0, le=1.0)

    # ── Google AI ─────────────────────────────────────────────────────────────

    google_ai_api_key: SecretStr | None = Field(default=None)
    google_ai_model: str = Field(default="gemini-1.5-pro")

    # ── Primary LLM Provider ──────────────────────────────────────────────────

    primary_llm_provider: LLMProvider = Field(default="groq")

    # ── JWT Authentication ────────────────────────────────────────────────────

    jwt_algorithm: str = Field(default="HS256")
    jwt_access_token_expire_minutes: int = Field(default=30, ge=1)
    jwt_refresh_token_expire_days: int = Field(default=7, ge=1)

    # ── Email (SMTP) ──────────────────────────────────────────────────────────

    smtp_host: str = Field(default="smtp.gmail.com")
    smtp_port: int = Field(default=587)
    smtp_username: EmailStr | None = Field(default=None)  # type: ignore[assignment]
    smtp_password: SecretStr | None = Field(default=None)
    smtp_from_email: EmailStr = Field(default="noreply@careeragent.ai")  # type: ignore[assignment]
    smtp_from_name: str = Field(default="AI Career Agent")
    smtp_tls: bool = Field(default=True)

    # ── File Storage ──────────────────────────────────────────────────────────

    storage_backend: StorageBackend = Field(default="local")
    local_storage_path: str = Field(default="./storage")
    aws_access_key_id: str | None = Field(default=None)
    aws_secret_access_key: SecretStr | None = Field(default=None)
    aws_region: str = Field(default="us-east-1")
    aws_s3_bucket: str | None = Field(default=None)
    gcs_bucket: str | None = Field(default=None)
    gcs_credentials_path: str | None = Field(default=None)

    # ── Logging ───────────────────────────────────────────────────────────────

    log_level: LogLevel = Field(default="INFO")
    log_format: LogFormat = Field(default="json")
    log_file_path: str = Field(default="./logs/app.log")
    log_max_bytes: int = Field(default=10_485_760)  # 10 MB
    log_backup_count: int = Field(default=5)
    log_enable_access_log: bool = Field(default=True)

    # ── Rate Limiting ─────────────────────────────────────────────────────────

    rate_limit_enabled: bool = Field(default=True)
    rate_limit_requests_per_minute: int = Field(default=60, ge=1)
    rate_limit_burst: int = Field(default=10, ge=1)

    # ── Job Scraping ──────────────────────────────────────────────────────────

    scraper_headless: bool = Field(default=True)
    scraper_timeout: int = Field(default=30, ge=5)
    scraper_max_concurrent: int = Field(default=3, ge=1)
    scraper_retry_attempts: int = Field(default=3, ge=1)
    scraper_retry_delay: int = Field(default=5, ge=1)

    # ── Job Providers ─────────────────────────────────────────────────────────

    linkedin_client_id: str | None = Field(default=None)
    linkedin_client_secret: SecretStr | None = Field(default=None)
    indeed_api_key: SecretStr | None = Field(default=None)
    glassdoor_api_key: SecretStr | None = Field(default=None)
    greenhouse_api_key: SecretStr | None = Field(default=None)
    lever_api_key: SecretStr | None = Field(default=None)
    workday_api_key: SecretStr | None = Field(default=None)

    # ── MVP Runtime Integration ───────────────────────────────────────────────

    scheduler_enabled: bool = Field(default=True)
    scheduler_interval_seconds: int = Field(default=900, ge=30)
    scheduler_query: str = Field(default="software engineer")
    scheduler_location: str | None = Field(default=None)
    scheduler_max_jobs: int = Field(default=20, ge=1, le=100)
    scheduler_providers: list[str] = Field(default=["remoteok", "wellfound"])
    base_resume_path: str | None = Field(default=None)
    candidate_profile_path: str | None = Field(default=None)
    job_match_threshold: float = Field(default=60.0, ge=0.0, le=100.0)
    job_match_max_ai_jobs: int = Field(default=5, ge=1, le=50)
    job_match_preferred_roles: list[str] = Field(default_factory=lambda: [
        "angular developer",
        "frontend developer",
        "front end developer",
        "full stack developer",
        "fullstack developer",
        "python developer",
        "ai engineer",
        "genai engineer",
        "software engineer",
    ])
    job_match_preferred_locations: list[str] = Field(
        default_factory=lambda: ["remote", "india"]
    )
    job_match_experience_tolerance_years: float = Field(default=0.5, ge=0.0, le=5.0)
    job_match_role_weight: float = Field(default=0.45, ge=0.0, le=1.0)
    job_match_skill_weight: float = Field(default=0.30, ge=0.0, le=1.0)
    job_match_experience_weight: float = Field(default=0.15, ge=0.0, le=1.0)
    job_match_location_weight: float = Field(default=0.10, ge=0.0, le=1.0)
    job_match_role_mismatch_penalty: float = Field(default=2.0, ge=1.0, le=10.0)
    job_search_terms: list[str] = Field(
        default_factory=lambda: ["LangChain", "LangGraph", "FastAPI"]
    )
    telegram_bot_token: SecretStr | None = Field(default=None)
    telegram_chat_id: str | None = Field(default=None)
    telegram_allowed_user_ids: list[int] = Field(default_factory=list)
    telegram_polling_enabled: bool = Field(default=True)
    telegram_approval_timeout_seconds: int = Field(default=1800, ge=30)

    # ── Monitoring ────────────────────────────────────────────────────────────

    sentry_dsn: AnyHttpUrl | None = Field(default=None)  # type: ignore[assignment]
    prometheus_enabled: bool = Field(default=True)
    prometheus_port: int = Field(default=9090)
    otel_exporter_otlp_endpoint: str | None = Field(default=None)

    # ── Feature Flags ─────────────────────────────────────────────────────────

    feature_auto_apply: bool = Field(default=False)
    feature_email_notifications: bool = Field(default=True)
    feature_slack_notifications: bool = Field(default=False)
    feature_resume_tailoring: bool = Field(default=True)
    feature_cover_letter_generation: bool = Field(default=True)
    feature_interview_prep: bool = Field(default=False)

    # ── Slack Integration ─────────────────────────────────────────────────────

    slack_bot_token: SecretStr | None = Field(default=None)
    slack_signing_secret: SecretStr | None = Field(default=None)
    slack_channel_id: str | None = Field(default=None)

    # ── Computed Properties ───────────────────────────────────────────────────

    @property
    def is_development(self) -> bool:
        """Return True when running in development mode."""
        return self.app_env == "development"

    @property
    def is_production(self) -> bool:
        """Return True when running in production mode."""
        return self.app_env == "production"

    @property
    def is_testing(self) -> bool:
        """Return True when running in test mode."""
        return self.app_env == "testing"

    @property
    def database_url_sync(self) -> str:
        """Return the synchronous (non-async) version of the database URL."""
        return self.database_url.replace(
            "postgresql+asyncpg://", "postgresql+psycopg2://"
        )

    @property
    def active_llm_provider_key(self) -> SecretStr | None:
        """Return the API key for the configured primary LLM provider."""
        mapping: dict[str, SecretStr | None] = {
            "groq": self.groq_api_key,
            "anthropic": self.anthropic_api_key,
            "google": self.google_ai_api_key,
        }
        return mapping.get(self.primary_llm_provider)

    # ── Validators ────────────────────────────────────────────────────────────

    @field_validator("secret_key", mode="before")
    @classmethod
    def validate_secret_key(cls, v: str | SecretStr) -> SecretStr:
        """Ensure the secret key is at least 32 characters long."""
        raw = v.get_secret_value() if isinstance(v, SecretStr) else str(v)
        if len(raw) < 32:
            raise ValueError(
                "SECRET_KEY must be at least 32 characters long. "
                "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )
        return SecretStr(raw)

    @model_validator(mode="after")
    def validate_llm_provider_key(self) -> Settings:
        """Warn (but do not error) when the primary LLM provider has no API key set."""
        key = self.active_llm_provider_key
        if key is None and self.app_env != "testing":
            import warnings
            warnings.warn(
                f"PRIMARY_LLM_PROVIDER is '{self.primary_llm_provider}' but the "
                f"corresponding API key is not set. LLM features will be unavailable.",
                stacklevel=2,
            )
        return self

    @model_validator(mode="after")
    def validate_production_constraints(self) -> Settings:
        """Enforce stricter rules in production."""
        if self.is_production:
            if self.app_debug:
                raise ValueError("APP_DEBUG must be false in production.")
            if self.app_reload:
                raise ValueError("APP_RELOAD must be false in production.")
            if self.database_echo:
                raise ValueError("DATABASE_ECHO must be false in production.")
            if self.secret_key.get_secret_value() == _DEVELOPMENT_SECRET_KEY:
                raise ValueError("SECRET_KEY must be explicitly configured in production.")
            if (
                self.postgres_password.get_secret_value()
                == _DEVELOPMENT_DATABASE_PASSWORD
                or _DEVELOPMENT_DATABASE_PASSWORD in self.database_url
            ):
                raise ValueError(
                    "Production database credentials must not use development defaults."
                )
            if self.active_llm_provider_key is None:
                raise ValueError(
                    f"{self.primary_llm_provider.upper()} API key is required in production."
                )
        return self


# ── Singleton Factory ──────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    Return the cached application settings singleton.

    The settings object is constructed once on first call and then reused
    for the lifetime of the process.  This is safe because Pydantic-Settings
    reads from the environment at construction time.

    Returns
    -------
    Settings
        The validated, fully-populated application settings instance.
    """
    return Settings()
