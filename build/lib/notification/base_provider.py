"""
notification/base_provider.py
==============================
Abstract notification provider interface and all shared message models.

Design Principles
-----------------
- Business logic NEVER imports from telegram.*  — it imports from here only.
- Adding WhatsApp, Slack, Teams, Discord, or Email later requires zero changes
  to existing code — only a new class that implements BaseNotificationProvider.
- Every message type is a typed Pydantic v2 model.
- NotificationResult is the uniform return type for every send operation.

Message Types Supported
-----------------------
  NEW_JOB_FOUND          — a new job matching the candidate's profile
  RESUME_OPTIMIZED       — resume was successfully optimized for a job
  ATS_SCORE              — ATS compatibility analysis result
  MATCH_SCORE            — AI match score for a job
  MISSING_SKILLS         — skills gap analysis
  COVER_LETTER_READY     — cover letter generated
  APPROVAL_REQUEST       — human approval needed before applying
  APPLICATION_SUBMITTED  — application was sent
  APPLICATION_FAILED     — application submission failed
  APPLICATION_SUCCESSFUL — application confirmed / acknowledged by employer
  REMINDER               — reminder for pending approval
  DAILY_SUMMARY          — end-of-day aggregated summary
  WEEKLY_SUMMARY         — end-of-week aggregated summary
  SYSTEM_ERROR           — internal error notification
"""

from __future__ import annotations

import abc
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from utils.logger import get_logger

_logger = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Enumerations
# ─────────────────────────────────────────────────────────────────────────────

class MessageType(str, Enum):
    NEW_JOB_FOUND          = "new_job_found"
    RESUME_OPTIMIZED       = "resume_optimized"
    ATS_SCORE              = "ats_score"
    MATCH_SCORE            = "match_score"
    MISSING_SKILLS         = "missing_skills"
    COVER_LETTER_READY     = "cover_letter_ready"
    APPROVAL_REQUEST       = "approval_request"
    APPLICATION_SUBMITTED  = "application_submitted"
    APPLICATION_FAILED     = "application_failed"
    APPLICATION_SUCCESSFUL = "application_successful"
    REMINDER               = "reminder"
    DAILY_SUMMARY          = "daily_summary"
    WEEKLY_SUMMARY         = "weekly_summary"
    SYSTEM_ERROR           = "system_error"


class NotificationStatus(str, Enum):
    SENT        = "sent"
    DELIVERED   = "delivered"
    FAILED      = "failed"
    PENDING     = "pending"
    RATE_LIMITED = "rate_limited"


class ApprovalDecision(str, Enum):
    APPROVED  = "approved"
    REJECTED  = "rejected"
    PENDING   = "pending"
    TIMED_OUT = "timed_out"


# ─────────────────────────────────────────────────────────────────────────────
# Shared payload models
# ─────────────────────────────────────────────────────────────────────────────

class JobPayload(BaseModel):
    """All fields about a single job — used in every job-related message."""

    model_config = {"extra": "allow"}

    job_id: str
    title: str
    company: str
    location: str | None = None
    provider: str | None = None
    employment_type: str | None = None
    work_mode: str | None = None       # remote | hybrid | on_site | unknown
    posted_at: str | None = None
    salary_text: str | None = None
    apply_url: str | None = None
    source_url: str | None = None
    match_score: float | None = None   # 0–100
    missing_skills: list[str] = Field(default_factory=list)
    resume_updated: bool = False
    cover_letter_ready: bool = False
    ai_recommendation: str | None = None
    ats_score: float | None = None


class SummaryPayload(BaseModel):
    """Payload for daily / weekly summary messages."""

    period: str                              # "daily" | "weekly"
    date_range: str                          # "Mon 27 Jul" or "21–27 Jul"
    jobs_discovered: int = 0
    jobs_matched: int = 0
    applications_submitted: int = 0
    applications_approved: int = 0
    applications_rejected: int = 0
    applications_pending: int = 0
    top_matches: list[JobPayload] = Field(default_factory=list)
    errors_count: int = 0
    extra: dict[str, Any] = Field(default_factory=dict)


class ErrorPayload(BaseModel):
    """Payload for system error notifications."""

    error_code: str
    message: str
    node: str | None = None              # LangGraph node where error occurred
    run_id: str | None = None
    traceback: str | None = None
    severity: str = "error"              # "warning" | "error" | "critical"
    timestamp: str = Field(default_factory=lambda: datetime.utcnow().isoformat())


class ReminderPayload(BaseModel):
    """Payload for reminder notifications."""

    job: JobPayload
    reminder_number: int = 1             # 1st, 2nd, … reminder
    max_reminders: int = 3
    timeout_minutes: int = 30
    original_sent_at: str | None = None


# ─────────────────────────────────────────────────────────────────────────────
# Notification message (provider-agnostic envelope)
# ─────────────────────────────────────────────────────────────────────────────

class NotificationMessage(BaseModel):
    """
    Provider-agnostic notification message passed to any provider's send().

    Providers translate this into their own native format (Telegram message,
    Slack block, email HTML, etc.).
    """

    model_config = {"arbitrary_types_allowed": True}

    message_type: MessageType
    recipient_id: str                    # platform-specific user/channel ID
    run_id: str | None = None
    job_payload: JobPayload | None = None
    summary_payload: SummaryPayload | None = None
    error_payload: ErrorPayload | None = None
    reminder_payload: ReminderPayload | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=lambda: datetime.utcnow().isoformat())

    # Optional overrides for providers that support rich text
    title_override: str | None = None
    body_override: str | None = None


# ─────────────────────────────────────────────────────────────────────────────
# Notification result
# ─────────────────────────────────────────────────────────────────────────────

class NotificationResult(BaseModel):
    """
    Uniform return type for every send/notify operation.

    Callers check ``success`` first, then read ``provider_message_id`` to
    correlate with the sent message for future edits or reminders.
    """

    model_config = {"extra": "forbid"}

    success: bool
    provider: str
    message_type: MessageType
    recipient_id: str
    status: NotificationStatus
    provider_message_id: str | None = None    # e.g. Telegram message_id
    provider_chat_id: str | None = None
    error: str | None = None
    retryable: bool = False
    sent_at: str = Field(default_factory=lambda: datetime.utcnow().isoformat())
    extra: dict[str, Any] = Field(default_factory=dict)


# ─────────────────────────────────────────────────────────────────────────────
# Approval request / result models
# ─────────────────────────────────────────────────────────────────────────────

class ApprovalRequest(BaseModel):
    """Represents a pending approval request sent via a notification provider."""

    model_config = {"extra": "forbid"}

    request_id: str                          # UUID linking to the LangGraph run
    run_id: str
    job: JobPayload
    recipient_id: str
    provider: str
    notification_result: NotificationResult | None = None
    created_at: str = Field(default_factory=lambda: datetime.utcnow().isoformat())
    expires_at: str | None = None
    reminders_sent: int = 0
    decision: ApprovalDecision = ApprovalDecision.PENDING
    decided_at: str | None = None
    decision_notes: str | None = None


class ApprovalResult(BaseModel):
    """The final outcome of an approval request."""

    model_config = {"extra": "forbid"}

    request_id: str
    run_id: str
    job_id: str
    decision: ApprovalDecision
    decided_at: str = Field(default_factory=lambda: datetime.utcnow().isoformat())
    decided_by: str | None = None            # user_id / "auto_approved" / "timed_out"
    notes: str | None = None


# ─────────────────────────────────────────────────────────────────────────────
# Abstract BaseNotificationProvider
# ─────────────────────────────────────────────────────────────────────────────

class BaseNotificationProvider(abc.ABC):
    """
    Abstract interface that every notification provider must implement.

    Concrete providers:  TelegramNotificationProvider, SlackNotificationProvider,
                         EmailNotificationProvider, DiscordNotificationProvider …

    Business logic ONLY depends on this class — never on a concrete provider.

    Lifecycle
    ---------
        provider = TelegramNotificationProvider(config)
        await provider.initialize()
        result = await provider.send(message)
        await provider.shutdown()

        # Or as async context manager:
        async with TelegramNotificationProvider(config) as provider:
            result = await provider.send(message)
    """

    def __init__(self, config: Any) -> None:
        """Store configuration supplied by the notification factory."""
        self._config = config

    # ── Required properties ───────────────────────────────────────────────────

    @property
    @abc.abstractmethod
    def provider_name(self) -> str:
        """Unique lowercase slug: 'telegram', 'slack', 'email', …"""

    @property
    @abc.abstractmethod
    def is_ready(self) -> bool:
        """True when the provider has been initialised and is ready to send."""

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    @abc.abstractmethod
    async def initialize(self) -> None:
        """Perform async setup (connect to API, validate token, etc.)."""

    @abc.abstractmethod
    async def shutdown(self) -> None:
        """Release all resources (close connections, stop polling, etc.)."""

    async def __aenter__(self) -> BaseNotificationProvider:
        await self.initialize()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.shutdown()

    # ── Core send method ──────────────────────────────────────────────────────

    @abc.abstractmethod
    async def send(self, message: NotificationMessage) -> NotificationResult:
        """
        Send a notification message.

        Must never raise — failures are captured in NotificationResult.
        """

    # ── Approval flow ─────────────────────────────────────────────────────────

    @abc.abstractmethod
    async def send_approval_request(
        self,
        request: ApprovalRequest,
    ) -> NotificationResult:
        """
        Send an approval request and register it for response handling.

        The provider stores the mapping {provider_message_id → request_id}
        so that when the user responds (button press / text reply), the
        correct ApprovalRequest is resolved.
        """

    @abc.abstractmethod
    async def wait_for_approval(
        self,
        request_id: str,
        *,
        timeout_seconds: float = 1800.0,
    ) -> ApprovalResult:
        """
        Block (async) until an approval decision is received or timeout fires.

        When the user approves or rejects, the provider resolves the internal
        asyncio.Event for this request_id, ending the wait.
        """

    # ── Convenience wrappers ──────────────────────────────────────────────────

    async def send_new_job(
        self,
        recipient_id: str,
        job: JobPayload,
        *,
        run_id: str | None = None,
    ) -> NotificationResult:
        """Send a NEW_JOB_FOUND notification."""
        return await self.send(NotificationMessage(
            message_type=MessageType.NEW_JOB_FOUND,
            recipient_id=recipient_id,
            job_payload=job,
            run_id=run_id,
        ))

    async def send_match_score(
        self,
        recipient_id: str,
        job: JobPayload,
        *,
        run_id: str | None = None,
    ) -> NotificationResult:
        """Send a MATCH_SCORE notification."""
        return await self.send(NotificationMessage(
            message_type=MessageType.MATCH_SCORE,
            recipient_id=recipient_id,
            job_payload=job,
            run_id=run_id,
        ))

    async def send_error(
        self,
        recipient_id: str,
        error: ErrorPayload,
        *,
        run_id: str | None = None,
    ) -> NotificationResult:
        """Send a SYSTEM_ERROR notification."""
        return await self.send(NotificationMessage(
            message_type=MessageType.SYSTEM_ERROR,
            recipient_id=recipient_id,
            error_payload=error,
            run_id=run_id,
        ))

    async def send_daily_summary(
        self,
        recipient_id: str,
        summary: SummaryPayload,
    ) -> NotificationResult:
        """Send a DAILY_SUMMARY notification."""
        return await self.send(NotificationMessage(
            message_type=MessageType.DAILY_SUMMARY,
            recipient_id=recipient_id,
            summary_payload=summary,
        ))

    async def send_reminder(
        self,
        recipient_id: str,
        reminder: ReminderPayload,
        *,
        run_id: str | None = None,
    ) -> NotificationResult:
        """Send a REMINDER notification."""
        return await self.send(NotificationMessage(
            message_type=MessageType.REMINDER,
            recipient_id=recipient_id,
            reminder_payload=reminder,
            run_id=run_id,
        ))

    # ── Health check ──────────────────────────────────────────────────────────

    async def health_check(self) -> dict[str, Any]:
        """
        Return provider health status.

        Default implementation returns a static ok/error based on is_ready.
        Providers should override to perform a real connectivity check.
        """
        return {
            "provider": self.provider_name,
            "status": "ok" if self.is_ready else "not_initialized",
        }

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"provider={self.provider_name!r}, "
            f"ready={self.is_ready})"
        )
