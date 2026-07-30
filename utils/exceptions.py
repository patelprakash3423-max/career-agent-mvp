"""
utils/exceptions.py
===================
Application-wide exception hierarchy for the AI Career Agent MVP.

Design principles
-----------------
- All custom exceptions inherit from ``CareerAgentError``, making it easy
  to catch any application error in a single ``except`` clause.
- Each exception carries a machine-readable ``error_code`` for API responses.
- HTTP status codes are baked into domain exceptions so handlers don't need
  to map them manually.
- Every exception logs itself at the appropriate level upon construction so
  that no error is ever silently swallowed.

Exception Hierarchy
-------------------
CareerAgentError (base)
├── ValidationError              400 – invalid input data
├── AuthenticationError          401 – unauthenticated
├── AuthorizationError           403 – forbidden
├── NotFoundError                404 – resource not found
├── ConflictError                409 – state / uniqueness conflict
├── RateLimitError               429 – too many requests
├── ExternalServiceError         502 – upstream dependency failure
│   ├── LLMProviderError         502 – LLM API call failure
│   └── JobProviderError         502 – job board API/scraping failure
├── DatabaseError                500 – database-level failure
├── FileProcessingError          422 – document parse / extraction failure
├── ConfigurationError           500 – misconfiguration detected at runtime
└── TaskError                    500 – Celery task failure
"""

from __future__ import annotations

from typing import Any

from utils.logger import get_logger

_logger = get_logger(__name__)


# ── Base Exception ─────────────────────────────────────────────────────────────

class CareerAgentError(Exception):
    """
    Base class for all AI Career Agent application exceptions.

    Attributes
    ----------
    message:
        Human-readable description of the error.
    error_code:
        Machine-readable snake_case identifier (e.g. ``"not_found"``).
    http_status:
        Suggested HTTP status code for API error responses.
    details:
        Optional arbitrary structured context for debugging.
    """

    http_status: int = 500
    error_code: str = "internal_error"

    def __init__(
        self,
        message: str,
        *,
        error_code: str | None = None,
        http_status: int | None = None,
        details: dict[str, Any] | None = None,
        log_level: str = "error",
    ) -> None:
        """
        Initialise the exception and emit a structured log record.

        Parameters
        ----------
        message:
            Human-readable error message.
        error_code:
            Override the class-level ``error_code``.
        http_status:
            Override the class-level ``http_status``.
        details:
            Extra context to include in logs and API responses.
        log_level:
            Structlog level to use when logging this exception
            (``debug``, ``info``, ``warning``, ``error``, ``critical``).
        """
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details or {}

        if error_code is not None:
            self.error_code = error_code
        if http_status is not None:
            self.http_status = http_status

        # Emit structured log at construction time
        log_fn = getattr(_logger, log_level, _logger.error)
        log_fn(
            "exception_raised",
            exception_type=self.__class__.__name__,
            error_code=self.error_code,
            http_status=self.http_status,
            message=message,
            **self.details,
        )

    def to_dict(self) -> dict[str, Any]:
        """
        Serialise to a dictionary suitable for a JSON API error response.

        Returns
        -------
        dict[str, Any]
            Structured error payload.
        """
        payload: dict[str, Any] = {
            "error": self.error_code,
            "message": self.message,
            "status_code": self.http_status,
        }
        if self.details:
            payload["details"] = self.details
        return payload

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"error_code={self.error_code!r}, "
            f"message={self.message!r}, "
            f"http_status={self.http_status})"
        )


# ── Client / Request Errors (4xx) ─────────────────────────────────────────────

class ValidationError(CareerAgentError):
    """
    Raised when user-supplied input fails validation.

    HTTP 400 Bad Request.
    """

    http_status = 400
    error_code = "validation_error"

    def __init__(
        self,
        message: str,
        *,
        field: str | None = None,
        value: Any = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        if field is not None:
            extra["field"] = field
        if value is not None:
            extra["value"] = repr(value)
        super().__init__(message, details=extra, log_level="warning")


class AuthenticationError(CareerAgentError):
    """
    Raised when a request is not authenticated.

    HTTP 401 Unauthorized.
    """

    http_status = 401
    error_code = "authentication_error"

    def __init__(
        self,
        message: str = "Authentication required.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, details=details, log_level="warning")


class AuthorizationError(CareerAgentError):
    """
    Raised when an authenticated user is not authorised to perform an action.

    HTTP 403 Forbidden.
    """

    http_status = 403
    error_code = "authorization_error"

    def __init__(
        self,
        message: str = "You do not have permission to perform this action.",
        *,
        resource: str | None = None,
        action: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        if resource:
            extra["resource"] = resource
        if action:
            extra["action"] = action
        super().__init__(message, details=extra, log_level="warning")


class NotFoundError(CareerAgentError):
    """
    Raised when a requested resource does not exist.

    HTTP 404 Not Found.
    """

    http_status = 404
    error_code = "not_found"

    def __init__(
        self,
        resource: str,
        identifier: str | int | None = None,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        id_str = f" with id '{identifier}'" if identifier is not None else ""
        message = f"{resource}{id_str} was not found."
        extra: dict[str, Any] = details or {}
        extra["resource"] = resource
        if identifier is not None:
            extra["identifier"] = str(identifier)
        super().__init__(message, details=extra, log_level="warning")


class ConflictError(CareerAgentError):
    """
    Raised when an operation conflicts with existing state (e.g., duplicate record).

    HTTP 409 Conflict.
    """

    http_status = 409
    error_code = "conflict"

    def __init__(
        self,
        message: str,
        *,
        resource: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        if resource:
            extra["resource"] = resource
        super().__init__(message, details=extra, log_level="warning")


class UnprocessableEntityError(CareerAgentError):
    """
    Raised when the request is well-formed but semantically incorrect.

    HTTP 422 Unprocessable Entity.
    """

    http_status = 422
    error_code = "unprocessable_entity"

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, details=details, log_level="warning")


class RateLimitError(CareerAgentError):
    """
    Raised when a client exceeds the configured rate limit.

    HTTP 429 Too Many Requests.
    """

    http_status = 429
    error_code = "rate_limit_exceeded"

    def __init__(
        self,
        message: str = "Rate limit exceeded. Please slow down your requests.",
        *,
        retry_after_seconds: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        if retry_after_seconds is not None:
            extra["retry_after_seconds"] = retry_after_seconds
        super().__init__(message, details=extra, log_level="warning")


# ── Server / Infrastructure Errors (5xx) ──────────────────────────────────────

class ExternalServiceError(CareerAgentError):
    """
    Raised when an upstream external dependency (API, database, broker) fails.

    HTTP 502 Bad Gateway.
    """

    http_status = 502
    error_code = "external_service_error"

    def __init__(
        self,
        service: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        extra["service"] = service
        super().__init__(message, details=extra, log_level="error")


class LLMProviderError(ExternalServiceError):
    """
    Raised when an LLM API call fails (timeout, quota exceeded, invalid response).

    HTTP 502 Bad Gateway.
    """

    error_code = "llm_provider_error"

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        model: str | None = None,
        token_count: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        extra["provider"] = provider
        if model:
            extra["model"] = model
        if token_count is not None:
            extra["token_count"] = token_count
        super().__init__(service=provider, message=message, details=extra)


class JobProviderError(ExternalServiceError):
    """
    Raised when a job board integration fails (scraping error, API failure).

    HTTP 502 Bad Gateway.
    """

    error_code = "job_provider_error"

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        url: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        extra["provider"] = provider
        if url:
            extra["url"] = url
        super().__init__(service=provider, message=message, details=extra)


class DatabaseError(CareerAgentError):
    """
    Raised when a database operation fails at the infrastructure level.

    HTTP 500 Internal Server Error.
    """

    http_status = 500
    error_code = "database_error"

    def __init__(
        self,
        message: str,
        *,
        operation: str | None = None,
        table: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        if operation:
            extra["operation"] = operation
        if table:
            extra["table"] = table
        super().__init__(message, details=extra, log_level="critical")


class FileProcessingError(CareerAgentError):
    """
    Raised when parsing or extracting content from an uploaded file fails.

    HTTP 422 Unprocessable Entity.
    """

    http_status = 422
    error_code = "file_processing_error"

    def __init__(
        self,
        message: str,
        *,
        filename: str | None = None,
        mime_type: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        if filename:
            extra["filename"] = filename
        if mime_type:
            extra["mime_type"] = mime_type
        super().__init__(message, details=extra, log_level="warning")


class ConfigurationError(CareerAgentError):
    """
    Raised when the application detects a misconfiguration at runtime.

    HTTP 500 Internal Server Error.
    """

    http_status = 500
    error_code = "configuration_error"

    def __init__(
        self,
        message: str,
        *,
        config_key: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        if config_key:
            extra["config_key"] = config_key
        super().__init__(message, details=extra, log_level="critical")


class TaskError(CareerAgentError):
    """
    Raised when a Celery background task encounters an unrecoverable error.

    HTTP 500 Internal Server Error.
    """

    http_status = 500
    error_code = "task_error"

    def __init__(
        self,
        message: str,
        *,
        task_name: str | None = None,
        task_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        if task_name:
            extra["task_name"] = task_name
        if task_id:
            extra["task_id"] = task_id
        super().__init__(message, details=extra, log_level="error")


class ApprovalError(CareerAgentError):
    """
    Raised when a human-in-the-loop approval action cannot be completed.

    HTTP 409 Conflict.
    """

    http_status = 409
    error_code = "approval_error"

    def __init__(
        self,
        message: str,
        *,
        approval_id: str | None = None,
        current_status: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        extra: dict[str, Any] = details or {}
        if approval_id:
            extra["approval_id"] = approval_id
        if current_status:
            extra["current_status"] = current_status
        super().__init__(message, details=extra, log_level="warning")


# ── Error Code Registry ───────────────────────────────────────────────────────

ERROR_CODE_REGISTRY: dict[str, type[CareerAgentError]] = {
    cls.error_code: cls
    for cls in [
        CareerAgentError,
        ValidationError,
        AuthenticationError,
        AuthorizationError,
        NotFoundError,
        ConflictError,
        UnprocessableEntityError,
        RateLimitError,
        ExternalServiceError,
        LLMProviderError,
        JobProviderError,
        DatabaseError,
        FileProcessingError,
        ConfigurationError,
        TaskError,
        ApprovalError,
    ]
}
