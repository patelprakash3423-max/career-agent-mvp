"""
app/providers/base/normalizer.py
=================================
``NormalizationLayer`` — shared utility functions that transform messy,
provider-specific raw values into the clean, canonical types expected by
:class:`~app.providers.base.models.NormalizedJob`.

The normalisation layer is provider-agnostic.  Each provider's parser calls
into it; none of the normalisation logic lives inside individual providers.

Key responsibilities
--------------------
1. Strip HTML from description fields.
2. Parse / normalise salary strings into :class:`~app.providers.base.models.SalaryInfo`.
3. Infer :class:`~app.providers.base.models.JobType` from free-text strings.
4. Infer :class:`~app.providers.base.models.WorkMode` from location / title / tags.
5. Infer :class:`~app.providers.base.models.ExperienceLevel` from text.
6. Parse date strings into ``datetime`` objects.
7. Extract skills / keywords from description text.
8. Normalise URL fields (strip tracking params, etc.).
9. Generate the deduplication fingerprint for a job.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import re
from typing import Any
import unicodedata
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from app.providers.base.models import (
    Currency,
    ExperienceLevel,
    JobType,
    SalaryInfo,
    WorkMode,
)
from utils.logger import get_logger

_logger = get_logger(__name__)

# ── Compiled patterns — built once at import time ─────────────────────────────

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_WHITESPACE_RE = re.compile(r"\s{2,}")
_CURRENCY_SYMBOL_RE = re.compile(r"[$€£₹¥₩]")
_SALARY_RANGE_RE = re.compile(
    r"(?P<min>[\d,]+(?:\.\d+)?)\s*[-–—]+\s*[^\d]*(?P<max>[\d,]+(?:\.\d+)?)",
    re.IGNORECASE,
)
_SALARY_SINGLE_RE = re.compile(r"(?P<amount>[\d,]+(?:\.\d+)?)")
_SALARY_MULTIPLIER_RE = re.compile(r"(\d+(?:\.\d+)?)\s*k\b", re.IGNORECASE)

# Keyword maps for enum inference
_JOB_TYPE_KEYWORDS: dict[JobType, list[str]] = {
    JobType.FULL_TIME: ["full-time", "full time", "permanent", "regular"],
    JobType.PART_TIME: ["part-time", "part time"],
    JobType.CONTRACT: ["contract", "contractor", "consulting", "freelance", "gig"],
    JobType.INTERNSHIP: ["intern", "internship", "trainee"],
    JobType.TEMPORARY: ["temp ", "temporary", "seasonal"],
}
_WORK_MODE_KEYWORDS: dict[WorkMode, list[str]] = {
    WorkMode.REMOTE: ["remote", "work from home", "wfh", "distributed", "anywhere"],
    WorkMode.HYBRID: ["hybrid", "flexible"],
    WorkMode.ON_SITE: ["on-site", "onsite", "on site", "in-office", "in office"],
}
_EXP_KEYWORDS: dict[ExperienceLevel, list[str]] = {
    ExperienceLevel.ENTRY: ["entry level", "entry-level", "junior", "graduate", "fresher", "0-1 year"],
    ExperienceLevel.MID: ["mid level", "mid-level", "2-4 years", "3-5 years"],
    ExperienceLevel.SENIOR: ["senior", "sr.", "5+ years", "6+ years", "7+ years", "8+ years"],
    ExperienceLevel.LEAD: ["lead", "principal", "staff", "architect"],
    ExperienceLevel.EXECUTIVE: ["director", "vp", "vice president", "c-level", "cto", "ceo", "cpo"],
}
_CURRENCY_MAP: dict[str, Currency] = {
    "$": Currency.USD,
    "usd": Currency.USD,
    "€": Currency.EUR,
    "eur": Currency.EUR,
    "£": Currency.GBP,
    "gbp": Currency.GBP,
    "₹": Currency.INR,
    "inr": Currency.INR,
    "cad": Currency.CAD,
    "aud": Currency.AUD,
    "sgd": Currency.SGD,
    "aed": Currency.AED,
}
_TRACKING_PARAMS = frozenset(
    ["utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "source"]
)


class NormalizationLayer:
    """
    Stateless collection of normalisation helpers.

    All methods are classmethods so they can be called without instantiation,
    but the class provides a convenient namespace and is easily injectable
    for testing.
    """

    # ── Text ──────────────────────────────────────────────────────────────────

    @classmethod
    def strip_html(cls, raw: str | None) -> str:
        """
        Remove all HTML tags and clean up whitespace.

        Returns an empty string for ``None`` input.
        """
        if not raw:
            return ""
        text = _HTML_TAG_RE.sub(" ", raw)
        text = _MULTI_WHITESPACE_RE.sub(" ", text)
        return text.strip()

    @classmethod
    def normalize_text(cls, raw: str | None, *, max_length: int | None = None) -> str:
        """
        Unicode-normalise, strip, and optionally truncate a string.

        Converts to NFC unicode form, strips surrounding whitespace, and
        collapses internal multi-space runs.
        """
        if not raw:
            return ""
        text = unicodedata.normalize("NFC", raw)
        text = _MULTI_WHITESPACE_RE.sub(" ", text).strip()
        if max_length and len(text) > max_length:
            text = text[:max_length]
        return text

    # ── Salary ────────────────────────────────────────────────────────────────

    @classmethod
    def parse_salary(
        cls,
        raw: str | None,
        *,
        currency_hint: str | None = None,
    ) -> SalaryInfo | None:
        """
        Parse a salary string into a :class:`~app.providers.base.models.SalaryInfo`.

        Handles:
        - ``"$80,000 - $120,000 per year"``
        - ``"£45k – £55k"``
        - ``"₹15 LPA"``
        - ``"Competitive"`` → returns ``None``

        Returns ``None`` when the string cannot be meaningfully parsed.
        """
        if not raw:
            return None

        raw_lower = raw.lower().strip()
        raw_text = raw.strip()

        # Non-parseable competitive/negotiable strings
        non_parseable = {"competitive", "negotiable", "market rate", "tbd", "n/a", "not specified"}
        if raw_lower in non_parseable or len(raw_lower) < 3:
            return None

        # Detect currency
        currency = Currency.OTHER
        for symbol, curr in _CURRENCY_MAP.items():
            if symbol in raw_lower:
                currency = curr
                break
        if currency == Currency.OTHER and currency_hint:
            currency = _CURRENCY_MAP.get(currency_hint.lower(), Currency.OTHER)

        # Expand "k" shorthand (e.g., 80k → 80000)
        expanded = _SALARY_MULTIPLIER_RE.sub(
            lambda m: str(int(float(m.group(1)) * 1000)), raw_lower
        )

        # Detect period
        period = "yearly"
        if any(w in raw_lower for w in ["hour", "/hr", "/h"]):
            period = "hourly"
        elif any(w in raw_lower for w in ["month", "/mo"]):
            period = "monthly"
        elif any(w in raw_lower for w in ["week", "/wk"]):
            period = "weekly"

        # Parse range
        match = _SALARY_RANGE_RE.search(expanded)
        if match:
            try:
                minimum = float(match.group("min").replace(",", ""))
                maximum = float(match.group("max").replace(",", ""))
                return SalaryInfo(
                    minimum=minimum,
                    maximum=maximum,
                    currency=currency,
                    period=period,
                    raw_text=raw_text,
                )
            except (ValueError, TypeError):
                pass

        # Parse single value
        match_single = _SALARY_SINGLE_RE.search(expanded)
        if match_single:
            try:
                amount = float(match_single.group("amount").replace(",", ""))
                return SalaryInfo(
                    minimum=amount,
                    maximum=amount,
                    currency=currency,
                    period=period,
                    raw_text=raw_text,
                )
            except (ValueError, TypeError):
                pass

        return None

    # ── Enum Inference ────────────────────────────────────────────────────────

    @classmethod
    def infer_job_type(cls, raw: str | None) -> JobType:
        """
        Infer :class:`~app.providers.base.models.JobType` from a free-text string.

        Falls back to :attr:`JobType.UNKNOWN` when no keyword matches.
        """
        if not raw:
            return JobType.UNKNOWN
        text = raw.lower()
        for job_type, keywords in _JOB_TYPE_KEYWORDS.items():
            if any(kw in text for kw in keywords):
                return job_type
        return JobType.UNKNOWN

    @classmethod
    def infer_work_mode(
        cls,
        location: str | None = None,
        title: str | None = None,
        tags: list[str] | None = None,
        description: str | None = None,
    ) -> WorkMode:
        """
        Infer :class:`~app.providers.base.models.WorkMode` from location,
        title, tags, and/or description text.
        """
        combined = " ".join(
            filter(None, [location, title, " ".join(tags or []), description or ""])
        ).lower()

        for mode, keywords in _WORK_MODE_KEYWORDS.items():
            if any(kw in combined for kw in keywords):
                return mode
        return WorkMode.UNKNOWN

    @classmethod
    def infer_experience_level(
        cls,
        title: str | None = None,
        description: str | None = None,
    ) -> ExperienceLevel:
        """
        Infer :class:`~app.providers.base.models.ExperienceLevel` from job
        title and/or description.
        """
        combined = " ".join(filter(None, [title, description])).lower()
        for level, keywords in _EXP_KEYWORDS.items():
            if any(kw in combined for kw in keywords):
                return level
        return ExperienceLevel.UNKNOWN

    # ── Dates ─────────────────────────────────────────────────────────────────

    @classmethod
    def parse_date(cls, raw: str | None) -> datetime | None:
        """
        Parse a date string into a UTC ``datetime``.

        Tries ISO-8601 first, then ``dateutil.parser`` for natural-language
        formats, then returns ``None`` on failure.
        """
        if not raw:
            return None
        # ISO 8601
        for fmt in (
            "%Y-%m-%dT%H:%M:%SZ",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%dT%H:%M:%S%z",
            "%Y-%m-%d",
        ):
            try:
                return datetime.strptime(raw.strip(), fmt)
            except ValueError:
                continue
        # Fallback: dateutil
        try:
            from dateutil import parser as dateutil_parser  # type: ignore[import]
            return dateutil_parser.parse(raw.strip(), fuzzy=True)
        except Exception:
            _logger.debug("date_parse_failed", raw=raw)
            return None

    # ── URL Utilities ─────────────────────────────────────────────────────────

    @classmethod
    def clean_url(cls, raw: str | None) -> str | None:
        """
        Clean a URL by removing tracking query parameters.

        Returns ``None`` for blank or unparseable inputs.
        """
        if not raw:
            return None
        raw = raw.strip()
        try:
            parsed = urlparse(raw)
            if not parsed.scheme or not parsed.netloc:
                return raw  # Relative or already clean
            qs = parse_qs(parsed.query, keep_blank_values=False)
            qs_clean = {k: v for k, v in qs.items() if k.lower() not in _TRACKING_PARAMS}
            cleaned = urlunparse(
                parsed._replace(query=urlencode(qs_clean, doseq=True))
            )
            return cleaned
        except Exception:
            return raw

    # ── Skills Extraction ─────────────────────────────────────────────────────

    @classmethod
    def extract_skills(
        cls,
        description: str | None,
        *,
        skill_vocabulary: list[str] | None = None,
    ) -> list[str]:
        """
        Extract skill keywords from a job description.

        When ``skill_vocabulary`` is provided, only return skills present in
        that vocabulary.  Otherwise return a basic heuristic extraction.

        This is a lightweight baseline; callers can swap in an NLP-based
        extractor without changing the interface.
        """
        if not description:
            return []

        text = cls.strip_html(description).lower()

        if skill_vocabulary:
            return sorted({
                skill
                for skill in skill_vocabulary
                if re.search(r"\b" + re.escape(skill.lower()) + r"\b", text)
            })

        # Heuristic: extract capitalised multi-word tokens that look like tech names
        tokens = re.findall(r"\b[A-Z][a-zA-Z0-9#+.\-]{1,30}\b", description)
        # Basic dedup and filter common English words
        _stop = {"The", "We", "Our", "You", "This", "In", "An", "Or", "And", "For"}
        return sorted({t for t in tokens if t not in _stop})[:50]

    # ── Fingerprint ───────────────────────────────────────────────────────────

    @classmethod
    def generate_fingerprint(
        cls,
        provider_name: str,
        provider_job_id: str,
        title: str,
        company: str,
    ) -> str:
        """
        Generate a deterministic SHA-256 fingerprint for deduplication.

        The fingerprint is derived from the four most stable identifying
        fields so that minor description edits do not create false duplicates.

        Returns
        -------
        str
            64-character lowercase hex digest.
        """
        raw = "|".join(
            [
                provider_name.lower().strip(),
                provider_job_id.strip(),
                cls.normalize_text(title).lower(),
                cls.normalize_text(company).lower(),
            ]
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    # ── Full Normalization Pipeline ───────────────────────────────────────────

    @classmethod
    def normalize_job(
        cls,
        provider_name: str,
        provider_job_id: str,
        title: str,
        company: str,
        description: str | None = None,
        location: str | None = None,
        apply_url: str | None = None,
        source_url: str | None = None,
        salary_raw: str | None = None,
        job_type_raw: str | None = None,
        tags: list[str] | None = None,
        extra: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """
        Run the full normalisation pipeline and return a dict that can be
        unpacked into :class:`~app.providers.base.models.NormalizedJob`.

        Individual provider parsers call this, add provider-specific fields,
        and then construct the ``NormalizedJob`` themselves.
        """
        clean_title = cls.normalize_text(title, max_length=500)
        clean_company = cls.normalize_text(company, max_length=500)
        clean_description = cls.strip_html(description)
        fingerprint = cls.generate_fingerprint(
            provider_name, provider_job_id, clean_title, clean_company
        )
        return {
            "provider_name": provider_name,
            "provider_job_id": provider_job_id,
            "fingerprint": fingerprint,
            "title": clean_title,
            "company": clean_company,
            "description": clean_description,
            "description_plain": cls.strip_html(clean_description),
            "location": cls.normalize_text(location),
            "work_mode": cls.infer_work_mode(
                location=location,
                title=title,
                tags=tags,
                description=clean_description,
            ),
            "job_type": cls.infer_job_type(job_type_raw),
            "experience_level": cls.infer_experience_level(title, clean_description),
            "salary": cls.parse_salary(salary_raw),
            "apply_url": cls.clean_url(apply_url),
            "source_url": cls.clean_url(source_url),
            "skills": cls.extract_skills(clean_description),
            "extra": extra or {},
        }
