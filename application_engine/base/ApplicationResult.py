"""
application_engine/base/ApplicationResult.py
=============================================
ApplicationResult — the typed output of every provider adapter and the
ApplicationService orchestrator.

Every automation step records its outcome in an ApplicationStepResult.
The final ApplicationResult aggregates all steps plus the overall status.

Status Enum
-----------
SUCCESS              — application submitted successfully
FAILED               — unrecoverable failure
PENDING_MANUAL       — CAPTCHA / manual verification required; paused
SKIPPED              — provider/form not supported; gracefully bypassed
ALREADY_APPLIED      — duplicate detected; application skipped
VALIDATION_ERROR     — application data failed pre-submission validation
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any
import uuid

from pydantic import BaseModel, Field

# ─────────────────────────────────────────────────────────────────────────────
# Status & step enums
# ─────────────────────────────────────────────────────────────────────────────

class ApplicationStatus(str, Enum):
    SUCCESS          = "success"
    FAILED           = "failed"
    PENDING_MANUAL   = "pending_manual"
    SKIPPED          = "skipped"
    ALREADY_APPLIED  = "already_applied"
    VALIDATION_ERROR = "validation_error"


class StepName(str, Enum):
    VALIDATE_REQUEST  = "validate_request"
    LAUNCH_BROWSER    = "launch_browser"
    RESTORE_SESSION   = "restore_session"
    NAVIGATE_TO_URL   = "navigate_to_url"
    VALIDATE_PAGE     = "validate_page"
    UPLOAD_RESUME     = "upload_resume"
    UPLOAD_COVER      = "upload_cover_letter"
    FILL_FIELDS       = "fill_fields"
    ANSWER_QUESTIONS  = "answer_questions"
    SUBMIT_FORM       = "submit_form"
    CONFIRM_SUBMIT    = "confirm_submission"
    CAPTURE_SCREENSHOT = "capture_screenshot"
    SAVE_SESSION      = "save_session"
    CLEANUP           = "cleanup"


class StepStatus(str, Enum):
    SUCCESS  = "success"
    FAILED   = "failed"
    SKIPPED  = "skipped"
    WARNING  = "warning"


# ─────────────────────────────────────────────────────────────────────────────
# Step result
# ─────────────────────────────────────────────────────────────────────────────

class ApplicationStepResult(BaseModel):
    """Outcome of a single automation step."""

    model_config = {"extra": "forbid", "arbitrary_types_allowed": True}

    step: StepName
    status: StepStatus
    message: str = ""
    error: str | None = None
    duration_ms: float = 0.0
    screenshot_path: Path | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @classmethod
    def ok(
        cls,
        step: StepName,
        message: str = "",
        *,
        duration_ms: float = 0.0,
        screenshot_path: Path | None = None,
        extra: dict[str, Any] | None = None,
    ) -> ApplicationStepResult:
        return cls(
            step=step,
            status=StepStatus.SUCCESS,
            message=message,
            duration_ms=duration_ms,
            screenshot_path=screenshot_path,
            extra=extra or {},
        )

    @classmethod
    def fail(
        cls,
        step: StepName,
        error: str,
        *,
        message: str = "",
        duration_ms: float = 0.0,
        screenshot_path: Path | None = None,
        extra: dict[str, Any] | None = None,
    ) -> ApplicationStepResult:
        return cls(
            step=step,
            status=StepStatus.FAILED,
            message=message or error,
            error=error,
            duration_ms=duration_ms,
            screenshot_path=screenshot_path,
            extra=extra or {},
        )

    @classmethod
    def skip(cls, step: StepName, reason: str = "") -> ApplicationStepResult:
        return cls(step=step, status=StepStatus.SKIPPED, message=reason)

    @classmethod
    def warn(cls, step: StepName, message: str) -> ApplicationStepResult:
        return cls(step=step, status=StepStatus.WARNING, message=message)


# ─────────────────────────────────────────────────────────────────────────────
# Main ApplicationResult
# ─────────────────────────────────────────────────────────────────────────────

class ApplicationResult(BaseModel):
    """
    Complete outcome of a job application automation run.

    Returned by every provider adapter and by ApplicationService.
    LangGraph reads this to decide the next node.
    """

    model_config = {"extra": "forbid", "arbitrary_types_allowed": True}

    # Identity
    result_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    context_id: str = ""             # Links back to ApplicationContext.context_id
    run_id: str | None = None        # LangGraph run ID
    job_id: str = ""
    provider: str = ""
    company: str = ""
    title: str = ""
    apply_url: str = ""

    # Outcome
    status: ApplicationStatus
    message: str = ""
    error: str | None = None
    retryable: bool = False

    # Steps
    steps: list[ApplicationStepResult] = Field(default_factory=list)

    # Screenshots
    screenshots: list[Path] = Field(default_factory=list)

    # Confirmation
    confirmation_number: str | None = None
    confirmation_url: str | None = None
    confirmation_screenshot: Path | None = None

    # Timing
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None
    duration_ms: float = 0.0

    # CAPTCHA / manual action
    captcha_detected: bool = False
    saved_browser_state: str | None = None    # Path to saved Playwright storage state

    # Extra
    extra: dict[str, Any] = Field(default_factory=dict)

    # ── Convenience class methods ──────────────────────────────────────────────

    @classmethod
    def success(
        cls,
        context_id: str,
        job_id: str,
        provider: str,
        company: str,
        title: str,
        apply_url: str,
        *,
        steps: list[ApplicationStepResult] | None = None,
        confirmation_number: str | None = None,
        confirmation_url: str | None = None,
        run_id: str | None = None,
        screenshots: list[Path] | None = None,
        duration_ms: float = 0.0,
    ) -> ApplicationResult:
        return cls(
            context_id=context_id,
            job_id=job_id,
            provider=provider,
            company=company,
            title=title,
            apply_url=apply_url,
            status=ApplicationStatus.SUCCESS,
            message="Application submitted successfully.",
            steps=steps or [],
            confirmation_number=confirmation_number,
            confirmation_url=confirmation_url,
            run_id=run_id,
            screenshots=screenshots or [],
            duration_ms=duration_ms,
            completed_at=datetime.now(UTC),
        )

    @classmethod
    def failed(
        cls,
        context_id: str,
        job_id: str,
        provider: str,
        company: str,
        title: str,
        apply_url: str,
        *,
        error: str,
        steps: list[ApplicationStepResult] | None = None,
        retryable: bool = False,
        run_id: str | None = None,
        screenshots: list[Path] | None = None,
        duration_ms: float = 0.0,
    ) -> ApplicationResult:
        return cls(
            context_id=context_id,
            job_id=job_id,
            provider=provider,
            company=company,
            title=title,
            apply_url=apply_url,
            status=ApplicationStatus.FAILED,
            message=error,
            error=error,
            retryable=retryable,
            steps=steps or [],
            run_id=run_id,
            screenshots=screenshots or [],
            duration_ms=duration_ms,
            completed_at=datetime.now(UTC),
        )

    @classmethod
    def pending_manual(
        cls,
        context_id: str,
        job_id: str,
        provider: str,
        company: str,
        title: str,
        apply_url: str,
        *,
        reason: str,
        saved_browser_state: str | None = None,
        steps: list[ApplicationStepResult] | None = None,
        run_id: str | None = None,
        screenshots: list[Path] | None = None,
        duration_ms: float = 0.0,
    ) -> ApplicationResult:
        return cls(
            context_id=context_id,
            job_id=job_id,
            provider=provider,
            company=company,
            title=title,
            apply_url=apply_url,
            status=ApplicationStatus.PENDING_MANUAL,
            message=reason,
            captcha_detected=True,
            saved_browser_state=saved_browser_state,
            steps=steps or [],
            run_id=run_id,
            screenshots=screenshots or [],
            duration_ms=duration_ms,
            completed_at=datetime.now(UTC),
        )

    @classmethod
    def skipped(
        cls,
        context_id: str,
        job_id: str,
        provider: str,
        company: str,
        title: str,
        apply_url: str,
        *,
        reason: str,
        run_id: str | None = None,
    ) -> ApplicationResult:
        return cls(
            context_id=context_id,
            job_id=job_id,
            provider=provider,
            company=company,
            title=title,
            apply_url=apply_url,
            status=ApplicationStatus.SKIPPED,
            message=reason,
            completed_at=datetime.now(UTC),
            run_id=run_id,
        )

    # ── Computed properties ───────────────────────────────────────────────────

    @property
    def is_success(self) -> bool:
        return self.status == ApplicationStatus.SUCCESS

    @property
    def needs_manual_action(self) -> bool:
        return self.status == ApplicationStatus.PENDING_MANUAL

    @property
    def failed_step(self) -> ApplicationStepResult | None:
        return next(
            (s for s in self.steps if s.status == StepStatus.FAILED), None
        )

    def summary(self) -> dict[str, Any]:
        return {
            "result_id": self.result_id,
            "status": self.status.value,
            "provider": self.provider,
            "company": self.company,
            "title": self.title,
            "job_id": self.job_id,
            "error": self.error,
            "retryable": self.retryable,
            "captcha_detected": self.captcha_detected,
            "duration_ms": round(self.duration_ms, 1),
            "steps_count": len(self.steps),
            "screenshots_count": len(self.screenshots),
            "confirmation_number": self.confirmation_number,
        }
