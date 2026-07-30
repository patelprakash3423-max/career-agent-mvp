"""
app/providers/base/config.py
=============================
Configuration models for every provider and the retry subsystem.

ProviderConfig  – per-provider settings (credentials, limits, timeouts, etc.)
RetryConfig     – exponential back-off retry parameters used by RetryHandler.

Every provider receives its own ``ProviderConfig`` instance populated from
environment variables or the application settings object.  No provider
hardcodes connection parameters.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

# ── Retry Config ──────────────────────────────────────────────────────────────

class RetryConfig(BaseModel):
    """
    Exponential back-off retry parameters.

    These are consumed by :class:`~app.providers.base.retry.RetryHandler`.

    Attributes
    ----------
    max_attempts:
        Total number of attempts (first try + retries).  Minimum 1.
    initial_delay_seconds:
        Wait time (in seconds) before the first retry.
    backoff_multiplier:
        Each successive delay is multiplied by this factor.
        A value of 2.0 gives classic binary exponential back-off.
    max_delay_seconds:
        Hard cap on any single retry delay, regardless of multiplier.
    jitter_seconds:
        Max random jitter added to each delay to avoid thundering herds.
    retry_on_status_codes:
        HTTP status codes that trigger a retry (e.g., 429, 500, 502, 503, 504).
    """

    max_attempts: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Total number of attempts including the initial try.",
    )
    initial_delay_seconds: float = Field(
        default=1.0,
        ge=0.0,
        description="Seconds to wait before the first retry.",
    )
    backoff_multiplier: float = Field(
        default=2.0,
        ge=1.0,
        description="Multiplier applied to delay after each failed attempt.",
    )
    max_delay_seconds: float = Field(
        default=60.0,
        ge=1.0,
        description="Maximum delay between retries in seconds.",
    )
    jitter_seconds: float = Field(
        default=0.5,
        ge=0.0,
        description="Maximum random jitter added to each retry delay.",
    )
    retry_on_status_codes: list[int] = Field(
        default_factory=lambda: [429, 500, 502, 503, 504],
        description="HTTP status codes that should trigger a retry.",
    )

    @field_validator("retry_on_status_codes")
    @classmethod
    def validate_status_codes(cls, v: list[int]) -> list[int]:
        """Ensure all status codes are valid HTTP codes."""
        for code in v:
            if not (100 <= code <= 599):
                raise ValueError(f"Invalid HTTP status code: {code}")
        return sorted(set(v))

    def delay_for_attempt(self, attempt: int) -> float:
        """
        Compute the delay (in seconds) before the given retry attempt.

        Parameters
        ----------
        attempt:
            1-based retry attempt number (attempt=1 → first retry).

        Returns
        -------
        float
            Capped, multiplied delay with random jitter included.
        """
        import random

        delay = self.initial_delay_seconds * (self.backoff_multiplier ** (attempt - 1))
        delay = min(delay, self.max_delay_seconds)
        delay += random.uniform(0, self.jitter_seconds)
        return delay


# ── Provider Config ───────────────────────────────────────────────────────────

class ProviderConfig(BaseModel):
    """
    Per-provider configuration container.

    Populated once at startup from environment variables or the global
    settings object, then injected into the provider instance via the
    :class:`~app.providers.base.factory.ProviderFactory`.

    Attributes
    ----------
    provider_name:
        Unique slug identifying the provider (e.g. ``"greenhouse"``).
    enabled:
        If ``False``, the provider is registered but skipped during crawls.
    api_key:
        Optional API key / bearer token for authenticated endpoints.
    api_secret:
        Optional API secret (for two-part OAuth / HMAC auth).
    base_url:
        Root URL override.  Use the provider's default if not set.
    timeout_seconds:
        Per-request HTTP timeout.
    max_concurrent_requests:
        Maximum simultaneous HTTP requests for this provider.
    rate_limit_requests_per_minute:
        Requests per minute allowed before the rate limiter blocks.
    rate_limit_burst:
        Burst capacity above the sustained rate (token bucket extra tokens).
    max_jobs_per_fetch:
        Maximum jobs to return in a single ``fetch_jobs()`` call.
    retry:
        Retry configuration.  Defaults to 3 attempts with exponential back-off.
    custom_headers:
        Additional HTTP headers to include in every request.
    proxy_url:
        Optional HTTP/S proxy for this provider (e.g., residential proxy).
    extra:
        Arbitrary provider-specific settings not covered by core fields.
    """

    model_config = {"extra": "forbid"}

    provider_name: str = Field(
        ...,
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9_-]+$",
        description="Unique lowercase slug for this provider.",
    )
    enabled: bool = Field(
        default=True,
        description="Set to False to disable without removing registration.",
    )

    # ── Credentials ───────────────────────────────────────────────────────────
    api_key: str | None = Field(
        default=None,
        description="API key or bearer token, if required by the provider.",
    )
    api_secret: str | None = Field(
        default=None,
        description="API secret for two-factor auth schemes.",
    )

    # ── HTTP ──────────────────────────────────────────────────────────────────
    base_url: str | None = Field(
        default=None,
        description="Override the provider's default base URL.",
    )
    timeout_seconds: float = Field(
        default=30.0,
        ge=1.0,
        le=300.0,
        description="Per-request HTTP timeout in seconds.",
    )
    max_concurrent_requests: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Max simultaneous HTTP requests for this provider.",
    )
    custom_headers: dict[str, str] = Field(
        default_factory=dict,
        description="Extra HTTP headers included in every request.",
    )
    proxy_url: str | None = Field(
        default=None,
        description="Optional proxy URL (e.g., http://user:pass@host:port).",
    )

    @field_validator("base_url", "proxy_url")
    @classmethod
    def validate_http_url(cls, value: str | None) -> str | None:
        """Reject overrides that httpx cannot resolve into absolute requests."""
        if value is None:
            return None
        normalized = value.strip().rstrip("/")
        if not normalized.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return normalized

    # ── Rate Limiting ─────────────────────────────────────────────────────────
    rate_limit_requests_per_minute: int = Field(
        default=60,
        ge=1,
        le=10_000,
        description="Sustained request rate (requests per minute).",
    )
    rate_limit_burst: int = Field(
        default=10,
        ge=0,
        description="Extra tokens above sustained rate for burst capacity.",
    )

    # ── Fetch Behaviour ───────────────────────────────────────────────────────
    max_jobs_per_fetch: int = Field(
        default=100,
        ge=1,
        le=10_000,
        description="Maximum jobs returned per fetch_jobs() call.",
    )

    # ── Retry ─────────────────────────────────────────────────────────────────
    retry: RetryConfig = Field(
        default_factory=RetryConfig,
        description="Retry / back-off configuration.",
    )

    # ── Provider-Specific ─────────────────────────────────────────────────────
    extra: dict[str, Any] = Field(
        default_factory=dict,
        description="Provider-specific settings not part of the core schema.",
    )

    @model_validator(mode="after")
    def burst_lte_rpm(self) -> ProviderConfig:
        """Rate-limit burst should not exceed the per-minute limit."""
        if self.rate_limit_burst > self.rate_limit_requests_per_minute:
            raise ValueError(
                "rate_limit_burst cannot exceed rate_limit_requests_per_minute"
            )
        return self

    def get_extra(self, key: str, default: Any = None) -> Any:
        """Retrieve a value from the ``extra`` dict with an optional default."""
        return self.extra.get(key, default)

    def __repr__(self) -> str:
        return (
            f"ProviderConfig("
            f"provider={self.provider_name!r}, "
            f"enabled={self.enabled}, "
            f"rpm={self.rate_limit_requests_per_minute})"
        )
