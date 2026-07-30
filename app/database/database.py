"""
app/database/database.py
========================
Top-level database façade for the AI Career Agent MVP.

Combines the engine, session factory, and schema utilities into one
cohesive module.  This is the primary import point for:

  - Initialising the database on application startup.
  - Running health checks.
  - Creating / dropping all tables (development / testing only).
  - Providing the FastAPI lifespan integration hook.

Production migrations are handled by Alembic (see ``migrations/``).
This module intentionally does NOT call ``Base.metadata.create_all()``
in production — use ``alembic upgrade head`` instead.

Usage
-----
    # In FastAPI lifespan:
    from app.database.database import init_db, close_db, check_db_health

    async with lifespan(app):
        await init_db()           # startup
        ...
        await close_db()          # shutdown

    # Health check endpoint:
    result = await check_db_health()
"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.database.session import (
    configure_database_url,
    dispose_engine,
    effective_database_url,
    get_engine,
)
from config.settings import get_settings
from utils.exceptions import DatabaseError
from utils.logger import get_logger

_logger = get_logger(__name__)


# ── Initialisation ─────────────────────────────────────────────────────────────

async def init_db(*, create_tables: bool = False) -> None:
    """
    Initialise the database connection and optionally create all tables.

    Should be called once during application startup (in the FastAPI lifespan
    or a dedicated startup event handler).

    In production, ``create_tables`` must be ``False`` — use Alembic instead.
    In development and testing, ``True`` is safe and convenient.

    Parameters
    ----------
    create_tables:
        When ``True``, issues ``CREATE TABLE IF NOT EXISTS`` for all models
        registered with ``Base.metadata``.  Defaults to ``False``.

    Raises
    ------
    DatabaseError
        When the database is unreachable or initialisation fails.
    """
    settings = get_settings()
    _logger.info(
        "database_init_started",
        env=settings.app_env,
        create_tables=create_tables,
        url_backend=_detect_backend(effective_database_url()),
    )

    try:
        # Warm up the connection pool with a connectivity probe
        engine = get_engine()
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        _logger.info("database_connectivity_verified")

        if create_tables:
            await _create_all_tables()

        _logger.info("database_init_complete", create_tables=create_tables)

    except OperationalError as exc:
        _logger.critical(
            "database_init_failed",
            error=str(exc),
            hint="Ensure the database server is running and DATABASE_URL is correct.",
        )
        raise DatabaseError(
            "Failed to connect to the database during startup.",
            operation="init",
            details={"error": str(exc)},
        ) from exc
    except SQLAlchemyError as exc:
        _logger.critical("database_init_sqlalchemy_error", error=str(exc))
        raise DatabaseError(
            "Unexpected database error during initialisation.",
            details={"error": str(exc)},
        ) from exc


async def close_db() -> None:
    """
    Gracefully shut down the database engine and release all connections.

    Should be called once during application shutdown (FastAPI lifespan or
    shutdown event handler).
    """
    _logger.info("database_shutdown_started")
    await dispose_engine()
    _logger.info("database_shutdown_complete")


async def init_db_with_fallback() -> str:
    """Initialize the configured database, falling back to local SQLite."""
    from pathlib import Path

    settings = get_settings()
    configured_url = settings.database_url
    # The stock development URL is a convenience template, not evidence that a
    # local PostgreSQL server exists. Explicit custom URLs are probed first.
    default_postgres = (
        "postgresql+asyncpg://career_agent_user:"
        "career_agent_secret@localhost:5432/career_agent"
    )
    sqlite_path = Path(settings.local_storage_path) / "career_agent.db"
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    fallback_url = f"sqlite+aiosqlite:///{sqlite_path.resolve()}"

    if settings.is_development and configured_url == default_postgres:
        configure_database_url(fallback_url)
        await init_db(create_tables=True)
        return "sqlite"

    try:
        await asyncio.wait_for(
            init_db(create_tables=not settings.is_production),
            timeout=5.0,
        )
        return _detect_backend(configured_url)
    except (DatabaseError, ModuleNotFoundError, TimeoutError):
        await dispose_engine()
        configure_database_url(fallback_url)
        _logger.warning("database_falling_back_to_sqlite", path=str(sqlite_path))
        await init_db(create_tables=True)
        return "sqlite"


# ── Table Management (dev / test only) ────────────────────────────────────────

async def _create_all_tables() -> None:
    """
    Issue ``CREATE TABLE IF NOT EXISTS`` for all registered ORM models.

    This is a convenience for development and tests only.  Production
    schemas must be managed exclusively by Alembic migrations.

    Raises
    ------
    DatabaseError
        When table creation fails.
    """
    from app.database.base import Base  # local import avoids circular deps
    import app.database.models  # noqa: F401  # register model metadata

    _logger.warning(
        "creating_all_tables",
        note="This bypasses Alembic. Use only in development/testing.",
    )
    engine = get_engine()
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        _logger.info("all_tables_created")
    except SQLAlchemyError as exc:
        _logger.error("create_tables_failed", error=str(exc))
        raise DatabaseError(
            "Failed to create database tables.",
            operation="create_all",
            details={"error": str(exc)},
        ) from exc


async def drop_all_tables() -> None:
    """
    Drop ALL tables in the database.

    Guarded to prevent accidental calls in production.

    Raises
    ------
    RuntimeError
        When called in the production environment.
    DatabaseError
        When the DROP operation fails.
    """
    from app.database.base import Base  # local import
    from config.environment import require_not_production

    require_not_production()

    _logger.warning("dropping_all_tables", note="Non-production only — all data will be lost.")
    engine = get_engine()
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        _logger.warning("all_tables_dropped")
    except SQLAlchemyError as exc:
        _logger.error("drop_tables_failed", error=str(exc))
        raise DatabaseError(
            "Failed to drop database tables.",
            operation="drop_all",
            details={"error": str(exc)},
        ) from exc


# ── Health Check ──────────────────────────────────────────────────────────────

async def check_db_health() -> dict[str, Any]:
    """
    Run a lightweight database health check.

    Executes ``SELECT 1`` through the connection pool within a short
    timeout and measures round-trip latency.

    Returns
    -------
    dict[str, Any]
        Health check result with the following keys:

        - ``status``        : ``"ok"`` or ``"error"``
        - ``backend``       : Backend name (``"postgresql"`` / ``"sqlite"``)
        - ``latency_ms``    : Round-trip time for the ping query in ms
        - ``pool_size``     : Current pool size (PostgreSQL only)
        - ``checked_out``   : Connections currently in use (PostgreSQL only)
        - ``error``         : Error message when ``status == "error"``

    Example
    -------
        {
            "status": "ok",
            "backend": "postgresql",
            "latency_ms": 2.4,
            "pool_size": 10,
            "checked_out": 1
        }
    """
    import time as _time

    backend = _detect_backend(effective_database_url())
    _logger.debug("db_health_check_started", backend=backend)

    try:
        engine = get_engine()
        start = _time.perf_counter()

        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

        latency_ms = round((_time.perf_counter() - start) * 1000, 2)

        result: dict[str, Any] = {
            "status": "ok",
            "backend": backend,
            "latency_ms": latency_ms,
        }

        # Append pool statistics for PostgreSQL
        pool = engine.pool
        if hasattr(pool, "size") and hasattr(pool, "checkedout"):
            result["pool_size"] = pool.size()
            result["checked_out"] = pool.checkedout()
            result["overflow"] = pool.overflow()

        _logger.debug("db_health_check_ok", latency_ms=latency_ms, backend=backend)
        return result

    except OperationalError as exc:
        _logger.error("db_health_check_failed", error=str(exc), backend=backend)
        return {
            "status": "error",
            "backend": backend,
            "error": f"Cannot connect to database: {exc}",
        }
    except SQLAlchemyError as exc:
        _logger.error("db_health_check_sqlalchemy_error", error=str(exc))
        return {
            "status": "error",
            "backend": backend,
            "error": str(exc),
        }


# ── Database Info ─────────────────────────────────────────────────────────────

async def get_db_info() -> dict[str, Any]:
    """
    Return detailed database version and settings information.

    Uses backend-specific queries to retrieve the database server version,
    current schema, and active time zone.

    Returns
    -------
    dict[str, Any]
        Database metadata including version, schema, and timezone.
    """
    settings = get_settings()
    backend = _detect_backend(settings.database_url)
    _logger.debug("db_info_requested", backend=backend)

    try:
        engine = get_engine()
        async with engine.connect() as conn:
            if backend == "postgresql":
                row = await conn.execute(
                    text(
                        "SELECT version(), current_schema(), current_setting('TIMEZONE')"
                    )
                )
                version, schema, timezone = row.fetchone()  # type: ignore[misc]
                info: dict[str, Any] = {
                    "backend": backend,
                    "version": version,
                    "schema": schema,
                    "timezone": timezone,
                }
            else:
                row = await conn.execute(text("SELECT sqlite_version()"))
                (version,) = row.fetchone()  # type: ignore[misc]
                info = {
                    "backend": backend,
                    "version": f"SQLite {version}",
                    "schema": "main",
                    "timezone": "UTC",
                }

        _logger.info("db_info_retrieved", backend=backend)
        return info

    except SQLAlchemyError as exc:
        _logger.error("db_info_failed", error=str(exc))
        raise DatabaseError(
            "Failed to retrieve database information.",
            details={"error": str(exc)},
        ) from exc


# ── Internal Helpers ──────────────────────────────────────────────────────────

def _detect_backend(database_url: str) -> str:
    """
    Infer the database backend name from the connection URL.

    Parameters
    ----------
    database_url:
        The full database connection URL string.

    Returns
    -------
    str
        Backend identifier: ``"postgresql"``, ``"sqlite"``, or ``"unknown"``.
    """
    url_lower = database_url.lower()
    if "postgresql" in url_lower or "postgres" in url_lower:
        return "postgresql"
    if "sqlite" in url_lower:
        return "sqlite"
    return "unknown"
