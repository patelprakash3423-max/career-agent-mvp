"""
app/providers/remoteok/__init__.py
====================================
RemoteOK provider package.

Public surface:

    from app.providers.remoteok import RemoteOKProvider, RemoteOKParser, RemoteOKMetrics

The provider is auto-registered in the global registry on import via the
``@registry.provider`` decorator on ``RemoteOKProvider``.
"""

from __future__ import annotations

from app.providers.remoteok.metrics import RemoteOKMetrics
from app.providers.remoteok.parser import RemoteOKParser
from app.providers.remoteok.provider import RemoteOKProvider

__all__ = [
    "RemoteOKMetrics",
    "RemoteOKParser",
    "RemoteOKProvider",
]
