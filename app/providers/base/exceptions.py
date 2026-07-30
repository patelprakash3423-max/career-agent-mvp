"""
app/providers/base/exceptions.py
=================================
Provider-specific exception hierarchy.

All provider exceptions inherit from ``ProviderException``, which itself
inherits from the project-wide ``JobProviderError`` so that generic error
handlers in main.py continue to catch them transparently.

Exception Hierarchy
-------------------
ProviderException  (base for all provider errors)
├── ProviderAuthError          – API key / credentials invalid or missing
├── ProviderRateLimitError     – upstream rate limit hit
├── ProviderTimeoutError       – HTTP timeout or connection error
├── ProviderNotFoundError      – provider name not registered
├── DuplicateJobError          – job already exists (deduplication)
├── JobParseError              – failed to parse raw job data
└── JobValidationError         – parsed job failed validation rules
"""

from __future__ import annotations

from typing import Any

from utils.logger import get_logger

_logger = get_logger(__name__)


# ── Base ──────────────────────────────────────────────────────────────────────

class ProviderException(Exception):
    """
    Base exception for the entire provider framework.

    Parameters
    ----------
    provider_name:
        The slug of the provider that raised the error (e.g. ``"greenhouse"``).
    message:
        Human-readable description.
    error_code:
        Machine-readable snake_case code.
    http_status:
        Suggested HTTP status for callers that re-raise as API errors.
    details:
        Arbitrary extra context for debugging / structured logging.
    retryable:
        Whether the caller should retry the operation automatically.
    """

    http_status: int = 502
    error_code: str = "provider_error"
    retryable: bool = False

    def __init__(
        self,
        provider_name: str,
        message: str,
        *,
        error_code: str | None = None,
        details: dict[str, Any] | None = None,
        retryable: bool | None = None,
    ) -> None:
        self.provider_name = provider_name
        self.message = message
        self.details: dict[str, Any] = details or {}

        if error_code is not None:
            self.error_code = error_code
        if retryable is not None:
            self.retryable = retryable

        _logger.error(
            "provider_exception",
            provider=provider_name,
            error_code=self.error_code,
            message=message,
            http_status=self.http_status,
            retryable=self.retryable,
            details=self.details,
        )
        super().__init__(message)

    def __str__(self) -> str:
        return f"[{self.provider_name}] {self.error_code}: {self.message}"

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"provider={self.provider_name!r}, "
            f"error_code={self.error_code!r}, "
            f"retryable={self.retryable})"
        )


# ── Auth ──────────────────────────────────────────────────────────────────────

class ProviderAuthError(ProviderException):
    """
    Raised when API credentials are missing, expired, or rejected.

    Not retryable — the caller must fix credentials first.
    HTTP 401 Unauthorized.
    """

    http_status = 401
    error_code = "provider_auth_error"
    retryable = False

    def __init__(
        self,
        provider_name: str,
        message: str = "Authentication failed. Check your API credentials.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(provider_name, message, details=details, retryable=False)


# ── Rate Limit ────────────────────────────────────────────────────────────────

class ProviderRateLimitError(ProviderException):
    """
    Raised when the upstream provider returns HTTP 429 or enforces quota.

    Retryable — after ``retry_after_seconds`` have elapsed.
    HTTP 429 Too Many Requests.
    """

    http_status = 429
    error_code = "provider_rate_limit"
    retryable = True

    def __init__(
        self,
        provider_name: str,
        message: str = "Rate limit exceeded for provider.",
        *,
        retry_after_seconds: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra = details or {}
        if retry_after_seconds is not None:
            extra["retry_after_seconds"] = retry_after_seconds
        self.retry_after_seconds = retry_after_seconds
        super().__init__(provider_name, message, details=extra, retryable=True)


# ── Timeout ───────────────────────────────────────────────────────────────────

class ProviderTimeoutError(ProviderException):
    """
    Raised when an HTTP request to the provider times out or the connection
    is refused / reset.

    Retryable — transient network failures.
    HTTP 504 Gateway Timeout.
    """

    http_status = 504
    error_code = "provider_timeout"
    retryable = True

    def __init__(
        self,
        provider_name: str,
        message: str = "Request to provider timed out.",
        *,
        timeout_seconds: float | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra = details or {}
        if timeout_seconds is not None:
            extra["timeout_seconds"] = timeout_seconds
        self.timeout_seconds = timeout_seconds
        super().__init__(provider_name, message, details=extra, retryable=True)


# ── Not Found ─────────────────────────────────────────────────────────────────

class ProviderNotFoundError(ProviderException):
    """
    Raised when the registry has no provider registered for the given name.

    Not retryable.
    HTTP 404 Not Found.
    """

    http_status = 404
    error_code = "provider_not_found"
    retryable = False

    def __init__(
        self,
        provider_name: str,
        *,
        registered: list[str] | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra = details or {}
        if registered is not None:
            extra["registered_providers"] = registered
        message = (
            f"No provider registered with name '{provider_name}'. "
            f"Available: {registered or []}"
        )
        super().__init__(provider_name, message, details=extra, retryable=False)


# ── Duplicate ─────────────────────────────────────────────────────────────────

class DuplicateJobError(ProviderException):
    """
    Raised by the duplicate-detection layer when a job posting already exists
    in the local store.

    Not retryable — not an error, just a skip signal.
    HTTP 409 Conflict.
    """

    http_status = 409
    error_code = "duplicate_job"
    retryable = False

    def __init__(
        self,
        provider_name: str,
        job_id: str,
        *,
        fingerprint: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra = details or {}
        extra["job_id"] = job_id
        if fingerprint is not None:
            extra["fingerprint"] = fingerprint
        self.job_id = job_id
        self.fingerprint = fingerprint
        message = f"Job '{job_id}' from provider '{provider_name}' is a duplicate."
        super().__init__(provider_name, message, details=extra, retryable=False)


# ── Parse ─────────────────────────────────────────────────────────────────────

class JobParseError(ProviderException):
    """
    Raised when the parser cannot extract structured data from a raw job payload.

    Not retryable without data changes.
    HTTP 422 Unprocessable Entity.
    """

    http_status = 422
    error_code = "job_parse_error"
    retryable = False

    def __init__(
        self,
        provider_name: str,
        message: str,
        *,
        field: str | None = None,
        raw_value: Any = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra = details or {}
        if field is not None:
            extra["field"] = field
        if raw_value is not None:
            extra["raw_value"] = str(raw_value)[:500]
        self.field = field
        super().__init__(provider_name, message, details=extra, retryable=False)


# ── Validation ────────────────────────────────────────────────────────────────

class JobValidationError(ProviderException):
    """
    Raised when a parsed job fails business-rule validation.

    Not retryable without source data changes.
    HTTP 422 Unprocessable Entity.
    """

    http_status = 422
    error_code = "job_validation_error"
    retryable = False

    def __init__(
        self,
        provider_name: str,
        message: str,
        *,
        violations: list[str] | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra = details or {}
        if violations:
            extra["violations"] = violations
        self.violations = violations or []
        super().__init__(provider_name, message, details=extra, retryable=False)
