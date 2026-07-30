"""Async retry policy for transient browser failures."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

T = TypeVar("T")


class RetryManager:
    async def run(
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        attempts: int,
        delay_seconds: float,
        retry_on: tuple[type[Exception], ...] = (
            PlaywrightTimeoutError,
            PlaywrightError,
        ),
    ) -> T:
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                return await operation()
            except retry_on as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    await asyncio.sleep(delay_seconds * (2**attempt))
        if last_error is None:
            raise RuntimeError("Retry operation was not attempted")
        raise last_error

