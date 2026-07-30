"""Concurrency-safe pool of Playwright browser processes."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from playwright.async_api import Browser


class BrowserPool:
    def __init__(
        self,
        launcher: Callable[[], Awaitable[Browser]],
        *,
        max_size: int = 3,
    ) -> None:
        if max_size < 1:
            raise ValueError("max_size must be at least 1")
        self._launcher = launcher
        self._max_size = max_size
        self._available: asyncio.Queue[Browser] = asyncio.Queue()
        self._all: list[Browser] = []
        self._lock = asyncio.Lock()

    async def acquire(self) -> Browser:
        try:
            browser = self._available.get_nowait()
            if browser.is_connected():
                return browser
        except asyncio.QueueEmpty:
            pass

        async with self._lock:
            if len(self._all) < self._max_size:
                browser = await self._launcher()
                self._all.append(browser)
                return browser

        while True:
            browser = await self._available.get()
            if browser.is_connected():
                return browser

    async def release(self, browser: Browser, *, discard: bool = False) -> None:
        if discard or not browser.is_connected():
            async with self._lock:
                if browser in self._all:
                    self._all.remove(browser)
            try:
                await browser.close()
            except Exception:
                pass
            return
        await self._available.put(browser)

    async def close(self) -> None:
        async with self._lock:
            browsers, self._all = self._all, []
        for browser in browsers:
            try:
                await browser.close()
            except Exception:
                pass

    @property
    def size(self) -> int:
        return len(self._all)

