"""
app/database/session.py
=======================
SQLAlchemy 2.0 async engine and session factory for the AI Career Agent MVP.

Supports two backends selectable via ``DATABASE_URL``:

  postgresql+asyncpg://...   — PostgreSQL (production / staging)
  sqlite+aiosqlite:///...    — SQLite (development / testing, no server needed)

Engine is configured with:
  - Connection pooling (``AsyncAdaptedQueuePool`` for PG, ``StaticPool`` for SQLite)
  - Per-session ``statement_timeout`` and ``lock_timeout`` for PostgreSQL
  - ``expire_on_commit=False`` so objects remain accessible after commit
  - Structured logging on every engine event (connect / disconnect / checkout)

Usage
-----
    # As a FastAPI dependency:
    from app.database.session import get_db_session
    async def my_route(db: AsyncSession = Depends(get_db_session)):
        ...

    # In tests or scripts:
    from app.database.session import AsyncSessionFactory
    async with AsyncSessionFactory() as session:
        result = await session.execute(select(User))
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
import re
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool, StaticPool

from config.constants import (
    DB_IDLE_IN_TRANSACTION_TIMEOUT_MS,
    DB_LOCK_TIMEOUT_MS,
    DB_STATEMENT_TIMEOUT_MS,
)
from config.settings import get_settings
from utils.exceptions import DatabaseError
from utils.logger import get_logger

_logger = get_logger(__name__)

# Module-level singletons (initialised lazily by get_engine())
_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_database_url_override: str | None = None


# ── Backend Detection ─────────────────────────────────────────────────────────

def _is_sqlite(url: str) -> bool:
    """Return True when the database URL points to SQLite."""
    return url.startswith("sqlite")


def _is_postgresql(url: str) -> bool:
    """Return True when the database URL points to PostgreSQL."""
    return "postgresql" in url or "postgres" in url


# ── SQLite URL Normalisation ──────────────────────────────────────────────────

def _normalize_sqlite_url(url: str) -> str:
    """
    Ensure the SQLite URL uses the async ``aiosqlite`` driver.

    Converts ``sqlite:///`` → ``sqlite+aiosqlite:///`` if needed.

    Parameters
    ----------
    url:
        Raw database URL string.

    Returns
    -------
    str
        Async-compatible SQLite URL.
    """
    if url.startswith("sqlite:///") and "+aiosqlite" not in url:
        url = url.replace("sqlite:///", "sqlite+aiosqlite:///", 1)
        _logger.debug("sqlite_url_normalized", url=url)
    return url


# ── Engine Factory ─────────────────────────────────────────────────────────────

def _build_engine(database_url: str, settings: Any) -> AsyncEngine:  # noqa: ANN401
    """
    Construct the ``AsyncEngine`` appropriate for the configured backend.

    PostgreSQL — uses ``AsyncAdaptedQueuePool`` with connection-pool settings
    from application settings.

    SQLite — uses ``StaticPool`` (single shared in-memory connection) for
    tests, or a file-based connection for development.

    Parameters
    ----------
    database_url:
        The resolved database connection URL.
    settings:
        Application settings object.

    Returns
    -------
    AsyncEngine
        Configured async SQLAlchemy engine.
    """
    is_sqlite = _is_sqlite(database_url)
    is_test = settings.app_env == "testing"

    common_kwargs: dict[str, Any] = {
        "echo": settings.database_echo,
        "echo_pool": settings.database_echo,
        "future": True,
    }

    if is_sqlite:
        database_url = _normalize_sqlite_url(database_url)

        if is_test:
            # In-memory SQLite for test isolation — single shared connection
            engine = create_async_engine(
                "sqlite+aiosqlite:///:memory:",
                connect_args={"check_same_thread": False},
                poolclass=StaticPool,
                **common_kwargs,
            )
            _logger.info("sqlite_in_memory_engine_created", environment="testing")
        else:
            engine = create_async_engine(
                database_url,
                connect_args={"check_same_thread": False},
                poolclass=NullPool,   # no pool for SQLite file-based dev
                **common_kwargs,
            )
            _logger.info("sqlite_file_engine_created", url=_redact_url(database_url))
    else:
        # PostgreSQL — full async connection pool
        engine = create_async_engine(
            database_url,
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            pool_timeout=settings.database_pool_timeout,
            pool_recycle=settings.database_pool_recycle,
            pool_pre_ping=True,       # validate connections before checkout
            **common_kwargs,
        )
        _logger.info(
            "postgresql_engine_created",
            url=_redact_url(database_url),
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
        )

    # Attach event listeners for structured logging and PG timeout injection
    _attach_engine_events(engine, is_sqlite=is_sqlite)
    return engine


# ── Engine Event Listeners ─────────────────────────────────────────────────────

def _attach_engine_events(engine: AsyncEngine, *, is_sqlite: bool) -> None:
    """
    Attach SQLAlchemy engine-level event hooks.

    Events registered:
      - ``connect``    — log new physical connections; set PG timeouts
      - ``checkout``   — log connection pool checkout
      - ``checkin``    — log connection pool return

    Parameters
    ----------
    engine:
        The engine to attach events to.
    is_sqlite:
        When True, skip PostgreSQL-specific timeout SET commands.
    """

    @event.listens_for(engine.sync_engine, "connect")
    def on_connect(dbapi_connection: Any, connection_record: Any) -> None:  # noqa: ANN401
        _logger.debug("db_connection_established")
        if not is_sqlite:
            # Set per-connection advisory timeouts for PostgreSQL
            with dbapi_connection.cursor() as cursor:
                cursor.execute(
                    f"SET statement_timeout = {DB_STATEMENT_TIMEOUT_MS};"
                    f"SET lock_timeout = {DB_LOCK_TIMEOUT_MS};"
                    f"SET idle_in_transaction_session_timeout = {DB_IDLE_IN_TRANSACTION_TIMEOUT_MS};"
                )

    @event.listens_for(engine.sync_engine, "checkout")
    def on_checkout(
        dbapi_connection: Any,
        connection_record: Any,
        connection_proxy: Any,
    ) -> None:
        _logger.debug("db_connection_checked_out")

    @event.listens_for(engine.sync_engine, "checkin")
    def on_checkin(dbapi_connection: Any, connection_record: Any) -> None:
        _logger.debug("db_connection_returned_to_pool")


# ── Singleton Accessors ────────────────────────────────────────────────────────

def get_engine() -> AsyncEngine:
    """
    Return the module-level ``AsyncEngine`` singleton, creating it on first call.

    Thread-safe for asyncio single-event-loop usage (FastAPI standard pattern).

    Returns
    -------
    AsyncEngine
        The shared async database engine.
    """
    global _engine
    if _engine is None:
        settings = get_settings()
        _logger.info("creating_database_engine", env=settings.app_env)
        _engine = _build_engine(_database_url_override or settings.database_url, settings)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """
    Return the module-level session factory singleton.

    Sessions are configured with:
    - ``expire_on_commit=False`` — objects remain accessible after commit
    - ``autoflush=False`` — explicit flush control for predictable behaviour
    - ``autocommit=False`` — all writes require explicit ``commit()``

    Returns
    -------
    async_sessionmaker[AsyncSession]
        The shared async session factory.
    """
    global _session_factory
    if _session_factory is None:
        _logger.info("creating_session_factory")
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
            autocommit=False,
        )
    return _session_factory


# ── Session Context Manager ────────────────────────────────────────────────────

async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """
    FastAPI dependency that yields a database session for each request.

    The session is automatically rolled back on error and closed after the
    request completes regardless of success or failure.

    Yields
    ------
    AsyncSession
        An open, transaction-ready SQLAlchemy async session.

    Raises
    ------
    DatabaseError
        When a session-level error occurs (wraps the original SQLAlchemy exc).

    Example
    -------
        @router.get("/jobs")
        async def list_jobs(db: AsyncSession = Depends(get_db_session)):
            result = await db.execute(select(Job))
            return result.scalars().all()
    """
    factory = get_session_factory()
    session: AsyncSession = factory()
    _logger.debug("db_session_opened")
    try:
        yield session
        await session.commit()
        _logger.debug("db_session_committed")
    except Exception as exc:
        _logger.error(
            "db_session_rollback",
            error=str(exc),
            error_type=type(exc).__name__,
        )
        await session.rollback()
        _raise_database_error(exc)
    finally:
        await session.close()
        _logger.debug("db_session_closed")


# ── Managed Connection ────────────────────────────────────────────────────────

async def get_db_connection() -> AsyncGenerator[AsyncConnection, None]:
    """
    Yield a raw ``AsyncConnection`` for DDL operations or migrations.

    Prefer ``get_db_session()`` for application-level queries.

    Yields
    ------
    AsyncConnection
        An open async database connection.
    """
    engine = get_engine()
    _logger.debug("db_connection_opened_raw")
    async with engine.begin() as conn:
        try:
            yield conn
        except Exception as exc:
            _logger.error(
                "db_connection_error",
                error=str(exc),
                error_type=type(exc).__name__,
            )
            raise


# ── Lifecycle Helpers ─────────────────────────────────────────────────────────

async def dispose_engine() -> None:
    """
    Gracefully close all pooled connections and dispose the engine.

    Call this during application shutdown to release database connections
    before the process exits.
    """
    global _engine, _session_factory
    if _engine is not None:
        _logger.info("disposing_database_engine")
        await _engine.dispose()
        _engine = None
        _session_factory = None
        _logger.info("database_engine_disposed")


def configure_database_url(database_url: str) -> None:
    """Select the database URL before the engine is first created."""
    global _database_url_override
    if _engine is not None:
        raise RuntimeError("Database URL cannot be changed after engine initialization.")
    _database_url_override = database_url


def effective_database_url() -> str:
    """Return the URL currently selected by the runtime."""
    return _database_url_override or get_settings().database_url


# ── Internal Helpers ──────────────────────────────────────────────────────────

def _redact_url(url: str) -> str:
    """
    Remove password from a database URL for safe logging.

    Parameters
    ----------
    url:
        Raw database URL string.

    Returns
    -------
    str
        URL with the password replaced by ``***``.
    """
    return re.sub(r"://([^:]+):([^@]+)@", r"://\1:***@", url)


def _raise_database_error(exc: Exception) -> None:
    """
    Wrap a raw SQLAlchemy exception in a ``DatabaseError`` and raise it.

    Parameters
    ----------
    exc:
        Original exception from SQLAlchemy.

    Raises
    ------
    DatabaseError
        Always raised.
    """
    from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError

    if isinstance(exc, IntegrityError):
        raise DatabaseError(
            "A database integrity constraint was violated.",
            operation="write",
            details={"original_error": str(exc.orig) if exc.orig else str(exc)},
        ) from exc
    if isinstance(exc, OperationalError):
        raise DatabaseError(
            "A database operational error occurred (connection or query failure).",
            operation="query",
            details={"original_error": str(exc)},
        ) from exc
    if isinstance(exc, SQLAlchemyError):
        raise DatabaseError(
            "An unexpected database error occurred.",
            details={"original_error": str(exc)},
        ) from exc
    # Non-SQLAlchemy exceptions pass through unchanged
    raise exc
