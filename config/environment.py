"""
config/environment.py
=====================
Environment detection helpers for the AI Career Agent MVP.

Provides a thin, stateless façade over the application settings so that
any module can quickly check what environment it is running in without
importing the full settings graph.

Additionally exposes:
  - ``Environment`` enum for type-safe comparisons.
  - ``get_environment()`` for the current environment name.
  - ``require_environment()`` to assert a specific environment at runtime.
  - ``is_*`` convenience predicates.
  - ``EnvironmentInfo`` dataclass for serialisation / health check payloads.

Usage
-----
    from config.environment import is_production, require_not_production

    require_not_production()          # raises in production
    if is_development():
        seed_demo_data()
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
import os
import platform
import socket
import sys

# ── Environment Enum ──────────────────────────────────────────────────────────

class Environment(str, Enum):
    """
    Valid application runtime environments.

    Inherits from ``str`` so instances can be compared directly with
    plain string values returned from os.environ.
    """

    DEVELOPMENT = "development"
    STAGING = "staging"
    PRODUCTION = "production"
    TESTING = "testing"

    @classmethod
    def from_string(cls, value: str) -> Environment:
        """
        Convert a raw string to an ``Environment`` member.

        Parameters
        ----------
        value:
            Environment name, case-insensitive.

        Returns
        -------
        Environment
            The matching enum member.

        Raises
        ------
        ValueError
            When ``value`` does not map to a known environment.
        """
        normalised = value.strip().lower()
        try:
            return cls(normalised)
        except ValueError:
            valid = ", ".join(e.value for e in cls)
            raise ValueError(
                f"Unknown environment: '{value}'. Valid values are: {valid}"
            ) from None


# ── Current Environment Resolution ────────────────────────────────────────────

def get_environment() -> Environment:
    """
    Return the current runtime environment.

    Resolution order:
      1. ``APP_ENV`` environment variable.
      2. ``ENVIRONMENT`` environment variable (alternate key).
      3. Defaults to ``Environment.DEVELOPMENT``.

    Returns
    -------
    Environment
        The resolved environment enum member.
    """
    raw = (
        os.environ.get("APP_ENV")
        or os.environ.get("ENVIRONMENT")
        or "development"
    )
    return Environment.from_string(raw)


# ── Convenience Predicates ─────────────────────────────────────────────────────

def is_development() -> bool:
    """Return ``True`` when running in the ``development`` environment."""
    return get_environment() == Environment.DEVELOPMENT


def is_staging() -> bool:
    """Return ``True`` when running in the ``staging`` environment."""
    return get_environment() == Environment.STAGING


def is_production() -> bool:
    """Return ``True`` when running in the ``production`` environment."""
    return get_environment() == Environment.PRODUCTION


def is_testing() -> bool:
    """Return ``True`` when running in the ``testing`` environment."""
    return get_environment() == Environment.TESTING


def is_local() -> bool:
    """Return ``True`` for non-production environments (dev or testing)."""
    return get_environment() in (Environment.DEVELOPMENT, Environment.TESTING)


# ── Environment Assertions ────────────────────────────────────────────────────

def require_environment(*allowed: Environment) -> None:
    """
    Assert that the current environment is one of the ``allowed`` values.

    Parameters
    ----------
    *allowed:
        One or more ``Environment`` members that are considered valid.

    Raises
    ------
    RuntimeError
        When the current environment is not in ``allowed``.

    Example
    -------
        require_environment(Environment.DEVELOPMENT, Environment.TESTING)
    """
    current = get_environment()
    if current not in allowed:
        allowed_str = ", ".join(e.value for e in allowed)
        raise RuntimeError(
            f"This operation requires one of [{allowed_str}] environments, "
            f"but the current environment is '{current.value}'."
        )


def require_not_production() -> None:
    """
    Assert that the current environment is NOT production.

    Useful for guarding dangerous operations (e.g., database seeding,
    test data deletion) that must never run in production.

    Raises
    ------
    RuntimeError
        When running in the ``production`` environment.
    """
    if is_production():
        raise RuntimeError(
            "This operation is forbidden in the production environment."
        )


def require_production() -> None:
    """
    Assert that the current environment IS production.

    Raises
    ------
    RuntimeError
        When not running in the ``production`` environment.
    """
    require_environment(Environment.PRODUCTION)


# ── Environment Info Dataclass ────────────────────────────────────────────────

@dataclass(frozen=True)
class EnvironmentInfo:
    """
    Snapshot of the current runtime environment, suitable for health checks
    and observability payloads.

    All fields are read-only (frozen dataclass).
    """

    environment: str
    python_version: str
    platform: str
    hostname: str
    pid: int
    is_docker: bool
    extra: dict[str, str] = field(default_factory=dict)

    @classmethod
    def capture(cls, extra: dict[str, str] | None = None) -> EnvironmentInfo:
        """
        Capture a snapshot of the current process environment.

        Parameters
        ----------
        extra:
            Optional mapping of additional key-value pairs to include.

        Returns
        -------
        EnvironmentInfo
            A frozen snapshot of the current environment.
        """
        return cls(
            environment=get_environment().value,
            python_version=sys.version,
            platform=platform.platform(),
            hostname=_get_hostname(),
            pid=os.getpid(),
            is_docker=_is_docker(),
            extra=extra or {},
        )

    def to_dict(self) -> dict[str, object]:
        """
        Serialise to a plain dictionary for JSON responses.

        Returns
        -------
        dict[str, object]
            All fields as a flat key-value mapping.
        """
        return {
            "environment": self.environment,
            "python_version": self.python_version,
            "platform": self.platform,
            "hostname": self.hostname,
            "pid": self.pid,
            "is_docker": self.is_docker,
            **self.extra,
        }


# ── Internal Helpers ──────────────────────────────────────────────────────────

def _get_hostname() -> str:
    """Return the current machine hostname, falling back gracefully."""
    try:
        return socket.gethostname()
    except OSError:
        return "unknown"


def _is_docker() -> bool:
    """
    Heuristically detect whether the process is running inside a Docker container.

    Checks:
      1. Existence of ``/.dockerenv`` file.
      2. ``container`` environment variable set to ``docker``.
      3. ``/proc/1/cgroup`` contains ``docker`` string (Linux only).

    Returns
    -------
    bool
        ``True`` when any heuristic indicates a Docker environment.
    """
    if os.path.exists("/.dockerenv"):
        return True
    if os.environ.get("container") == "docker":
        return True
    cgroup_path = "/proc/1/cgroup"
    if os.path.exists(cgroup_path):
        try:
            with open(cgroup_path, encoding="utf-8") as f:
                return "docker" in f.read()
        except OSError:
            pass
    return False


# ── Feature Flag Helper ───────────────────────────────────────────────────────

def environment_switch(
    *,
    development: Callable[[], object] | None = None,
    staging: Callable[[], object] | None = None,
    production: Callable[[], object] | None = None,
    testing: Callable[[], object] | None = None,
    default: Callable[[], object] | None = None,
) -> object | None:
    """
    Execute a callable appropriate for the current environment.

    Provides a functional alternative to ``if is_production(): … elif …`` chains.
    Unspecified environments fall back to ``default``.

    Parameters
    ----------
    development:
        Callable to invoke when in development.
    staging:
        Callable to invoke when in staging.
    production:
        Callable to invoke when in production.
    testing:
        Callable to invoke when in testing.
    default:
        Fallback callable when no environment-specific callable is provided.

    Returns
    -------
    object | None
        Return value of the matched callable, or ``None``.

    Example
    -------
        email_backend = environment_switch(
            production=lambda: SmtpBackend(),
            default=lambda: ConsoleBackend(),
        )
    """
    mapping: dict[Environment, Callable[[], object] | None] = {
        Environment.DEVELOPMENT: development,
        Environment.STAGING: staging,
        Environment.PRODUCTION: production,
        Environment.TESTING: testing,
    }
    current = get_environment()
    handler = mapping.get(current) or default
    return handler() if handler is not None else None
