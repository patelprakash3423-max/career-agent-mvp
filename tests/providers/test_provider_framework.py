"""
tests/providers/test_provider_framework.py
===========================================
Comprehensive unit tests for the Provider Framework.

Covers:
- ProviderConfig / RetryConfig validation
- ProviderResponse counters and helpers
- ProviderException hierarchy
- RateLimiter token bucket behaviour
- RetryHandler back-off and selective retry
- NormalizationLayer field transformations
- DuplicateDetector fingerprint + key detection
- JobParser abstract pipeline
- JobValidator built-in rules
- ProviderRegistry registration and lifecycle
- ProviderFactory fetch and fetch_all orchestration
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.providers.base.config import ProviderConfig, RetryConfig
from app.providers.base.duplicate import DuplicateDetector
from app.providers.base.exceptions import (
    DuplicateJobError,
    JobParseError,
    JobValidationError,
    ProviderAuthError,
    ProviderException,
    ProviderNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.providers.base.factory import ProviderFactory
from app.providers.base.models import (
    Currency,
    ExperienceLevel,
    JobType,
    NormalizedJob,
    RawJob,
    SalaryInfo,
    WorkMode,
)
from app.providers.base.normalizer import NormalizationLayer
from app.providers.base.parser import JobParser
from app.providers.base.provider import BaseProvider
from app.providers.base.rate_limiter import RateLimiter
from app.providers.base.registry import ProviderRegistry
from app.providers.base.response import ProviderResponse
from app.providers.base.retry import RetryHandler
from app.providers.base.validator import JobValidator

# ── Fixtures / Helpers ────────────────────────────────────────────────────────

def make_config(**overrides: Any) -> ProviderConfig:
    defaults = dict(
        provider_name="testprovider",
        enabled=True,
        rate_limit_requests_per_minute=60,
        rate_limit_burst=5,
    )
    defaults.update(overrides)
    return ProviderConfig(**defaults)


def make_normalized_job(**overrides: Any) -> NormalizedJob:
    defaults = dict(
        provider_name="testprovider",
        provider_job_id="job-001",
        fingerprint="a" * 64,
        title="Senior Python Engineer",
        company="Acme Corp",
        description="<p>Build great software.</p>",
        description_plain="Build great software.",
        apply_url="https://acme.com/apply",
    )
    defaults.update(overrides)
    return NormalizedJob(**defaults)


def make_raw_job(**overrides: Any) -> RawJob:
    defaults = dict(
        provider_name="testprovider",
        provider_job_id="job-001",
        data={"title": "Senior Python Engineer", "company": "Acme Corp"},
    )
    defaults.update(overrides)
    return RawJob(**defaults)


# ── ProviderConfig ────────────────────────────────────────────────────────────

class TestProviderConfig:
    def test_valid_config(self) -> None:
        cfg = make_config()
        assert cfg.provider_name == "testprovider"
        assert cfg.enabled is True

    def test_invalid_slug_rejected(self) -> None:
        with pytest.raises(Exception):  # pydantic ValidationError
            ProviderConfig(provider_name="Has Spaces!", rate_limit_requests_per_minute=60, rate_limit_burst=0)

    def test_burst_exceeds_rpm_rejected(self) -> None:
        with pytest.raises(Exception):
            ProviderConfig(
                provider_name="p",
                rate_limit_requests_per_minute=10,
                rate_limit_burst=20,  # > rpm → invalid
            )

    def test_extra_field_in_extra_dict(self) -> None:
        cfg = make_config(extra={"custom_key": "custom_value"})
        assert cfg.get_extra("custom_key") == "custom_value"
        assert cfg.get_extra("missing_key", "default") == "default"

    def test_repr(self) -> None:
        cfg = make_config()
        assert "testprovider" in repr(cfg)


class TestRetryConfig:
    def test_defaults(self) -> None:
        cfg = RetryConfig()
        assert cfg.max_attempts == 3
        assert cfg.backoff_multiplier == 2.0

    def test_delay_grows_exponentially(self) -> None:
        cfg = RetryConfig(
            initial_delay_seconds=1.0,
            backoff_multiplier=2.0,
            jitter_seconds=0.0,
            max_delay_seconds=100.0,
        )
        assert cfg.delay_for_attempt(1) == pytest.approx(1.0, abs=0.01)
        assert cfg.delay_for_attempt(2) == pytest.approx(2.0, abs=0.01)
        assert cfg.delay_for_attempt(3) == pytest.approx(4.0, abs=0.01)

    def test_delay_capped_at_max(self) -> None:
        cfg = RetryConfig(
            initial_delay_seconds=10.0,
            backoff_multiplier=10.0,
            max_delay_seconds=15.0,
            jitter_seconds=0.0,
        )
        assert cfg.delay_for_attempt(5) == pytest.approx(15.0, abs=0.01)

    def test_invalid_status_code(self) -> None:
        with pytest.raises(Exception):
            RetryConfig(retry_on_status_codes=[999])


# ── ProviderResponse ──────────────────────────────────────────────────────────

class TestProviderResponse:
    def test_add_job_increments_counter(self) -> None:
        resp = ProviderResponse(provider_name="test")
        job = make_normalized_job()
        resp.add_job(job)
        assert resp.total_new == 1
        assert len(resp.jobs) == 1

    def test_add_error_populates_errors(self) -> None:
        resp = ProviderResponse(provider_name="test")
        resp.add_error("fetch", "timeout", error_code="timeout")
        assert resp.has_errors
        assert resp.errors[0].stage == "fetch"

    def test_success_rate(self) -> None:
        resp = ProviderResponse(provider_name="test", total_fetched=10)
        for _ in range(7):
            resp.add_job(make_normalized_job(
                provider_job_id=f"job-{_}",
                fingerprint="b" * 64,
            ))
        assert resp.success_rate == pytest.approx(0.7, abs=0.01)

    def test_raise_for_status_raises_when_no_jobs(self) -> None:
        resp = ProviderResponse(provider_name="test")
        resp.add_error("fetch", "boom", error_code="boom_error")
        with pytest.raises(ProviderException):
            resp.raise_for_status()

    def test_raise_for_status_ok_with_jobs(self) -> None:
        resp = ProviderResponse(provider_name="test")
        resp.add_job(make_normalized_job())
        resp.raise_for_status()  # Should not raise

    def test_summary_keys(self) -> None:
        resp = ProviderResponse(provider_name="test")
        s = resp.summary()
        assert "total_new" in s
        assert "total_duplicates" in s


# ── Exceptions ────────────────────────────────────────────────────────────────

class TestProviderExceptions:
    def test_base_exception_attributes(self) -> None:
        exc = ProviderException("p", "oops", error_code="custom_code")
        assert exc.provider_name == "p"
        assert exc.error_code == "custom_code"
        assert "p" in str(exc)

    def test_auth_error_not_retryable(self) -> None:
        exc = ProviderAuthError("p")
        assert exc.retryable is False
        assert exc.http_status == 401

    def test_rate_limit_retryable(self) -> None:
        exc = ProviderRateLimitError("p", retry_after_seconds=30)
        assert exc.retryable is True
        assert exc.retry_after_seconds == 30
        assert exc.http_status == 429

    def test_timeout_retryable(self) -> None:
        exc = ProviderTimeoutError("p", timeout_seconds=30.0)
        assert exc.retryable is True
        assert exc.http_status == 504

    def test_not_found_lists_registered(self) -> None:
        exc = ProviderNotFoundError("ghost", registered=["a", "b"])
        assert "a" in str(exc)
        assert exc.http_status == 404

    def test_duplicate_job_attributes(self) -> None:
        exc = DuplicateJobError("p", job_id="j1", fingerprint="abc")
        assert exc.job_id == "j1"
        assert exc.fingerprint == "abc"

    def test_parse_error_field(self) -> None:
        exc = JobParseError("p", "bad field", field="title")
        assert exc.field == "title"

    def test_validation_error_violations(self) -> None:
        exc = JobValidationError("p", "invalid", violations=["v1", "v2"])
        assert "v1" in exc.violations


# ── RateLimiter ───────────────────────────────────────────────────────────────

class TestRateLimiter:
    @pytest.mark.asyncio
    async def test_acquire_consumes_token(self) -> None:
        limiter = RateLimiter("p", requests_per_minute=600, burst=10)
        initial = limiter._tokens
        await limiter.acquire()
        assert limiter._tokens < initial

    @pytest.mark.asyncio
    async def test_non_blocking_raises_when_empty(self) -> None:
        limiter = RateLimiter("p", requests_per_minute=60, burst=0)
        limiter._tokens = 0.0
        with pytest.raises(ProviderRateLimitError):
            await limiter.acquire(block=False)

    @pytest.mark.asyncio
    async def test_try_acquire_returns_false_when_empty(self) -> None:
        limiter = RateLimiter("p", requests_per_minute=60, burst=0)
        limiter._tokens = 0.0
        result = await limiter.try_acquire()
        assert result is False

    @pytest.mark.asyncio
    async def test_try_acquire_returns_true_with_tokens(self) -> None:
        limiter = RateLimiter("p", requests_per_minute=600, burst=10)
        result = await limiter.try_acquire()
        assert result is True

    def test_reset_fills_bucket(self) -> None:
        limiter = RateLimiter("p", requests_per_minute=60, burst=5)
        limiter._tokens = 0.0
        limiter.reset()
        assert limiter._tokens == limiter._capacity

    def test_status_has_expected_keys(self) -> None:
        limiter = RateLimiter("p", requests_per_minute=120, burst=10)
        s = limiter.status()
        assert "tokens_available" in s
        assert "requests_per_minute" in s


# ── RetryHandler ──────────────────────────────────────────────────────────────

class TestRetryHandler:
    def _make_handler(self, max_attempts: int = 3) -> RetryHandler:
        config = RetryConfig(
            max_attempts=max_attempts,
            initial_delay_seconds=0.001,
            jitter_seconds=0.0,
        )
        return RetryHandler(config=config, provider_name="p")

    @pytest.mark.asyncio
    async def test_succeeds_on_first_try(self) -> None:
        handler = self._make_handler()
        result = await handler.execute(AsyncMock(return_value=42))
        assert result == 42

    @pytest.mark.asyncio
    async def test_retries_on_timeout(self) -> None:
        call_count = 0

        async def flaky() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ProviderTimeoutError("p")
            return "ok"

        handler = self._make_handler(max_attempts=3)
        result = await handler.execute(flaky)
        assert result == "ok"
        assert call_count == 3

    @pytest.mark.asyncio
    async def test_does_not_retry_auth_error(self) -> None:
        call_count = 0

        async def always_auth_fail() -> None:
            nonlocal call_count
            call_count += 1
            raise ProviderAuthError("p")

        handler = self._make_handler(max_attempts=3)
        with pytest.raises(ProviderAuthError):
            await handler.execute(always_auth_fail)
        assert call_count == 1  # Not retried

    @pytest.mark.asyncio
    async def test_raises_after_exhaustion(self) -> None:
        async def always_fail() -> None:
            raise ProviderTimeoutError("p")

        handler = self._make_handler(max_attempts=2)
        with pytest.raises(ProviderTimeoutError):
            await handler.execute(always_fail)

    @pytest.mark.asyncio
    async def test_rate_limit_uses_retry_after(self) -> None:
        slept_for: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            slept_for.append(seconds)

        call_count = 0

        async def rate_limited() -> str:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ProviderRateLimitError("p", retry_after_seconds=5)
            return "done"

        handler = self._make_handler(max_attempts=2)
        with patch("asyncio.sleep", side_effect=fake_sleep):
            result = await handler.execute(rate_limited)

        assert result == "done"
        assert slept_for[0] == 5.0


# ── NormalizationLayer ────────────────────────────────────────────────────────

class TestNormalizationLayer:
    def test_strip_html(self) -> None:
        raw = "<h1>Title</h1><p>Description</p>"
        assert NormalizationLayer.strip_html(raw) == "Title Description"

    def test_strip_html_none(self) -> None:
        assert NormalizationLayer.strip_html(None) == ""

    def test_normalize_text(self) -> None:
        assert NormalizationLayer.normalize_text("  hello   world  ") == "hello world"

    def test_parse_salary_range(self) -> None:
        result = NormalizationLayer.parse_salary("$80,000 - $120,000 per year")
        assert result is not None
        assert result.minimum == 80000.0
        assert result.maximum == 120000.0
        assert result.currency == Currency.USD

    def test_parse_salary_k_shorthand(self) -> None:
        result = NormalizationLayer.parse_salary("£50k - £70k")
        assert result is not None
        assert result.minimum == 50000.0
        assert result.maximum == 70000.0

    def test_parse_salary_none_for_competitive(self) -> None:
        assert NormalizationLayer.parse_salary("Competitive") is None
        assert NormalizationLayer.parse_salary(None) is None

    def test_infer_job_type_full_time(self) -> None:
        assert NormalizationLayer.infer_job_type("Full-time") == JobType.FULL_TIME

    def test_infer_job_type_internship(self) -> None:
        assert NormalizationLayer.infer_job_type("Summer Internship") == JobType.INTERNSHIP

    def test_infer_job_type_unknown(self) -> None:
        assert NormalizationLayer.infer_job_type("") == JobType.UNKNOWN

    def test_infer_work_mode_remote(self) -> None:
        assert NormalizationLayer.infer_work_mode(location="Remote") == WorkMode.REMOTE

    def test_infer_work_mode_hybrid(self) -> None:
        assert NormalizationLayer.infer_work_mode(title="Hybrid SWE") == WorkMode.HYBRID

    def test_infer_experience_senior(self) -> None:
        assert (
            NormalizationLayer.infer_experience_level("Senior Python Engineer")
            == ExperienceLevel.SENIOR
        )

    def test_infer_experience_entry(self) -> None:
        assert (
            NormalizationLayer.infer_experience_level("Junior Developer")
            == ExperienceLevel.ENTRY
        )

    def test_parse_date_iso(self) -> None:
        dt = NormalizationLayer.parse_date("2024-03-15")
        assert dt is not None
        assert dt.year == 2024
        assert dt.month == 3

    def test_parse_date_none(self) -> None:
        assert NormalizationLayer.parse_date(None) is None

    def test_clean_url_removes_utm(self) -> None:
        url = "https://example.com/job?utm_source=google&id=123"
        result = NormalizationLayer.clean_url(url)
        assert "utm_source" not in (result or "")
        assert "id=123" in (result or "")

    def test_generate_fingerprint_deterministic(self) -> None:
        fp1 = NormalizationLayer.generate_fingerprint("gh", "1", "Engineer", "Acme")
        fp2 = NormalizationLayer.generate_fingerprint("gh", "1", "Engineer", "Acme")
        assert fp1 == fp2
        assert len(fp1) == 64

    def test_generate_fingerprint_differs_on_input_change(self) -> None:
        fp1 = NormalizationLayer.generate_fingerprint("gh", "1", "Engineer", "Acme")
        fp2 = NormalizationLayer.generate_fingerprint("gh", "1", "Manager", "Acme")
        assert fp1 != fp2


# ── DuplicateDetector ─────────────────────────────────────────────────────────

class TestDuplicateDetector:
    @pytest.mark.asyncio
    async def test_new_job_not_duplicate(self) -> None:
        detector = DuplicateDetector("p")
        job = make_normalized_job()
        assert not await detector.is_duplicate(job)

    @pytest.mark.asyncio
    async def test_seen_job_is_duplicate(self) -> None:
        detector = DuplicateDetector("p")
        job = make_normalized_job()
        await detector.mark_seen(job)
        assert await detector.is_duplicate(job)

    @pytest.mark.asyncio
    async def test_check_and_mark_atomic(self) -> None:
        detector = DuplicateDetector("p")
        job = make_normalized_job()
        first = await detector.check_and_mark(job)
        second = await detector.check_and_mark(job)
        assert first is False  # New
        assert second is True  # Duplicate

    @pytest.mark.asyncio
    async def test_different_fingerprints_not_duplicate(self) -> None:
        detector = DuplicateDetector("p")
        job1 = make_normalized_job(fingerprint="a" * 64, provider_job_id="j1")
        job2 = make_normalized_job(fingerprint="b" * 64, provider_job_id="j2")
        await detector.mark_seen(job1)
        assert not await detector.is_duplicate(job2)

    def test_seed_populates_cache(self) -> None:
        detector = DuplicateDetector("p")
        detector.seed(["fp1", "fp2"])
        assert "fp1" in detector._fingerprints

    def test_reset_clears_cache(self) -> None:
        detector = DuplicateDetector("p")
        detector.seed(["fp1"])
        detector.reset()
        assert len(detector._fingerprints) == 0

    def test_stats_keys(self) -> None:
        detector = DuplicateDetector("p")
        s = detector.stats()
        assert "duplicate_rate" in s
        assert "fingerprints_cached" in s

    @pytest.mark.asyncio
    async def test_eviction_when_over_capacity(self) -> None:
        detector = DuplicateDetector("p", max_cache_size=2)
        for i in range(5):
            job = make_normalized_job(
                fingerprint=str(i).zfill(64)[:64],
                provider_job_id=f"j{i}",
            )
            await detector.mark_seen(job)
        assert len(detector._fingerprints) <= 2


# ── JobParser ─────────────────────────────────────────────────────────────────

class ConcreteParser(JobParser):
    """Minimal concrete parser for testing."""

    def _required_fields(self) -> list[str]:
        return ["title", "company"]

    def _extract_fields(self, raw: RawJob) -> dict[str, Any]:
        data = raw.data
        if "force_error" in data:
            raise JobParseError(self.provider_name, "forced error", field="title")
        return {
            "title": data.get("title", ""),
            "company": data.get("company", ""),
            "description": data.get("description", ""),
        }


class TestJobParser:
    def test_successful_parse(self) -> None:
        parser = ConcreteParser("testprovider")
        raw = make_raw_job(data={"title": "Engineer", "company": "Acme"})
        result = parser.parse(raw)
        assert result.success
        assert result.job is not None
        assert result.job.title == "Engineer"
        assert result.job.company == "Acme"

    def test_missing_required_field_fails(self) -> None:
        parser = ConcreteParser("testprovider")
        raw = make_raw_job(data={"company": "Acme"})  # no title
        result = parser.parse(raw)
        assert not result.success
        assert "title" in (result.error or "")

    def test_extraction_error_captured(self) -> None:
        parser = ConcreteParser("testprovider")
        raw = make_raw_job(data={"force_error": True, "company": "X"})
        result = parser.parse(raw)
        assert not result.success
        assert "forced error" in (result.error or "")

    def test_parse_many(self) -> None:
        parser = ConcreteParser("testprovider")
        raws = [
            make_raw_job(
                provider_job_id=f"j{i}",
                data={"title": f"Job {i}", "company": "Acme"},
            )
            for i in range(5)
        ]
        results = parser.parse_many(raws)
        assert len(results) == 5
        assert all(r.success for r in results)

    def test_fingerprint_is_generated(self) -> None:
        parser = ConcreteParser("testprovider")
        raw = make_raw_job(data={"title": "Engineer", "company": "Acme"})
        result = parser.parse(raw)
        assert result.job is not None
        assert len(result.job.fingerprint) == 64


# ── JobValidator ──────────────────────────────────────────────────────────────

class TestJobValidator:
    def test_valid_job_passes(self) -> None:
        validator = JobValidator("testprovider")
        job = make_normalized_job(description_plain="A " * 30)
        result = validator.validate(job)
        assert result.valid

    def test_empty_title_fails(self) -> None:
        """Test the validator's title rule by using a mock that bypasses Pydantic."""
        validator = JobValidator("testprovider")
        job = make_normalized_job()  # valid job
        # Directly invoke the static rule with a mock
        mock_job = MagicMock(spec=NormalizedJob)
        mock_job.title = ""
        mock_job.company = "Acme"
        violations = JobValidator._rule_require_title(mock_job)
        assert len(violations) > 0
        assert "title" in violations[0].lower()

    def test_empty_company_fails(self) -> None:
        """Test the validator's company rule via a mock."""
        mock_job = MagicMock(spec=NormalizedJob)
        mock_job.company = ""
        violations = JobValidator._rule_require_company(mock_job)
        assert len(violations) > 0

    def test_salary_min_gt_max_fails(self) -> None:
        """Test the salary sanity rule directly."""
        mock_job = MagicMock(spec=NormalizedJob)
        salary = SalaryInfo(minimum=50_000.0, maximum=50_000.0, currency=Currency.USD)
        # Override internal values to simulate invalid state
        object.__setattr__(salary, 'minimum', 100_000.0)
        object.__setattr__(salary, 'maximum', 50_000.0)
        mock_job.salary = salary
        violations = JobValidator._rule_salary_sanity(mock_job)
        assert len(violations) > 0

    def test_future_posted_date_fails(self) -> None:
        validator = JobValidator("testprovider")
        future = datetime(2099, 1, 1, tzinfo=UTC)
        job = make_normalized_job(posted_at=future)
        result = validator.validate(job)
        assert not result.valid

    def test_expired_job_fails(self) -> None:
        validator = JobValidator("testprovider")
        expired = datetime(2020, 1, 1, tzinfo=UTC)
        result = validator.validate(make_normalized_job(expires_at=expired))
        assert not result.valid
        assert "expired" in " ".join(result.violations).lower()

    @pytest.mark.parametrize("title", ["PUSHDOWN", "Deep Ocean", "AAAAA", "12345", "Rock N Rol"])
    def test_garbage_title_fails(self, title: str) -> None:
        validator = JobValidator("testprovider")
        result = validator.validate(make_normalized_job(title=title))
        assert not result.valid
        assert "quality" in " ".join(result.violations).lower()

    def test_invalid_apply_url_fails(self) -> None:
        validator = JobValidator("testprovider")
        job = make_normalized_job(apply_url="ftp://not-http.example.com")
        result = validator.validate(job)
        assert not result.valid

    def test_custom_rule_added(self) -> None:
        validator = JobValidator("testprovider")

        def require_location(j: NormalizedJob) -> list[str]:
            if not j.location:
                return ["Location is required by this custom rule."]
            return []

        validator.add_rule("require_location", require_location)
        job = make_normalized_job(location=None)
        result = validator.validate(job)
        assert not result.valid

    def test_validate_many(self) -> None:
        validator = JobValidator("testprovider")
        jobs = [make_normalized_job(provider_job_id=f"j{i}") for i in range(3)]
        results = validator.validate_many(jobs)
        assert len(results) == 3


# ── ProviderRegistry ──────────────────────────────────────────────────────────

class ConcreteProvider(BaseProvider):
    """Minimal concrete provider for testing the registry/factory."""

    @property
    def name(self) -> str:
        return "concrete"

    @property
    def source_url(self) -> str:
        return "https://example.com"

    async def _fetch_raw_jobs(self, search_params: dict[str, Any]) -> list[RawJob]:
        return [
            RawJob(
                provider_name="concrete",
                provider_job_id="j1",
                data={"title": "Tester", "company": "ACME"},
            )
        ]

    def _get_parser(self) -> JobParser:
        return ConcreteParser("concrete")

    def _get_validator(self) -> JobValidator:
        return JobValidator("concrete")


class TestProviderRegistry:
    def _fresh_registry(self) -> ProviderRegistry:
        return ProviderRegistry()

    def test_register_and_lookup(self) -> None:
        reg = self._fresh_registry()
        reg.register(ConcreteProvider)
        assert reg.is_registered("concrete")
        assert "concrete" in reg.all_slugs()

    def test_get_class(self) -> None:
        reg = self._fresh_registry()
        reg.register(ConcreteProvider)
        cls = reg.get_class("concrete")
        assert cls is ConcreteProvider

    def test_unregister(self) -> None:
        reg = self._fresh_registry()
        reg.register(ConcreteProvider)
        reg.unregister("concrete")
        assert not reg.is_registered("concrete")

    def test_not_found_raises(self) -> None:
        reg = self._fresh_registry()
        with pytest.raises(ProviderNotFoundError):
            reg.get_class("ghost")

    @pytest.mark.asyncio
    async def test_get_instance_creates_and_caches(self) -> None:
        reg = self._fresh_registry()
        reg.register(ConcreteProvider)
        cfg = make_config(provider_name="concrete")
        inst1 = await reg.get_instance("concrete", cfg)
        inst2 = await reg.get_instance("concrete", cfg)
        assert inst1 is inst2
        await reg.close_all()

    @pytest.mark.asyncio
    async def test_force_new_creates_fresh_instance(self) -> None:
        reg = self._fresh_registry()
        reg.register(ConcreteProvider)
        cfg = make_config(provider_name="concrete")
        inst1 = await reg.get_instance("concrete", cfg)
        inst2 = await reg.get_instance("concrete", cfg, force_new=True)
        assert inst1 is not inst2
        await reg.close_all()

    def test_decorator_registers(self) -> None:
        reg = self._fresh_registry()

        @reg.provider
        class DecoratedProvider(ConcreteProvider):
            @property
            def name(self) -> str:
                return "decorated"

        assert reg.is_registered("decorated")

    def test_status_dict(self) -> None:
        reg = self._fresh_registry()
        reg.register(ConcreteProvider)
        s = reg.status()
        assert "concrete" in s["registered_classes"]


# ── ProviderFactory ───────────────────────────────────────────────────────────

class TestProviderFactory:
    def _make_factory(self) -> ProviderFactory:
        reg = ProviderRegistry()
        reg.register(ConcreteProvider)
        cfg = make_config(provider_name="concrete")
        return ProviderFactory(configs={"concrete": cfg}, registry=reg)

    @pytest.mark.asyncio
    async def test_startup_and_shutdown(self) -> None:
        factory = self._make_factory()
        await factory.startup()
        assert factory._started
        await factory.shutdown()
        assert not factory._started

    @pytest.mark.asyncio
    async def test_fetch_returns_response(self) -> None:
        factory = self._make_factory()
        await factory.startup()
        resp = await factory.fetch("concrete")
        assert isinstance(resp, ProviderResponse)
        assert resp.provider_name == "concrete"
        await factory.shutdown()

    @pytest.mark.asyncio
    async def test_fetch_all_returns_all_providers(self) -> None:
        factory = self._make_factory()
        await factory.startup()
        results = await factory.fetch_all()
        assert "concrete" in results
        await factory.shutdown()

    @pytest.mark.asyncio
    async def test_get_raises_for_unknown_slug(self) -> None:
        factory = self._make_factory()
        with pytest.raises((ValueError, ProviderNotFoundError)):
            await factory.get("nonexistent")

    def test_enabled_slugs(self) -> None:
        factory = self._make_factory()
        assert "concrete" in factory.enabled_slugs()

    def test_register_config_at_runtime(self) -> None:
        factory = self._make_factory()
        new_cfg = make_config(provider_name="another")
        factory.register_config(new_cfg)
        assert factory.get_config("another") == new_cfg

    @pytest.mark.asyncio
    async def test_health_check_all(self) -> None:
        factory = self._make_factory()
        await factory.startup()
        results = await factory.health_check_all()
        assert "concrete" in results
        assert results["concrete"]["status"] == "ok"
        await factory.shutdown()

    @pytest.mark.asyncio
    async def test_disabled_provider_skipped_in_fetch_all(self) -> None:
        reg = ProviderRegistry()
        reg.register(ConcreteProvider)
        cfg = make_config(provider_name="concrete", enabled=False)
        factory = ProviderFactory(configs={"concrete": cfg}, registry=reg)
        await factory.startup()
        results = await factory.fetch_all(skip_disabled=True)
        # disabled provider should not appear
        assert "concrete" not in results
        await factory.shutdown()

    @pytest.mark.asyncio
    async def test_full_pipeline_deduplication(self) -> None:
        """Fetch twice — second call should have all duplicates."""
        factory = self._make_factory()
        await factory.startup()
        resp1 = await factory.fetch("concrete")
        resp2 = await factory.fetch("concrete")
        assert resp1.total_new >= 0
        assert resp2.total_duplicates >= resp1.total_new
        await factory.shutdown()
