"""
app/providers/remoteok/parser.py
=================================
RemoteOK-specific ``JobParser`` implementation.

RemoteOK API returns a JSON array.  The **first element** is always a metadata
dict (``{"legal": "...", "apiVersion": "..."}``) and must be skipped.  Each
subsequent element is a job posting.

Typical job object shape:
{
    "id":          "remoteok-job-123",
    "epoch":       1699000000,              ← UNIX timestamp
    "date":        "2024-10-25T09:00:00Z",
    "company":     "Acme Corp",
    "company_logo":"https://...",
    "position":    "Senior Python Developer",
    "tags":        ["python", "django", "remote"],
    "logo":        null | "https://...",
    "description": "<p>We are looking…</p>",
    "location":    "Worldwide" | "USA" | null,
    "salary_min":  80000,
    "salary_max":  120000,
    "salary_currency": "USD",
    "url":         "https://remoteok.com/remote-jobs/123",
    "apply_url":   "https://example.com/apply/123"
}
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.providers.base.exceptions import JobParseError
from app.providers.base.models import (
    Currency,
    JobParseResult,
    NormalizedJob,
    RawJob,
    SalaryInfo,
    WorkMode,
)
from app.providers.base.normalizer import NormalizationLayer
from app.providers.base.parser import JobParser
from utils.logger import get_logger

_logger = get_logger(__name__)

PROVIDER_NAME = "remoteok"


class RemoteOKParser(JobParser):
    """
    Parser for raw RemoteOK API job objects.

    Handles:
    - UNIX epoch and ISO-8601 date parsing
    - Salary fields (salary_min / salary_max / salary_currency)
    - Tag-based work mode and category inference
    - Company logo URL extraction
    - Apply URL fallback to listing URL

    Note: ``parse()`` is overridden here so we can inject ``posted_at``
    directly into ``NormalizedJob`` (it's not a ``normalize_job()`` kwarg).
    """

    def __init__(self) -> None:
        super().__init__(provider_name=PROVIDER_NAME)

    # ── Required interface ────────────────────────────────────────────────────

    def _required_fields(self) -> list[str]:
        return ["title", "company"]

    def _extract_fields(self, raw: RawJob) -> dict[str, Any]:
        data = raw.data

        # ── Core identity ─────────────────────────────────────────────────────
        title = (
            data.get("position")
            or data.get("title")
            or ""
        )
        company = data.get("company") or ""

        if not title:
            raise JobParseError(
                PROVIDER_NAME,
                f"Missing job title in payload id={raw.provider_job_id}",
                field="title",
            )
        if not company:
            raise JobParseError(
                PROVIDER_NAME,
                f"Missing company name in payload id={raw.provider_job_id}",
                field="company",
            )

        # ── Description ───────────────────────────────────────────────────────
        description = data.get("description") or ""

        # ── Location ──────────────────────────────────────────────────────────
        location = data.get("location") or "Worldwide"

        # ── Tags ──────────────────────────────────────────────────────────────
        tags: list[str] = []
        raw_tags = data.get("tags") or []
        if isinstance(raw_tags, list):
            tags = [str(t).strip().lower() for t in raw_tags if t]

        # ── URLs ──────────────────────────────────────────────────────────────
        apply_url = (
            data.get("apply_url")
            or data.get("url")
            or raw.source_url
        )
        source_url = data.get("url") or raw.source_url
        company_logo = data.get("company_logo") or data.get("logo")

        return {
            "title": title,
            "company": company,
            "description": description,
            "location": location,
            "tags": tags,
            "apply_url": apply_url,
            "source_url": source_url,
            "company_logo_url": company_logo,
            "extra": {
                "tags": tags,
                "slug": data.get("slug"),
                "remoteok_id": data.get("id"),
                "views": data.get("views"),
                "applications": data.get("applications"),
                "original": bool(data.get("original")),
                "verified": bool(data.get("verified")),
                "featured": bool(data.get("featured")),
            },
        }

    def parse(self, raw: RawJob) -> JobParseResult:
        """
        Full parse pipeline — extends base parse() to inject fields that
        cannot be passed through ``normalize_job()`` (e.g. ``posted_at``).
        """
        result = super().parse(raw)
        if not result.success or result.job is None:
            return result

        data = raw.data
        job = result.job

        # Inject posted_at (not a normalize_job parameter)
        posted_at = self._parse_posted_date(data)
        if posted_at is not None:
            job = job.model_copy(update={"posted_at": posted_at})

        return JobParseResult.ok(job=job, raw_job=raw, warnings=result.warnings)

    def _post_process(self, job: NormalizedJob, raw: RawJob) -> NormalizedJob:
        """Attach salary, categories, logo and force work_mode=REMOTE."""
        data = raw.data

        # Salary
        salary = self._build_salary(data)

        # Tags in lowercase for skills
        raw_tags = data.get("tags") or []
        tags_lower: list[str] = []
        if isinstance(raw_tags, list):
            tags_lower = [str(t).strip().lower() for t in raw_tags if t]

        updates: dict[str, Any] = {
            "work_mode": WorkMode.REMOTE,  # RemoteOK is exclusively remote
            "categories": tags_lower[:10],
            "skills": tags_lower,
            "company_logo_url": NormalizationLayer.clean_url(
                data.get("company_logo") or data.get("logo")
            ),
        }
        if salary is not None:
            updates["salary"] = salary

        return job.model_copy(update=updates)

    # ── Private helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _build_salary(data: dict[str, Any]) -> SalaryInfo | None:
        """Build a ``SalaryInfo`` from RemoteOK's structured salary fields."""
        sal_min = data.get("salary_min")
        sal_max = data.get("salary_max")
        currency_raw = data.get("salary_currency") or "USD"

        # Map currency string to Currency enum
        _map: dict[str, Currency] = {
            "USD": Currency.USD,
            "EUR": Currency.EUR,
            "GBP": Currency.GBP,
            "INR": Currency.INR,
            "CAD": Currency.CAD,
            "AUD": Currency.AUD,
            "SGD": Currency.SGD,
        }
        currency = _map.get(str(currency_raw).upper(), Currency.OTHER)

        try:
            sal_min_f = float(sal_min) if sal_min is not None else None
            sal_max_f = float(sal_max) if sal_max is not None else None
        except (TypeError, ValueError):
            sal_min_f = sal_max_f = None

        if sal_min_f is None and sal_max_f is None:
            return None

        # Sanity: ensure min ≤ max
        if sal_min_f is not None and sal_max_f is not None:
            if sal_min_f > sal_max_f:
                sal_min_f, sal_max_f = sal_max_f, sal_min_f

        return SalaryInfo(
            minimum=sal_min_f,
            maximum=sal_max_f,
            currency=currency,
            period="yearly",
            raw_text=(
                f"{currency_raw} {sal_min_f}–{sal_max_f}"
                if sal_min_f and sal_max_f
                else str(sal_min_f or sal_max_f)
            ),
        )

    @staticmethod
    def _parse_posted_date(data: dict[str, Any]) -> datetime | None:
        """Parse epoch or ISO date from RemoteOK payload."""
        epoch = data.get("epoch")
        if epoch is not None:
            try:
                return datetime.fromtimestamp(float(epoch), tz=UTC)
            except (TypeError, ValueError, OSError):
                pass

        date_str = data.get("date")
        if date_str:
            return NormalizationLayer.parse_date(str(date_str))

        return None
