"""
app/providers/base/registry.py
================================
``ProviderRegistry`` — singleton registry mapping provider slugs to
:class:`~app.providers.base.provider.BaseProvider` classes and live instances.

Responsibilities
----------------
1. **Class Registration**: Store provider classes (not instances) keyed by
   their slug.  Registration happens at module import time via decorators or
   explicit ``register()`` calls.
2. **Instance Lifecycle**: Create, initialise, cache, and close provider
   instances on demand.
3. **Discovery**: Enumerate all registered or enabled providers.
4. **Validation**: Prevent registration of duplicate slugs or providers that
   don't implement the full ``BaseProvider`` interface.

Thread / Coroutine Safety
-------------------------
An ``asyncio.Lock`` guards all instance mutations.  Class registration
(which happens at import time) is protected by a plain ``threading.Lock``.

Usage
-----
    # At import time in each provider module:
    from app.providers.base.registry import registry

    @registry.provider
    class GreenhouseProvider(BaseProvider):
        ...

    # At runtime:
    instance = await registry.get_instance("greenhouse", config)
    response = await instance.fetch_jobs(search_params)
"""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING, Any

from app.providers.base.config import ProviderConfig
from app.providers.base.exceptions import ProviderNotFoundError
from utils.logger import get_logger

if TYPE_CHECKING:
    from app.providers.base.provider import BaseProvider


_logger = get_logger(__name__)


class ProviderRegistry:
    """
    Singleton registry for all job provider classes and live instances.

    Do not instantiate this class directly — use the module-level
    ``registry`` singleton below.
    """

    def __init__(self) -> None:
        # slug → provider class (not instance)
        self._classes: dict[str, type[BaseProvider]] = {}
        # slug → live initialised instance
        self._instances: dict[str, BaseProvider] = {}
        # Protects class registration (import-time, sync)
        self._class_lock = threading.Lock()
        # Protects instance creation/deletion (async)
        self._instance_lock: asyncio.Lock | None = None  # Lazy init inside event loop

    # ── Class Registration ────────────────────────────────────────────────────

    def register(self, provider_class: type[BaseProvider]) -> type[BaseProvider]:
        """
        Register a provider class in the registry.

        Parameters
        ----------
        provider_class:
            Must be a concrete subclass of :class:`~BaseProvider`.

        Returns
        -------
        Type[BaseProvider]
            The same class, unchanged.  This allows using ``register`` as a
            class decorator.

        Raises
        ------
        TypeError
            If ``provider_class`` is not a subclass of ``BaseProvider``.
        ValueError
            If a different class is already registered for the same slug.
        """
        from app.providers.base.provider import BaseProvider

        if not (isinstance(provider_class, type) and issubclass(provider_class, BaseProvider)):
            raise TypeError(
                f"'{provider_class}' must be a concrete subclass of BaseProvider."
            )

        # Determine the slug — try _provider_name class var first, then the property
        slug = getattr(provider_class, "_provider_name", None)
        if slug is None:
            # Try reading the property via its descriptor (fget) with a dummy self
            name_prop = getattr(provider_class, "name", None)
            if name_prop is not None and hasattr(name_prop, "fget") and callable(name_prop.fget):
                try:
                    # Create a bare instance bypassing __init__
                    dummy = object.__new__(provider_class)
                    slug = name_prop.fget(dummy)
                except Exception:
                    slug = None
        if not slug:
            raise ValueError(
                f"Cannot determine provider slug for '{provider_class.__name__}'. "
                "Ensure the 'name' property is implemented and returns a non-empty string, "
                "or set a '_provider_name' class variable."
            )

        with self._class_lock:
            existing = self._classes.get(slug)
            if existing is not None and existing is not provider_class:
                raise ValueError(
                    f"A different provider is already registered as '{slug}': "
                    f"{existing.__name__!r}.  Use a unique slug."
                )
            self._classes[slug] = provider_class

        _logger.debug(
            "provider_class_registered",
            slug=slug,
            class_name=provider_class.__name__,
        )
        return provider_class

    def provider(self, cls: type[BaseProvider]) -> type[BaseProvider]:
        """
        Class decorator alias for :meth:`register`.

        Usage::

            @registry.provider
            class MyProvider(BaseProvider):
                ...
        """
        return self.register(cls)

    def unregister(self, slug: str) -> None:
        """
        Remove a provider class from the registry.

        Does NOT close any live instance.  Call :meth:`close_instance` first
        if needed.
        """
        with self._class_lock:
            self._classes.pop(slug, None)
        _logger.debug("provider_class_unregistered", slug=slug)

    # ── Instance Lifecycle ────────────────────────────────────────────────────

    async def get_instance(
        self,
        slug: str,
        config: ProviderConfig,
        *,
        force_new: bool = False,
    ) -> BaseProvider:
        """
        Return a live, initialised provider instance for ``slug``.

        Instances are cached in ``_instances``.  On first access the provider
        class is instantiated and ``initialize()`` is called.

        Parameters
        ----------
        slug:
            The provider slug (e.g. ``"greenhouse"``).
        config:
            The :class:`~app.providers.base.config.ProviderConfig` for this
            provider.
        force_new:
            When ``True``, close and recreate any existing instance.

        Raises
        ------
        ProviderNotFoundError
            If ``slug`` is not registered.
        """
        lock = await self._get_instance_lock()

        async with lock:
            if slug not in self._classes:
                raise ProviderNotFoundError(
                    provider_name=slug,
                    registered=list(self._classes),
                )

            if force_new and slug in self._instances:
                await self._instances[slug].close()
                del self._instances[slug]

            if slug not in self._instances:
                provider_cls = self._classes[slug]
                instance = provider_cls(config=config)
                await instance.initialize()
                self._instances[slug] = instance
                _logger.info("provider_instance_created", slug=slug)

            return self._instances[slug]

    async def close_instance(self, slug: str) -> None:
        """Close and remove the live instance for ``slug`` (if any)."""
        lock = await self._get_instance_lock()
        async with lock:
            instance = self._instances.pop(slug, None)
            if instance is not None:
                await instance.close()
                _logger.info("provider_instance_closed", slug=slug)

    async def close_all(self) -> None:
        """Close and remove all live provider instances."""
        lock = await self._get_instance_lock()
        async with lock:
            slugs = list(self._instances)
        for slug in slugs:
            await self.close_instance(slug)
        _logger.info("provider_registry_all_closed", count=len(slugs))

    # ── Discovery ─────────────────────────────────────────────────────────────

    def all_slugs(self) -> list[str]:
        """Return the sorted list of all registered provider slugs."""
        return sorted(self._classes)

    def is_registered(self, slug: str) -> bool:
        """Return ``True`` if a class is registered for ``slug``."""
        return slug in self._classes

    def get_class(self, slug: str) -> type[BaseProvider]:
        """
        Return the provider class for ``slug`` without creating an instance.

        Raises
        ------
        ProviderNotFoundError
        """
        if slug not in self._classes:
            raise ProviderNotFoundError(
                provider_name=slug,
                registered=list(self._classes),
            )
        return self._classes[slug]

    def active_instances(self) -> dict[str, BaseProvider]:
        """Return a snapshot of all currently-live provider instances."""
        return dict(self._instances)

    def status(self) -> dict[str, Any]:
        """Return registry state for health checks / admin endpoints."""
        return {
            "registered_classes": self.all_slugs(),
            "active_instances": list(self._instances),
            "total_registered": len(self._classes),
            "total_active": len(self._instances),
        }

    # ── Internal ─────────────────────────────────────────────────────────────

    async def _get_instance_lock(self) -> asyncio.Lock:
        """Lazily create the asyncio.Lock inside the running event loop."""
        if self._instance_lock is None:
            self._instance_lock = asyncio.Lock()
        return self._instance_lock

    def __repr__(self) -> str:
        return (
            f"ProviderRegistry("
            f"registered={len(self._classes)}, "
            f"active={len(self._instances)})"
        )


# ── Module-level Singleton ────────────────────────────────────────────────────

#: The global registry instance.  Import this in provider modules to register.
registry: ProviderRegistry = ProviderRegistry()
