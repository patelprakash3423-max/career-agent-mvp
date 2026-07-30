"""
app/providers/wellfound/parser.py
==================================
Wellfound (AngelList Talent) job parser.

Wellfound exposes a public GraphQL API at https://wellfound.com/graphql.
Each job node in the response follows this shape:

{
  "id":        "Job_12345",
  "slug":      "acme-corp-senior-python-engineer",
  "title":     "Senior Python Engineer",
  "url":       "https://wellfound.com/jobs/12345-senior-python-engineer",
  "remote":    true,
  "description": "<p>…</p>",
  "jobType":   "full_time",
  "createdAt": "2024-01-15T10:00:00Z",
  "locationNames": ["San Francisco, CA", "Remote"],
  "salary": {
    "min": 120000,
    "max": 180000,
    "currency": "USD",
    "equity": false
  },
  "startup": {
    "id":        "Startup_789",
    "name":      "Acme Corp",
    "slug":      "acme-corp",
    "logoUrl":   "https://photos.wellfound.com/...",
    "websiteUrl": "https://acme.com"
  },
  "tags": [
    {"id": "Tag_1", "name": "Python"},
    {"id": "Tag_2", "name": "AWS"}
  ]
}
"""

from __future__ import annotations

from typing import Any

from app.providers.base.exceptions import JobParseError
from app.providers.base.models import (
    Currency,
    JobParseResult,
    JobType,
    NormalizedJob,
    RawJob,
    SalaryInfo,
    WorkMode,
)
from app.providers.base.normalizer import NormalizationLayer
from app.providers.base.parser import JobParser
from utils.logger import get_logger

_logger = get_logger(__name__)

PROVIDER_NAME = "wellfound"

# Map Wellfound jobType strings → JobType enum
_JOB_TYPE_MAP: dict[str, JobType] = {
    "full_time": JobType.FULL_TIME,
    "fulltime": JobType.FULL_TIME,
    "part_time": JobType.PART_TIME,
    "parttime": JobType.PART_TIME,
    "contract": JobType.CONTRACT,
    "contractor": JobType.CONTRACT,
    "internship": JobType.INTERNSHIP,
    "intern": JobType.INTERNSHIP,
    "co-op": JobType.INTERNSHIP,
}

_CURRENCY_MAP: dict[str, Currency] = {
    "USD": Currency.USD,
    "EUR": Currency.EUR,
    "GBP": Currency.GBP,
    "INR": Currency.INR,
    "CAD": Currency.CAD,
    "AUD": Currency.AUD,
    "SGD": Currency.SGD,
}


class WellfoundParser(JobParser):
    """
    Parser for raw Wellfound GraphQL job nodes.

    Handles:
    - Nested startup (company) object extraction
    - Structured salary (min/max/currency)
    - Tag objects → skills list
    - locationNames array → location string + work_mode inference
    - jobType string → JobType enum
    - createdAt ISO date → posted_at
    """

    def __init__(self) -> None:
        super().__init__(provider_name=PROVIDER_NAME)

    # ── Required interface ────────────────────────────────────────────────────

    def _required_fields(self) -> list[str]:
        return ["title", "company"]

    def _extract_fields(self, raw: RawJob) -> dict[str, Any]:
        data = raw.data

        # ── Company (startup) ─────────────────────────────────────────────────
        startup = data.get("startup") or {}
        company = (
            startup.get("name")
            or data.get("companyName")
            or data.get("company")
            or ""
        )

        # ── Title ─────────────────────────────────────────────────────────────
        title = data.get("title") or data.get("name") or ""

        if not title:
            raise JobParseError(
                PROVIDER_NAME,
                f"Missing job title in payload id={raw.provider_job_id}",
                field="title",
            )
        if not company:
            raise JobParseError(
                PROVIDER_NAME,
                f"Missing company in payload id={raw.provider_job_id}",
                field="company",
            )

        # ── Description ───────────────────────────────────────────────────────
        description = data.get("description") or data.get("descriptionHtml") or ""

        # ── Location ──────────────────────────────────────────────────────────
        location_names: list[str] = data.get("locationNames") or []
        location = ", ".join(location_names) if location_names else None

        # ── Job type ──────────────────────────────────────────────────────────
        job_type_raw = (data.get("jobType") or "").lower().replace("-", "_")

        # ── Tags / Skills ──────────────────────────────────────────────────────
        raw_tags = data.get("tags") or []
        tags: list[str] = []
        if isinstance(raw_tags, list):
            for tag in raw_tags:
                if isinstance(tag, dict):
                    name = tag.get("name") or tag.get("displayName") or ""
                elif isinstance(tag, str):
                    name = tag
                else:
                    name = ""
                if name:
                    tags.append(name.lower().strip())

        # ── URLs ──────────────────────────────────────────────────────────────
        apply_url = (
            data.get("applyUrl")
            or data.get("apply_url")
            or data.get("url")
            or raw.source_url
        )
        source_url = data.get("url") or raw.source_url
        company_logo = startup.get("logoUrl") or data.get("companyLogoUrl")
        company_website = startup.get("websiteUrl") or startup.get("website")

        return {
            "title": title,
            "company": company,
            "description": description,
            "location": location,
            "tags": tags,
            "job_type_raw": job_type_raw,
            "apply_url": apply_url,
            "source_url": source_url,
            "company_logo_url": company_logo,
            "company_website": company_website,
            "extra": {
                "wellfound_id": data.get("id"),
                "startup_id": startup.get("id"),
                "startup_slug": startup.get("slug"),
                "equity": (data.get("salary") or {}).get("equity"),
                "highlights": data.get("highlights"),
                "remote": data.get("remote"),
            },
        }

    def parse(self, raw: RawJob) -> JobParseResult:
        """Extend base parse to inject posted_at and structured salary."""
        result = super().parse(raw)
        if not result.success or result.job is None:
            return result

        data = raw.data
        job = result.job
        updates: dict[str, Any] = {}

        # posted_at
        posted_at = NormalizationLayer.parse_date(
            data.get("createdAt") or data.get("created_at") or data.get("postedAt")
        )
        if posted_at is not None:
            updates["posted_at"] = posted_at

        # Salary
        salary = self._build_salary(data)
        if salary is not None:
            updates["salary"] = salary

        if updates:
            job = job.model_copy(update=updates)

        return JobParseResult.ok(job=job, raw_job=raw, warnings=result.warnings)

    def _post_process(self, job: NormalizedJob, raw: RawJob) -> NormalizedJob:
        """Set work_mode, job_type, skills, company logo, and website."""
        data = raw.data
        updates: dict[str, Any] = {}

        # Work mode
        is_remote = data.get("remote") is True
        location_names: list[str] = data.get("locationNames") or []
        location_text = " ".join(location_names).lower()

        if is_remote or "remote" in location_text:
            updates["work_mode"] = WorkMode.REMOTE
        elif "hybrid" in location_text:
            updates["work_mode"] = WorkMode.HYBRID

        # Job type
        job_type_raw = (data.get("jobType") or "").lower().replace("-", "_")
        job_type = _JOB_TYPE_MAP.get(job_type_raw, JobType.UNKNOWN)
        if job_type != JobType.UNKNOWN:
            updates["job_type"] = job_type

        # Skills — always override heuristic extraction with explicit tags
        raw_tags = data.get("tags") or []
        tag_skills: list[str] = []
        if isinstance(raw_tags, list):
            for tag in raw_tags:
                if isinstance(tag, dict):
                    name = tag.get("name") or tag.get("displayName") or ""
                elif isinstance(tag, str):
                    name = tag
                else:
                    name = ""
                if name:
                    tag_skills.append(name.lower().strip())
        # Always set skills from tags (empty list when no tags)
        updates["skills"] = tag_skills

        # Company logo and website
        startup = data.get("startup") or {}
        logo = startup.get("logoUrl") or data.get("companyLogoUrl")
        if logo:
            updates["company_logo_url"] = NormalizationLayer.clean_url(logo)

        website = startup.get("websiteUrl") or startup.get("website")
        if website:
            updates["company_website"] = website

        if updates:
            job = job.model_copy(update=updates)

        return job

    # ── Private helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _build_salary(data: dict[str, Any]) -> SalaryInfo | None:
        """Build a ``SalaryInfo`` from Wellfound's nested salary object."""
        salary_data = data.get("salary") or data.get("compensation")
        if not salary_data or not isinstance(salary_data, dict):
            return None

        sal_min = salary_data.get("min") or salary_data.get("minimum")
        sal_max = salary_data.get("max") or salary_data.get("maximum")
        currency_raw = salary_data.get("currency") or "USD"
        currency = _CURRENCY_MAP.get(str(currency_raw).upper(), Currency.OTHER)

        try:
            sal_min_f = float(sal_min) if sal_min is not None else None
            sal_max_f = float(sal_max) if sal_max is not None else None
        except (TypeError, ValueError):
            return None

        if sal_min_f is None and sal_max_f is None:
            return None

        # Sanity
        if sal_min_f is not None and sal_max_f is not None:
            if sal_min_f > sal_max_f:
                sal_min_f, sal_max_f = sal_max_f, sal_min_f

        return SalaryInfo(
            minimum=sal_min_f,
            maximum=sal_max_f,
            currency=currency,
            period="yearly",
            raw_text=f"{currency_raw} {sal_min_f}–{sal_max_f}",
        )
