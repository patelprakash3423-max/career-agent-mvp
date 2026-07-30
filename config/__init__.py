"""
config/__init__.py
==================
Public re-exports for the config package.
"""

from config.constants import SERVICE_NAME, SERVICE_VERSION
from config.environment import (
    Environment,
    EnvironmentInfo,
    environment_switch,
    get_environment,
    is_development,
    is_local,
    is_production,
    is_staging,
    is_testing,
    require_environment,
    require_not_production,
    require_production,
)
from config.logging import configure_logging
from config.settings import Settings, get_settings

__all__ = [
    # settings
    "Settings",
    "get_settings",
    # logging
    "configure_logging",
    # environment
    "Environment",
    "EnvironmentInfo",
    "environment_switch",
    "get_environment",
    "is_development",
    "is_local",
    "is_production",
    "is_staging",
    "is_testing",
    "require_environment",
    "require_not_production",
    "require_production",
    # constants
    "SERVICE_NAME",
    "SERVICE_VERSION",
]
