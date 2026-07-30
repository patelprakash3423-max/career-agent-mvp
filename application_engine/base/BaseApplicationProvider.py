r"""
application_engine/base/BaseApplicationProvider.py
====================================================
BaseApplicationProvider — the mandatory interface every ATS adapter must implement.

Architecture
------------
Every ATS provider (Greenhouse, Lever, Ashby, Workday, Teamtailor) subclasses
``BaseApplicationProvider`` and implements exactly:

  ``provider_name``   — lowercase slug, e.g. "greenhouse"
  ``url_patterns``    — list of URL regex patterns this provider handles
  ``apply()``         — run the full automation pipeline for one application

The base class provides:
  - Structured logging via get_logger()
  - Step timing via _time_step() context manager
  - Screenshot capture hooks before/after each major step
  - CAPTCHA detection trigger (delegates to CaptchaDetector)
  - Retry integration hooks

Concrete providers only implement ``apply()`` — no retry logic, no screenshot
service wiring, no CAPTCHA polling in the provider itself. Those concerns stay
in the browser layer and RetryManager.

Usage
-----
    @registry.register("greenhouse")
    class GreenhouseProvider(BaseApplicationProvider):
        @property
        def provider_name(self) -> str:
            return "greenhouse"

        @property
        def url_patterns(self) -> list[str]:
            return [r"boards\.greenhouse\.io", r"grnh\.se"]

        async def apply(self, context, page) -> ApplicationResult:
            ...
"""

from __future__ import annotations

import abc
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import re
import time
from typing import TYPE_CHECKING, Any

from application_engine.base.ApplicationContext import ApplicationContext
from application_engine.base.ApplicationResult import (
    ApplicationResult,
    ApplicationStepResult,
    StepName,
)
from utils.logger import get_logger

if TYPE_CHECKING:
    from playwright.async_api import Page


_logger = get_logger(__name__)


class BaseApplicationProvider(abc.ABC):
    """
    Abstract base class for all ATS application providers.

    Every concrete provider must implement:
    - ``provider_name`` property
    - ``url_patterns`` property
    - ``apply(context, page)`` coroutine

    The base provides helpers for step timing, logging, and screenshot hooks.
    """

    # ── Abstract interface ────────────────────────────────────────────────────

    @property
    @abc.abstractmethod
    def provider_name(self) -> str:
        """Unique lowercase slug: 'greenhouse', 'lever', 'ashby', …"""

    @property
    @abc.abstractmethod
    def url_patterns(self) -> list[str]:
        """
        List of regex patterns (matched against apply_url) that this
        provider can handle.

        Example: [r"boards\\.greenhouse\\.io", r"grnh\\.se"]
        """

    @abc.abstractmethod
    async def apply(
        self,
        context: ApplicationContext,
        page: Page,
    ) -> ApplicationResult:
        """
        Run the full application automation for this ATS.

        Parameters
        ----------
        context:
            Immutable ApplicationContext with candidate data, documents,
            job info, and browser settings.
        page:
            A live Playwright ``Page`` object already navigated to
            ``context.job.apply_url`` (or the pre-navigation page if
            the provider prefers to handle navigation itself).

        Returns
        -------
        ApplicationResult
            Always returned — never raises. Failures are captured in the result.
        """

    # ── URL matching ──────────────────────────────────────────────────────────

    def can_handle(self, url: str) -> bool:
        """
        Return True if this provider can handle the given application URL.

        Tries each pattern in ``url_patterns`` as a regex search.
        """
        for pattern in self.url_patterns:
            try:
                if re.search(pattern, url, re.IGNORECASE):
                    return True
            except re.error:
                _logger.warning(
                    "provider_invalid_url_pattern",
                    provider=self.provider_name,
                    pattern=pattern,
                )
        return False

    # ── Step timing context manager ───────────────────────────────────────────

    @asynccontextmanager
    async def _time_step(
        self,
        step: StepName,
        context: ApplicationContext,
        *,
        skip_on_none_page: bool = False,
    ) -> AsyncIterator[dict[str, Any]]:
        """
        Async context manager that measures wall-clock time for a step and
        emits a structured log line on entry and exit.

        Usage::

            async with self._time_step(StepName.UPLOAD_RESUME, ctx) as meta:
                # do work ...
                meta["screenshot"] = screenshot_path   # optional

        The dict ``meta`` can be used to pass optional data (e.g. screenshot
        paths) back to the caller without changing the method signature.
        """
        start = time.monotonic()
        meta: dict[str, Any] = {}
        _logger.debug(
            "application_step_start",
            provider=self.provider_name,
            step=step.value,
            job_id=context.job.job_id,
            context_id=context.context_id,
        )
        try:
            yield meta
        finally:
            elapsed_ms = (time.monotonic() - start) * 1000
            meta["duration_ms"] = elapsed_ms
            _logger.debug(
                "application_step_end",
                provider=self.provider_name,
                step=step.value,
                job_id=context.job.job_id,
                context_id=context.context_id,
                duration_ms=round(elapsed_ms, 1),
            )

    # ── Logging helpers ───────────────────────────────────────────────────────

    def _log_step_ok(
        self,
        step: StepName,
        context: ApplicationContext,
        *,
        message: str = "",
        duration_ms: float = 0.0,
    ) -> None:
        _logger.info(
            "application_step_success",
            provider=self.provider_name,
            step=step.value,
            job_id=context.job.job_id,
            company=context.job.company,
            message=message,
            duration_ms=round(duration_ms, 1),
        )

    def _log_step_fail(
        self,
        step: StepName,
        context: ApplicationContext,
        *,
        error: str,
        duration_ms: float = 0.0,
    ) -> None:
        _logger.error(
            "application_step_failed",
            provider=self.provider_name,
            step=step.value,
            job_id=context.job.job_id,
            company=context.job.company,
            error=error,
            duration_ms=round(duration_ms, 1),
        )

    def _log_step_skip(
        self,
        step: StepName,
        context: ApplicationContext,
        *,
        reason: str = "",
    ) -> None:
        _logger.info(
            "application_step_skipped",
            provider=self.provider_name,
            step=step.value,
            job_id=context.job.job_id,
            reason=reason,
        )

    # ── Result builders ───────────────────────────────────────────────────────

    def _success(
        self,
        context: ApplicationContext,
        steps: list[ApplicationStepResult],
        *,
        confirmation_number: str | None = None,
        confirmation_url: str | None = None,
        duration_ms: float = 0.0,
        screenshots: list[Any] | None = None,
    ) -> ApplicationResult:
        _logger.info(
            "application_submitted",
            provider=self.provider_name,
            job_id=context.job.job_id,
            company=context.job.company,
            title=context.job.title,
            confirmation=confirmation_number,
        )
        return ApplicationResult.success(
            context_id=context.context_id,
            job_id=context.job.job_id,
            provider=self.provider_name,
            company=context.job.company,
            title=context.job.title,
            apply_url=context.job.apply_url,
            steps=steps,
            confirmation_number=confirmation_number,
            confirmation_url=confirmation_url,
            run_id=context.job.run_id,
            screenshots=screenshots or [],
            duration_ms=duration_ms,
        )

    def _failed(
        self,
        context: ApplicationContext,
        steps: list[ApplicationStepResult],
        *,
        error: str,
        retryable: bool = False,
        duration_ms: float = 0.0,
        screenshots: list[Any] | None = None,
    ) -> ApplicationResult:
        _logger.error(
            "application_failed",
            provider=self.provider_name,
            job_id=context.job.job_id,
            company=context.job.company,
            error=error,
            retryable=retryable,
        )
        return ApplicationResult.failed(
            context_id=context.context_id,
            job_id=context.job.job_id,
            provider=self.provider_name,
            company=context.job.company,
            title=context.job.title,
            apply_url=context.job.apply_url,
            error=error,
            steps=steps,
            retryable=retryable,
            run_id=context.job.run_id,
            screenshots=screenshots or [],
            duration_ms=duration_ms,
        )

    def _pending_manual(
        self,
        context: ApplicationContext,
        steps: list[ApplicationStepResult],
        *,
        reason: str,
        saved_browser_state: str | None = None,
        duration_ms: float = 0.0,
        screenshots: list[Any] | None = None,
    ) -> ApplicationResult:
        _logger.warning(
            "application_pending_manual",
            provider=self.provider_name,
            job_id=context.job.job_id,
            reason=reason,
        )
        return ApplicationResult.pending_manual(
            context_id=context.context_id,
            job_id=context.job.job_id,
            provider=self.provider_name,
            company=context.job.company,
            title=context.job.title,
            apply_url=context.job.apply_url,
            reason=reason,
            saved_browser_state=saved_browser_state,
            steps=steps,
            run_id=context.job.run_id,
            screenshots=screenshots or [],
            duration_ms=duration_ms,
        )

    def _skipped(
        self,
        context: ApplicationContext,
        *,
        reason: str,
    ) -> ApplicationResult:
        _logger.info(
            "application_skipped",
            provider=self.provider_name,
            job_id=context.job.job_id,
            reason=reason,
        )
        return ApplicationResult.skipped(
            context_id=context.context_id,
            job_id=context.job.job_id,
            provider=self.provider_name,
            company=context.job.company,
            title=context.job.title,
            apply_url=context.job.apply_url,
            reason=reason,
            run_id=context.job.run_id,
        )

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(provider={self.provider_name!r})"
