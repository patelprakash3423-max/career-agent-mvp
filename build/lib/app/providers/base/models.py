"""
app/providers/base/models.py
=============================
Pydantic v2 data models shared across the entire provider framework.

Models
------
RawJob          – unprocessed dict-like payload from any provider source.
NormalizedJob   – canonical, provider-agnostic job representation.
JobParseResult  – outcome object returned by JobParser.parse().
JobValidationResult – outcome object returned by JobValidator.validate().
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any
import uuid

from pydantic import BaseModel, Field, field_validator

# ── Enumerations ──────────────────────────────────────────────────────────────

class JobType(str, Enum):
    """Employment type classification."""

    FULL_TIME = "full_time"
    PART_TIME = "part_time"
    CONTRACT = "contract"
    INTERNSHIP = "internship"
    FREELANCE = "freelance"
    TEMPORARY = "temporary"
    UNKNOWN = "unknown"


class WorkMode(str, Enum):
    """Location / remote working classification."""

    REMOTE = "remote"
    HYBRID = "hybrid"
    ON_SITE = "on_site"
    UNKNOWN = "unknown"


class ExperienceLevel(str, Enum):
    """Seniority / experience level classification."""

    ENTRY = "entry"
    MID = "mid"
    SENIOR = "senior"
    LEAD = "lead"
    EXECUTIVE = "executive"
    UNKNOWN = "unknown"


class Currency(str, Enum):
    """ISO 4217 currency codes for salary normalisation."""

    USD = "USD"
    EUR = "EUR"
    GBP = "GBP"
    INR = "INR"
    CAD = "CAD"
    AUD = "AUD"
    SGD = "SGD"
    AED = "AED"
    OTHER = "OTHER"


# ── Raw Job ───────────────────────────────────────────────────────────────────

class RawJob(BaseModel):
    """
    Unprocessed payload received from a provider before any normalisation.

    The ``data`` field accepts any dict structure so every provider can
    forward its native response format unchanged.
    """

    model_config = {"extra": "allow"}

    provider_name: str = Field(
        ...,
        description="Slug of the provider that produced this raw record.",
        examples=["greenhouse", "lever"],
    )
    provider_job_id: str = Field(
        ...,
        description="Unique job identifier within the provider's system.",
    )
    source_url: str | None = Field(
        default=None,
        description="Direct URL to the job posting page.",
    )
    data: dict[str, Any] = Field(
        ...,
        description="Raw, unmodified job payload from the provider.",
    )
    fetched_at: datetime = Field(
        default_factory=lambda: datetime.utcnow(),
        description="UTC timestamp when the record was fetched.",
    )

    def __repr__(self) -> str:
        return (
            f"RawJob(provider={self.provider_name!r}, "
            f"job_id={self.provider_job_id!r})"
        )


# ── Salary Info ───────────────────────────────────────────────────────────────

class SalaryInfo(BaseModel):
    """Structured salary / compensation information."""

    minimum: float | None = Field(default=None, ge=0)
    maximum: float | None = Field(default=None, ge=0)
    currency: Currency = Field(default=Currency.OTHER)
    period: str = Field(
        default="yearly",
        description="Salary period: 'yearly', 'monthly', 'hourly', 'weekly'.",
    )
    raw_text: str | None = Field(
        default=None,
        description="Original salary string before parsing.",
    )

    @field_validator("maximum")
    @classmethod
    def max_gte_min(cls, v: float | None, info: Any) -> float | None:
        """Ensure maximum >= minimum when both are present."""
        if v is not None and info.data.get("minimum") is not None:
            if v < info.data["minimum"]:
                raise ValueError("maximum salary must be >= minimum salary")
        return v


# ── Normalized Job ────────────────────────────────────────────────────────────

class NormalizedJob(BaseModel):
    """
    Provider-agnostic canonical job posting representation.

    Every provider's parser must produce a ``NormalizedJob``.  Downstream
    services (matching, storage, deduplication) all consume this model
    exclusively — they have zero knowledge of provider-specific formats.
    """

    model_config = {"extra": "forbid"}

    # ── Identity ──────────────────────────────────────────────────────────────
    id: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        description="Internal UUID generated on normalisation.",
    )
    provider_name: str = Field(
        ...,
        description="Slug of the originating provider.",
    )
    provider_job_id: str = Field(
        ...,
        description="Provider-specific unique job identifier.",
    )
    fingerprint: str = Field(
        ...,
        description=(
            "SHA-256 hash of (provider_name + provider_job_id + title + company) "
            "for fast duplicate detection."
        ),
    )

    # ── Core Fields ───────────────────────────────────────────────────────────
    title: str = Field(..., min_length=1, max_length=500)
    company: str = Field(..., min_length=1, max_length=500)
    description: str = Field(default="", description="Full job description HTML or plain text.")
    description_plain: str = Field(default="", description="Stripped plain-text description.")

    # ── Location ──────────────────────────────────────────────────────────────
    location: str | None = Field(default=None)
    city: str | None = Field(default=None)
    state: str | None = Field(default=None)
    country: str | None = Field(default=None)
    country_code: str | None = Field(default=None, max_length=2)
    work_mode: WorkMode = Field(default=WorkMode.UNKNOWN)

    # ── Classification ────────────────────────────────────────────────────────
    job_type: JobType = Field(default=JobType.UNKNOWN)
    experience_level: ExperienceLevel = Field(default=ExperienceLevel.UNKNOWN)
    categories: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    departments: list[str] = Field(default_factory=list)

    # ── Salary ────────────────────────────────────────────────────────────────
    salary: SalaryInfo | None = Field(default=None)

    # ── Links & Metadata ──────────────────────────────────────────────────────
    apply_url: str | None = Field(default=None)
    source_url: str | None = Field(default=None)
    company_logo_url: str | None = Field(default=None)
    company_website: str | None = Field(default=None)

    # ── Dates ─────────────────────────────────────────────────────────────────
    posted_at: datetime | None = Field(default=None)
    expires_at: datetime | None = Field(default=None)
    fetched_at: datetime = Field(default_factory=lambda: datetime.utcnow())
    normalized_at: datetime = Field(default_factory=lambda: datetime.utcnow())

    # ── Extra ─────────────────────────────────────────────────────────────────
    raw_data: dict[str, Any] = Field(
        default_factory=dict,
        description="Original raw payload, kept for audit / re-processing.",
    )
    extra: dict[str, Any] = Field(
        default_factory=dict,
        description="Provider-specific fields that do not map to core schema.",
    )

    def __repr__(self) -> str:
        return (
            f"NormalizedJob("
            f"provider={self.provider_name!r}, "
            f"title={self.title!r}, "
            f"company={self.company!r})"
        )

    @property
    def unique_key(self) -> str:
        """Composite key: ``<provider>:<provider_job_id>``."""
        return f"{self.provider_name}:{self.provider_job_id}"


# ── Parse Result ──────────────────────────────────────────────────────────────

class JobParseResult(BaseModel):
    """
    Outcome returned by :class:`~app.providers.base.parser.JobParser`.

    On success, ``success=True`` and ``job`` is populated.
    On failure, ``success=False`` and ``error`` describes what went wrong.
    """

    model_config = {"arbitrary_types_allowed": True}

    success: bool
    job: NormalizedJob | None = None
    error: str | None = None
    error_field: str | None = None
    raw_job: RawJob | None = None
    warnings: list[str] = Field(default_factory=list)

    @classmethod
    def ok(cls, job: NormalizedJob, raw_job: RawJob | None = None, warnings: list[str] | None = None) -> JobParseResult:
        """Construct a successful parse result."""
        return cls(success=True, job=job, raw_job=raw_job, warnings=warnings or [])

    @classmethod
    def fail(
        cls,
        error: str,
        raw_job: RawJob | None = None,
        error_field: str | None = None,
    ) -> JobParseResult:
        """Construct a failed parse result."""
        return cls(
            success=False,
            error=error,
            error_field=error_field,
            raw_job=raw_job,
        )


# ── Validation Result ─────────────────────────────────────────────────────────

class JobValidationResult(BaseModel):
    """
    Outcome returned by :class:`~app.providers.base.validator.JobValidator`.

    On success, ``valid=True``.
    On failure, ``valid=False`` and ``violations`` lists all rule breaches.
    """

    valid: bool
    violations: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    job: NormalizedJob | None = None

    @classmethod
    def ok(cls, job: NormalizedJob, warnings: list[str] | None = None) -> JobValidationResult:
        """Construct a passing validation result."""
        return cls(valid=True, job=job, warnings=warnings or [])

    @classmethod
    def fail(cls, violations: list[str], job: NormalizedJob | None = None) -> JobValidationResult:
        """Construct a failing validation result."""
        return cls(valid=False, violations=violations, job=job)
