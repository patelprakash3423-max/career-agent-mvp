"""
utils/logger.py
===============
Thin structlog wrapper that provides a consistent, pre-bound logger factory
for the AI Career Agent MVP.

Every logger returned by ``get_logger()`` automatically inherits the shared
structlog pipeline configured in ``config/logging.py``, including JSON
rendering, timestamps, and service-name injection.

Usage
-----
    from utils.logger import get_logger

    logger = get_logger(__name__)

    logger.info("job_discovered", job_id="abc", provider="linkedin", score=0.92)
    logger.warning("rate_limited", provider="indeed", retry_after=30)
    logger.error(
        "llm_call_failed",
        exc_info=True,
        provider="groq",
        model="llama-3.3-70b-versatile",
    )

Context Variables
-----------------
Structlog supports request-scoped context via ``contextvars``:

    from utils.logger import bind_context, clear_context

    bind_context(request_id="req-123", user_id="usr-456")
    # All log lines in the current async task/thread will include these fields
    clear_context()
"""

from __future__ import annotations

import logging
from typing import Any

import structlog
from structlog.types import FilteringBoundLogger

# ── Logger Factory ────────────────────────────────────────────────────────────

def get_logger(name: str | None = None, **initial_values: Any) -> FilteringBoundLogger:  # noqa: ANN401
    """
    Return a structlog bound logger for the given module name.

    The returned logger is already wired into the shared pipeline
    configured by ``config.logging.configure_logging()``.  It supports
    the same call signatures as the standard ``logging.Logger``:

        logger.debug(event, **context)
        logger.info(event, **context)
        logger.warning(event, **context)
        logger.error(event, **context)
        logger.critical(event, **context)
        logger.exception(event, **context)   # logs exc_info automatically

    Parameters
    ----------
    name:
        Module name — conventionally ``__name__``.  Defaults to the root
        logger when ``None``.
    **initial_values:
        Key-value pairs bound into every log record emitted by this logger.

    Returns
    -------
    FilteringBoundLogger
        A structlog bound logger pre-populated with ``initial_values``.
    """
    logger: FilteringBoundLogger = structlog.get_logger(name)
    if initial_values:
        logger = logger.bind(**initial_values)
    return logger


# ── Context Variable Management ───────────────────────────────────────────────

def bind_context(**values: Any) -> None:  # noqa: ANN401
    """
    Bind key-value pairs into the current async context.

    All log records emitted after this call (within the same async task or
    OS thread) will include these fields automatically — even if the code
    that emits them has no direct reference to these values.

    This is ideal for injecting request-scoped data (request_id, user_id,
    trace_id) at middleware level.

    Parameters
    ----------
    **values:
        Arbitrary key-value pairs to inject into all subsequent log records.

    Example
    -------
        bind_context(request_id="req-abc", user_id="usr-xyz")
    """
    structlog.contextvars.bind_contextvars(**values)


def unbind_context(*keys: str) -> None:
    """
    Remove specific keys from the current async context.

    Parameters
    ----------
    *keys:
        Names of the context variables to remove.
    """
    structlog.contextvars.unbind_contextvars(*keys)


def clear_context() -> None:
    """
    Clear ALL context variables for the current async task or thread.

    Call this at the end of each request (e.g., in a middleware
    ``finally`` block) to prevent context leaking between requests.
    """
    structlog.contextvars.clear_contextvars()


def get_context() -> dict[str, Any]:
    """
    Return a copy of all currently bound context variables.

    Returns
    -------
    dict[str, Any]
        The current context variable mapping.
    """
    return dict(structlog.contextvars.get_contextvars())


# ── Stdlib Bridge ─────────────────────────────────────────────────────────────

def get_stdlib_logger(name: str) -> logging.Logger:
    """
    Return a standard-library ``logging.Logger`` that feeds into structlog.

    Use this when integrating with code that expects a ``logging.Logger``
    instance rather than a structlog logger.

    Parameters
    ----------
    name:
        Logger name (usually ``__name__``).

    Returns
    -------
    logging.Logger
        A stdlib logger whose output is routed through structlog.
    """
    return logging.getLogger(name)


# ── Convenience Logger ─────────────────────────────────────────────────────────

# Pre-bound application root logger — use this for quick one-off messages
# that don't need module-level granularity.
app_logger: FilteringBoundLogger = get_logger("career_agent")
