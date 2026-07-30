"""
config/logging.py
=================
Structlog configuration for the AI Career Agent MVP.

Sets up a shared logging pipeline that:
  - Emits JSON in production / staging (structured, machine-parseable).
  - Emits coloured console output in development (human-readable).
  - Injects common context fields (timestamp, level, environment, service).
  - Wires stdlib ``logging`` into the structlog pipeline so third-party
    libraries (SQLAlchemy, uvicorn, httpx, …) also produce structured logs.
  - Supports rotating file output alongside the configured handler.

Usage
-----
    from config.logging import configure_logging

    configure_logging()   # call once at application startup

    # Then anywhere in the codebase:
    from utils.logger import get_logger
    logger = get_logger(__name__)
    logger.info("job_discovered", job_id="abc123", provider="linkedin")
"""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path
import sys
from typing import Any

import structlog
from structlog.types import EventDict, Processor

from config.constants import SERVICE_NAME

# ── Shared Processors ─────────────────────────────────────────────────────────

def _add_service_context(
    logger: Any,  # noqa: ANN401
    method_name: str,
    event_dict: EventDict,
) -> EventDict:
    """Inject the service name and module path into every log record."""
    event_dict.setdefault("service", SERVICE_NAME)
    return event_dict


def _drop_color_message_key(
    logger: Any,  # noqa: ANN401
    method_name: str,
    event_dict: EventDict,
) -> EventDict:
    """Remove the ``color_message`` key added by uvicorn's access logger."""
    event_dict.pop("color_message", None)
    return event_dict


# ── Stdlib → Structlog Bridge ──────────────────────────────────────────────────

def _build_shared_processors(environment: str, log_level: str) -> list[Processor]:
    """
    Construct the processor chain shared between structlog and stdlib logging.

    Parameters
    ----------
    environment:
        The runtime environment string (development | staging | production).
    log_level:
        The configured log level string (DEBUG | INFO | …).

    Returns
    -------
    list[Processor]
        Ordered list of structlog processors.
    """
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _add_service_context,
        _drop_color_message_key,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
    ]


# ── Main Configuration Entrypoint ─────────────────────────────────────────────

def configure_logging(
    *,
    environment: str = "development",
    log_level: str = "INFO",
    log_format: str = "json",
    log_file_path: str = "./logs/app.log",
    log_max_bytes: int = 10_485_760,
    log_backup_count: int = 5,
    enable_access_log: bool = True,
) -> None:
    """
    Initialise the structlog + stdlib logging pipeline.

    Must be called exactly once at application startup, before any loggers
    are obtained.  Subsequent calls are idempotent (structlog configuration
    is module-level).

    Parameters
    ----------
    environment:
        Runtime environment for conditional formatting.
    log_level:
        Minimum level to emit (DEBUG, INFO, WARNING, ERROR, CRITICAL).
    log_format:
        Output format — ``json`` for production, ``console`` for development.
    log_file_path:
        File path for the rotating file handler. Directories are created
        automatically.  Set to an empty string to disable file logging.
    log_max_bytes:
        Maximum size in bytes before the log file rotates.
    log_backup_count:
        Number of rotated backup files to retain.
    enable_access_log:
        Whether to include uvicorn / ASGI access log records in the pipeline.
    """
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    shared_processors = _build_shared_processors(environment, log_level)

    # ── Structlog Configuration ────────────────────────────────────────────────
    if log_format == "json":
        final_processor: Processor = structlog.processors.JSONRenderer()
    else:
        final_processor = structlog.dev.ConsoleRenderer(
            colors=True,
            exception_formatter=structlog.dev.plain_traceback,
        )

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    # ── Stdlib Handler & Formatter ─────────────────────────────────────────────
    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            final_processor,
        ],
        foreign_pre_chain=shared_processors,
    )

    # Console (stdout) handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    console_handler.setLevel(numeric_level)

    # Rotating file handler (optional)
    handlers: list[logging.Handler] = [console_handler]
    if log_file_path:
        log_path = Path(log_file_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            filename=str(log_path),
            maxBytes=log_max_bytes,
            backupCount=log_backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler.setLevel(numeric_level)
        handlers.append(file_handler)

    # ── Root Logger ────────────────────────────────────────────────────────────
    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    for handler in handlers:
        root_logger.addHandler(handler)
    root_logger.setLevel(numeric_level)

    # ── Third-Party Logger Levels ──────────────────────────────────────────────
    _configure_third_party_loggers(
        numeric_level=numeric_level,
        enable_access_log=enable_access_log,
    )

    # Emit startup confirmation via stdlib so it goes through the pipeline
    startup_logger = logging.getLogger("config.logging")
    startup_logger.info(
        "Logging configured",
        extra={
            "environment": environment,
            "log_level": log_level,
            "log_format": log_format,
            "file_logging_enabled": bool(log_file_path),
        },
    )


def _configure_third_party_loggers(
    *,
    numeric_level: int,
    enable_access_log: bool,
) -> None:
    """
    Tune verbosity for noisy third-party libraries.

    Parameters
    ----------
    numeric_level:
        The numeric log level derived from the application's configured level.
    enable_access_log:
        Whether to enable uvicorn's access log.
    """
    # SQLAlchemy — only show SQL in DEBUG mode
    logging.getLogger("sqlalchemy.engine").setLevel(
        logging.DEBUG if numeric_level <= logging.DEBUG else logging.WARNING
    )
    logging.getLogger("sqlalchemy.pool").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.orm").setLevel(logging.WARNING)

    # Alembic
    logging.getLogger("alembic").setLevel(logging.INFO)

    # Uvicorn
    logging.getLogger("uvicorn").setLevel(logging.INFO)
    logging.getLogger("uvicorn.error").setLevel(logging.INFO)
    access_level = logging.INFO if enable_access_log else logging.WARNING
    logging.getLogger("uvicorn.access").setLevel(access_level)

    # FastAPI / Starlette
    logging.getLogger("fastapi").setLevel(logging.INFO)
    logging.getLogger("starlette").setLevel(logging.WARNING)

    # HTTP clients
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)

    # OpenAI-compatible Groq client / Anthropic SDK
    logging.getLogger("openai").setLevel(logging.WARNING)
    logging.getLogger("anthropic").setLevel(logging.WARNING)

    # Celery
    logging.getLogger("celery").setLevel(logging.INFO)
    logging.getLogger("kombu").setLevel(logging.WARNING)

    # Playwright
    logging.getLogger("playwright").setLevel(logging.WARNING)
