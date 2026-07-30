from typing import Any

from pydantic import SecretStr, ValidationError
import pytest

from app.resume.ai_client import ResumeAIClient
from config.settings import Settings
from notification.base_provider import (
    ApprovalRequest,
    ApprovalResult,
    BaseNotificationProvider,
    NotificationMessage,
    NotificationResult,
)
from notification.provider_factory import NotificationFactory


def test_production_rejects_development_secrets() -> None:
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            app_reload=False,
            app_debug=False,
            database_echo=False,
            _env_file=None,
        )


def test_production_accepts_explicit_secrets() -> None:
    settings = Settings(
        app_env="production",
        app_reload=False,
        app_debug=False,
        database_echo=False,
        secret_key=SecretStr("s" * 48),
        postgres_password=SecretStr("production-db-password"),
        database_url=(
            "postgresql+asyncpg://career_agent_user:"
            "production-db-password@postgres:5432/career_agent"
        ),
        groq_api_key=SecretStr("test-groq-key"),
        _env_file=None,
    )
    assert settings.is_production


def test_groq_is_the_default_llm_provider() -> None:
    settings = Settings(groq_api_key=SecretStr("test-groq-key"), _env_file=None)

    assert settings.primary_llm_provider == "groq"
    assert settings.groq_model == "llama-3.3-70b-versatile"
    assert settings.active_llm_provider_key is settings.groq_api_key


def test_resume_client_targets_groq_compatible_endpoint() -> None:
    client = ResumeAIClient(api_key="test-groq-key").client

    assert str(client.base_url).rstrip("/") == "https://api.groq.com/openai/v1"


def test_groq_retry_after_message_is_parsed() -> None:
    assert ResumeAIClient._extract_retry_after(
        Exception("Please try again in 1h9m49.536s.")
    ) == 4190
    assert ResumeAIClient._extract_retry_after(
        Exception("Please try again in 520ms.")
    ) == 1


class FakeNotificationProvider(BaseNotificationProvider):
    @property
    def provider_name(self) -> str:
        return "fake"

    @property
    def is_ready(self) -> bool:
        return True

    async def initialize(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    async def send(self, message: NotificationMessage) -> NotificationResult:
        raise NotImplementedError

    async def send_approval_request(
        self,
        request: ApprovalRequest,
    ) -> NotificationResult:
        raise NotImplementedError

    async def wait_for_approval(
        self,
        request_id: str,
        *,
        timeout_seconds: float,
    ) -> ApprovalResult:
        raise NotImplementedError


@pytest.mark.asyncio
async def test_notification_factory_injects_provider_config() -> None:
    config: dict[str, Any] = {"token": "redacted"}
    factory = NotificationFactory()
    factory.register_class("fake", FakeNotificationProvider)
    factory.set_config("fake", config)

    provider = await factory.get("fake")

    assert provider._config == config
    await factory.shutdown()
