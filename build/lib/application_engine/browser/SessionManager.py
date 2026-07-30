"""Persistent browser-session recovery and cleanup."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from playwright.async_api import BrowserContext

from application_engine.base.ApplicationContext import ApplicationContext
from application_engine.browser.CookieManager import CookieManager
from application_engine.browser.StorageStateManager import StorageStateManager


class SessionManager:
    def __init__(
        self,
        storage: StorageStateManager | None = None,
        cookies: CookieManager | None = None,
    ) -> None:
        self.storage = storage or StorageStateManager()
        self.cookies = cookies or CookieManager()

    @staticmethod
    def session_id(context: ApplicationContext) -> str:
        user_key = str(context.extra.get("user_id", "default"))
        return f"{user_key}-{context.provider_slug}"

    async def restore_state(self, context: ApplicationContext) -> dict[str, Any] | None:
        explicit = context.browser.session_storage_path
        if explicit:
            manager = StorageStateManager(Path(explicit).parent)
            return await manager.load(Path(explicit).stem)
        return await self.storage.load(self.session_id(context))

    async def restore_cookies(
        self,
        browser_context: BrowserContext,
        context: ApplicationContext,
    ) -> int:
        return await self.cookies.restore(browser_context, context.browser.cookies_path)

    async def save(
        self,
        browser_context: BrowserContext,
        context: ApplicationContext,
    ) -> Path:
        target = await self.storage.save(self.session_id(context), browser_context)
        if context.browser.cookies_path:
            await self.cookies.save(browser_context, context.browser.cookies_path)
        return target

    async def clear(self, context: ApplicationContext) -> None:
        await self.storage.delete(self.session_id(context))

