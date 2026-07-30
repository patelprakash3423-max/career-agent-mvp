"""
tests/providers/test_remoteok.py
=================================
Comprehensive unit tests for the RemoteOK provider.

Covers:
- Provider registration and initialization
- Parser: field extraction, salary parsing, date parsing, post-processing
- Provider: fetch_raw_jobs — success, pagination, error mapping
- Metrics: counters, snapshot, reset
- Health check
- fetch_page / fetch_all_pages pagination helpers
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
    RawJob,
    WorkMode,
)
from app.providers.base.response import ProviderResponse
from app.providers.remoteok.metrics import RemoteOKMetrics
from app.providers.remoteok.parser import RemoteOKParser
from app.providers.remoteok.provider import RemoteOKProvider

# ── Fixtures ──────────────────────────────────────────────────────────────────

def make_config(**overrides: Any) -> ProviderConfig:
    defaults = dict(
        provider_name="remoteok",
        enabled=True,
        rate_limit_requests_per_minute=30,
        rate_limit_burst=5,
        retry=RetryConfig(max_attempts=1),  # No retries in unit tests
        timeout_seconds=10.0,
    )
    defaults.update(overrides)
    return ProviderConfig(**defaults)


def make_raw_job(job_id: str = "test-123", **overrides: Any) -> RawJob:
    """Build a RawJob that mimics a RemoteOK API response element."""
    data: dict[str, Any] = {
        "id": job_id,
        "slug": f"remote-python-developer-{job_id}",
        "epoch": 1699000000,
        "date": "2023-11-03T09:00:00Z",
        "company": "Acme Corp",
        "company_logo": "https://cdn.remoteok.com/acme.png",
        "position": "Senior Python Developer",
        "tags": ["python", "django", "remote", "backend"],
        "description": "<p>We are building awesome things with Python and Django. "
                        "Join us remotely from anywhere in the world.</p>",
        "location": "Worldwide",
        "salary_min": 80000,
        "salary_max": 120000,
        "salary_currency": "USD",
        "url": f"https://remoteok.com/remote-jobs/{job_id}",
        "apply_url": f"https://example.com/apply/{job_id}",
        "views": 1500,
        "applications": 45,
        "original": True,
        "verified": True,
        "featured": False,
    }
    data.update(overrides)
    return RawJob(
        provider_name="remoteok",
        provider_job_id=job_id,
        source_url=data["url"],
        data=data,
    )


def make_api_response_list(jobs: list[dict[str, Any]]) -> list[Any]:
    """Build a full RemoteOK API response array (metadata first)."""
    metadata = {"legal": "This data is ...", "apiVersion": "1.0"}
    return [metadata] + jobs


def make_http_response(
    body: Any,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """Create a fake httpx.Response."""
    return httpx.Response(
        status_code=status_code,
        headers=headers or {"Content-Type": "application/json"},
        content=json.dumps(body).encode(),
        request=httpx.Request("GET", "https://remoteok.com/api"),
    )


# ── Parser Tests ──────────────────────────────────────────────────────────────

class TestRemoteOKParser:

    def setup_method(self) -> None:
        self.parser = RemoteOKParser()

    def test_provider_name(self) -> None:
        assert self.parser.provider_name == "remoteok"

    def test_required_fields(self) -> None:
        assert "title" in self.parser._required_fields()
        assert "company" in self.parser._required_fields()

    def test_parse_happy_path(self) -> None:
        raw = make_raw_job()
        result = self.parser.parse(raw)

        assert result.success is True
        assert result.job is not None
        assert result.job.title == "Senior Python Developer"
        assert result.job.company == "Acme Corp"
        assert result.job.provider_name == "remoteok"
        assert result.job.provider_job_id == "test-123"

    def test_work_mode_is_always_remote(self) -> None:
        raw = make_raw_job(location="New York")  # Even on-site location → remote
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.work_mode == WorkMode.REMOTE

    def test_salary_extracted(self) -> None:
        raw = make_raw_job()
        result = self.parser.parse(raw)

        assert result.success is True
        assert result.job.salary is not None
        assert result.job.salary.minimum == 80000.0
        assert result.job.salary.maximum == 120000.0
        assert result.job.salary.currency == Currency.USD
        assert result.job.salary.period == "yearly"

    def test_salary_missing_returns_none(self) -> None:
        raw = make_raw_job(salary_min=None, salary_max=None)
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.salary is None

    def test_salary_swaps_min_max_if_inverted(self) -> None:
        raw = make_raw_job(salary_min=120000, salary_max=80000)
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.salary.minimum == 80000.0
        assert result.job.salary.maximum == 120000.0

    def test_tags_become_categories_and_skills(self) -> None:
        raw = make_raw_job(tags=["python", "django", "aws"])
        result = self.parser.parse(raw)
        assert result.success is True
        assert "python" in result.job.categories
        assert "django" in result.job.skills

    def test_epoch_date_parsed(self) -> None:
        raw = make_raw_job(epoch=1699000000)
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.posted_at is not None
        assert result.job.posted_at.year == 2023

    def test_iso_date_fallback(self) -> None:
        raw = make_raw_job(epoch=None, date="2023-06-15T10:00:00Z")
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.posted_at is not None
        assert result.job.posted_at.month == 6

    def test_missing_title_raises_parse_error(self) -> None:
        raw = make_raw_job(position=None, title=None)
        result = self.parser.parse(raw)
        assert result.success is False
        assert "title" in result.error.lower()

    def test_missing_company_raises_parse_error(self) -> None:
        raw = make_raw_job(company=None)
        result = self.parser.parse(raw)
        assert result.success is False
        assert "company" in result.error.lower()

    def test_apply_url_fallback_to_listing_url(self) -> None:
        raw = make_raw_job(apply_url=None)
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.apply_url is not None
        assert "remoteok.com" in result.job.apply_url

    def test_extra_fields_stored(self) -> None:
        raw = make_raw_job(views=999, applications=42, featured=True)
        result = self.parser.parse(raw)
        assert result.success is True
        extra = result.job.extra
        assert extra.get("views") == 999
        assert extra.get("applications") == 42

    def test_html_stripped_from_description(self) -> None:
        raw = make_raw_job(description="<p><strong>Great job!</strong></p>")
        result = self.parser.parse(raw)
        assert result.success is True
        assert "<p>" not in result.job.description_plain
        assert "Great job!" in result.job.description_plain

    def test_currency_eur_mapped(self) -> None:
        raw = make_raw_job(salary_min=50000, salary_max=70000, salary_currency="EUR")
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.salary.currency == Currency.EUR

    def test_tags_as_string_list(self) -> None:
        raw = make_raw_job(tags=["React", "TypeScript", "Node.js"])
        result = self.parser.parse(raw)
        assert result.success is True
        assert "react" in result.job.skills

    def test_empty_tags_list(self) -> None:
        raw = make_raw_job(tags=[])
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.skills == []

    def test_fingerprint_deterministic(self) -> None:
        raw = make_raw_job()
        r1 = self.parser.parse(raw)
        r2 = self.parser.parse(raw)
        assert r1.job.fingerprint == r2.job.fingerprint

    def test_company_logo_url_extracted(self) -> None:
        raw = make_raw_job(company_logo="https://cdn.example.com/logo.png")
        result = self.parser.parse(raw)
        assert result.success is True
        assert result.job.company_logo_url == "https://cdn.example.com/logo.png"


# ── Metrics Tests ─────────────────────────────────────────────────────────────

class TestRemoteOKMetrics:

    def test_initial_state(self) -> None:
        m = RemoteOKMetrics()
        assert m.fetch_attempts == 0
        assert m.fetch_successes == 0
        assert m.fetch_failures == 0
        assert m.jobs_fetched_raw == 0

    def test_record_fetch_start(self) -> None:
        m = RemoteOKMetrics()
        m.record_fetch_start()
        assert m.fetch_attempts == 1
        assert m.first_fetch_at is not None
        assert m.last_fetch_at is not None

    def test_record_fetch_success(self) -> None:
        m = RemoteOKMetrics()
        m.record_fetch_start()
        m.record_fetch_success(
            raw_count=10,
            accepted=8,
            duplicates=1,
            parse_errors=1,
            validation_errors=0,
        )
        assert m.fetch_successes == 1
        assert m.jobs_fetched_raw == 10
        assert m.jobs_accepted == 8
        assert m.jobs_duplicates == 1
        assert m.jobs_parse_errors == 1
        assert m.last_success_at is not None

    def test_record_fetch_failure(self) -> None:
        m = RemoteOKMetrics()
        m.record_fetch_start()
        m.record_fetch_failure(error="connection refused")
        assert m.fetch_failures == 1
        assert m.last_failure_at is not None

    def test_success_rate_calculation(self) -> None:
        m = RemoteOKMetrics()
        m.record_fetch_start()
        m.record_fetch_success(raw_count=5, accepted=5, duplicates=0, parse_errors=0, validation_errors=0)
        m.record_fetch_start()
        m.record_fetch_failure(error="error")
        assert m.success_rate == pytest.approx(0.5)

    def test_success_rate_zero_when_no_attempts(self) -> None:
        m = RemoteOKMetrics()
        assert m.success_rate == 0.0

    def test_rate_limit_counter(self) -> None:
        m = RemoteOKMetrics()
        m.record_rate_limit_hit()
        m.record_rate_limit_hit()
        assert m.rate_limit_hits == 2

    def test_retry_counter(self) -> None:
        m = RemoteOKMetrics()
        m.record_retry()
        assert m.retry_attempts == 1

    def test_snapshot_structure(self) -> None:
        m = RemoteOKMetrics()
        snap = m.snapshot()
        assert snap["provider"] == "remoteok"
        assert "fetch_attempts" in snap
        assert "avg_latency_ms" in snap
        assert "success_rate" in snap

    def test_reset(self) -> None:
        m = RemoteOKMetrics()
        m.record_fetch_start()
        m.record_fetch_success(raw_count=5, accepted=4, duplicates=1, parse_errors=0, validation_errors=0)
        m.reset()
        assert m.fetch_attempts == 0
        assert m.fetch_successes == 0
        assert m.jobs_fetched_raw == 0
        assert m.first_fetch_at is None

    def test_avg_latency_ms_after_fetches(self) -> None:
        m = RemoteOKMetrics()
        m.record_fetch_start()
        m.record_fetch_success(raw_count=1, accepted=1, duplicates=0, parse_errors=0, validation_errors=0)
        assert m.avg_latency_ms >= 0.0


# ── Provider Unit Tests ───────────────────────────────────────────────────────

class TestRemoteOKProvider:
    """Tests for provider business logic (HTTP mocked via httpx.MockTransport)."""

    def _make_provider(self, **config_overrides: Any) -> RemoteOKProvider:
        config = make_config(**config_overrides)
        provider = RemoteOKProvider(config=config)
        # Inject a mock HTTP client so no real requests are made
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        provider._http_client = mock_client
        provider._owns_http_client = False
        return provider

    def test_provider_name(self) -> None:
        p = self._make_provider()
        assert p.name == "remoteok"

    def test_source_url(self) -> None:
        p = self._make_provider()
        assert "remoteok.com" in p.source_url

    def test_provider_registered_in_registry(self) -> None:
        from app.providers.base.registry import registry
        assert registry.is_registered("remoteok")

    @pytest.mark.asyncio
    async def test_fetch_jobs_success(self) -> None:
        p = self._make_provider()

        sample_job = {
            "id": "job-001",
            "slug": "senior-python-developer",
            "epoch": 1699000000,
            "company": "TestCo",
            "position": "Senior Python Developer",
            "tags": ["python", "remote"],
            "description": "<p>A Python developer role for remote work at TestCo.</p>",
            "location": "Worldwide",
            "salary_min": 90000,
            "salary_max": 130000,
            "salary_currency": "USD",
            "url": "https://remoteok.com/remote-jobs/job-001",
            "apply_url": "https://testco.com/apply",
        }

        api_response = make_api_response_list([sample_job])
        http_resp = make_http_response(api_response)
        p._http_client.get = AsyncMock(return_value=http_resp)

        response = await p.fetch_jobs({"page": 1})

        assert isinstance(response, ProviderResponse)
        assert response.total_fetched == 1
        assert response.total_new == 1
        assert len(response.jobs) == 1
        assert response.jobs[0].title == "Senior Python Developer"
        assert response.jobs[0].company == "TestCo"
        assert response.jobs[0].work_mode == WorkMode.REMOTE

    @pytest.mark.asyncio
    async def test_fetch_jobs_filters_irrelevant_api_results_locally(self) -> None:
        provider = self._make_provider()
        records = [
            {
                "id": "python-1",
                "company": "RelevantCo",
                "position": "Python Developer",
                "tags": ["python"],
                "description": "Build Python services in a fully remote engineering team.",
                "location": "Worldwide",
                "url": "https://remoteok.com/remote-jobs/python-1",
            },
            {
                "id": "admin-1",
                "company": "OtherCo",
                "position": "Administrative Assistant",
                "tags": ["operations"],
                "description": "Coordinate schedules and office operations for a distributed team.",
                "location": "Worldwide",
                "url": "https://remoteok.com/remote-jobs/admin-1",
            },
        ]
        provider._http_client.get = AsyncMock(
            return_value=make_http_response(make_api_response_list(records))
        )

        response = await provider.fetch_jobs({"query": "Python Developer"})

        assert [job.provider_job_id for job in response.jobs] == ["python-1"]

    @pytest.mark.asyncio
    async def test_fetch_jobs_skips_metadata_element(self) -> None:
        p = self._make_provider()

        # Only metadata, no actual jobs
        api_response = [{"legal": "...", "apiVersion": "1.0"}]
        http_resp = make_http_response(api_response)
        p._http_client.get = AsyncMock(return_value=http_resp)

        response = await p.fetch_jobs({})
        assert response.total_fetched == 0
        assert len(response.jobs) == 0

    @pytest.mark.asyncio
    async def test_fetch_jobs_http_429_raises_rate_limit_error(self) -> None:
        p = self._make_provider()
        http_resp = make_http_response({}, status_code=429, headers={"Retry-After": "60"})
        p._http_client.get = AsyncMock(return_value=http_resp)

        response = await p.fetch_jobs({})
        # Rate limit error becomes a pipeline error (not raised, captured)
        assert response.has_errors
        assert "rate_limit" in response.errors[0].error_code

    @pytest.mark.asyncio
    async def test_fetch_jobs_http_500_marks_error(self) -> None:
        p = self._make_provider()
        http_resp = make_http_response({}, status_code=500)
        p._http_client.get = AsyncMock(return_value=http_resp)

        response = await p.fetch_jobs({})
        assert response.has_errors

    @pytest.mark.asyncio
    async def test_fetch_jobs_timeout_marks_error(self) -> None:
        p = self._make_provider()
        p._http_client.get = AsyncMock(side_effect=httpx.TimeoutException("timed out"))

        response = await p.fetch_jobs({})
        assert response.has_errors

    @pytest.mark.asyncio
    async def test_fetch_jobs_non_json_marks_error(self) -> None:
        p = self._make_provider()
        http_resp = httpx.Response(
            status_code=200,
            content=b"not-json!!!",
            request=httpx.Request("GET", "https://remoteok.com/api"),
        )
        p._http_client.get = AsyncMock(return_value=http_resp)

        response = await p.fetch_jobs({})
        assert response.has_errors

    @pytest.mark.asyncio
    async def test_fetch_jobs_non_array_json_marks_error(self) -> None:
        p = self._make_provider()
        http_resp = make_http_response({"error": "not an array"})
        p._http_client.get = AsyncMock(return_value=http_resp)

        response = await p.fetch_jobs({})
        assert response.has_errors

    @pytest.mark.asyncio
    async def test_fetch_jobs_disabled_provider_returns_empty(self) -> None:
        p = self._make_provider(enabled=False)
        p._http_client.get = AsyncMock()  # Should not be called

        response = await p.fetch_jobs({})
        assert len(response.jobs) == 0
        p._http_client.get.assert_not_called()

    @pytest.mark.asyncio
    async def test_fetch_page_sets_page_number(self) -> None:
        p = self._make_provider()
        sample_job = {
            "id": "job-002",
            "company": "PageCo",
            "position": "DevOps Engineer",
            "tags": ["devops"],
            "description": "DevOps role at PageCo with full remote benefits and great culture.",
            "location": "Worldwide",
            "url": "https://remoteok.com/remote-jobs/job-002",
        }
        api_response = make_api_response_list([sample_job])
        http_resp = make_http_response(api_response)
        p._http_client.get = AsyncMock(return_value=http_resp)

        response = await p.fetch_page(page=2, page_size=20)
        assert response.page_fetched == 2

    @pytest.mark.asyncio
    async def test_fetch_all_pages_stops_on_no_more(self) -> None:
        p = self._make_provider()

        # First page has 1 job (less than page_size=20) → has_more=False
        sample_job = {
            "id": "job-003",
            "company": "FinalCo",
            "position": "ML Engineer",
            "tags": ["ml", "python"],
            "description": "Machine learning engineer role fully remote at FinalCo. Python required.",
            "location": "Worldwide",
            "url": "https://remoteok.com/remote-jobs/job-003",
        }
        api_response = make_api_response_list([sample_job])
        http_resp = make_http_response(api_response)
        p._http_client.get = AsyncMock(return_value=http_resp)

        responses = await p.fetch_all_pages(max_pages=5, page_size=20)
        assert len(responses) == 1  # Stopped after page 1 because has_more=False

    @pytest.mark.asyncio
    async def test_metrics_updated_after_fetch(self) -> None:
        p = self._make_provider()
        sample_job = {
            "id": "job-004",
            "company": "MetricsCo",
            "position": "Data Engineer",
            "tags": ["data", "sql"],
            "description": "Remote data engineering role at MetricsCo. SQL and Python required.",
            "location": "Worldwide",
            "url": "https://remoteok.com/remote-jobs/job-004",
        }
        api_response = make_api_response_list([sample_job])
        p._http_client.get = AsyncMock(return_value=make_http_response(api_response))

        await p.fetch_jobs({})
        snap = p.metrics_snapshot()

        assert snap["fetch_attempts"] == 1
        assert snap["fetch_successes"] == 1
        assert snap["jobs_fetched_raw"] == 1

    @pytest.mark.asyncio
    async def test_health_check_ok(self) -> None:
        p = self._make_provider()
        sample_data = [{"legal": "..."}]
        p._http_client.get = AsyncMock(return_value=make_http_response(sample_data))

        result = await p.health_check()
        assert result["provider"] == "remoteok"
        assert result["status"] == "ok"
        assert "latency_ms" in result

    @pytest.mark.asyncio
    async def test_health_check_error(self) -> None:
        p = self._make_provider()
        p._http_client.get = AsyncMock(side_effect=httpx.ConnectError("refused"))

        result = await p.health_check()
        assert result["status"] == "error"
        assert "error" in result

    def test_resolve_tags_from_string(self) -> None:
        tags = RemoteOKProvider._resolve_tags({"tags": "python,django,remote"})
        assert tags == ["python", "django", "remote"]

    def test_resolve_tags_from_list(self) -> None:
        tags = RemoteOKProvider._resolve_tags({"tags": ["Python", "Django"]})
        assert tags == ["python", "django"]

    def test_resolve_tags_empty(self) -> None:
        tags = RemoteOKProvider._resolve_tags({})
        assert tags == []

    @pytest.mark.asyncio
    async def test_multiple_jobs_all_parsed(self) -> None:
        p = self._make_provider()
        jobs = [
            {
                "id": f"job-{i}",
                "company": f"Company{i}",
                "position": f"Engineer {i}",
                "tags": ["python"],
                "description": f"Great remote engineering role at Company{i}. Python skills required.",
                "location": "Worldwide",
                "url": f"https://remoteok.com/remote-jobs/job-{i}",
            }
            for i in range(5)
        ]
        api_response = make_api_response_list(jobs)
        p._http_client.get = AsyncMock(return_value=make_http_response(api_response))

        response = await p.fetch_jobs({})
        assert response.total_fetched == 5
        assert response.total_new == 5
        assert len(response.jobs) == 5

    @pytest.mark.asyncio
    async def test_connect_error_captured_in_response(self) -> None:
        p = self._make_provider()
        p._http_client.get = AsyncMock(side_effect=httpx.ConnectError("no route"))

        response = await p.fetch_jobs({})
        assert response.has_errors
        assert "connection_error" in response.errors[0].error_code

    @pytest.mark.asyncio
    async def test_tag_filter_sent_in_request(self) -> None:
        p = self._make_provider()
        p._http_client.get = AsyncMock(
            return_value=make_http_response([{"legal": "..."}])
        )

        await p.fetch_jobs({"tags": ["python", "django"]})
        call_args = p._http_client.get.call_args
        # The URL should contain tag info
        url_arg = call_args[0][0] if call_args[0] else call_args.kwargs.get("url", "")
        assert "python" in url_arg or "tags" in str(call_args)
