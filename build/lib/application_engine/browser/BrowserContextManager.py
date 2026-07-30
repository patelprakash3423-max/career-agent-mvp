"""High-level context lifecycle with session restore and persistence."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from playwright.async_api import BrowserContext, Page

from application_engine.base.ApplicationContext import ApplicationContext
from application_engine.browser.BrowserManager import BrowserManager
from application_engine.browser.SessionManager import SessionManager


class BrowserContextManager:
    def __init__(
        self,
        browser_manager: BrowserManager,
        session_manager: SessionManager | None = None,
    ) -> None:
        self.browser_manager = browser_manager
        self.session_manager = session_manager or SessionManager()

    @asynccontextmanager
    async def open(
        self,
        context: ApplicationContext,
    ) -> AsyncIterator[tuple[BrowserContext, Page]]:
        state = await self.session_manager.restore_state(context)
        async with self.browser_manager.new_context(
            context,
            storage_state=state,
        ) as (browser_context, page):
            await self.session_manager.restore_cookies(browser_context, context)
            try:
                yield browser_context, page
            finally:
                await self.session_manager.save(browser_context, context)

