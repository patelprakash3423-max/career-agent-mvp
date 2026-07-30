"""Bound structured logging for one application run."""

from __future__ import annotations

from typing import Any

from application_engine.base.ApplicationContext import ApplicationContext
from utils.logger import get_logger


class ApplicationLogger:
    def __init__(self, context: ApplicationContext) -> None:
        self._logger = get_logger(
            "application_engine",
            context_id=context.context_id,
            run_id=context.job.run_id,
            job_id=context.job.job_id,
            provider=context.provider_slug,
        )

    def info(self, event: str, **values: Any) -> None:
        self._logger.info(event, **values)

    def warning(self, event: str, **values: Any) -> None:
        self._logger.warning(event, **values)

    def error(self, event: str, **values: Any) -> None:
        self._logger.error(event, **values)

