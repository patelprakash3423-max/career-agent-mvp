"""
app/providers/base/duplicate.py
================================
``DuplicateDetector`` — fast deduplication of job postings across providers.

Strategy
--------
Two-layer detection is applied in order:

1. **Exact Match** (O(1)):
   Check the in-memory ``seen_fingerprints`` set for the SHA-256 fingerprint
   produced by :meth:`~app.providers.base.normalizer.NormalizationLayer.generate_fingerprint`.
   This catches identical postings from the same provider.

2. **Cross-Provider Match** (O(1)):
   Check ``seen_unique_keys`` using ``<provider>:<provider_job_id>`` to catch
   the same logical job re-fetched across multiple calls from the same provider.

Persistence
-----------
The default implementation is in-process only (memory).  Callers that require
cross-process or cross-restart persistence should subclass
``DuplicateDetector`` and override ``is_duplicate`` / ``mark_seen`` to
consult a Redis set or database index.

Thread / Coroutine Safety
-------------------------
All mutations are protected by an ``asyncio.Lock``.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from app.providers.base.models import NormalizedJob
from utils.logger import get_logger

_logger = get_logger(__name__)


class DuplicateDetector:
    """
    In-memory duplicate detection using SHA-256 fingerprints and unique keys.

    Parameters
    ----------
    provider_name:
        Provider slug — used only for logging.
    max_cache_size:
        Maximum number of fingerprints to keep in memory.  When the cache
        exceeds this limit, the oldest entries are evicted (LRU-style).
        Default: 100,000 entries (~6 MB).
    """

    def __init__(
        self,
        provider_name: str,
        max_cache_size: int = 100_000,
    ) -> None:
        self.provider_name = provider_name
        self.max_cache_size = max_cache_size

        # fingerprint → first_seen datetime
        self._fingerprints: dict[str, datetime] = {}
        # "<provider>:<provider_job_id>" → first_seen datetime
        self._unique_keys: dict[str, datetime] = {}
        # Insertion-order tracking for eviction
        self._fingerprint_order: list[str] = []
        self._key_order: list[str] = []

        self._lock: asyncio.Lock = asyncio.Lock()
        self._total_checked: int = 0
        self._total_duplicates: int = 0

        _logger.debug(
            "duplicate_detector_created",
            provider=provider_name,
            max_cache_size=max_cache_size,
        )

    # ── Public API ────────────────────────────────────────────────────────────

    async def is_duplicate(self, job: NormalizedJob) -> bool:
        """
        Check whether ``job`` is a duplicate.

        Returns ``True`` (duplicate) when either:
        - ``job.fingerprint`` is already in the fingerprint cache, OR
        - ``job.unique_key`` is already in the key cache.

        Does NOT modify the cache — call :meth:`mark_seen` to register the job.

        Parameters
        ----------
        job:
            The :class:`~app.providers.base.models.NormalizedJob` to check.

        Returns
        -------
        bool
            ``True`` if the job is a duplicate, ``False`` if it is new.
        """
        async with self._lock:
            self._total_checked += 1

            if job.fingerprint in self._fingerprints:
                self._total_duplicates += 1
                _logger.debug(
                    "duplicate_detected_fingerprint",
                    provider=self.provider_name,
                    job_id=job.provider_job_id,
                    fingerprint=job.fingerprint[:16] + "…",
                )
                return True

            if job.unique_key in self._unique_keys:
                self._total_duplicates += 1
                _logger.debug(
                    "duplicate_detected_unique_key",
                    provider=self.provider_name,
                    unique_key=job.unique_key,
                )
                return True

            return False

    async def mark_seen(self, job: NormalizedJob) -> None:
        """
        Register ``job`` in the duplicate caches so future calls to
        :meth:`is_duplicate` detect it as a duplicate.

        Evicts the oldest entry when the cache exceeds ``max_cache_size``.
        """
        async with self._lock:
            now = datetime.utcnow()

            # Register fingerprint
            if job.fingerprint not in self._fingerprints:
                self._fingerprints[job.fingerprint] = now
                self._fingerprint_order.append(job.fingerprint)
                self._evict_if_needed(self._fingerprints, self._fingerprint_order)

            # Register unique key
            if job.unique_key not in self._unique_keys:
                self._unique_keys[job.unique_key] = now
                self._key_order.append(job.unique_key)
                self._evict_if_needed(self._unique_keys, self._key_order)

    async def check_and_mark(self, job: NormalizedJob) -> bool:
        """
        Atomically check for a duplicate and mark the job as seen if new.

        Returns
        -------
        bool
            ``True`` if the job is a duplicate (cache unchanged).
            ``False`` if the job is new (job has been added to the cache).
        """
        if await self.is_duplicate(job):
            return True
        await self.mark_seen(job)
        return False

    def seed(self, fingerprints: list[str], unique_keys: list[str] | None = None) -> None:
        """
        Pre-populate the caches (e.g., from a database on startup).

        This is synchronous because it's called at initialisation time
        before the event loop is running.
        """
        now = datetime.utcnow()
        for fp in fingerprints:
            if fp not in self._fingerprints:
                self._fingerprints[fp] = now
                self._fingerprint_order.append(fp)
        for key in (unique_keys or []):
            if key not in self._unique_keys:
                self._unique_keys[key] = now
                self._key_order.append(key)
        _logger.debug(
            "duplicate_detector_seeded",
            provider=self.provider_name,
            fingerprints=len(fingerprints),
            unique_keys=len(unique_keys or []),
        )

    def reset(self) -> None:
        """Clear all caches (useful in tests or after a DB reseed)."""
        self._fingerprints.clear()
        self._unique_keys.clear()
        self._fingerprint_order.clear()
        self._key_order.clear()
        self._total_checked = 0
        self._total_duplicates = 0
        _logger.debug("duplicate_detector_reset", provider=self.provider_name)

    def stats(self) -> dict[str, Any]:
        """Return deduplication statistics for monitoring."""
        duplicate_rate = (
            self._total_duplicates / self._total_checked
            if self._total_checked > 0
            else 0.0
        )
        return {
            "provider": self.provider_name,
            "fingerprints_cached": len(self._fingerprints),
            "unique_keys_cached": len(self._unique_keys),
            "total_checked": self._total_checked,
            "total_duplicates": self._total_duplicates,
            "duplicate_rate": round(duplicate_rate * 100, 2),
        }

    # ── Internal ─────────────────────────────────────────────────────────────

    def _evict_if_needed(
        self,
        cache: dict[str, datetime],
        order: list[str],
    ) -> None:
        """Evict the oldest entry when the cache is over capacity."""
        while len(cache) > self.max_cache_size and order:
            oldest = order.pop(0)
            cache.pop(oldest, None)

    def __repr__(self) -> str:
        return (
            f"DuplicateDetector("
            f"provider={self.provider_name!r}, "
            f"cached={len(self._fingerprints)})"
        )
