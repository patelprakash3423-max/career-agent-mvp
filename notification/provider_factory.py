"""
notification/provider_factory.py
==================================
NotificationFactory — registry and lifecycle manager for notification providers.

Responsibilities
----------------
1. Register provider classes by slug (telegram, slack, email, …).
2. Instantiate, initialise, and cache live provider instances.
3. Support DI — configs are injected at construction; providers are lazy-init.
4. Expose ``get(slug)`` for business logic to fetch a ready provider.
5. Support graceful shutdown of all active providers.

Usage
-----
    from notification.provider_factory import NotificationFactory
    from notification.telegram import TelegramNotificationProvider

    factory = NotificationFactory()
    factory.register_class("telegram", TelegramNotificationProvider)

    await factory.startup({"telegram": telegram_config})
    provider = await factory.get("telegram")
    result = await provider.send(message)
    await factory.shutdown()
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from notification.base_provider import BaseNotificationProvider
from utils.logger import get_logger

_logger = get_logger(__name__)


class NotificationFactory:
    """
    Registry and lifecycle manager for notification providers.

    Thread-safe class registration (happens at import time).
    Async-safe instance lifecycle (happens at runtime inside event loop).
    """

    def __init__(self) -> None:
        # slug → provider class (registered at import time)
        self._classes: dict[str, type[BaseNotificationProvider]] = {}
        # slug → live initialised instance
        self._instances: dict[str, BaseNotificationProvider] = {}
        # Config injected at startup — slug → config dict/object
        self._configs: dict[str, Any] = {}

        self._class_lock = threading.Lock()
        self._instance_lock: asyncio.Lock | None = None  # lazy — created inside event loop

    # ── Registration ──────────────────────────────────────────────────────────

    def register_class(
        self,
        slug: str,
        provider_class: type[BaseNotificationProvider],
    ) -> None:
        """
        Register a provider class under the given slug.

        Raises
        ------
        TypeError
            If provider_class is not a subclass of BaseNotificationProvider.
        ValueError
            If a different class is already registered under this slug.
        """
        if not (isinstance(provider_class, type)
                and issubclass(provider_class, BaseNotificationProvider)):
            raise TypeError(
                f"'{provider_class}' must be a subclass of BaseNotificationProvider."
            )
        with self._class_lock:
            existing = self._classes.get(slug)
            if existing is not None and existing is not provider_class:
                raise ValueError(
                    f"Provider slug '{slug}' is already registered to "
                    f"'{existing.__name__}'. Use a unique slug."
                )
            self._classes[slug] = provider_class
        _logger.debug(
            "notification_provider_class_registered",
            slug=slug,
            class_name=provider_class.__name__,
        )

    def provider(self, slug: str) -> Any:
        """
        Decorator for registering a provider class.

        Usage::

            @factory.provider("telegram")
            class TelegramNotificationProvider(BaseNotificationProvider):
                ...
        """
        def _decorator(cls: type[BaseNotificationProvider]) -> type[BaseNotificationProvider]:
            self.register_class(slug, cls)
            return cls
        return _decorator

    def unregister_class(self, slug: str) -> None:
        """Remove a provider class from the registry."""
        with self._class_lock:
            self._classes.pop(slug, None)

    # ── Config injection ──────────────────────────────────────────────────────

    def set_config(self, slug: str, config: Any) -> None:
        """Set or replace the config for a provider slug."""
        self._configs[slug] = config
        _logger.debug("notification_provider_config_set", slug=slug)

    def get_config(self, slug: str) -> Any | None:
        """Return the config for a slug, or None."""
        return self._configs.get(slug)

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def startup(
        self,
        configs: dict[str, Any] | None = None,
    ) -> None:
        """
        Initialise all registered + configured providers concurrently.

        Parameters
        ----------
        configs:
            Optional dict of ``{slug: config}`` to inject at startup.
            Merges with any previously set configs.
        """
        if configs:
            self._configs.update(configs)

        slugs = [s for s in self._classes if s in self._configs]
        _logger.info(
            "notification_factory_startup",
            total_registered=len(self._classes),
            total_with_config=len(slugs),
        )

        await asyncio.gather(*[self._safe_init(slug) for slug in slugs])

    async def shutdown(self) -> None:
        """Shut down all live provider instances."""
        slugs = list(self._instances.keys())
        _logger.info("notification_factory_shutdown", providers=slugs)
        await asyncio.gather(*[self._safe_shutdown(slug) for slug in slugs])

    # ── Instance access ───────────────────────────────────────────────────────

    async def get(self, slug: str) -> BaseNotificationProvider:
        """
        Return a live, initialised provider for ``slug``.

        Creates and initialises the instance on first call.

        Raises
        ------
        KeyError
            If the slug is not registered.
        ValueError
            If no config is available for the slug.
        """
        lock = await self._get_lock()
        async with lock:
            if slug not in self._classes:
                available = list(self._classes)
                raise KeyError(
                    f"Notification provider '{slug}' is not registered. "
                    f"Available: {available}"
                )
            if slug not in self._instances:
                config = self._configs.get(slug)
                if config is None:
                    raise ValueError(
                        f"No config found for provider '{slug}'. "
                        f"Call set_config('{slug}', config) first."
                    )
                instance = self._classes[slug](config)
                await instance.initialize()
                self._instances[slug] = instance
                _logger.info("notification_provider_instance_created", slug=slug)

            return self._instances[slug]

    def get_sync(self, slug: str) -> BaseNotificationProvider | None:
        """
        Return a cached live instance synchronously (no init).

        Returns None if the instance has not been created yet.
        """
        return self._instances.get(slug)

    async def close(self, slug: str) -> None:
        """Shut down and remove the instance for ``slug``."""
        lock = await self._get_lock()
        async with lock:
            instance = self._instances.pop(slug, None)
            if instance is not None:
                try:
                    await instance.shutdown()
                except Exception as exc:
                    _logger.error(
                        "notification_provider_shutdown_error",
                        slug=slug,
                        error=str(exc),
                    )

    # ── Introspection ─────────────────────────────────────────────────────────

    def registered_slugs(self) -> list[str]:
        """Return all registered provider slugs."""
        return sorted(self._classes)

    def active_slugs(self) -> list[str]:
        """Return slugs of all currently-live instances."""
        return list(self._instances)

    def is_registered(self, slug: str) -> bool:
        return slug in self._classes

    def is_active(self, slug: str) -> bool:
        return slug in self._instances and self._instances[slug].is_ready

    async def health_check_all(self) -> dict[str, dict[str, Any]]:
        """Run health checks on all active provider instances."""
        results: dict[str, dict[str, Any]] = {}
        for slug, instance in list(self._instances.items()):
            try:
                results[slug] = await instance.health_check()
            except Exception as exc:
                results[slug] = {"provider": slug, "status": "error", "error": str(exc)}
        return results

    def status(self) -> dict[str, Any]:
        return {
            "registered": self.registered_slugs(),
            "active": self.active_slugs(),
            "total_registered": len(self._classes),
            "total_active": len(self._instances),
        }

    # ── Internal helpers ──────────────────────────────────────────────────────

    async def _get_lock(self) -> asyncio.Lock:
        if self._instance_lock is None:
            self._instance_lock = asyncio.Lock()
        return self._instance_lock

    async def _safe_init(self, slug: str) -> None:
        try:
            await self.get(slug)
            _logger.info("notification_provider_init_ok", slug=slug)
        except Exception as exc:
            _logger.error("notification_provider_init_failed", slug=slug, error=str(exc))

    async def _safe_shutdown(self, slug: str) -> None:
        try:
            await self.close(slug)
            _logger.info("notification_provider_shutdown_ok", slug=slug)
        except Exception as exc:
            _logger.error("notification_provider_shutdown_error", slug=slug, error=str(exc))

    def __repr__(self) -> str:
        return (
            f"NotificationFactory("
            f"registered={len(self._classes)}, "
            f"active={len(self._instances)})"
        )


# ─────────────────────────────────────────────────────────────────────────────
# Module-level singleton
# ─────────────────────────────────────────────────────────────────────────────

#: Global factory singleton — import and use throughout the application.
notification_factory: NotificationFactory = NotificationFactory()
