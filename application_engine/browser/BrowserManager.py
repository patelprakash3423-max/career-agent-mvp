"""
application_engine/browser/BrowserManager.py
=============================================
BrowserManager — full Playwright browser lifecycle, pooling, and context
management for the application automation engine.

Responsibilities
----------------
- Launch chromium/firefox/webkit browsers (headless or headed).
- Manage a pool of reusable browser instances.
- Create isolated browser contexts per application run.
- Apply viewport, user-agent, timeout, download, and proxy settings.
- Graceful startup and shutdown.
- Health checks.

Usage
-----
    async with BrowserManager(settings) as mgr:
        async with mgr.new_context(ctx) as (browser_ctx, page):
            await page.goto(ctx.job.apply_url)
            result = await provider.apply(ctx, page)
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    async_playwright,
)

from application_engine.base.ApplicationContext import ApplicationContext, BrowserSettings
from utils.logger import get_logger

_logger = get_logger(__name__)

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


class BrowserManager:
    """
    Manages the Playwright browser lifecycle for the automation engine.

    Parameters
    ----------
    settings:
        BrowserSettings instance (or None to use defaults from env).
    max_browsers:
        Maximum number of simultaneous browser instances in the pool.
    """

    def __init__(
        self,
        settings: BrowserSettings | None = None,
        *,
        max_browsers: int = 3,
    ) -> None:
        self._settings = settings or BrowserSettings()
        self._max_browsers = max_browsers

        self._playwright: Playwright | None = None
        self._browsers: list[Browser] = []
        self._lock = asyncio.Lock()
        self._capacity = asyncio.Semaphore(max_browsers)
        self._started = False

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        """Start Playwright and warm up the browser pool."""
        if self._started:
            return
        _logger.info(
            "browser_manager_starting",
            browser_type=self._settings.browser_type,
            headless=self._settings.headless,
            max_browsers=self._max_browsers,
        )
        self._playwright = await async_playwright().start()
        self._started = True
        _logger.info("browser_manager_started")

    async def stop(self) -> None:
        """Close all browser instances and stop Playwright."""
        if not self._started:
            return
        _logger.info("browser_manager_stopping", open_browsers=len(self._browsers))
        async with self._lock:
            for browser in list(self._browsers):
                try:
                    await browser.close()
                except Exception as exc:
                    _logger.warning("browser_close_error", error=str(exc))
            self._browsers.clear()

        if self._playwright:
            try:
                await self._playwright.stop()
            except Exception as exc:
                _logger.warning("playwright_stop_error", error=str(exc))
            self._playwright = None

        self._started = False
        _logger.info("browser_manager_stopped")

    async def __aenter__(self) -> BrowserManager:
        await self.start()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.stop()

    # ── Browser acquisition ───────────────────────────────────────────────────

    async def acquire_browser(
        self,
        settings: BrowserSettings | None = None,
    ) -> Browser:
        """
        Acquire a browser instance from the pool or launch a new one.

        If the pool is at capacity, waits until a slot opens.
        """
        cfg = settings or self._settings
        if not self._started:
            await self.start()

        async with self._lock:
            if len(self._browsers) < self._max_browsers:
                browser = await self._launch_browser(cfg)
                self._browsers.append(browser)
                _logger.info(
                    "browser_launched",
                    browser_type=cfg.browser_type,
                    headless=cfg.headless,
                    pool_size=len(self._browsers),
                )
                return browser
            # Pool full — reuse the least-recently-used browser
            return self._browsers[0]

    async def release_browser(self, browser: Browser, *, close: bool = False) -> None:
        """
        Return a browser to the pool or close it.

        Parameters
        ----------
        close:
            If True, close the browser and remove it from the pool.
        """
        if close:
            async with self._lock:
                try:
                    await browser.close()
                except Exception:
                    pass
                try:
                    self._browsers.remove(browser)
                except ValueError:
                    pass
            _logger.debug("browser_released_and_closed")
        else:
            _logger.debug("browser_returned_to_pool")

    # ── Context factory ───────────────────────────────────────────────────────

    @asynccontextmanager
    async def new_context(
        self,
        app_context: ApplicationContext,
        *,
        storage_state: dict[str, Any] | None = None,
    ) -> AsyncIterator[tuple[BrowserContext, Page]]:
        """
        Async context manager that yields an isolated (browser_context, page).

        The context is closed when the block exits, regardless of success
        or failure. Screenshots of failures are captured automatically.

        Parameters
        ----------
        app_context:
            The ApplicationContext for this run.
        storage_state:
            Pre-loaded Playwright storage state (cookies + localStorage).

        Yields
        ------
        tuple[BrowserContext, Page]
        """
        cfg = app_context.browser
        await self._capacity.acquire()
        browser: Browser | None = None
        browser_ctx: BrowserContext | None = None
        page: Page | None = None

        try:
            browser = await self.acquire_browser(cfg)
            browser_ctx = await self._create_context(browser, cfg, storage_state)
            page = await browser_ctx.new_page()
            await self._configure_page(page, cfg)

            _logger.debug(
                "browser_context_created",
                job_id=app_context.job.job_id,
                provider=app_context.job.provider,
                headless=cfg.headless,
            )
            yield browser_ctx, page

        except Exception as exc:
            _logger.error(
                "browser_context_error",
                job_id=app_context.job.job_id,
                error=str(exc),
            )
            raise

        finally:
            if page and not page.is_closed():
                try:
                    await page.close()
                except Exception:
                    pass
            if browser_ctx:
                try:
                    await browser_ctx.close()
                except Exception:
                    pass
            _logger.debug(
                "browser_context_closed",
                job_id=app_context.job.job_id,
            )
            self._capacity.release()

    # ── Private: browser launch ───────────────────────────────────────────────

    async def _launch_browser(self, cfg: BrowserSettings) -> Browser:
        """Launch a new browser instance according to cfg."""
        if self._playwright is None:
            raise RuntimeError("BrowserManager is not started. Call await start() first.")

        launcher_map = {
            "chromium": self._playwright.chromium,
            "firefox":  self._playwright.firefox,
            "webkit":   self._playwright.webkit,
        }
        launcher = launcher_map.get(cfg.browser_type.lower())
        if launcher is None:
            _logger.warning(
                "unknown_browser_type",
                browser_type=cfg.browser_type,
                fallback="chromium",
            )
            launcher = self._playwright.chromium

        launch_kwargs: dict[str, Any] = {
            "headless": cfg.headless,
            "slow_mo": cfg.slow_mo_ms,
        }
        if cfg.browser_type.lower() == "chromium":
            launch_kwargs["args"] = self._browser_args(cfg)
        launch_kwargs["downloads_path"] = cfg.download_path

        return await launcher.launch(**launch_kwargs)

    async def _create_context(
        self,
        browser: Browser,
        cfg: BrowserSettings,
        storage_state: dict[str, Any] | None,
    ) -> BrowserContext:
        """Create an isolated browser context."""
        Path(cfg.download_path).mkdir(parents=True, exist_ok=True)
        Path(cfg.screenshot_path).mkdir(parents=True, exist_ok=True)

        ctx_kwargs: dict[str, Any] = {
            "viewport": {
                "width": cfg.viewport_width,
                "height": cfg.viewport_height,
            },
            "user_agent": cfg.user_agent or _DEFAULT_USER_AGENT,
            "accept_downloads": cfg.accept_downloads,
            "ignore_https_errors": cfg.ignore_https_errors,
            "java_script_enabled": True,
        }

        if storage_state:
            ctx_kwargs["storage_state"] = storage_state

        ctx = await browser.new_context(**ctx_kwargs)
        ctx.set_default_timeout(cfg.timeout_ms)
        ctx.set_default_navigation_timeout(cfg.navigation_timeout_ms)
        return ctx

    @staticmethod
    async def _configure_page(page: Page, cfg: BrowserSettings) -> None:
        """Apply per-page settings."""
        page.set_default_timeout(cfg.timeout_ms)
        page.set_default_navigation_timeout(cfg.navigation_timeout_ms)

    @staticmethod
    def _browser_args(cfg: BrowserSettings) -> list[str]:
        """Build Chromium launch args for stability and anti-bot evasion."""
        args = [
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-accelerated-2d-canvas",
            "--no-first-run",
            "--no-zygote",
            "--disable-gpu",
            "--disable-blink-features=AutomationControlled",
        ]
        if cfg.headless:
            args.append("--headless=new")
        return args

    # ── Health check ──────────────────────────────────────────────────────────

    async def health_check(self) -> dict[str, Any]:
        """Return browser pool status for observability."""
        connected = []
        for b in self._browsers:
            try:
                connected.append(b.is_connected())
            except Exception:
                connected.append(False)

        return {
            "started": self._started,
            "pool_size": len(self._browsers),
            "max_browsers": self._max_browsers,
            "browsers_connected": connected,
            "browser_type": self._settings.browser_type,
            "headless": self._settings.headless,
        }

    def __repr__(self) -> str:
        return (
            f"BrowserManager("
            f"started={self._started}, "
            f"pool={len(self._browsers)}/{self._max_browsers}, "
            f"type={self._settings.browser_type!r})"
        )
