"""
app/providers/base/provider.py
================================
``BaseProvider`` — the mandatory interface contract every job provider must
implement.

Architecture
------------
``BaseProvider`` is an abstract class that defines the complete provider
contract.  It also:

- Wires the :class:`~app.providers.base.rate_limiter.RateLimiter` and
  :class:`~app.providers.base.retry.RetryHandler` into the lifecycle.
- Provides concrete ``fetch_jobs()`` pipeline that calls each abstract step.
- Exposes telemetry hooks (``_before_fetch`` / ``_after_fetch``) for logging
  and metrics without coupling providers to observability details.

Provider Interface (must implement)
------------------------------------
``_fetch_raw_jobs(search_params)``
    Perform the actual HTTP call(s) and return a list of ``RawJob`` objects.
    This is where provider-specific HTTP logic lives.

``_get_parser()``
    Return the provider-specific :class:`~app.providers.base.parser.JobParser`
    instance.

``_get_validator()``
    Return the provider-specific :class:`~app.providers.base.validator.JobValidator`
    instance (or the framework default).

``name`` (property)
    Return the unique lowercase slug (e.g., ``"greenhouse"``).

``source_url`` (property)
    Return the canonical URL of the job board.

Provider Lifecycle
------------------
    provider = await GreenhouseProvider.create(config)
    response = await provider.fetch_jobs(search_params={"query": "Python Engineer"})
    await provider.close()

Or use as an async context manager::

    async with GreenhouseProvider(config) as provider:
        response = await provider.fetch_jobs(...)
"""

from __future__ import annotations

import abc
import time
from typing import Any

import httpx

from app.providers.base.config import ProviderConfig
from app.providers.base.duplicate import DuplicateDetector
from app.providers.base.exceptions import (
    ProviderException,
)
from app.providers.base.models import NormalizedJob, RawJob
from app.providers.base.parser import JobParser
from app.providers.base.rate_limiter import RateLimiter
from app.providers.base.response import ProviderResponse
from app.providers.base.retry import RetryHandler
from app.providers.base.validator import JobValidator
from utils.logger import get_logger

_logger = get_logger(__name__)


class BaseProvider(abc.ABC):
    """
    Abstract base class enforcing a uniform interface on every job provider.

    All 20+ providers in this system (Greenhouse, Lever, Workday, etc.)
    must subclass ``BaseProvider`` and implement the abstract interface.
    The framework supplies rate limiting, retry logic, normalisation,
    validation, and duplicate detection — providers only implement
    data fetching and field extraction.

    Parameters
    ----------
    config:
        A :class:`~app.providers.base.config.ProviderConfig` instance for
        this provider.  Passed in by the factory.
    http_client:
        Optional pre-configured ``httpx.AsyncClient``.  When ``None``, a
        client is created in :meth:`_build_http_client` using the config.
    duplicate_detector:
        Optional shared :class:`~app.providers.base.duplicate.DuplicateDetector`.
        When ``None``, a new per-provider detector is created.
    """

    def __init__(
        self,
        config: ProviderConfig,
        *,
        http_client: httpx.AsyncClient | None = None,
        duplicate_detector: DuplicateDetector | None = None,
    ) -> None:
        self.config = config
        self._http_client: httpx.AsyncClient | None = http_client
        self._owns_http_client: bool = http_client is None  # True → we created it

        self._rate_limiter = RateLimiter(
            provider_name=config.provider_name,
            requests_per_minute=config.rate_limit_requests_per_minute,
            burst=config.rate_limit_burst,
        )
        self._retry_handler = RetryHandler(
            config=config.retry,
            provider_name=config.provider_name,
        )
        self._duplicate_detector = duplicate_detector or DuplicateDetector(
            provider_name=config.provider_name
        )

        _logger.info(
            "provider_initialized",
            provider=self.name,
            enabled=config.enabled,
            rpm=config.rate_limit_requests_per_minute,
        )

    # ── Abstract Interface ────────────────────────────────────────────────────

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """
        Unique lowercase slug identifying this provider.

        Examples: ``"greenhouse"``, ``"lever"``, ``"workday"``.
        Must match the ``provider_name`` in ``ProviderConfig``.
        """

    @property
    @abc.abstractmethod
    def source_url(self) -> str:
        """
        Canonical URL of the job board this provider covers.

        Examples: ``"https://boards.greenhouse.io"``.
        """

    @abc.abstractmethod
    async def _fetch_raw_jobs(
        self,
        search_params: dict[str, Any],
    ) -> list[RawJob]:
        """
        Perform the actual HTTP call(s) and return raw job payloads.

        This is the *only* method where provider-specific HTTP logic lives.
        The method must:

        - Acquire a rate-limiter token before each HTTP request by calling
          ``await self._rate_limiter.acquire()``.
        - Raise a :exc:`~app.providers.base.exceptions.ProviderException`
          subclass on unrecoverable errors.
        - Return raw payloads wrapped in :class:`~app.providers.base.models.RawJob`.

        The retry handler is applied *outside* this method by the framework,
        so this method should not implement its own retry loop.

        Parameters
        ----------
        search_params:
            Provider-specific search/filter parameters forwarded from
            the caller of :meth:`fetch_jobs`.

        Returns
        -------
        list[RawJob]
        """

    @abc.abstractmethod
    def _get_parser(self) -> JobParser:
        """
        Return the provider-specific :class:`~app.providers.base.parser.JobParser`.

        Called once per :meth:`fetch_jobs` call.
        """

    @abc.abstractmethod
    def _get_validator(self) -> JobValidator:
        """
        Return the :class:`~app.providers.base.validator.JobValidator` to use.

        Providers may return the default ``JobValidator(self.name)`` or a
        subclass with extra rules.
        """

    # ── Optional Hooks ────────────────────────────────────────────────────────

    async def _before_fetch(self, search_params: dict[str, Any]) -> None:
        """
        Hook called immediately before :meth:`_fetch_raw_jobs`.

        Override to add provider-specific pre-fetch logic (e.g., refreshing
        OAuth tokens, updating pagination state).  Default is a no-op.
        """

    async def _after_fetch(self, response: ProviderResponse) -> None:
        """
        Hook called after the full pipeline completes.

        Override to add post-fetch logic (e.g., persisting pagination cursors,
        emitting metrics).  Default is a no-op.
        """

    async def health_check(self) -> dict[str, Any]:
        """
        Lightweight connectivity check.

        Override to perform a real API ping.  The default implementation
        returns a static "healthy" status without making a network call.

        Returns
        -------
        dict[str, Any]
            Must contain at least ``{"status": "ok" | "error"}`` and
            optionally ``{"latency_ms": float}``.
        """
        return {
            "provider": self.name,
            "status": "ok",
            "enabled": self.config.enabled,
        }

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def initialize(self) -> None:
        """
        Async initialisation — called once after construction.

        Override to perform async setup (e.g., loading auth tokens, seeding
        the duplicate detector from a database).
        """
        if self._http_client is None:
            self._http_client = self._build_http_client()
        _logger.debug("provider_ready", provider=self.name)

    async def close(self) -> None:
        """
        Release all resources held by this provider.

        Always called by the registry/factory during shutdown or when the
        context manager exits.
        """
        if self._http_client is not None and self._owns_http_client:
            await self._http_client.aclose()
            self._http_client = None
            _logger.debug("provider_http_client_closed", provider=self.name)

    async def __aenter__(self) -> BaseProvider:
        await self.initialize()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    # ── Public Fetch API ──────────────────────────────────────────────────────

    async def fetch_jobs(
        self,
        search_params: dict[str, Any] | None = None,
    ) -> ProviderResponse:
        """
        Execute the complete job-fetching pipeline for this provider.

        Pipeline Stages
        ---------------
        1. Guard: return empty response if provider is disabled.
        2. ``_before_fetch`` hook.
        3. ``_fetch_raw_jobs`` (with retry wrapper).
        4. Per-job: parse → validate → deduplicate.
        5. ``_after_fetch`` hook.
        6. Return :class:`~app.providers.base.response.ProviderResponse`.

        Parameters
        ----------
        search_params:
            Optional filter / search parameters forwarded to the provider.
            The schema is provider-specific.

        Returns
        -------
        ProviderResponse
            Always returned — never raises unless the caller calls
            :meth:`~app.providers.base.response.ProviderResponse.raise_for_status`.
        """
        params = search_params or {}
        response = ProviderResponse(provider_name=self.name)
        start = time.monotonic()

        if not self.config.enabled:
            _logger.info("provider_disabled_skip", provider=self.name)
            return response

        try:
            await self._before_fetch(params)
            raw_jobs = await self._retry_handler.execute(
                self._fetch_raw_jobs,
                params,
                operation_name="fetch_raw_jobs",
            )
        except ProviderException as exc:
            response.add_error(
                stage="fetch",
                message=str(exc),
                error_code=exc.error_code,
                retryable=exc.retryable,
            )
            return response
        except Exception as exc:
            _logger.exception("provider_fetch_unexpected", provider=self.name)
            response.add_error(
                stage="fetch",
                message=f"Unexpected error during fetch: {exc}",
                error_code="unexpected_fetch_error",
            )
            return response

        response.total_fetched = len(raw_jobs)
        _logger.info(
            "provider_raw_jobs_fetched",
            provider=self.name,
            count=response.total_fetched,
        )

        parser = self._get_parser()
        validator = self._get_validator()

        for raw in raw_jobs:
            # Parse
            parse_result = parser.parse(raw)
            if not parse_result.success or parse_result.job is None:
                response.increment_parse_errors()
                response.add_error(
                    stage="parse",
                    message=parse_result.error or "Unknown parse error",
                    error_code="job_parse_error",
                    provider_job_id=raw.provider_job_id,
                )
                continue

            job: NormalizedJob = parse_result.job

            # Validate
            validation_result = validator.validate(job)
            if not validation_result.valid:
                response.increment_validation_errors()
                response.add_error(
                    stage="validate",
                    message=f"Validation failed: {'; '.join(validation_result.violations)}",
                    error_code="job_validation_error",
                    provider_job_id=raw.provider_job_id,
                )
                continue

            # Deduplicate
            is_dup = await self._duplicate_detector.check_and_mark(job)
            if is_dup:
                response.increment_duplicates()
                _logger.debug(
                    "job_skipped_duplicate",
                    provider=self.name,
                    job_id=raw.provider_job_id,
                )
                continue

            response.add_job(job)

        response.fetch_duration_ms = (time.monotonic() - start) * 1000
        _logger.info(
            "provider_fetch_complete",
            **response.summary(),
        )

        await self._after_fetch(response)
        return response

    # ── HTTP Client Factory ───────────────────────────────────────────────────

    def _build_http_client(self) -> httpx.AsyncClient:
        """
        Build the ``httpx.AsyncClient`` for this provider.

        Applies timeout, proxy, and custom headers from ``ProviderConfig``.
        Override in subclasses to customise transport, auth, or certificate handling.
        """
        headers = {
            "User-Agent": "CareerAgent/1.0 (+https://github.com/your-org/career-agent)",
            "Accept": "application/json",
            **self.config.custom_headers,
        }
        base_url = self.config.base_url or self.source_url
        return httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            timeout=httpx.Timeout(self.config.timeout_seconds),
            limits=httpx.Limits(
                max_connections=self.config.max_concurrent_requests,
                max_keepalive_connections=self.config.max_concurrent_requests,
            ),
            proxy=self.config.proxy_url,  # type: ignore[arg-type]
            follow_redirects=True,
        )

    # ── Convenience Properties ────────────────────────────────────────────────

    @property
    def http(self) -> httpx.AsyncClient:
        """
        The underlying HTTP client.

        Raises ``RuntimeError`` when called before :meth:`initialize` or after
        :meth:`close`.
        """
        if self._http_client is None:
            raise RuntimeError(
                f"HTTP client for provider '{self.name}' is not initialised. "
                "Call `await provider.initialize()` or use it as an async context manager."
            )
        return self._http_client

    @property
    def rate_limiter(self) -> RateLimiter:
        """The rate limiter for this provider (read-only access)."""
        return self._rate_limiter

    @property
    def retry_handler(self) -> RetryHandler:
        """The retry handler for this provider (read-only access)."""
        return self._retry_handler

    @property
    def duplicate_detector(self) -> DuplicateDetector:
        """The duplicate detector for this provider (read-only access)."""
        return self._duplicate_detector

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"name={self.name!r}, "
            f"enabled={self.config.enabled})"
        )
