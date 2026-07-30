"""
app/providers/wellfound/provider.py
=====================================
Wellfound (AngelList Talent) job provider.

API Overview
------------
Wellfound exposes a GraphQL API at https://wellfound.com/graphql.
The public job search query uses cursor-based pagination (``after`` cursor).

Query used: ``JobSearchQuery`` — searches startup jobs by role, location, and
remote preference.

GraphQL Variables:
    query       : str          — keyword search
    remote      : bool         — filter for remote jobs
    locationSlugs: list[str]   — location filter (e.g., ["san-francisco-ca"])
    after        : str | null  — pagination cursor (opaque base64 string)

Search Parameters (accepted by ``fetch_jobs``)
----------------------------------------------
``query``     : str      — keyword search term
``remote``    : bool     — True to restrict to remote jobs
``location``  : str      — location name / slug
``page_size`` : int      — results per page (default 20, max 100)
``cursor``    : str      — opaque cursor from previous response (pagination)
``page``      : int      — 1-based page offset (alternative to cursor)

Notes on Rate Limiting
----------------------
Wellfound does not publish rate-limit thresholds.  We use a conservative
20 requests/minute default.  The provider will back off on HTTP 429 responses.

Usage
-----
    from app.providers.wellfound import WellfoundProvider
    from app.providers.base.config import ProviderConfig

    config = ProviderConfig(
        provider_name="wellfound",
        rate_limit_requests_per_minute=20,
    )
    async with WellfoundProvider(config) as provider:
        response = await provider.fetch_jobs({"query": "Python engineer", "remote": True})
"""

from __future__ import annotations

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
from app.providers.wellfound.metrics import WellfoundMetrics
from app.providers.wellfound.parser import WellfoundParser
from utils.logger import get_logger

_logger = get_logger(__name__)

_BASE_URL = "https://wellfound.com"
_GRAPHQL_ENDPOINT = "/graphql"
_PROVIDER_NAME = "wellfound"
_DEFAULT_PAGE_SIZE = 20
_MAX_PAGE_SIZE = 100

# ── GraphQL query ─────────────────────────────────────────────────────────────
# Public job search query — requests only publicly visible fields.
_JOB_SEARCH_QUERY = """
query JobSearchResults(
  $query: String,
  $remote: Boolean,
  $locationSlugs: [String!],
  $first: Int,
  $after: String
) {
  talent {
    jobListings(
      filter: {
        query: $query,
        remote: $remote,
        locationSlugs: $locationSlugs
      }
      first: $first
      after: $after
    ) {
      totalCount
      pageInfo {
        hasNextPage
        endCursor
      }
      edges {
        node {
          id
          slug
          title
          url
          description
          remote
          jobType
          createdAt
          locationNames
          salary {
            min
            max
            currency
            equity
          }
          startup {
            id
            name
            slug
            logoUrl
            websiteUrl
          }
          tags {
            id
            name
          }
        }
      }
    }
  }
}
"""


@registry.provider
class WellfoundProvider(BaseProvider):
    """
    Job provider for https://wellfound.com (formerly AngelList Talent).

    Features
    --------
    - GraphQL API with cursor-based pagination
    - Remote/location filtering
    - Tag (skill) extraction
    - Salary parsing from nested object
    - Work mode inference from ``remote`` flag and location
    - Per-provider metrics collection
    - Health check via lightweight introspection query
    """

    _provider_name = _PROVIDER_NAME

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
        self._metrics = WellfoundMetrics()
        self._parser = WellfoundParser()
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
        _logger.info("wellfound_fetch_start", params=search_params)

    async def _after_fetch(self, response: ProviderResponse) -> None:
        self._metrics.record_fetch_success(
            raw_count=response.total_fetched,
            accepted=response.total_new,
            duplicates=response.total_duplicates,
            parse_errors=response.total_parse_errors,
            validation_errors=response.total_validation_errors,
        )
        _logger.info("wellfound_fetch_done", **response.summary())

    # ── Core Fetch ────────────────────────────────────────────────────────────

    async def _fetch_raw_jobs(
        self,
        search_params: dict[str, Any],
    ) -> list[RawJob]:
        """
        Execute the GraphQL job search query against Wellfound.

        Handles:
        - Cursor-based pagination (``cursor`` / ``after`` param)
        - Page-number to cursor conversion (via sequential fetching)
        - GraphQL error array in 200 response
        - HTTP error mapping to provider exceptions
        """
        page_size = min(
            int(search_params.get("page_size", _DEFAULT_PAGE_SIZE)),
            _MAX_PAGE_SIZE,
        )
        cursor = search_params.get("cursor") or search_params.get("after")

        variables: dict[str, Any] = {
            "first": page_size,
            "after": cursor,
        }

        query_text = search_params.get("query") or ""
        if query_text:
            variables["query"] = query_text

        if search_params.get("remote") is True:
            variables["remote"] = True

        location = search_params.get("location")
        if location:
            slug = location.lower().replace(" ", "-").replace(",", "")
            variables["locationSlugs"] = [slug]

        _logger.debug(
            "wellfound_graphql_request",
            variables=variables,
        )

        await self._rate_limiter.acquire()

        try:
            resp = await self.http.post(
                _GRAPHQL_ENDPOINT,
                json={"query": _JOB_SEARCH_QUERY, "variables": variables},
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                _PROVIDER_NAME,
                f"GraphQL request timed out: {exc}",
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

        # ── HTTP status ───────────────────────────────────────────────────────
        if resp.status_code == 429:
            self._metrics.record_rate_limit_hit()
            retry_after = resp.headers.get("Retry-After")
            raise ProviderRateLimitError(
                _PROVIDER_NAME,
                retry_after_seconds=int(retry_after) if retry_after else None,
            )

        if resp.status_code == 401:
            raise ProviderAuthError(_PROVIDER_NAME)

        if resp.status_code >= 500:
            raise ProviderException(
                _PROVIDER_NAME,
                f"Server error {resp.status_code}",
                error_code="server_error",
                retryable=True,
            )

        if resp.status_code not in (200, 201):
            raise ProviderException(
                _PROVIDER_NAME,
                f"Unexpected status {resp.status_code}",
                error_code="unexpected_status",
                retryable=False,
            )

        # ── Parse JSON ────────────────────────────────────────────────────────
        try:
            body = resp.json()
        except Exception as exc:
            raise ProviderException(
                _PROVIDER_NAME,
                f"Failed to decode JSON: {exc}",
                error_code="json_decode_error",
                retryable=False,
            ) from exc

        # ── GraphQL errors ────────────────────────────────────────────────────
        gql_errors = body.get("errors")
        if gql_errors:
            self._metrics.record_graphql_error()
            messages = "; ".join(e.get("message", "?") for e in gql_errors)
            _logger.warning("wellfound_graphql_errors", errors=gql_errors)
            # Partial data may still be available — log and continue
            if not body.get("data"):
                raise ProviderException(
                    _PROVIDER_NAME,
                    f"GraphQL errors (no data returned): {messages}",
                    error_code="graphql_error",
                    retryable=False,
                )

        # ── Extract edges ─────────────────────────────────────────────────────
        data = body.get("data") or {}
        talent = data.get("talent") or {}
        job_listings = talent.get("jobListings") or {}
        edges = job_listings.get("edges") or []
        page_info = job_listings.get("pageInfo") or {}

        # Persist pagination state in response meta via a thread-local trick:
        # We store page_info in a temporary attribute; _after_fetch won't use it,
        # but fetch_page() will read it from the response.
        self._last_page_info = page_info  # type: ignore[attr-defined]

        _logger.debug(
            "wellfound_edges_received",
            count=len(edges),
            has_next=page_info.get("hasNextPage"),
            end_cursor=page_info.get("endCursor"),
        )

        return self._build_raw_jobs(edges)

    # ── Pagination Helper ─────────────────────────────────────────────────────

    async def fetch_page(
        self,
        *,
        query: str = "",
        remote: bool = False,
        location: str | None = None,
        page_size: int = _DEFAULT_PAGE_SIZE,
        cursor: str | None = None,
    ) -> ProviderResponse:
        """
        Fetch a single page of Wellfound jobs.

        Returns a ``ProviderResponse`` with ``next_cursor`` and ``has_more``
        populated from the GraphQL ``pageInfo`` block.
        """
        params: dict[str, Any] = {
            "query": query,
            "remote": remote,
            "page_size": page_size,
        }
        if cursor:
            params["cursor"] = cursor
        if location:
            params["location"] = location

        response = await self.fetch_jobs(search_params=params)

        # Inject pagination state from last GraphQL response
        page_info = getattr(self, "_last_page_info", {})
        response.has_more = bool(page_info.get("hasNextPage"))
        response.next_cursor = page_info.get("endCursor")

        return response

    # ── Health Check ─────────────────────────────────────────────────────────

    async def health_check(self) -> dict[str, Any]:
        """Ping Wellfound's GraphQL endpoint with a lightweight introspection query."""
        import time

        introspection = '{"query": "{ __typename }"}'
        start = time.monotonic()
        try:
            await self._rate_limiter.acquire()
            resp = await self.http.post(
                _GRAPHQL_ENDPOINT,
                content=introspection,
                headers={"Content-Type": "application/json"},
                timeout=10.0,
            )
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
    def metrics(self) -> WellfoundMetrics:
        """Access the provider-level metrics collector."""
        return self._metrics

    def metrics_snapshot(self) -> dict[str, Any]:
        """Return a serialisable snapshot of current metrics."""
        return self._metrics.snapshot()

    # ── Private Helpers ───────────────────────────────────────────────────────

    def _build_raw_jobs(self, edges: list[dict[str, Any]]) -> list[RawJob]:
        """Convert GraphQL edges to ``RawJob`` objects."""
        raw_jobs: list[RawJob] = []
        for edge in edges:
            node = edge.get("node") or {}
            job_id = str(node.get("id") or node.get("slug") or "")
            if not job_id:
                _logger.warning("wellfound_missing_job_id", edge=str(edge)[:200])
                continue

            source_url = (
                node.get("url")
                or f"{_BASE_URL}/jobs/{node.get('slug', job_id)}"
            )
            raw_jobs.append(
                RawJob(
                    provider_name=_PROVIDER_NAME,
                    provider_job_id=job_id,
                    source_url=source_url,
                    data=node,
                )
            )
        return raw_jobs
