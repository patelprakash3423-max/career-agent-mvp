"""Deterministic, sanitized application screenshots."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from playwright.async_api import Page

from application_engine.base.ApplicationContext import ApplicationContext


class ScreenshotService:
    async def capture(
        self,
        page: Page,
        context: ApplicationContext,
        label: str,
        *,
        full_page: bool = True,
    ) -> Path:
        root = Path(context.browser.screenshot_path) / context.context_id
        root.mkdir(parents=True, exist_ok=True)
        safe_label = "".join(c for c in label if c.isalnum() or c in "-_") or "capture"
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        target = root / f"{stamp}-{safe_label}.png"
        await page.screenshot(path=str(target), full_page=full_page)
        return target

