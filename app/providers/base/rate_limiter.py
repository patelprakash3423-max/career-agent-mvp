"""
app/providers/base/rate_limiter.py
===================================
Token-bucket rate limiter for provider HTTP requests.

``RateLimiter`` enforces the per-provider ``rate_limit_requests_per_minute``
and ``rate_limit_burst`` settings from :class:`~app.providers.base.config.ProviderConfig`.

Algorithm — Token Bucket
------------------------
- The bucket starts full (capacity = burst + sustained rate per second).
- One token is consumed per request.
- Tokens refill at a constant rate (``rate_limit_requests_per_minute / 60``
  tokens per second).
- When the bucket is empty, ``acquire()`` either raises
  ``ProviderRateLimitError`` (non-blocking mode) or sleeps until a token
  is available (blocking mode).

Thread / Coroutine Safety
-------------------------
All state mutations are protected by an ``asyncio.Lock`` so that concurrent
``fetch_jobs()`` coroutines in the same event loop are serialised correctly.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from utils.logger import get_logger

_logger = get_logger(__name__)


class RateLimiter:
    """
    Async token-bucket rate limiter.

    Parameters
    ----------
    provider_name:
        Provider slug — used only for logging / error messages.
    requests_per_minute:
        Sustained request rate.  Fractional values are allowed.
    burst:
        Extra token capacity above the per-second refill rate.
        Allows short bursts without being throttled.
    """

    def __init__(
        self,
        provider_name: str,
        requests_per_minute: int,
        burst: int = 0,
    ) -> None:
        if requests_per_minute <= 0:
            raise ValueError("requests_per_minute must be > 0")

        self.provider_name = provider_name
        self.requests_per_minute = requests_per_minute
        self.burst = burst

        # Token refill rate in tokens-per-second
        self._rate: float = requests_per_minute / 60.0
        # Maximum token capacity (sustained per-second + burst)
        self._capacity: float = self._rate + burst
        # Current token count — starts full
        self._tokens: float = self._capacity
        # Last time the bucket was refilled
        self._last_refill: float = time.monotonic()
        # Asyncio lock for coroutine-safe mutations
        self._lock: asyncio.Lock = asyncio.Lock()

        _logger.debug(
            "rate_limiter_created",
            provider=provider_name,
            requests_per_minute=requests_per_minute,
            burst=burst,
            capacity=self._capacity,
        )

    # ── Internal ─────────────────────────────────────────────────────────────

    def _refill(self) -> None:
        """Add tokens that have accrued since the last refill call."""
        now = time.monotonic()
        elapsed = now - self._last_refill
        new_tokens = elapsed * self._rate
        self._tokens = min(self._capacity, self._tokens + new_tokens)
        self._last_refill = now

    @property
    def _wait_time(self) -> float:
        """Seconds until one token will be available (0 if already available)."""
        if self._tokens >= 1.0:
            return 0.0
        return (1.0 - self._tokens) / self._rate

    # ── Public API ────────────────────────────────────────────────────────────

    async def acquire(self, *, block: bool = True) -> None:
        """
        Acquire one token from the bucket.

        Parameters
        ----------
        block:
            When ``True`` (default), sleep until a token is available.
            When ``False``, raise :exc:`ProviderRateLimitError` immediately
            if no token is available.

        Raises
        ------
        ProviderRateLimitError
            If ``block=False`` and the bucket is empty.
        """
        from app.providers.base.exceptions import ProviderRateLimitError

        async with self._lock:
            self._refill()

            if self._tokens >= 1.0:
                self._tokens -= 1.0
                _logger.debug(
                    "rate_limiter_token_acquired",
                    provider=self.provider_name,
                    tokens_remaining=round(self._tokens, 2),
                )
                return

            if not block:
                wait = self._wait_time
                raise ProviderRateLimitError(
                    provider_name=self.provider_name,
                    message=(
                        f"Rate limit exceeded for '{self.provider_name}'. "
                        f"Retry after {wait:.2f}s."
                    ),
                    retry_after_seconds=int(wait) + 1,
                )

            # Blocking: sleep until a token is available
            wait = self._wait_time
            _logger.debug(
                "rate_limiter_sleeping",
                provider=self.provider_name,
                wait_seconds=round(wait, 3),
            )

        # Release the lock while sleeping so other coroutines don't deadlock
        await asyncio.sleep(wait)

        # Re-acquire with blocking after sleep
        await self.acquire(block=True)

    async def try_acquire(self) -> bool:
        """
        Non-blocking token acquisition.

        Returns
        -------
        bool
            ``True`` if a token was acquired, ``False`` if the bucket is empty.
        """
        async with self._lock:
            self._refill()
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return True
            return False

    def status(self) -> dict[str, Any]:
        """Return a snapshot of the rate limiter state for observability."""
        self._refill()
        return {
            "provider": self.provider_name,
            "tokens_available": round(self._tokens, 2),
            "capacity": round(self._capacity, 2),
            "rate_per_second": round(self._rate, 4),
            "requests_per_minute": self.requests_per_minute,
            "burst": self.burst,
        }

    def reset(self) -> None:
        """Reset the bucket to full capacity (useful in tests)."""
        self._tokens = self._capacity
        self._last_refill = time.monotonic()
        _logger.debug("rate_limiter_reset", provider=self.provider_name)

    def __repr__(self) -> str:
        return (
            f"RateLimiter("
            f"provider={self.provider_name!r}, "
            f"rpm={self.requests_per_minute}, "
            f"burst={self.burst}, "
            f"tokens={self._tokens:.2f})"
        )
