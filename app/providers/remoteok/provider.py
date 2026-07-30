"""
app/providers/remoteok/provider.py
===================================
RemoteOK job provider — fetches remote job listings from https://remoteok.com/api.

API Overview
------------
- Endpoint : GET https://remoteok.com/api
- Auth     : None (public API)
- Format   : JSON array
- First element: metadata object (legal / apiVersion) — MUST be skipped
- Pagination : offset-based via ``?offset=<int>``
- Filtering  : tag-based via ``?tags=<tag1>,<tag2>`` or ``?remote=true``
- Rate limit : ~30 req/min recommended by RemoteOK

Pagination Strategy
-------------------
RemoteOK does not expose a total count or explicit "next page" cursor.
We fetch in pages of ``page_size`` (default 20) using an integer offset.
If the number of jobs returned equals ``page_size``, we assume more pages exist.
Once fewer results are returned we stop.

Search Parameters (accepted by ``fetch_jobs``)
----------------------------------------------
``query``   : str  — keyword filter (matched against title/tags by RemoteOK)
``tags``    : list[str] | str  — technology/category tags
``page``    : int  — 1-based page number (default 1)
``page_size``: int — results per page (default 20, max 100)
``offset``  : int  — raw offset override (takes precedence over page)

Usage
-----
    from app.providers.remoteok import RemoteOKProvider
    from app.providers.base.config import ProviderConfig

    config = ProviderConfig(provider_name="remoteok")
    async with RemoteOKProvider(config) as provider:
        response = await provider.fetch_jobs({"tags": ["python", "django"], "page": 1})
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx

from app.providers.base.config import ProviderConfig
from app.providers.base.exceptions import (
    ProviderAuthError,
    ProviderException,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.providers.base.models import RawJob
from app.providers.base.parser import JobParser
from app.providers.base.provider import BaseProvider
from app.providers.base.registry import registry
from app.providers.base.response import ProviderResponse
from app.providers.base.validator import JobValidator
from app.providers.remoteok.metrics import RemoteOKMetrics
from app.providers.remoteok.parser import RemoteOKParser
from utils.logger import get_logger

_logger = get_logger(__name__)

# RemoteOK API constants
_BASE_URL = "https://remoteok.com"
_API_PATH = "/api"
_DEFAULT_PAGE_SIZE = 20
_MAX_PAGE_SIZE = 100
_PROVIDER_NAME = "remoteok"


@registry.provider
class RemoteOKProvider(BaseProvider):
    """
    Job provider for https://remoteok.com.

    Features
    --------
    - Public JSON API — no authentication required
    - Tag/keyword filtering
    - Offset-based pagination
    - Full normalization pipeline (salary, work mode, skills)
    - Per-provider metrics collection
    - Health check via lightweight API ping
    """

    _provider_name = _PROVIDER_NAME  # Used by registry for slug resolution

    def __init__(
        self,
        config: ProviderConfig,
        *,
        http_client: httpx.AsyncClient | None = None,
        duplicate_detector: Any = None,
    ) -> None:
        super().__init__(
            config,
            http_client=http_client,
            duplicate_detector=duplicate_detector,
        )
        self._metrics = RemoteOKMetrics()
        self._parser = RemoteOKParser()
        self._validator = JobValidator(provider_name=_PROVIDER_NAME)

    # ── BaseProvider interface ────────────────────────────────────────────────

    @property
    def name(self) -> str:
        return _PROVIDER_NAME

    @property
    def source_url(self) -> str:
        return _BASE_URL

    def _get_parser(self) -> JobParser:
        return self._parser

    def _get_validator(self) -> JobValidator:
        return self._validator

    # ── Hooks ─────────────────────────────────────────────────────────────────

    async def _before_fetch(self, search_params: dict[str, Any]) -> None:
        self._metrics.record_fetch_start()
        _logger.info(
            "remoteok_fetch_start",
            params=search_params,
        )

    async def _after_fetch(self, response: ProviderResponse) -> None:
        self._metrics.record_fetch_success(
            raw_count=response.total_fetched,
            accepted=response.total_new,
            duplicates=response.total_duplicates,
            parse_errors=response.total_parse_errors,
            validation_errors=response.total_validation_errors,
        )
        _logger.info(
            "remoteok_fetch_done",
            **response.summary(),
        )

    # ── Core Fetch ────────────────────────────────────────────────────────────

    async def _fetch_raw_jobs(
        self,
        search_params: dict[str, Any],
    ) -> list[RawJob]:
        """
        Fetch raw job listings from the RemoteOK API.

        Handles:
        - Tag-based and keyword filtering
        - Offset/page-based pagination
        - HTTP error mapping to provider exceptions
        - Response validation (is it really a JSON array?)
        """
        page = int(search_params.get("page", 1))
        page_size = min(
            int(search_params.get("page_size", _DEFAULT_PAGE_SIZE)),
            _MAX_PAGE_SIZE,
        )
        # Allow raw offset override
        if "offset" in search_params:
            offset = int(search_params["offset"])
        else:
            offset = (page - 1) * page_size

        tags = self._resolve_tags(search_params)
        query = search_params.get("query", "")

        url = self._build_url(tags=tags, query=query)
        params: dict[str, Any] = {}

        if offset > 0:
            params["offset"] = offset

        _logger.debug(
            "remoteok_http_request",
            url=url,
            params=params,
            tags=tags,
            offset=offset,
        )

        await self._rate_limiter.acquire()

        try:
            response = await self.http.get(url, params=params)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                _PROVIDER_NAME,
                f"Request timed out: {exc}",
                timeout_seconds=self.config.timeout_seconds,
            ) from exc
        except httpx.ConnectError as exc:
            raise ProviderException(
                _PROVIDER_NAME,
                f"Connection error: {exc}",
                error_code="connection_error",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderException(
                _PROVIDER_NAME,
                f"HTTP error: {exc}",
                error_code="http_error",
                retryable=True,
            ) from exc

        # ── Response status handling ──────────────────────────────────────────
        if response.status_code == 429:
            self._metrics.record_rate_limit_hit()
            retry_after = response.headers.get("Retry-After")
            raise ProviderRateLimitError(
                _PROVIDER_NAME,
                retry_after_seconds=int(retry_after) if retry_after else None,
            )

        if response.status_code == 401:
            raise ProviderAuthError(_PROVIDER_NAME)

        if response.status_code >= 500:
            raise ProviderException(
                _PROVIDER_NAME,
                f"Server error {response.status_code}",
                error_code="server_error",
                retryable=True,
            )

        if response.status_code not in (200, 201):
            raise ProviderException(
                _PROVIDER_NAME,
                f"Unexpected status {response.status_code}",
                error_code="unexpected_status",
                retryable=False,
            )

        # ── Parse JSON ────────────────────────────────────────────────────────
        try:
            data = response.json()
        except Exception as exc:
            raise ProviderException(
                _PROVIDER_NAME,
                f"Failed to decode JSON response: {exc}",
                error_code="json_decode_error",
                retryable=False,
            ) from exc

        if not isinstance(data, list):
            raise ProviderException(
                _PROVIDER_NAME,
                f"Expected a JSON array from RemoteOK, got {type(data).__name__}",
                error_code="unexpected_response_format",
                retryable=False,
            )

        # Skip the first metadata element if present
        job_records = [item for item in data if isinstance(item, dict) and "id" in item]
        job_records = self._filter_relevant_records(job_records, search_params)

        # Apply page_size slicing
        job_records = job_records[:page_size]

        _logger.debug(
            "remoteok_raw_jobs_parsed",
            total_in_response=len(data),
            job_records=len(job_records),
            offset=offset,
        )

        return self._build_raw_jobs(job_records)

    # ── Pagination Helper ─────────────────────────────────────────────────────

    async def fetch_page(
        self,
        *,
        page: int = 1,
        page_size: int = _DEFAULT_PAGE_SIZE,
        tags: list[str] | None = None,
        query: str = "",
    ) -> ProviderResponse:
        """
        Convenience method to fetch a specific page of results.

        Returns a ``ProviderResponse`` with ``has_more`` set based on
        whether the page was fully populated.
        """
        params: dict[str, Any] = {
            "page": page,
            "page_size": page_size,
            "query": query,
        }
        if tags:
            params["tags"] = tags

        response = await self.fetch_jobs(search_params=params)
        response.page_fetched = page
        # If we got a full page worth of raw jobs, assume more exist
        response.has_more = response.total_fetched >= page_size
        return response

    async def fetch_all_pages(
        self,
        *,
        max_pages: int = 5,
        page_size: int = _DEFAULT_PAGE_SIZE,
        tags: list[str] | None = None,
        query: str = "",
        delay_between_pages: float = 1.0,
    ) -> list[ProviderResponse]:
        """
        Fetch multiple pages sequentially with a delay between requests.

        Parameters
        ----------
        max_pages:
            Hard cap on pages to fetch (safety valve).
        page_size:
            Results per page.
        tags:
            Tag filters.
        query:
            Keyword search.
        delay_between_pages:
            Seconds to wait between page requests (be polite to the API).

        Returns
        -------
        list[ProviderResponse]
            One response per page fetched.
        """
        responses: list[ProviderResponse] = []

        for page_num in range(1, max_pages + 1):
            response = await self.fetch_page(
                page=page_num,
                page_size=page_size,
                tags=tags,
                query=query,
            )
            responses.append(response)

            _logger.info(
                "remoteok_page_fetched",
                page=page_num,
                jobs=response.total_new,
                has_more=response.has_more,
            )

            if not response.has_more:
                break

            if page_num < max_pages:
                await asyncio.sleep(delay_between_pages)

        return responses

    # ── Health Check ─────────────────────────────────────────────────────────

    async def health_check(self) -> dict[str, Any]:
        """Ping the RemoteOK API and return latency info."""
        import time

        start = time.monotonic()
        try:
            await self._rate_limiter.acquire()
            resp = await self.http.get(_API_PATH, timeout=10.0)
            latency_ms = (time.monotonic() - start) * 1000
            status = "ok" if resp.status_code == 200 else "degraded"
            return {
                "provider": self.name,
                "status": status,
                "http_status": resp.status_code,
                "latency_ms": round(latency_ms, 2),
                "enabled": self.config.enabled,
            }
        except Exception as exc:
            latency_ms = (time.monotonic() - start) * 1000
            return {
                "provider": self.name,
                "status": "error",
                "error": str(exc),
                "latency_ms": round(latency_ms, 2),
                "enabled": self.config.enabled,
            }

    # ── Metrics ───────────────────────────────────────────────────────────────

    @property
    def metrics(self) -> RemoteOKMetrics:
        """Access the provider-level metrics collector."""
        return self._metrics

    def metrics_snapshot(self) -> dict[str, Any]:
        """Return a serialisable snapshot of current metrics."""
        return self._metrics.snapshot()

    # ── Private Helpers ───────────────────────────────────────────────────────

    def _build_url(self, *, tags: list[str], query: str) -> str:
        """Build the RemoteOK API URL with optional tag path segments."""
        if tags:
            return f"{_API_PATH}?tags={','.join(tags)}"
        if query:
            return f"{_API_PATH}?tags={query.lower().replace(' ', '-')}"
        return _API_PATH

    @staticmethod
    def _resolve_tags(params: dict[str, Any]) -> list[str]:
        """Normalise the ``tags`` parameter to a list of lowercase strings."""
        raw = params.get("tags", [])
        if isinstance(raw, str):
            return [t.strip().lower() for t in raw.split(",") if t.strip()]
        if isinstance(raw, list):
            return [str(t).strip().lower() for t in raw if t]
        return []

    def _build_raw_jobs(self, records: list[dict[str, Any]]) -> list[RawJob]:
        """Convert raw API dicts to ``RawJob`` objects."""
        raw_jobs: list[RawJob] = []
        for record in records:
            job_id = str(record.get("id") or record.get("slug") or "")
            if not job_id:
                _logger.warning("remoteok_missing_job_id", data=str(record)[:200])
                continue

            source_url = record.get("url") or f"{_BASE_URL}/remote-jobs/{job_id}"
            raw_jobs.append(
                RawJob(
                    provider_name=_PROVIDER_NAME,
                    provider_job_id=job_id,
                    source_url=source_url,
                    data=record,
                )
            )
        return raw_jobs

    @staticmethod
    def _filter_relevant_records(
        records: list[dict[str, Any]],
        search_params: dict[str, Any],
    ) -> list[dict[str, Any]]:
        query = str(search_params.get("query") or "").strip().casefold()
        tags = RemoteOKProvider._resolve_tags(search_params)
        terms = {
            term
            for term in re.findall(r"[a-z0-9+#.]+", " ".join([query, *tags]))
            if len(term) > 1 and term not in {"developer", "engineer", "job", "role"}
        }
        if not terms:
            return records

        relevant: list[dict[str, Any]] = []
        for record in records:
            searchable = " ".join([
                str(record.get("position") or ""),
                str(record.get("company") or ""),
                str(record.get("location") or ""),
                " ".join(str(tag) for tag in record.get("tags") or []),
                str(record.get("description") or ""),
            ]).casefold()
            if any(
                re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", searchable)
                for term in terms
            ):
                relevant.append(record)
        return relevant
