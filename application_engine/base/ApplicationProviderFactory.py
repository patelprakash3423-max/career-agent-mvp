"""
application_engine/base/ApplicationProviderFactory.py
=======================================================
ApplicationProviderFactory — registry and resolver for ATS provider adapters.

Responsibilities
----------------
1. Maintain a class-level registry of provider slug → class mappings.
2. Provide a ``register`` decorator so providers self-register on import.
3. Resolve the correct provider for a given URL (URL pattern matching).
4. Resolve by explicit slug for direct invocation.
5. Return lightweight (non-instantiated) classes — callers instantiate.

Usage
-----
    # Registration (in each provider's __init__.py):
    from application_engine.base.ApplicationProviderFactory import registry

    @registry.register("greenhouse")
    class GreenhouseProvider(BaseApplicationProvider):
        ...

    # Resolution:
    provider_cls = registry.get_by_slug("greenhouse")
    provider_cls = registry.get_by_url("https://boards.greenhouse.io/acme/jobs/123")

    # Instantiate and apply:
    provider = provider_cls()
    result = await provider.apply(context, page)
"""

from __future__ import annotations

import threading
from typing import Any

from application_engine.base.BaseApplicationProvider import BaseApplicationProvider
from utils.logger import get_logger

_logger = get_logger(__name__)


class ApplicationProviderRegistry:
    """
    Thread-safe class registry for ATS application provider adapters.

    All registration happens at import time via the ``@registry.register``
    decorator, which is called at module-load (before any event loop exists).
    Resolution happens at runtime and is safe to call from async code because
    the underlying dict operations are GIL-protected.
    """

    def __init__(self) -> None:
        self._by_slug: dict[str, type[BaseApplicationProvider]] = {}
        self._lock = threading.Lock()

    # ── Registration ──────────────────────────────────────────────────────────

    def register(self, slug: str) -> Any:
        """
        Class decorator that registers a provider under ``slug``.

        Usage::

            @registry.register("greenhouse")
            class GreenhouseProvider(BaseApplicationProvider):
                ...
        """
        normalized_slug = slug.lower().strip()

        def _decorator(
            cls: type[BaseApplicationProvider],
        ) -> type[BaseApplicationProvider]:
            if not (isinstance(cls, type) and issubclass(cls, BaseApplicationProvider)):
                raise TypeError(
                    f"'{cls}' must be a subclass of BaseApplicationProvider."
                )
            with self._lock:
                existing = self._by_slug.get(normalized_slug)
                if existing is not None and existing is not cls:
                    raise ValueError(
                        f"Provider slug '{normalized_slug}' is already registered to "
                        f"'{existing.__name__}'. Choose a unique slug."
                    )
                self._by_slug[normalized_slug] = cls
            _logger.debug(
                "application_provider_registered",
                slug=normalized_slug,
                class_name=cls.__name__,
            )
            return cls
        return _decorator

    def register_class(
        self,
        slug: str,
        provider_class: type[BaseApplicationProvider],
    ) -> None:
        """Programmatic registration (alternative to the decorator)."""
        if not (isinstance(provider_class, type)
                and issubclass(provider_class, BaseApplicationProvider)):
            raise TypeError(
                f"'{provider_class}' must be a subclass of BaseApplicationProvider."
            )
        with self._lock:
            self._by_slug[slug.lower().strip()] = provider_class
        _logger.debug(
            "application_provider_registered",
            slug=slug,
            class_name=provider_class.__name__,
        )

    def unregister(self, slug: str) -> None:
        """Remove a provider from the registry."""
        with self._lock:
            self._by_slug.pop(slug, None)

    # ── Resolution ────────────────────────────────────────────────────────────

    def get_by_slug(self, slug: str) -> type[BaseApplicationProvider]:
        """
        Return the provider class for the given slug.

        Raises
        ------
        KeyError
            If no provider is registered for ``slug``.
        """
        cls = self._by_slug.get(slug.lower().strip())
        if cls is None:
            available = self.registered_slugs()
            raise KeyError(
                f"No application provider registered for slug '{slug}'. "
                f"Available: {available}"
            )
        return cls

    def get_by_url(self, url: str) -> type[BaseApplicationProvider] | None:
        """
        Return the first provider class whose ``url_patterns`` match ``url``.

        Returns ``None`` when no provider matches.
        """
        for slug, cls in self._by_slug.items():
            # Instantiate temporarily to call can_handle (which uses url_patterns property)
            try:
                instance = cls()
                if instance.can_handle(url):
                    _logger.debug(
                        "application_provider_url_match",
                        slug=slug,
                        url=url[:100],
                    )
                    return cls
            except Exception as exc:
                _logger.warning(
                    "application_provider_url_check_error",
                    slug=slug,
                    error=str(exc),
                )
        return None

    def resolve(
        self,
        slug: str | None = None,
        url: str | None = None,
    ) -> type[BaseApplicationProvider]:
        """
        Resolve a provider class by slug or URL.

        Slug takes priority over URL when both are provided.

        Raises
        ------
        ValueError
            If neither slug nor url is provided, or if resolution fails.
        """
        if not slug and not url:
            raise ValueError("Provide at least one of: slug or url.")

        if slug:
            return self.get_by_slug(slug)

        if url is None:
            raise ValueError("url is required when slug is not provided")
        cls = self.get_by_url(url)
        if cls is None:
            raise ValueError(
                f"No application provider matches URL: {url!r}. "
                f"Registered providers: {self.registered_slugs()}"
            )
        return cls

    def create(
        self,
        slug: str | None = None,
        url: str | None = None,
    ) -> BaseApplicationProvider:
        """
        Resolve and instantiate a provider in one call.

        Returns a fresh instance ready to call ``.apply()``.
        """
        cls = self.resolve(slug=slug, url=url)
        return cls()

    # ── Introspection ─────────────────────────────────────────────────────────

    def registered_slugs(self) -> list[str]:
        """Return sorted list of all registered provider slugs."""
        return sorted(self._by_slug)

    def is_registered(self, slug: str) -> bool:
        return slug.lower().strip() in self._by_slug

    def status(self) -> dict[str, Any]:
        return {
            "registered_providers": self.registered_slugs(),
            "total": len(self._by_slug),
        }

    def __repr__(self) -> str:
        return (
            f"ApplicationProviderRegistry("
            f"registered={self.registered_slugs()})"
        )


# ─────────────────────────────────────────────────────────────────────────────
# Module-level singleton
# ─────────────────────────────────────────────────────────────────────────────

#: Global provider registry — imported by every provider module for self-registration.
registry: ApplicationProviderRegistry = ApplicationProviderRegistry()
