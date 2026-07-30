"""
app/providers/__init__.py
==========================
Job Provider Framework — top-level package.

Quick imports for the most common symbols:

    from app.providers import (
        BaseProvider,
        ProviderFactory,
        ProviderRegistry,
        ProviderConfig,
        ProviderResponse,
        ProviderException,
        registry,
    )
"""

from __future__ import annotations

from app.providers.base import (
    BaseProvider,
    DuplicateDetector,
    DuplicateJobError,
    JobParseError,
    JobParser,
    JobParseResult,
    JobValidationError,
    JobValidationResult,
    JobValidator,
    NormalizationLayer,
    NormalizedJob,
    ProviderAuthError,
    ProviderConfig,
    ProviderException,
    ProviderFactory,
    ProviderNotFoundError,
    ProviderRateLimitError,
    ProviderRegistry,
    ProviderResponse,
    ProviderTimeoutError,
    RateLimiter,
    RawJob,
    RetryConfig,
    RetryHandler,
)
from app.providers.base.registry import registry

__all__ = [
    # Core
    "BaseProvider",
    "ProviderFactory",
    "ProviderRegistry",
    "registry",
    # Config & Response
    "ProviderConfig",
    "RetryConfig",
    "ProviderResponse",
    # Exceptions
    "ProviderException",
    "ProviderAuthError",
    "ProviderRateLimitError",
    "ProviderTimeoutError",
    "ProviderNotFoundError",
    "DuplicateJobError",
    "JobParseError",
    "JobValidationError",
    # Infrastructure
    "RateLimiter",
    "RetryHandler",
    "NormalizationLayer",
    "DuplicateDetector",
    "JobParser",
    "JobValidator",
    # Data Models
    "NormalizedJob",
    "RawJob",
    "JobParseResult",
    "JobValidationResult",
]
