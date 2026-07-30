"""Application attempt persistence behind a small injectable interface."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Protocol

from application_engine.base.ApplicationResult import ApplicationResult, ApplicationStatus


class ApplicationHistoryStore(Protocol):
    async def record(self, result: ApplicationResult) -> None: ...
    async def was_submitted(self, job_id: str) -> bool: ...


class ApplicationHistory:
    """Append-only JSONL history suitable for local MVP deployments."""

    def __init__(self, path: str | Path = "./storage/application_history.jsonl") -> None:
        self.path = Path(path)
        self._lock = asyncio.Lock()

    async def record(self, result: ApplicationResult) -> None:
        payload = result.model_dump_json() + "\n"
        async with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(self._append, payload)

    async def was_submitted(self, job_id: str) -> bool:
        for item in await self.list(job_id=job_id):
            if item.status == ApplicationStatus.SUCCESS:
                return True
        return False

    async def list(self, *, job_id: str | None = None) -> list[ApplicationResult]:
        if not self.path.is_file():
            return []
        async with self._lock:
            text = await asyncio.to_thread(self.path.read_text, encoding="utf-8")
        results: list[ApplicationResult] = []
        for line in text.splitlines():
            try:
                result = ApplicationResult.model_validate_json(line)
                if job_id is None or result.job_id == job_id:
                    results.append(result)
            except (ValueError, json.JSONDecodeError):
                continue
        return results

    def _append(self, payload: str) -> None:
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(payload)
