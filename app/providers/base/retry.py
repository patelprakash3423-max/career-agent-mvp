"""
app/providers/base/retry.py
============================
``RetryHandler`` — exponential back-off retry logic for provider HTTP calls.

Usage
-----
    handler = RetryHandler(config=provider_config.retry, provider_name="greenhouse")

    async def my_operation() -> dict:
        ...

    result = await handler.execute(my_operation)

The ``execute()`` method wraps any coroutine with:
  1. Configurable max attempts.
  2. Per-attempt delay with exponential back-off + jitter.
  3. Selective retry based on exception type and HTTP status code.
  4. Structured logging of every attempt and outcome.
  5. Re-raises the *last* exception if all attempts are exhausted.

Retryable Exceptions
--------------------
- :exc:`ProviderRateLimitError`   (always retried, respects retry_after_seconds)
- :exc:`ProviderTimeoutError`     (always retried)
- ``httpx.ConnectError``          (transient network failure)
- ``httpx.ReadTimeout``           (transient network failure)
- Any ``ProviderException`` where ``retryable=True``

Non-Retryable Exceptions
------------------------
- :exc:`ProviderAuthError`        (must fix credentials first)
- :exc:`ProviderNotFoundError`    (provider is simply not registered)
- :exc:`JobParseError`            (data issue, retrying will not help)
- :exc:`JobValidationError`       (data issue, retrying will not help)
- Any exception not in the retryable set
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import functools
from typing import Any, TypeVar

from app.providers.base.config import RetryConfig
from utils.logger import get_logger

_logger = get_logger(__name__)
_T = TypeVar("_T")


class RetryHandler:
    """
    Configurable exponential back-off retry wrapper for async operations.

    Parameters
    ----------
    config:
        :class:`~app.providers.base.config.RetryConfig` instance specifying
        attempt count, delays, multipliers, and retryable HTTP status codes.
    provider_name:
        Provider slug — used in log messages only.
    """

    def __init__(self, config: RetryConfig, provider_name: str) -> None:
        self.config = config
        self.provider_name = provider_name

    # ── Core Execute ─────────────────────────────────────────────────────────

    async def execute(
        self,
        operation: Callable[..., Awaitable[_T]],
        *args: Any,
        operation_name: str = "provider_operation",
        **kwargs: Any,
    ) -> _T:
        """
        Execute ``operation(*args, **kwargs)`` with automatic retries.

        Parameters
        ----------
        operation:
            An async callable to retry.
        *args:
            Positional arguments forwarded to ``operation``.
        operation_name:
            Label used in log messages for clarity.
        **kwargs:
            Keyword arguments forwarded to ``operation``.

        Returns
        -------
        _T
            The return value of a successful ``operation`` call.

        Raises
        ------
        Exception
            The last exception raised after all attempts are exhausted, or
            immediately for non-retryable errors.
        """
        last_exc: BaseException | None = None

        for attempt in range(1, self.config.max_attempts + 1):
            try:
                _logger.debug(
                    "retry_attempt",
                    provider=self.provider_name,
                    operation=operation_name,
                    attempt=attempt,
                    max_attempts=self.config.max_attempts,
                )
                result: _T = await operation(*args, **kwargs)
                if attempt > 1:
                    _logger.info(
                        "retry_succeeded",
                        provider=self.provider_name,
                        operation=operation_name,
                        attempt=attempt,
                    )
                return result

            except Exception as exc:
                last_exc = exc

                if not self._should_retry(exc):
                    _logger.warning(
                        "retry_non_retryable",
                        provider=self.provider_name,
                        operation=operation_name,
                        attempt=attempt,
                        error=str(exc),
                        exc_type=type(exc).__name__,
                    )
                    raise

                if attempt == self.config.max_attempts:
                    _logger.error(
                        "retry_exhausted",
                        provider=self.provider_name,
                        operation=operation_name,
                        total_attempts=self.config.max_attempts,
                        error=str(exc),
                    )
                    raise

                delay = self._compute_delay(attempt, exc)
                _logger.warning(
                    "retry_sleeping",
                    provider=self.provider_name,
                    operation=operation_name,
                    attempt=attempt,
                    next_attempt=attempt + 1,
                    delay_seconds=round(delay, 3),
                    error=str(exc),
                )
                await asyncio.sleep(delay)

        # Should be unreachable, but satisfies type checker
        assert last_exc is not None
        raise last_exc

    # ── Decorator API ─────────────────────────────────────────────────────────

    def retryable(
        self,
        operation_name: str | None = None,
    ) -> Callable[[Callable[..., Awaitable[_T]]], Callable[..., Awaitable[_T]]]:
        """
        Decorator that wraps an async method with retry logic.

        Example
        -------
            handler = RetryHandler(config, "greenhouse")

            @handler.retryable(operation_name="fetch_jobs")
            async def _do_fetch(self, page: int) -> list[dict]:
                ...
        """

        def decorator(
            func: Callable[..., Awaitable[_T]],
        ) -> Callable[..., Awaitable[_T]]:
            @functools.wraps(func)
            async def wrapper(*args: Any, **kwargs: Any) -> _T:
                name = operation_name or func.__name__
                return await self.execute(func, *args, operation_name=name, **kwargs)

            return wrapper

        return decorator

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _should_retry(self, exc: BaseException) -> bool:
        """
        Determine whether the given exception warrants a retry attempt.

        Priority order
        --------------
        1. Always retry ``ProviderRateLimitError`` and ``ProviderTimeoutError``.
        2. Check ``retryable`` flag on any ``ProviderException``.
        3. Retry on ``httpx`` network errors (ConnectError, ReadTimeout, etc.).
        4. Default: do not retry.
        """
        from app.providers.base.exceptions import (
            JobParseError,
            JobValidationError,
            ProviderAuthError,
            ProviderException,
            ProviderNotFoundError,
            ProviderRateLimitError,
            ProviderTimeoutError,
        )

        # Explicit non-retryable types
        if isinstance(exc, (ProviderAuthError, ProviderNotFoundError, JobParseError, JobValidationError)):
            return False

        # Always retry these
        if isinstance(exc, (ProviderRateLimitError, ProviderTimeoutError)):
            return True

        # Honour the retryable flag on generic ProviderException
        if isinstance(exc, ProviderException):
            return exc.retryable

        # Retry on httpx transient network errors (import lazily to avoid hard dep)
        try:
            import httpx

            if isinstance(
                exc,
                (
                    httpx.ConnectError,
                    httpx.ReadTimeout,
                    httpx.WriteTimeout,
                    httpx.ConnectTimeout,
                    httpx.RemoteProtocolError,
                ),
            ):
                return True
        except ImportError:
            pass

        return False

    def _compute_delay(self, attempt: int, exc: BaseException) -> float:
        """
        Compute the delay before the next attempt.

        For ``ProviderRateLimitError`` with a known ``retry_after_seconds``,
        that value takes precedence over the back-off formula.
        """
        from app.providers.base.exceptions import ProviderRateLimitError

        if isinstance(exc, ProviderRateLimitError) and exc.retry_after_seconds is not None:
            return float(exc.retry_after_seconds)

        return self.config.delay_for_attempt(attempt)

    def __repr__(self) -> str:
        return (
            f"RetryHandler("
            f"provider={self.provider_name!r}, "
            f"max_attempts={self.config.max_attempts})"
        )
