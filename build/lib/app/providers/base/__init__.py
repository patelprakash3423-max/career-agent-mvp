"""
app/providers/base/__init__.py
==============================
Provider Framework public surface.

Import everything from this package to get the complete provider framework:

    from app.providers.base import (
        BaseProvider,
        ProviderFactory,
        ProviderRegistry,
        ProviderConfig,
        ProviderResponse,
        ProviderException,
        RateLimiter,
        RetryConfig,
        NormalizationLayer,
        DuplicateDetector,
        JobParser,
        JobValidator,
        NormalizedJob,
        RawJob,
        JobParseResult,
        JobValidationResult,
    )
"""

from __future__ import annotations

from app.providers.base.config import ProviderConfig, RetryConfig
from app.providers.base.duplicate import DuplicateDetector
from app.providers.base.exceptions import (
    DuplicateJobError,
    JobParseError,
    JobValidationError,
    ProviderAuthError,
    ProviderException,
    ProviderNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.providers.base.factory import ProviderFactory
from app.providers.base.models import (
    JobParseResult,
    JobValidationResult,
    NormalizedJob,
    RawJob,
)
from app.providers.base.normalizer import NormalizationLayer
from app.providers.base.parser import JobParser
from app.providers.base.provider import BaseProvider
from app.providers.base.rate_limiter import RateLimiter
from app.providers.base.registry import ProviderRegistry
from app.providers.base.response import ProviderResponse
from app.providers.base.retry import RetryHandler
from app.providers.base.validator import JobValidator

__all__ = [
    # Core
    "BaseProvider",
    "ProviderFactory",
    "ProviderRegistry",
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
