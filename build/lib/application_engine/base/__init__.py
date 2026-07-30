"""Public contracts for application automation."""

from application_engine.base.ApplicationContext import (
    ApplicationContext,
    ApplicationDocuments,
    BrowserSettings,
    CandidateProfile,
    JobApplicationInfo,
)
from application_engine.base.ApplicationProviderFactory import registry
from application_engine.base.ApplicationResult import ApplicationResult, ApplicationStatus
from application_engine.base.BaseApplicationProvider import BaseApplicationProvider

__all__ = [
    "ApplicationContext",
    "ApplicationDocuments",
    "ApplicationResult",
    "ApplicationStatus",
    "BaseApplicationProvider",
    "BrowserSettings",
    "CandidateProfile",
    "JobApplicationInfo",
    "registry",
]

