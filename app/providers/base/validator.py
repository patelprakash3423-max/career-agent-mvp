"""
app/providers/base/validator.py
================================
``JobValidator`` — business-rule validation for
:class:`~app.providers.base.models.NormalizedJob` objects.

Design
------
``JobValidator`` runs a configurable ruleset against a ``NormalizedJob``
after parsing.  Rules are registered as plain methods decorated with
``@rule`` and execute in declaration order.  All violations are collected
(not short-circuited), so callers get a complete picture of what is wrong.

Built-in Rules
--------------
Rule name               Description
─────────────────────── ─────────────────────────────────────────────────────
require_title           Title must be non-empty.
require_company         Company must be non-empty.
require_apply_url       Apply URL (if present) must be a valid HTTP URL.
title_length            Title must be between 2 and 500 chars.
company_length          Company must be between 2 and 500 chars.
no_spam_keywords        Title/description must not contain spam patterns.
salary_sanity           If salary is set, min must be ≤ max.
posted_date_future      Posted date must not be in the future.

Extensibility
-------------
Providers can subclass ``JobValidator`` and add rules via ``@self.rule()``
in ``__init__``, or override ``_custom_rules()`` to append provider-specific
checks.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import re

from app.providers.base.models import JobValidationResult, NormalizedJob
from utils.logger import get_logger

_logger = get_logger(__name__)

# Spam / low-quality job patterns to reject
_SPAM_PATTERNS = [
    re.compile(r"\b(?:make money fast|work from home - earn|click here)\b", re.IGNORECASE),
    re.compile(r"\b(?:mlm|pyramid|network marketing)\b", re.IGNORECASE),
    re.compile(r"[\$€£]{3,}", re.IGNORECASE),  # Too many currency symbols
]

_GARBAGE_TITLE_PATTERNS = [
    re.compile(r"^\s*(?:pushdown|deep ocean|rock n(?:[^\w]+)?rol)\s*$", re.IGNORECASE),
    re.compile(r"^\s*[a-z]\s*$", re.IGNORECASE),
    re.compile(r"^\s*([a-z])\1{4,}\s*$", re.IGNORECASE),
    re.compile(r"^\s*\d+\s*$"),
]

RuleFunc = Callable[[NormalizedJob], list[str]]


class JobValidator:
    """
    Extensible job validation engine.

    Parameters
    ----------
    provider_name:
        Provider slug — used for logging.
    strict:
        When ``True``, warnings are treated as violations.
        Defaults to ``False``.
    """

    def __init__(self, provider_name: str, *, strict: bool = False) -> None:
        self.provider_name = provider_name
        self.strict = strict
        self._rules: list[tuple[str, RuleFunc]] = []
        self._warning_rules: list[tuple[str, RuleFunc]] = []

        # Register built-in rules
        self._register_builtin_rules()

    # ── Rule Registration ─────────────────────────────────────────────────────

    def add_rule(self, name: str, func: RuleFunc) -> None:
        """
        Register a validation rule function.

        Parameters
        ----------
        name:
            A short identifier for the rule (used in violation messages).
        func:
            A callable that accepts a ``NormalizedJob`` and returns a list of
            violation strings (empty list = passes).
        """
        self._rules.append((name, func))

    def add_warning_rule(self, name: str, func: RuleFunc) -> None:
        """
        Register a warning rule — fails only when ``strict=True``.
        """
        self._warning_rules.append((name, func))

    # ── Core Validation ───────────────────────────────────────────────────────

    def validate(self, job: NormalizedJob) -> JobValidationResult:
        """
        Validate a single :class:`~app.providers.base.models.NormalizedJob`.

        Runs all registered rules (in registration order) and collects
        every violation before returning.  Does not short-circuit.

        Returns
        -------
        JobValidationResult
            Always returned — never raised.
        """
        violations: list[str] = []
        warnings: list[str] = []

        # Hard rules
        for rule_name, rule_func in self._rules:
            try:
                rule_violations = rule_func(job)
                violations.extend(rule_violations)
            except Exception as exc:
                _logger.exception(
                    "validator_rule_error",
                    provider=self.provider_name,
                    rule=rule_name,
                    job_id=job.provider_job_id,
                )
                violations.append(f"Rule '{rule_name}' raised an unexpected error: {exc}")

        # Warning rules
        for rule_name, rule_func in self._warning_rules:
            try:
                rule_violations = rule_func(job)
                if rule_violations:
                    warnings.extend(rule_violations)
                    if self.strict:
                        violations.extend(rule_violations)
            except Exception:
                _logger.exception(
                    "validator_warning_rule_error",
                    provider=self.provider_name,
                    rule=rule_name,
                    job_id=job.provider_job_id,
                )

        if violations:
            _logger.debug(
                "job_validation_failed",
                provider=self.provider_name,
                job_id=job.provider_job_id,
                violation_count=len(violations),
            )
            return JobValidationResult.fail(violations=violations, job=job)

        _logger.debug(
            "job_validation_passed",
            provider=self.provider_name,
            job_id=job.provider_job_id,
            warning_count=len(warnings),
        )
        return JobValidationResult.ok(job=job, warnings=warnings)

    def validate_many(self, jobs: list[NormalizedJob]) -> list[JobValidationResult]:
        """Validate a list of jobs and return all results."""
        return [self.validate(job) for job in jobs]

    # ── Built-in Rules ────────────────────────────────────────────────────────

    def _register_builtin_rules(self) -> None:
        """Register all built-in hard rules."""
        self.add_rule("require_title", self._rule_require_title)
        self.add_rule("require_company", self._rule_require_company)
        self.add_rule("title_length", self._rule_title_length)
        self.add_rule("company_length", self._rule_company_length)
        self.add_rule("salary_sanity", self._rule_salary_sanity)
        self.add_rule("posted_date_future", self._rule_posted_date_future)
        self.add_rule("not_expired", self._rule_not_expired)
        self.add_rule("quality_title", self._rule_quality_title)
        self.add_rule("apply_url_scheme", self._rule_apply_url_scheme)
        # Warning rules
        self.add_warning_rule("no_spam_keywords", self._rule_no_spam_keywords)
        self.add_warning_rule("description_empty", self._rule_description_not_empty)

    @staticmethod
    def _rule_require_title(job: NormalizedJob) -> list[str]:
        if not job.title or not job.title.strip():
            return ["Job title is required and must not be empty."]
        return []

    @staticmethod
    def _rule_require_company(job: NormalizedJob) -> list[str]:
        if not job.company or not job.company.strip():
            return ["Company name is required and must not be empty."]
        return []

    @staticmethod
    def _rule_title_length(job: NormalizedJob) -> list[str]:
        if job.title and (len(job.title) < 2 or len(job.title) > 500):
            return [f"Job title must be 2–500 characters (got {len(job.title)})."]
        return []

    @staticmethod
    def _rule_company_length(job: NormalizedJob) -> list[str]:
        if job.company and (len(job.company) < 2 or len(job.company) > 500):
            return [f"Company name must be 2–500 characters (got {len(job.company)})."]
        return []

    @staticmethod
    def _rule_salary_sanity(job: NormalizedJob) -> list[str]:
        if job.salary and job.salary.minimum is not None and job.salary.maximum is not None:
            if job.salary.minimum > job.salary.maximum:
                return [
                    f"Salary minimum ({job.salary.minimum}) must be ≤ maximum ({job.salary.maximum})."
                ]
        return []

    @staticmethod
    def _rule_posted_date_future(job: NormalizedJob) -> list[str]:
        if job.posted_at:
            now = datetime.now(UTC)
            # Make posted_at timezone-aware if naive
            posted = job.posted_at
            if posted.tzinfo is None:
                posted = posted.replace(tzinfo=UTC)
            if posted > now:
                return [
                    f"Posted date ({job.posted_at.isoformat()}) is in the future."
                ]
        return []

    @staticmethod
    def _rule_not_expired(job: NormalizedJob) -> list[str]:
        if not job.expires_at:
            return []
        expires_at = job.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at < datetime.now(UTC):
            return [f"Job expired at {job.expires_at.isoformat()}."]
        return []

    @staticmethod
    def _rule_quality_title(job: NormalizedJob) -> list[str]:
        title = (job.title or "").strip()
        for pattern in _GARBAGE_TITLE_PATTERNS:
            if pattern.fullmatch(title):
                return [f"Job title failed deterministic quality checks: {title!r}."]
        return []

    @staticmethod
    def _rule_apply_url_scheme(job: NormalizedJob) -> list[str]:
        if job.apply_url:
            if not job.apply_url.startswith(("http://", "https://")):
                return [f"Apply URL must start with http:// or https:// (got: {job.apply_url[:80]})."]
        return []

    @staticmethod
    def _rule_no_spam_keywords(job: NormalizedJob) -> list[str]:
        text = f"{job.title or ''} {job.description_plain or ''}"
        for pattern in _SPAM_PATTERNS:
            if pattern.search(text):
                return [f"Job content matches spam pattern: '{pattern.pattern}'."]
        return []

    @staticmethod
    def _rule_description_not_empty(job: NormalizedJob) -> list[str]:
        if not job.description_plain or len(job.description_plain.strip()) < 50:
            return ["Job description is empty or too short (< 50 characters)."]
        return []

    def __repr__(self) -> str:
        return (
            f"JobValidator("
            f"provider={self.provider_name!r}, "
            f"rules={len(self._rules)}, "
            f"strict={self.strict})"
        )
