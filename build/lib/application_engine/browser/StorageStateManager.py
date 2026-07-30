"""Atomic persistence of Playwright storage state."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from playwright.async_api import BrowserContext


class StorageStateManager:
    def __init__(self, root: str | Path = "./storage/browser_sessions") -> None:
        self.root = Path(root)

    def path_for(self, session_id: str) -> Path:
        safe = "".join(char for char in session_id if char.isalnum() or char in "-_")
        if not safe:
            raise ValueError("session_id must contain a safe character")
        return self.root / f"{safe}.json"

    async def load(self, session_id: str) -> dict[str, Any] | None:
        path = self.path_for(session_id)
        if not path.is_file():
            return None
        try:
            raw = await asyncio.to_thread(path.read_text, encoding="utf-8")
            value = json.loads(raw)
            return value if isinstance(value, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    async def save(self, session_id: str, context: BrowserContext) -> Path:
        path = self.path_for(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        state = await context.storage_state()
        temporary = path.with_suffix(".tmp")
        payload = json.dumps(state, ensure_ascii=False)
        await asyncio.to_thread(temporary.write_text, payload, encoding="utf-8")
        temporary.replace(path)
        return path

    async def delete(self, session_id: str) -> None:
        path = self.path_for(session_id)
        if path.exists():
            await asyncio.to_thread(path.unlink)

