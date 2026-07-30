"""
app/providers/base/response.py
===============================
``ProviderResponse`` — the unified envelope returned by every provider method
that fetches or searches for jobs.

Design
------
Rather than raising exceptions for partial failures or empty result sets,
providers return a ``ProviderResponse`` that captures both the happy path
(a list of ``NormalizedJob`` objects) and any per-job errors encountered
during the fetch/parse/validate pipeline.  This keeps callers simple:
they always receive a ``ProviderResponse`` and decide how to handle it.

Callers that *want* exceptions on error can call ``.raise_for_status()``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.providers.base.models import NormalizedJob

# ── Per-Job Error Record ──────────────────────────────────────────────────────

class JobError(BaseModel):
    """Captures a single per-job failure inside a ProviderResponse."""

    provider_job_id: str | None = Field(
        default=None,
        description="Provider-specific job ID that failed, if known.",
    )
    error_code: str = Field(..., description="Machine-readable error code.")
    message: str = Field(..., description="Human-readable error description.")
    stage: str = Field(
        ...,
        description="Pipeline stage where the failure occurred: "
                    "'fetch', 'parse', 'validate', 'normalize', 'deduplicate'.",
    )
    retryable: bool = Field(
        default=False,
        description="True when a retry might succeed.",
    )
    details: dict[str, Any] = Field(default_factory=dict)


# ── Provider Response ─────────────────────────────────────────────────────────

class ProviderResponse(BaseModel):
    """
    Unified envelope returned by every provider fetch operation.

    Attributes
    ----------
    provider_name:
        Slug of the provider that produced this response.
    jobs:
        List of fully normalised, validated, deduplicated job postings.
    errors:
        Per-job (or per-fetch) errors that did not prevent other jobs
        from being returned.
    total_fetched:
        Raw count of job records received from the provider before any
        filtering (parse failures, duplicates, validation failures).
    total_new:
        Count of jobs that passed all pipeline stages and are truly new.
    total_duplicates:
        Count of jobs skipped because they already exist in the store.
    total_parse_errors:
        Count of jobs dropped due to parse failures.
    total_validation_errors:
        Count of jobs dropped due to validation failures.
    has_more:
        True when the provider has additional pages / results available.
    next_cursor:
        Opaque pagination cursor to pass in the next fetch call.
    page_fetched:
        1-based page number that was fetched (where applicable).
    fetch_duration_ms:
        Wall-clock time of the entire fetch pipeline in milliseconds.
    fetched_at:
        UTC timestamp when the fetch was initiated.
    meta:
        Arbitrary provider-specific metadata (e.g. rate-limit headers,
        API version, quota remaining).
    """

    model_config = {"arbitrary_types_allowed": True}

    # ── Identity ──────────────────────────────────────────────────────────────
    provider_name: str = Field(..., description="Originating provider slug.")

    # ── Results ───────────────────────────────────────────────────────────────
    jobs: list[NormalizedJob] = Field(default_factory=list)
    errors: list[JobError] = Field(default_factory=list)

    # ── Counters ──────────────────────────────────────────────────────────────
    total_fetched: int = Field(default=0, ge=0)
    total_new: int = Field(default=0, ge=0)
    total_duplicates: int = Field(default=0, ge=0)
    total_parse_errors: int = Field(default=0, ge=0)
    total_validation_errors: int = Field(default=0, ge=0)

    # ── Pagination ────────────────────────────────────────────────────────────
    has_more: bool = Field(default=False)
    next_cursor: str | None = Field(default=None)
    page_fetched: int | None = Field(default=None, ge=1)

    # ── Timing & Context ─────────────────────────────────────────────────────
    fetch_duration_ms: float = Field(default=0.0, ge=0.0)
    fetched_at: datetime = Field(default_factory=lambda: datetime.utcnow())
    meta: dict[str, Any] = Field(default_factory=dict)

    # ── Computed Properties ───────────────────────────────────────────────────

    @property
    def ok(self) -> bool:
        """True when at least one job was successfully returned."""
        return len(self.jobs) > 0 or not self.has_errors

    @property
    def has_errors(self) -> bool:
        """True when the errors list is non-empty."""
        return len(self.errors) > 0

    @property
    def success_rate(self) -> float:
        """
        Fraction of fetched records that became valid, new jobs.

        Returns 0.0 when ``total_fetched == 0``.
        """
        if self.total_fetched == 0:
            return 0.0
        return self.total_new / self.total_fetched

    # ── Mutators ──────────────────────────────────────────────────────────────

    def add_job(self, job: NormalizedJob) -> None:
        """Append a successfully processed job and increment the counter."""
        self.jobs.append(job)
        self.total_new += 1

    def add_error(
        self,
        stage: str,
        message: str,
        error_code: str = "unknown_error",
        *,
        provider_job_id: str | None = None,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Record a per-job pipeline failure."""
        self.errors.append(
            JobError(
                provider_job_id=provider_job_id,
                error_code=error_code,
                message=message,
                stage=stage,
                retryable=retryable,
                details=details or {},
            )
        )

    def increment_duplicates(self) -> None:
        """Increment the duplicate counter."""
        self.total_duplicates += 1

    def increment_parse_errors(self) -> None:
        """Increment the parse-error counter."""
        self.total_parse_errors += 1

    def increment_validation_errors(self) -> None:
        """Increment the validation-error counter."""
        self.total_validation_errors += 1

    # ── Raising ───────────────────────────────────────────────────────────────

    def raise_for_status(self) -> None:
        """
        Raise a ``ProviderException`` when the response contains only errors
        and no jobs were returned.

        Useful for callers that prefer exception semantics over checking
        ``has_errors`` and ``jobs`` manually.
        """
        from app.providers.base.exceptions import ProviderException

        if not self.jobs and self.errors:
            first = self.errors[0]
            raise ProviderException(
                provider_name=self.provider_name,
                message=f"Provider returned no jobs. First error: {first.message}",
                error_code=first.error_code,
                retryable=first.retryable,
                details={"errors": [e.model_dump() for e in self.errors]},
            )

    # ── Serialisation Helpers ─────────────────────────────────────────────────

    def summary(self) -> dict[str, Any]:
        """Return a compact dict with key counters (for logging)."""
        return {
            "provider": self.provider_name,
            "total_fetched": self.total_fetched,
            "total_new": self.total_new,
            "total_duplicates": self.total_duplicates,
            "total_parse_errors": self.total_parse_errors,
            "total_validation_errors": self.total_validation_errors,
            "has_more": self.has_more,
            "fetch_duration_ms": round(self.fetch_duration_ms, 2),
            "success_rate": round(self.success_rate * 100, 1),
        }

    def __repr__(self) -> str:
        return (
            f"ProviderResponse("
            f"provider={self.provider_name!r}, "
            f"jobs={len(self.jobs)}, "
            f"errors={len(self.errors)}, "
            f"has_more={self.has_more})"
        )
