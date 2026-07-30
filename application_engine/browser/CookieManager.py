"""Cookie import/export without coupling providers to Playwright internals."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from playwright.async_api import BrowserContext


class CookieManager:
    async def restore(self, context: BrowserContext, path: str | Path | None) -> int:
        if path is None or not Path(path).is_file():
            return 0
        try:
            raw = await asyncio.to_thread(Path(path).read_text, encoding="utf-8")
            cookies: Any = json.loads(raw)
            if not isinstance(cookies, list):
                return 0
            await context.add_cookies(cookies)
            return len(cookies)
        except (OSError, json.JSONDecodeError, TypeError):
            return 0

    async def save(self, context: BrowserContext, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        cookies = await context.cookies()
        await asyncio.to_thread(
            target.write_text,
            json.dumps(cookies, ensure_ascii=False),
            encoding="utf-8",
        )
        return target

