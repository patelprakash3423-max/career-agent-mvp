"""
app/providers/wellfound/__init__.py
=====================================
Wellfound (AngelList Talent) provider package.

Public surface:

    from app.providers.wellfound import WellfoundProvider, WellfoundParser, WellfoundMetrics

The provider is auto-registered in the global registry on import via the
``@registry.provider`` decorator on ``WellfoundProvider``.
"""

from __future__ import annotations

from app.providers.wellfound.metrics import WellfoundMetrics
from app.providers.wellfound.parser import WellfoundParser
from app.providers.wellfound.provider import WellfoundProvider

__all__ = [
    "WellfoundMetrics",
    "WellfoundParser",
    "WellfoundProvider",
]
