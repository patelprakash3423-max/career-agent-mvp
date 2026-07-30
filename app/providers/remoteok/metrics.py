"""
app/providers/remoteok/metrics.py
==================================
Provider-level metrics collector for the RemoteOK provider.

Tracks:
- Total fetch attempts
- Successful fetches
- Failed fetches
- Total jobs fetched (raw count from API)
- Total jobs accepted (passed all pipeline stages)
- Total duplicates skipped
- Total parse errors
- Total validation errors
- Cumulative and average fetch latency
- Rate-limit hit count
- Last fetch timestamp
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import time
from typing import Any

from utils.logger import get_logger

_logger = get_logger(__name__)

PROVIDER_NAME = "remoteok"


@dataclass
class RemoteOKMetrics:
    """
    Thread-safe-ish in-process metrics store for the RemoteOK provider.

    All counters are integers; latency values are floats (milliseconds).
    Use :meth:`snapshot` to read a consistent dict for export to Prometheus,
    StatsD, or structured logs.
    """

    # ── Counters ──────────────────────────────────────────────────────────────
    fetch_attempts: int = 0
    fetch_successes: int = 0
    fetch_failures: int = 0

    jobs_fetched_raw: int = 0
    jobs_accepted: int = 0
    jobs_duplicates: int = 0
    jobs_parse_errors: int = 0
    jobs_validation_errors: int = 0

    rate_limit_hits: int = 0
    retry_attempts: int = 0

    # ── Latency (ms) ─────────────────────────────────────────────────────────
    total_latency_ms: float = 0.0
    min_latency_ms: float = float("inf")
    max_latency_ms: float = 0.0

    # ── Timestamps ───────────────────────────────────────────────────────────
    first_fetch_at: datetime | None = None
    last_fetch_at: datetime | None = None
    last_success_at: datetime | None = None
    last_failure_at: datetime | None = None

    # ── Internal timing state ─────────────────────────────────────────────────
    _fetch_start: float = field(default=0.0, repr=False, compare=False)

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def record_fetch_start(self) -> None:
        """Call when a fetch pipeline begins."""
        self._fetch_start = time.monotonic()
        self.fetch_attempts += 1
        now = datetime.utcnow()
        if self.first_fetch_at is None:
            self.first_fetch_at = now
        self.last_fetch_at = now
        _logger.debug(
            "remoteok_metrics_fetch_start",
            attempt=self.fetch_attempts,
        )

    def record_fetch_success(
        self,
        *,
        raw_count: int,
        accepted: int,
        duplicates: int,
        parse_errors: int,
        validation_errors: int,
    ) -> None:
        """Call when a fetch pipeline completes successfully."""
        self.fetch_successes += 1
        self.last_success_at = datetime.utcnow()

        self.jobs_fetched_raw += raw_count
        self.jobs_accepted += accepted
        self.jobs_duplicates += duplicates
        self.jobs_parse_errors += parse_errors
        self.jobs_validation_errors += validation_errors

        elapsed_ms = (time.monotonic() - self._fetch_start) * 1000
        self._update_latency(elapsed_ms)

        _logger.info(
            "remoteok_metrics_fetch_success",
            raw_count=raw_count,
            accepted=accepted,
            duplicates=duplicates,
            latency_ms=round(elapsed_ms, 2),
        )

    def record_fetch_failure(self, *, error: str) -> None:
        """Call when the fetch pipeline raises an unrecoverable error."""
        self.fetch_failures += 1
        self.last_failure_at = datetime.utcnow()
        elapsed_ms = (time.monotonic() - self._fetch_start) * 1000
        self._update_latency(elapsed_ms)
        _logger.warning(
            "remoteok_metrics_fetch_failure",
            error=error,
            latency_ms=round(elapsed_ms, 2),
        )

    def record_rate_limit_hit(self) -> None:
        """Increment rate-limit hit counter."""
        self.rate_limit_hits += 1
        _logger.debug("remoteok_metrics_rate_limit_hit", total=self.rate_limit_hits)

    def record_retry(self) -> None:
        """Increment retry counter."""
        self.retry_attempts += 1

    # ── Latency helpers ───────────────────────────────────────────────────────

    def _update_latency(self, ms: float) -> None:
        self.total_latency_ms += ms
        if ms < self.min_latency_ms:
            self.min_latency_ms = ms
        if ms > self.max_latency_ms:
            self.max_latency_ms = ms

    @property
    def avg_latency_ms(self) -> float:
        """Average fetch latency in milliseconds."""
        total = self.fetch_successes + self.fetch_failures
        if total == 0:
            return 0.0
        return self.total_latency_ms / total

    @property
    def success_rate(self) -> float:
        """Fraction of fetch attempts that succeeded (0.0–1.0)."""
        if self.fetch_attempts == 0:
            return 0.0
        return self.fetch_successes / self.fetch_attempts

    # ── Export ────────────────────────────────────────────────────────────────

    def snapshot(self) -> dict[str, Any]:
        """
        Return a serialisable snapshot of all current metrics.

        Suitable for Prometheus labels, StatsD gauges, or structured log lines.
        """
        return {
            "provider": PROVIDER_NAME,
            # Fetch counts
            "fetch_attempts": self.fetch_attempts,
            "fetch_successes": self.fetch_successes,
            "fetch_failures": self.fetch_failures,
            "success_rate": round(self.success_rate, 4),
            # Job counts
            "jobs_fetched_raw": self.jobs_fetched_raw,
            "jobs_accepted": self.jobs_accepted,
            "jobs_duplicates": self.jobs_duplicates,
            "jobs_parse_errors": self.jobs_parse_errors,
            "jobs_validation_errors": self.jobs_validation_errors,
            # Reliability
            "rate_limit_hits": self.rate_limit_hits,
            "retry_attempts": self.retry_attempts,
            # Latency
            "avg_latency_ms": round(self.avg_latency_ms, 2),
            "min_latency_ms": round(self.min_latency_ms, 2) if self.fetch_attempts else 0.0,
            "max_latency_ms": round(self.max_latency_ms, 2),
            # Timestamps
            "first_fetch_at": self.first_fetch_at.isoformat() if self.first_fetch_at else None,
            "last_fetch_at": self.last_fetch_at.isoformat() if self.last_fetch_at else None,
            "last_success_at": self.last_success_at.isoformat() if self.last_success_at else None,
            "last_failure_at": self.last_failure_at.isoformat() if self.last_failure_at else None,
        }

    def reset(self) -> None:
        """Reset all metrics to zero / None (useful in tests)."""
        self.fetch_attempts = 0
        self.fetch_successes = 0
        self.fetch_failures = 0
        self.jobs_fetched_raw = 0
        self.jobs_accepted = 0
        self.jobs_duplicates = 0
        self.jobs_parse_errors = 0
        self.jobs_validation_errors = 0
        self.rate_limit_hits = 0
        self.retry_attempts = 0
        self.total_latency_ms = 0.0
        self.min_latency_ms = float("inf")
        self.max_latency_ms = 0.0
        self.first_fetch_at = None
        self.last_fetch_at = None
        self.last_success_at = None
        self.last_failure_at = None

    def __repr__(self) -> str:
        return (
            f"RemoteOKMetrics("
            f"attempts={self.fetch_attempts}, "
            f"success={self.fetch_successes}, "
            f"accepted={self.jobs_accepted})"
        )
