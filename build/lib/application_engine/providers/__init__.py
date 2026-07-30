"""Register all supported ATS application providers."""

from application_engine.providers.ashby import AshbyApplicationProvider
from application_engine.providers.greenhouse import GreenhouseApplicationProvider
from application_engine.providers.lever import LeverApplicationProvider
from application_engine.providers.teamtailor import TeamtailorApplicationProvider
from application_engine.providers.workday import WorkdayApplicationProvider

__all__ = [
    "AshbyApplicationProvider",
    "GreenhouseApplicationProvider",
    "LeverApplicationProvider",
    "TeamtailorApplicationProvider",
    "WorkdayApplicationProvider",
]

