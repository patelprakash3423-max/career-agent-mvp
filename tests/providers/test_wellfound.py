"""
tests/providers/test_wellfound.py
===================================
Comprehensive unit tests for the Wellfound provider.

Covers:
- Provider registration and initialization
- Parser: field extraction, salary, tags, location, work_mode, job_type, date
- Provider: _fetch_raw_jobs — success, errors, pagination meta
- Metrics: counters, snapshot, reset
- Health check
- fetch_page pagination helper
- Integration: full fetch_jobs pipeline via mocked HTTP
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from app.providers.base.config import ProviderConfig, RetryConfig
from app.providers.base.models import (
    Currency,
    JobType,
    RawJob,
    WorkMode,
)
from app.providers.base.response import ProviderResponse
from app.providers.wellfound.metrics import WellfoundMetrics
from app.providers.wellfound.parser import WellfoundParser
from app.providers.wellfound.provider import WellfoundProvider

# ── Fixtures / Helpers ────────────────────────────────────────────────────────

def make_config(**overrides: Any) -> ProviderConfig:
    defaults = dict(
        provider_name="wellfound",
        enabled=True,
        rate_limit_requests_per_minute=20,
        rate_limit_burst=5,
        retry=RetryConfig(max_attempts=1),
        timeout_seconds=15.0,
    )
    defaults.update(overrides)
    return ProviderConfig(**defaults)


def make_job_node(job_id: str = "Job_12345", **overrides: Any) -> dict[str, Any]:
    """Build a Wellfound GraphQL job node."""
    node: dict[str, Any] = {
        "id": job_id,
        "slug": f"acme-corp-senior-python-engineer-{job_id}",
        "title": "Senior Python Engineer",
        "url": f"https://wellfound.com/jobs/{job_id}-senior-python-engineer",
        "description": "<p>We are building a great product. "
                        "Looking for a senior Python engineer to join our remote team.</p>",
        "remote": True,
        "jobType": "full_time",
        "createdAt": "2024-01-15T10:00:00Z",
        "locationNames": ["Remote", "San Francisco, CA"],
        "salary": {
            "min": 120000,
            "max": 180000,
            "currency": "USD",
            "equity": True,
        },
        "startup": {
            "id": "Startup_789",
            "name": "Acme Corp",
            "slug": "acme-corp",
            "logoUrl": "https://photos.wellfound.com/acme.png",
            "websiteUrl": "https://acme.com",
        },
        "tags": [
            {"id": "Tag_1", "name": "Python"},
            {"id": "Tag_2", "name": "AWS"},
            {"id": "Tag_3", "name": "FastAPI"},
        ],
    }
    node.update(overrides)
    return node


def make_raw_job(job_id: str = "Job_12345", **overrides: Any) -> RawJob:
    node = make_job_node(job_id, **overrides)
    return RawJob(
        provider_name="wellfound",
        provider_job_id=job_id,
        source_url=node["url"],
        data=node,
    )


def make_graphql_response(
    nodes: list[dict[str, Any]],
    has_next_page: bool = False,
    end_cursor: str | None = None,
    total_count: int | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a full Wellfound GraphQL response dict."""
    edges = [{"node": n} for n in nodes]
    body: dict[str, Any] = {
        "data": {
            "talent": {
                "jobListings": {
                    "totalCount": total_count if total_count is not None else len(nodes),
                    "pageInfo": {
                        "hasNextPage": has_next_page,
                        "endCursor": end_cursor,
                    },
                    "edges": edges,
                }
            }
        }
    }
    if errors:
        body["errors"] = errors
    return body


def make_http_response(
    body: Any,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return httpx.Response(
        status_code=status_code,
        headers=headers or {"Content-Type": "application/json"},
        content=json.dumps(body).encode(),
        request=httpx.Request("POST", "https://wellfound.com/graphql"),
    )


# ── Parser Tests ──────────────────────────────────────────────────────────────

class TestWellfoundParser:

    def setup_method(self) -> None:
        self.parser = WellfoundParser()

    def test_provider_name(self) -> None:
        assert self.parser.provider_name == "wellfound"

    def test_required_fields(self) -> None:
        reqs = self.parser._required_fields()
        assert "title" in reqs
        assert "company" in reqs

    def test_parse_happy_path(self) -> None:
        raw = make_raw_job()
        result = self.parser.parse(raw)

        assert result.success is True
        assert result.job is not None
        assert result.job.title == "Senior Python Engineer"
        assert result.job.company == "Acme Corp"
        assert result.job.provider_name == "wellfound"
        assert result.job.provider_job_id == "Job_12345"

    def test_salary_extracted(self) -> None:
        raw = make_raw_job()
        result = self.parser.parse(raw)

        assert result.success is True
        assert result.job.salary is not None
        assert result.job.salary.minimum == 120000.0
        assert result.job.salary.maximum == 180000.0
        assert result.job.salary.currency == Currency.USD

    def test_salary_swaps_inverted_min_max(self) -> None:
        raw = make_raw_job(salary={"min": 180000, "max": 120000, "currency": "USD"})
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.salary.minimum == 120000.0
        assert result.job.salary.maximum == 180000.0

    def test_salary_missing(self) -> None:
        raw = make_raw_job(salary=None)
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.salary is None

    def test_tags_become_skills(self) -> None:
        raw = make_raw_job()
        result = self.parser.parse(raw)
        assert result.success is True
        skills = result.job.skills
        assert "python" in skills
        assert "aws" in skills
        assert "fastapi" in skills

    def test_tags_as_strings(self) -> None:
        raw = make_raw_job(tags=["Go", "Kubernetes"])
        result = self.parser.parse(raw)
        assert result.success is True
        assert "go" in result.job.skills

    def test_work_mode_remote_when_flag_set(self) -> None:
        raw = make_raw_job(remote=True)
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.work_mode == WorkMode.REMOTE

    def test_work_mode_remote_from_location_name(self) -> None:
        raw = make_raw_job(remote=False, locationNames=["Remote", "NYC"])
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.work_mode == WorkMode.REMOTE

    def test_work_mode_hybrid_from_location(self) -> None:
        raw = make_raw_job(remote=False, locationNames=["Hybrid - New York"])
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.work_mode == WorkMode.HYBRID

    def test_job_type_full_time(self) -> None:
        raw = make_raw_job(jobType="full_time")
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.job_type == JobType.FULL_TIME

    def test_job_type_contract(self) -> None:
        raw = make_raw_job(jobType="contract")
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.job_type == JobType.CONTRACT

    def test_job_type_internship(self) -> None:
        raw = make_raw_job(jobType="internship")
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.job_type == JobType.INTERNSHIP

    def test_posted_at_extracted(self) -> None:
        raw = make_raw_job(createdAt="2024-01-15T10:00:00Z")
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.posted_at is not None
        assert result.job.posted_at.year == 2024
        assert result.job.posted_at.month == 1

    def test_company_logo_extracted(self) -> None:
        raw = make_raw_job()
        result = self.parser.parse(raw)
        assert result.success is True
        assert "acme.png" in (result.job.company_logo_url or "")

    def test_company_website_extracted(self) -> None:
        raw = make_raw_job()
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.company_website == "https://acme.com"

    def test_missing_title_fails(self) -> None:
        raw = make_raw_job(title=None, name=None)
        result = self.parser.parse(raw)
        assert result.success is False
        assert "title" in (result.error or "").lower()

    def test_missing_company_fails(self) -> None:
        node = make_job_node()
        node["startup"] = {}
        node.pop("companyName", None)
        raw = RawJob(provider_name="wellfound", provider_job_id="x", data=node)
        result = self.parser.parse(raw)
        assert result.success is False
        assert "company" in (result.error or "").lower()

    def test_html_stripped_from_description(self) -> None:
        raw = make_raw_job(description="<strong>Great role</strong>")
        result = self.parser.parse(raw)
        assert result.success is True
        assert "<strong>" not in result.job.description_plain
        assert "Great role" in result.job.description_plain

    def test_location_joined_from_list(self) -> None:
        raw = make_raw_job(locationNames=["New York, NY", "Boston, MA"])
        result = self.parser.parse(raw)
        assert result.success is True
        assert "New York" in (result.job.location or "")

    def test_fingerprint_deterministic(self) -> None:
        raw = make_raw_job()
        r1 = self.parser.parse(raw)
        r2 = self.parser.parse(raw)
        assert r1.job.fingerprint == r2.job.fingerprint

    def test_extra_stores_startup_id(self) -> None:
        raw = make_raw_job()
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.extra.get("startup_id") == "Startup_789"

    def test_eur_currency(self) -> None:
        raw = make_raw_job(salary={"min": 60000, "max": 90000, "currency": "EUR"})
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.salary.currency == Currency.EUR

    def test_empty_tags(self) -> None:
        raw = make_raw_job(tags=[])
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.skills == []


# ── Metrics Tests ─────────────────────────────────────────────────────────────

class TestWellfoundMetrics:

    def test_initial_state(self) -> None:
        m = WellfoundMetrics()
        assert m.fetch_attempts == 0
        assert m.graphql_errors == 0

    def test_record_fetch_start(self) -> None:
        m = WellfoundMetrics()
        m.record_fetch_start()
        assert m.fetch_attempts == 1
        assert m.first_fetch_at is not None

    def test_record_fetch_success(self) -> None:
        m = WellfoundMetrics()
        m.record_fetch_start()
        m.record_fetch_success(raw_count=8, accepted=7, duplicates=1, parse_errors=0, validation_errors=0)
        assert m.fetch_successes == 1
        assert m.jobs_fetched_raw == 8
        assert m.jobs_accepted == 7

    def test_record_fetch_failure(self) -> None:
        m = WellfoundMetrics()
        m.record_fetch_start()
        m.record_fetch_failure(error="timeout")
        assert m.fetch_failures == 1
        assert m.last_failure_at is not None

    def test_graphql_error_counter(self) -> None:
        m = WellfoundMetrics()
        m.record_graphql_error()
        m.record_graphql_error()
        assert m.graphql_errors == 2

    def test_rate_limit_counter(self) -> None:
        m = WellfoundMetrics()
        m.record_rate_limit_hit()
        assert m.rate_limit_hits == 1

    def test_success_rate(self) -> None:
        m = WellfoundMetrics()
        m.record_fetch_start()
        m.record_fetch_success(raw_count=5, accepted=5, duplicates=0, parse_errors=0, validation_errors=0)
        assert m.success_rate == 1.0

    def test_success_rate_zero_on_no_attempts(self) -> None:
        assert WellfoundMetrics().success_rate == 0.0

    def test_snapshot_structure(self) -> None:
        m = WellfoundMetrics()
        snap = m.snapshot()
        assert snap["provider"] == "wellfound"
        assert "graphql_errors" in snap
        assert "avg_latency_ms" in snap

    def test_reset(self) -> None:
        m = WellfoundMetrics()
        m.record_fetch_start()
        m.record_fetch_success(raw_count=3, accepted=3, duplicates=0, parse_errors=0, validation_errors=0)
        m.reset()
        assert m.fetch_attempts == 0
        assert m.jobs_accepted == 0


# ── Provider Unit Tests ───────────────────────────────────────────────────────

class TestWellfoundProvider:

    def _make_provider(self, **config_overrides: Any) -> WellfoundProvider:
        config = make_config(**config_overrides)
        provider = WellfoundProvider(config=config)
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        provider._http_client = mock_client
        provider._owns_http_client = False
        return provider

    def test_provider_name(self) -> None:
        assert WellfoundProvider(make_config()).name == "wellfound"

    def test_source_url(self) -> None:
        assert "wellfound.com" in WellfoundProvider(make_config()).source_url

    def test_provider_registered_in_registry(self) -> None:
        from app.providers.base.registry import registry
        assert registry.is_registered("wellfound")

    @pytest.mark.asyncio
    async def test_fetch_jobs_success(self) -> None:
        p = self._make_provider()
        node = make_job_node()
        body = make_graphql_response([node])
        p._http_client.post = AsyncMock(return_value=make_http_response(body))

        response = await p.fetch_jobs({})

        assert isinstance(response, ProviderResponse)
        assert response.total_new == 1
        assert response.jobs[0].title == "Senior Python Engineer"
        assert response.jobs[0].company == "Acme Corp"

    @pytest.mark.asyncio
    async def test_fetch_jobs_multiple(self) -> None:
        p = self._make_provider()
        nodes = [make_job_node(f"Job_{i}", title=f"Engineer {i}") for i in range(4)]
        body = make_graphql_response(nodes)
        p._http_client.post = AsyncMock(return_value=make_http_response(body))

        response = await p.fetch_jobs({})
        assert response.total_new == 4
        assert len(response.jobs) == 4

    @pytest.mark.asyncio
    async def test_fetch_jobs_http_429(self) -> None:
        p = self._make_provider()
        p._http_client.post = AsyncMock(
            return_value=make_http_response({}, status_code=429, headers={"Retry-After": "30"})
        )
        response = await p.fetch_jobs({})
        assert response.has_errors
        assert "rate_limit" in response.errors[0].error_code

    @pytest.mark.asyncio
    async def test_fetch_jobs_http_500(self) -> None:
        p = self._make_provider()
        p._http_client.post = AsyncMock(return_value=make_http_response({}, status_code=500))
        response = await p.fetch_jobs({})
        assert response.has_errors

    @pytest.mark.asyncio
    async def test_fetch_jobs_http_401(self) -> None:
        p = self._make_provider()
        p._http_client.post = AsyncMock(return_value=make_http_response({}, status_code=401))
        response = await p.fetch_jobs({})
        assert response.has_errors

    @pytest.mark.asyncio
    async def test_fetch_jobs_timeout(self) -> None:
        p = self._make_provider()
        p._http_client.post = AsyncMock(side_effect=httpx.TimeoutException("timeout"))
        response = await p.fetch_jobs({})
        assert response.has_errors

    @pytest.mark.asyncio
    async def test_fetch_jobs_connection_error(self) -> None:
        p = self._make_provider()
        p._http_client.post = AsyncMock(side_effect=httpx.ConnectError("refused"))
        response = await p.fetch_jobs({})
        assert response.has_errors
        assert "connection_error" in response.errors[0].error_code

    @pytest.mark.asyncio
    async def test_fetch_jobs_graphql_errors_no_data(self) -> None:
        p = self._make_provider()
        body = {"errors": [{"message": "Unauthorized"}]}
        p._http_client.post = AsyncMock(return_value=make_http_response(body))
        response = await p.fetch_jobs({})
        assert response.has_errors

    @pytest.mark.asyncio
    async def test_fetch_jobs_invalid_json(self) -> None:
        p = self._make_provider()
        bad_resp = httpx.Response(
            status_code=200,
            content=b"not-json",
            request=httpx.Request("POST", "https://wellfound.com/graphql"),
        )
        p._http_client.post = AsyncMock(return_value=bad_resp)
        response = await p.fetch_jobs({})
        assert response.has_errors

    @pytest.mark.asyncio
    async def test_fetch_jobs_disabled(self) -> None:
        p = self._make_provider(enabled=False)
        p._http_client.post = AsyncMock()
        response = await p.fetch_jobs({})
        assert len(response.jobs) == 0
        p._http_client.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_fetch_page_sets_has_more_true(self) -> None:
        p = self._make_provider()
        node = make_job_node()
        body = make_graphql_response(
            [node],
            has_next_page=True,
            end_cursor="cursor-abc-123",
        )
        p._http_client.post = AsyncMock(return_value=make_http_response(body))
        response = await p.fetch_page(query="python")

        assert response.has_more is True
        assert response.next_cursor == "cursor-abc-123"

    @pytest.mark.asyncio
    async def test_fetch_page_sets_has_more_false(self) -> None:
        p = self._make_provider()
        node = make_job_node()
        body = make_graphql_response([node], has_next_page=False)
        p._http_client.post = AsyncMock(return_value=make_http_response(body))

        response = await p.fetch_page()
        assert response.has_more is False

    @pytest.mark.asyncio
    async def test_metrics_updated_after_fetch(self) -> None:
        p = self._make_provider()
        body = make_graphql_response([make_job_node()])
        p._http_client.post = AsyncMock(return_value=make_http_response(body))

        await p.fetch_jobs({})
        snap = p.metrics_snapshot()
        assert snap["fetch_attempts"] == 1
        assert snap["fetch_successes"] == 1

    @pytest.mark.asyncio
    async def test_graphql_metrics_incremented_on_error(self) -> None:
        p = self._make_provider()
        body = {"errors": [{"message": "Unauthorized"}]}
        p._http_client.post = AsyncMock(return_value=make_http_response(body))

        await p.fetch_jobs({})
        assert p.metrics.graphql_errors >= 1

    @pytest.mark.asyncio
    async def test_health_check_ok(self) -> None:
        p = self._make_provider()
        p._http_client.post = AsyncMock(
            return_value=httpx.Response(
                200,
                content=b'{"data":{"__typename":"Query"}}',
                request=httpx.Request("POST", "https://wellfound.com/graphql"),
            )
        )
        result = await p.health_check()
        assert result["provider"] == "wellfound"
        assert result["status"] == "ok"

    @pytest.mark.asyncio
    async def test_health_check_error(self) -> None:
        p = self._make_provider()
        p._http_client.post = AsyncMock(side_effect=httpx.ConnectError("refused"))
        result = await p.health_check()
        assert result["status"] == "error"

    @pytest.mark.asyncio
    async def test_remote_filter_passed_to_graphql(self) -> None:
        p = self._make_provider()
        body = make_graphql_response([])
        p._http_client.post = AsyncMock(return_value=make_http_response(body))

        await p.fetch_jobs({"remote": True})
        call_args = p._http_client.post.call_args
        payload = call_args.kwargs.get("json") or (call_args[1].get("json") if len(call_args) > 1 else {})
        variables = payload.get("variables", {}) if payload else {}
        assert variables.get("remote") is True

    @pytest.mark.asyncio
    async def test_empty_edges_returns_no_jobs(self) -> None:
        p = self._make_provider()
        body = make_graphql_response([])
        p._http_client.post = AsyncMock(return_value=make_http_response(body))
        response = await p.fetch_jobs({})
        assert response.total_new == 0
        assert len(response.jobs) == 0
