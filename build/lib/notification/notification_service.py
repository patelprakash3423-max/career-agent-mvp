"""
notification/notification_service.py
======================================
NotificationService — the single entry point for all notification logic.

This service:
- Abstracts provider selection from callers.
- Routes messages to the correct provider.
- Handles multi-provider fan-out (send to all, or primary only).
- Manages the approval flow end-to-end.
- Logs every outbound/inbound event with structlog.
- Records all activity via an optional repository.

Business logic imports ONLY this service — never a concrete provider.

Usage
-----
    from notification.notification_service import NotificationService

    service = NotificationService(factory=notification_factory)

    # Send a new job notification via the primary provider
    result = await service.notify_new_job(recipient_id="123456", job=job_payload)

    # Full approval flow (blocks until decision or timeout)
    approval = await service.request_approval(run_id=run_id, job=job_payload)
    if approval.decision == ApprovalDecision.APPROVED:
        ...  # continue LangGraph workflow
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
import uuid

from notification.base_provider import (
    ApprovalDecision,
    ApprovalRequest,
    ApprovalResult,
    ErrorPayload,
    JobPayload,
    MessageType,
    NotificationMessage,
    NotificationResult,
    NotificationStatus,
    SummaryPayload,
)
from notification.provider_factory import NotificationFactory, notification_factory
from utils.logger import get_logger

_logger = get_logger(__name__)


class NotificationService:
    """
    High-level notification orchestration service.

    Parameters
    ----------
    factory:
        The NotificationFactory to source providers from.
        Defaults to the module-level singleton.
    primary_provider:
        Slug of the default provider to use when no explicit slug is passed.
        Defaults to ``"telegram"``.
    fallback_provider:
        Slug of a secondary provider to use if the primary fails.
        Pass ``None`` to disable fallback.
    default_recipient_id:
        Default recipient identifier used when no recipient is specified.
        Typically the configured Telegram user ID.
    approval_timeout_seconds:
        How long to wait for an approval decision before timing out.
    max_reminder_attempts:
        Maximum reminder messages sent before declaring TIMED_OUT.
    reminder_interval_seconds:
        Seconds between reminder messages.
    """

    def __init__(
        self,
        factory: NotificationFactory | None = None,
        *,
        primary_provider: str = "telegram",
        fallback_provider: str | None = None,
        default_recipient_id: str | None = None,
        approval_timeout_seconds: float = 1800.0,
        max_reminder_attempts: int = 3,
        reminder_interval_seconds: float = 600.0,
    ) -> None:
        self._factory = factory or notification_factory
        self._primary = primary_provider
        self._fallback = fallback_provider
        self._default_recipient = default_recipient_id
        self._approval_timeout = approval_timeout_seconds
        self._max_reminders = max_reminder_attempts
        self._reminder_interval = reminder_interval_seconds

    # ─────────────────────────────────────────────────────────────────────────
    # Low-level send
    # ─────────────────────────────────────────────────────────────────────────

    async def send(
        self,
        message: NotificationMessage,
        *,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """
        Send a notification through the specified (or primary) provider.

        Falls back to ``fallback_provider`` when the primary fails and a
        fallback is configured.

        Parameters
        ----------
        message:
            Provider-agnostic NotificationMessage to send.
        provider_slug:
            Override the provider. Defaults to ``primary_provider``.

        Returns
        -------
        NotificationResult
            Always returned — never raises.
        """
        slug = provider_slug or self._primary
        try:
            provider = await self._factory.get(slug)
            result = await provider.send(message)
            self._log_send(result, message)
            return result
        except Exception as exc:
            _logger.error(
                "notification_send_primary_failed",
                provider=slug,
                message_type=message.message_type.value,
                error=str(exc),
            )
            if self._fallback and self._fallback != slug:
                return await self._send_via_fallback(message, error=str(exc))
            return NotificationResult(
                success=False,
                provider=slug,
                message_type=message.message_type,
                recipient_id=message.recipient_id,
                status=NotificationStatus.FAILED,
                error=str(exc),
                retryable=True,
            )

    async def _send_via_fallback(
        self,
        message: NotificationMessage,
        *,
        error: str,
    ) -> NotificationResult:
        """Attempt delivery via the fallback provider."""
        slug = self._fallback
        if slug is None:
            raise RuntimeError("Fallback provider is not configured.")
        try:
            provider = await self._factory.get(slug)
            result = await provider.send(message)
            _logger.info(
                "notification_send_fallback_success",
                fallback_provider=slug,
                message_type=message.message_type.value,
            )
            return result
        except Exception as fb_exc:
            _logger.error(
                "notification_send_fallback_failed",
                fallback_provider=slug,
                error=str(fb_exc),
                original_error=error,
            )
            return NotificationResult(
                success=False,
                provider=slug,
                message_type=message.message_type,
                recipient_id=message.recipient_id,
                status=NotificationStatus.FAILED,
                error=f"Primary: {error} | Fallback: {fb_exc}",
                retryable=False,
            )

    # ─────────────────────────────────────────────────────────────────────────
    # Convenience notify methods
    # ─────────────────────────────────────────────────────────────────────────

    async def notify_new_job(
        self,
        job: JobPayload,
        *,
        recipient_id: str | None = None,
        run_id: str | None = None,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """Notify the user about a newly discovered job."""
        return await self.send(
            NotificationMessage(
                message_type=MessageType.NEW_JOB_FOUND,
                recipient_id=self._resolve_recipient(recipient_id),
                job_payload=job,
                run_id=run_id,
            ),
            provider_slug=provider_slug,
        )

    async def notify_match_score(
        self,
        job: JobPayload,
        *,
        recipient_id: str | None = None,
        run_id: str | None = None,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """Notify the user of a job match score."""
        return await self.send(
            NotificationMessage(
                message_type=MessageType.MATCH_SCORE,
                recipient_id=self._resolve_recipient(recipient_id),
                job_payload=job,
                run_id=run_id,
            ),
            provider_slug=provider_slug,
        )

    async def notify_ats_score(
        self,
        job: JobPayload,
        *,
        recipient_id: str | None = None,
        run_id: str | None = None,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """Notify the user of an ATS compatibility score."""
        return await self.send(
            NotificationMessage(
                message_type=MessageType.ATS_SCORE,
                recipient_id=self._resolve_recipient(recipient_id),
                job_payload=job,
                run_id=run_id,
            ),
            provider_slug=provider_slug,
        )

    async def notify_resume_optimized(
        self,
        job: JobPayload,
        *,
        recipient_id: str | None = None,
        run_id: str | None = None,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """Notify the user that their resume was optimized."""
        return await self.send(
            NotificationMessage(
                message_type=MessageType.RESUME_OPTIMIZED,
                recipient_id=self._resolve_recipient(recipient_id),
                job_payload=job,
                run_id=run_id,
            ),
            provider_slug=provider_slug,
        )

    async def notify_cover_letter_ready(
        self,
        job: JobPayload,
        *,
        recipient_id: str | None = None,
        run_id: str | None = None,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """Notify the user that a cover letter is ready."""
        return await self.send(
            NotificationMessage(
                message_type=MessageType.COVER_LETTER_READY,
                recipient_id=self._resolve_recipient(recipient_id),
                job_payload=job,
                run_id=run_id,
            ),
            provider_slug=provider_slug,
        )

    async def notify_application_submitted(
        self,
        job: JobPayload,
        *,
        recipient_id: str | None = None,
        run_id: str | None = None,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """Notify the user that an application was submitted."""
        return await self.send(
            NotificationMessage(
                message_type=MessageType.APPLICATION_SUBMITTED,
                recipient_id=self._resolve_recipient(recipient_id),
                job_payload=job,
                run_id=run_id,
            ),
            provider_slug=provider_slug,
        )

    async def notify_application_failed(
        self,
        job: JobPayload,
        *,
        recipient_id: str | None = None,
        run_id: str | None = None,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """Notify the user that an application failed."""
        return await self.send(
            NotificationMessage(
                message_type=MessageType.APPLICATION_FAILED,
                recipient_id=self._resolve_recipient(recipient_id),
                job_payload=job,
                run_id=run_id,
            ),
            provider_slug=provider_slug,
        )

    async def notify_application_successful(
        self,
        job: JobPayload,
        *,
        recipient_id: str | None = None,
        run_id: str | None = None,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """Notify the user that an application was successful."""
        return await self.send(
            NotificationMessage(
                message_type=MessageType.APPLICATION_SUCCESSFUL,
                recipient_id=self._resolve_recipient(recipient_id),
                job_payload=job,
                run_id=run_id,
            ),
            provider_slug=provider_slug,
        )

    async def notify_error(
        self,
        error: ErrorPayload,
        *,
        recipient_id: str | None = None,
        run_id: str | None = None,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """Send a system error notification."""
        return await self.send(
            NotificationMessage(
                message_type=MessageType.SYSTEM_ERROR,
                recipient_id=self._resolve_recipient(recipient_id),
                error_payload=error,
                run_id=run_id,
            ),
            provider_slug=provider_slug,
        )

    async def notify_daily_summary(
        self,
        summary: SummaryPayload,
        *,
        recipient_id: str | None = None,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """Send a daily summary notification."""
        return await self.send(
            NotificationMessage(
                message_type=MessageType.DAILY_SUMMARY,
                recipient_id=self._resolve_recipient(recipient_id),
                summary_payload=summary,
            ),
            provider_slug=provider_slug,
        )

    async def notify_weekly_summary(
        self,
        summary: SummaryPayload,
        *,
        recipient_id: str | None = None,
        provider_slug: str | None = None,
    ) -> NotificationResult:
        """Send a weekly summary notification."""
        return await self.send(
            NotificationMessage(
                message_type=MessageType.WEEKLY_SUMMARY,
                recipient_id=self._resolve_recipient(recipient_id),
                summary_payload=summary,
            ),
            provider_slug=provider_slug,
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Approval flow
    # ─────────────────────────────────────────────────────────────────────────

    async def request_approval(
        self,
        run_id: str,
        job: JobPayload,
        *,
        recipient_id: str | None = None,
        provider_slug: str | None = None,
        timeout_seconds: float | None = None,
    ) -> ApprovalResult:
        """
        Send an approval request and wait for the user's decision.

        This is the LangGraph Approval Node integration point.
        The calling code should await this coroutine; it will block until
        the user approves, rejects, or the timeout fires.

        Parameters
        ----------
        run_id:
            LangGraph run identifier — used to resume the graph.
        job:
            The job payload to present for approval.
        recipient_id:
            Notification recipient (defaults to default_recipient_id).
        provider_slug:
            Provider to use (defaults to primary_provider).
        timeout_seconds:
            How long to wait. Defaults to ``approval_timeout_seconds``.

        Returns
        -------
        ApprovalResult
            Contains the decision: APPROVED, REJECTED, or TIMED_OUT.
        """
        slug = provider_slug or self._primary
        timeout = timeout_seconds or self._approval_timeout
        recipient = self._resolve_recipient(recipient_id)
        request_id = str(uuid.uuid4())
        expires_at = (
            datetime.utcnow() + timedelta(seconds=timeout)
        ).isoformat()

        request = ApprovalRequest(
            request_id=request_id,
            run_id=run_id,
            job=job,
            recipient_id=recipient,
            provider=slug,
            expires_at=expires_at,
        )

        _logger.info(
            "approval_request_sending",
            run_id=run_id,
            job_id=job.job_id,
            provider=slug,
            timeout_seconds=timeout,
        )

        try:
            provider = await self._factory.get(slug)
            notification_result = await provider.send_approval_request(request)
            request = request.model_copy(update={"notification_result": notification_result})

            if not notification_result.success:
                _logger.error(
                    "approval_request_send_failed",
                    run_id=run_id,
                    error=notification_result.error,
                )
                return ApprovalResult(
                    request_id=request_id,
                    run_id=run_id,
                    job_id=job.job_id,
                    decision=ApprovalDecision.TIMED_OUT,
                    decided_by="send_failed",
                    notes=f"Could not send approval request: {notification_result.error}",
                )

            # Wait for decision (provider internally handles reminders)
            result = await provider.wait_for_approval(
                request_id,
                timeout_seconds=timeout,
            )

            _logger.info(
                "approval_decision_received",
                run_id=run_id,
                job_id=job.job_id,
                decision=result.decision.value,
            )
            return result

        except Exception as exc:
            _logger.exception(
                "approval_request_error",
                run_id=run_id,
                job_id=job.job_id,
                error=str(exc),
            )
            return ApprovalResult(
                request_id=request_id,
                run_id=run_id,
                job_id=job.job_id,
                decision=ApprovalDecision.TIMED_OUT,
                decided_by="exception",
                notes=str(exc),
            )

    # ─────────────────────────────────────────────────────────────────────────
    # Broadcast to all active providers
    # ─────────────────────────────────────────────────────────────────────────

    async def broadcast(
        self,
        message: NotificationMessage,
    ) -> dict[str, NotificationResult]:
        """
        Send a message through all currently active providers.

        Returns a dict of ``{provider_slug: NotificationResult}``.
        Never raises.
        """
        results: dict[str, NotificationResult] = {}
        for slug in self._factory.active_slugs():
            try:
                provider = await self._factory.get(slug)
                results[slug] = await provider.send(message)
            except Exception as exc:
                results[slug] = NotificationResult(
                    success=False,
                    provider=slug,
                    message_type=message.message_type,
                    recipient_id=message.recipient_id,
                    status=NotificationStatus.FAILED,
                    error=str(exc),
                )
        return results

    # ─────────────────────────────────────────────────────────────────────────
    # Health check
    # ─────────────────────────────────────────────────────────────────────────

    async def health_check(self) -> dict[str, Any]:
        """Return health of all providers plus factory status."""
        provider_health = await self._factory.health_check_all()
        return {
            "factory": self._factory.status(),
            "providers": provider_health,
            "primary_provider": self._primary,
            "fallback_provider": self._fallback,
        }

    # ─────────────────────────────────────────────────────────────────────────
    # Internal helpers
    # ─────────────────────────────────────────────────────────────────────────

    def _resolve_recipient(self, recipient_id: str | None) -> str:
        """Return the given recipient_id or fall back to the default."""
        resolved = recipient_id or self._default_recipient
        if not resolved:
            raise ValueError(
                "No recipient_id provided and no default_recipient_id configured. "
                "Pass a recipient_id explicitly or set default_recipient_id."
            )
        return resolved

    @staticmethod
    def _log_send(result: NotificationResult, message: NotificationMessage) -> None:
        """Emit a structured log line for every send attempt."""
        _logger.info(
            "notification_sent",
            provider=result.provider,
            message_type=message.message_type.value,
            recipient=message.recipient_id,
            success=result.success,
            status=result.status.value,
            message_id=result.provider_message_id,
        )

    def __repr__(self) -> str:
        return (
            f"NotificationService("
            f"primary={self._primary!r}, "
            f"fallback={self._fallback!r})"
        )
