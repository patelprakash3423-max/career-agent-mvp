"""
app/providers/base/factory.py
==============================
``ProviderFactory`` — the authoritative entry point for creating and managing
provider instances throughout the application.

Responsibilities
----------------
1. Accept a dict of ``ProviderConfig`` objects (one per provider).
2. Lazily instantiate providers via the :class:`~app.providers.base.registry.ProviderRegistry`.
3. Provide a single ``get(slug)`` method used everywhere in the application.
4. Manage the full lifecycle (``startup`` / ``shutdown``).
5. Expose aggregate operations:  ``fetch_all``, ``enabled_providers``, ``health_check_all``.

Placement in the Application
-----------------------------
``ProviderFactory`` is created once during application startup inside the
FastAPI lifespan handler and stored as an application-state attribute::

    app.state.provider_factory = factory
    await factory.startup()

Downstream services retrieve it via ``request.app.state.provider_factory``.

Usage
-----
    factory = ProviderFactory(configs={
        "greenhouse": ProviderConfig(provider_name="greenhouse", api_key="..."),
        "lever":      ProviderConfig(provider_name="lever"),
    })
    await factory.startup()

    response = await factory.fetch("greenhouse", search_params={"query": "Python"})
    responses = await factory.fetch_all(search_params={"query": "Python"})

    await factory.shutdown()
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.providers.base.config import ProviderConfig
from app.providers.base.registry import ProviderRegistry
from app.providers.base.registry import registry as _global_registry
from app.providers.base.response import ProviderResponse
from utils.logger import get_logger

_logger = get_logger(__name__)


class ProviderFactory:
    """
    Central factory for provider instantiation, lifecycle, and aggregate ops.

    Parameters
    ----------
    configs:
        Dict mapping provider slugs to their :class:`~ProviderConfig`.
        Providers not listed here can still be created on-demand with
        :meth:`get` if their config is passed explicitly.
    registry:
        The :class:`~app.providers.base.registry.ProviderRegistry` to use.
        Defaults to the module-level global ``registry`` singleton.
    """

    def __init__(
        self,
        configs: dict[str, ProviderConfig] | None = None,
        registry: ProviderRegistry | None = None,
    ) -> None:
        self._configs: dict[str, ProviderConfig] = configs or {}
        self._registry: ProviderRegistry = registry or _global_registry
        self._started: bool = False

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def startup(self) -> None:
        """
        Eagerly initialise all *enabled* providers in the config map.

        Called once during application startup.  Providers that fail to
        initialise are logged but do not prevent the application from starting.
        """
        if self._started:
            _logger.warning("provider_factory_already_started")
            return

        enabled = [
            (slug, cfg)
            for slug, cfg in self._configs.items()
            if cfg.enabled and self._registry.is_registered(slug)
        ]

        _logger.info(
            "provider_factory_startup",
            total_configured=len(self._configs),
            total_enabled=len(enabled),
        )

        tasks = [self._safe_init(slug, cfg) for slug, cfg in enabled]
        await asyncio.gather(*tasks)
        self._started = True

    async def shutdown(self) -> None:
        """
        Close all live provider instances.

        Called during application shutdown to release HTTP connections.
        """
        _logger.info("provider_factory_shutdown_begin")
        await self._registry.close_all()
        self._started = False
        _logger.info("provider_factory_shutdown_complete")

    # ── Instance Access ───────────────────────────────────────────────────────

    async def get(
        self,
        slug: str,
        config: ProviderConfig | None = None,
    ) -> Any:  # Returns BaseProvider
        """
        Return a live, initialised provider instance.

        Parameters
        ----------
        slug:
            The provider slug to retrieve.
        config:
            Config to use if not already in the factory's config map.
            When ``None``, the factory's pre-loaded config is used.

        Raises
        ------
        ProviderNotFoundError
            If the slug is not registered in the registry.
        ValueError
            If no config is available for the slug.
        """
        resolved_config = config or self._configs.get(slug)
        if resolved_config is None:
            registered = self._registry.all_slugs()
            raise ValueError(
                f"No ProviderConfig found for '{slug}'. "
                f"Pass a config explicitly or add it to the factory at construction. "
                f"Registered providers: {registered}"
            )
        return await self._registry.get_instance(slug, resolved_config)

    def get_config(self, slug: str) -> ProviderConfig | None:
        """Return the ``ProviderConfig`` for ``slug``, or ``None`` if not set."""
        return self._configs.get(slug)

    def register_config(self, config: ProviderConfig) -> None:
        """
        Add or replace the config for a provider at runtime.

        Useful when configs are loaded from the database after startup.
        """
        self._configs[config.provider_name] = config
        _logger.debug(
            "provider_config_registered",
            slug=config.provider_name,
        )

    # ── Fetch Operations ──────────────────────────────────────────────────────

    async def fetch(
        self,
        slug: str,
        search_params: dict[str, Any] | None = None,
    ) -> ProviderResponse:
        """
        Fetch jobs from a single provider.

        Parameters
        ----------
        slug:
            Provider slug.
        search_params:
            Optional filter / search parameters.

        Returns
        -------
        ProviderResponse
        """
        provider = await self.get(slug)
        return await provider.fetch_jobs(search_params=search_params)

    async def fetch_all(
        self,
        search_params: dict[str, Any] | None = None,
        *,
        concurrency: int = 5,
        skip_disabled: bool = True,
    ) -> dict[str, ProviderResponse]:
        """
        Fetch jobs from all configured providers concurrently.

        Parameters
        ----------
        search_params:
            Shared filter parameters applied to every provider.  Providers
            silently ignore keys they don't recognise.
        concurrency:
            Maximum number of providers to fetch from simultaneously.
        skip_disabled:
            When ``True`` (default), skip providers with ``enabled=False``.

        Returns
        -------
        dict[str, ProviderResponse]
            Mapping of ``slug → ProviderResponse``.  Never raises.
        """
        slugs = [
            slug
            for slug, cfg in self._configs.items()
            if (not skip_disabled or cfg.enabled) and self._registry.is_registered(slug)
        ]

        semaphore = asyncio.Semaphore(concurrency)
        results: dict[str, ProviderResponse] = {}

        async def _fetch_one(slug: str) -> None:
            async with semaphore:
                try:
                    results[slug] = await self.fetch(slug, search_params=search_params)
                except Exception as exc:
                    _logger.error(
                        "provider_factory_fetch_all_error",
                        slug=slug,
                        error=str(exc),
                    )
                    # Return an empty error response so callers get a complete map
                    from app.providers.base.response import ProviderResponse
                    r = ProviderResponse(provider_name=slug)
                    r.add_error(
                        stage="fetch",
                        message=str(exc),
                        error_code="unexpected_error",
                    )
                    results[slug] = r

        await asyncio.gather(*(_fetch_one(s) for s in slugs))
        return results

    # ── Health Checks ─────────────────────────────────────────────────────────

    async def health_check(self, slug: str) -> dict[str, Any]:
        """Run the health check for a single provider."""
        provider = await self.get(slug)
        return await provider.health_check()

    async def health_check_all(self) -> dict[str, dict[str, Any]]:
        """
        Run health checks for all registered, enabled providers concurrently.

        Returns
        -------
        dict[str, dict[str, Any]]
            ``slug → health_check_result``
        """
        slugs = [
            slug for slug, cfg in self._configs.items()
            if cfg.enabled and self._registry.is_registered(slug)
        ]
        results: dict[str, dict[str, Any]] = {}

        async def _check(slug: str) -> None:
            try:
                results[slug] = await self.health_check(slug)
            except Exception as exc:
                results[slug] = {"provider": slug, "status": "error", "error": str(exc)}

        await asyncio.gather(*(_check(s) for s in slugs))
        return results

    # ── Introspection ─────────────────────────────────────────────────────────

    def enabled_slugs(self) -> list[str]:
        """Return slugs of all enabled providers in the config map."""
        return [
            slug for slug, cfg in self._configs.items()
            if cfg.enabled and self._registry.is_registered(slug)
        ]

    def status(self) -> dict[str, Any]:
        """Return factory state summary for observability."""
        return {
            "started": self._started,
            "configured_providers": list(self._configs),
            "enabled_providers": self.enabled_slugs(),
            "registry": self._registry.status(),
        }

    def __repr__(self) -> str:
        return (
            f"ProviderFactory("
            f"configured={len(self._configs)}, "
            f"enabled={len(self.enabled_slugs())}, "
            f"started={self._started})"
        )

    # ── Private Helpers ───────────────────────────────────────────────────────

    async def _safe_init(self, slug: str, config: ProviderConfig) -> None:
        """Initialise a provider instance, logging (not raising) on failure."""
        try:
            await self._registry.get_instance(slug, config)
            _logger.info("provider_factory_init_ok", slug=slug)
        except Exception as exc:
            _logger.error(
                "provider_factory_init_failed",
                slug=slug,
                error=str(exc),
            )
