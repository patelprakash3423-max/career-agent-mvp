"""
application_engine/base/ApplicationContext.py
==============================================
ApplicationContext — the complete, immutable input to every provider adapter.

Carries everything needed to fill and submit a job application:
- Candidate personal profile (name, email, phone, …)
- Document paths (resume, cover letter, portfolio)
- Job metadata (URL, provider, company)
- Runtime browser configuration (headless, timeouts, screenshot path)
- Answer overrides for specific form questions

Constructed once by ApplicationService and passed unchanged through the
entire automation pipeline. Providers must not mutate it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
import uuid

from pydantic import BaseModel, Field, field_validator

# ─────────────────────────────────────────────────────────────────────────────
# Candidate profile
# ─────────────────────────────────────────────────────────────────────────────

class CandidateProfile(BaseModel):
    """
    All personal information the automation engine may need to fill
    application forms. Values come from the user's stored profile —
    never hardcoded.
    """

    model_config = {"extra": "allow"}

    # Identity
    first_name: str
    last_name: str
    email: str
    phone: str | None = None

    # Location
    city: str | None = None
    state: str | None = None
    country: str | None = None
    country_code: str | None = None
    zip_code: str | None = None
    address: str | None = None

    # Professional
    current_company: str | None = None
    current_title: str | None = None
    years_of_experience: float | None = Field(default=None, ge=0)
    linkedin_url: str | None = None
    github_url: str | None = None
    portfolio_url: str | None = None
    website_url: str | None = None

    # Work preferences
    notice_period_days: int | None = Field(default=None, ge=0)
    salary_expectation_min: int | None = Field(default=None, ge=0)
    salary_expectation_max: int | None = Field(default=None, ge=0)
    salary_currency: str = "USD"
    work_authorization: str | None = None
    requires_sponsorship: bool = False
    open_to_remote: bool = True
    open_to_relocation: bool = False

    # Additional
    summary: str | None = None
    extra_answers: dict[str, str] = Field(
        default_factory=dict,
        description="Question label → answer overrides for non-standard form fields.",
    )

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    def get_answer(self, question: str, default: str = "") -> str:
        """
        Retrieve an answer for a form question.

        Checks extra_answers with case-insensitive substring matching,
        then returns ``default``.
        """
        q_lower = question.lower().strip()
        for key, val in self.extra_answers.items():
            if key.lower().strip() in q_lower or q_lower in key.lower().strip():
                return val
        return default


# ─────────────────────────────────────────────────────────────────────────────
# Document paths
# ─────────────────────────────────────────────────────────────────────────────

class ApplicationDocuments(BaseModel):
    """Paths to files that will be uploaded during the application."""

    model_config = {"arbitrary_types_allowed": True}

    resume_path: Path | None = None
    cover_letter_path: Path | None = None
    portfolio_path: Path | None = None
    additional_files: list[Path] = Field(default_factory=list)

    @field_validator("resume_path", "cover_letter_path", "portfolio_path", mode="before")
    @classmethod
    def _coerce_path(cls, v: Any) -> Path | None:
        return Path(v) if v is not None else None

    @field_validator("additional_files", mode="before")
    @classmethod
    def _coerce_paths(cls, v: Any) -> list[Path]:
        if not v:
            return []
        return [Path(p) for p in v]


# ─────────────────────────────────────────────────────────────────────────────
# Job information
# ─────────────────────────────────────────────────────────────────────────────

class JobApplicationInfo(BaseModel):
    """Metadata about the specific job being applied to."""

    model_config = {"extra": "allow"}

    job_id: str
    provider: str             # ATS provider slug: greenhouse, lever, ashby, …
    apply_url: str
    company: str
    title: str
    location: str | None = None
    run_id: str | None = None


# ─────────────────────────────────────────────────────────────────────────────
# Browser / automation settings
# ─────────────────────────────────────────────────────────────────────────────

class BrowserSettings(BaseModel):
    """Runtime browser configuration for a single application attempt."""

    model_config = {"extra": "forbid"}

    headless: bool = True
    browser_type: str = "chromium"      # chromium | firefox | webkit
    user_agent: str | None = None
    viewport_width: int = Field(default=1920, ge=800)
    viewport_height: int = Field(default=1080, ge=600)
    timeout_ms: int = Field(default=30_000, ge=5_000, le=300_000)
    navigation_timeout_ms: int = Field(default=60_000, ge=10_000)
    slow_mo_ms: int = Field(default=0, ge=0)
    screenshot_on_each_step: bool = False
    screenshot_path: str = "./storage/screenshots"
    download_path: str = "./storage/downloads"
    accept_downloads: bool = True
    ignore_https_errors: bool = False
    # Session persistence
    session_storage_path: str | None = None
    cookies_path: str | None = None


# ─────────────────────────────────────────────────────────────────────────────
# Main ApplicationContext
# ─────────────────────────────────────────────────────────────────────────────

class ApplicationContext(BaseModel):
    """
    Complete, immutable input to every ATS provider adapter.

    Constructed once by ApplicationService and passed unchanged to providers.
    """

    model_config = {"arbitrary_types_allowed": True}

    # Core inputs
    candidate: CandidateProfile
    documents: ApplicationDocuments
    job: JobApplicationInfo
    browser: BrowserSettings = Field(default_factory=BrowserSettings)

    # Retry
    max_retries: int = Field(default=3, ge=1, le=10)
    retry_delay_seconds: float = Field(default=2.0, ge=0.5)

    # Metadata
    context_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    extra: dict[str, Any] = Field(default_factory=dict)

    # Submission authorization. ApplicationService refuses to launch a browser
    # unless this is true and the approval identifiers are present.
    approved: bool = False
    approval_request_id: str | None = None
    approved_by: str | None = None
    approved_at: datetime | None = None

    @property
    def provider_slug(self) -> str:
        return self.job.provider.lower().strip()
