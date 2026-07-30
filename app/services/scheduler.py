"""Small asyncio scheduler with no mandatory Redis dependency."""

from __future__ import annotations

import asyncio
from contextlib import suppress

from app.agents.workflow import CareerAgentWorkflow
from utils.logger import get_logger

_logger = get_logger(__name__)


class WorkflowScheduler:
    def __init__(self, workflow: CareerAgentWorkflow, interval_seconds: int) -> None:
        self.workflow = workflow
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="career-agent-scheduler")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                result = await self.workflow.run()
                _logger.info("scheduled_workflow_complete", summary=result.get("run_summary"))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _logger.exception("scheduled_workflow_failed", error=str(exc))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
            except TimeoutError:
                pass
