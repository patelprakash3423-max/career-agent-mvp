"""Validated request and response models for the public REST API."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class JobStatus(str, Enum):
    DISCOVERED = "discovered"
    APPROVED = "approved"
    REJECTED = "rejected"
    APPLYING = "applying"
    APPLIED = "applied"
    ERROR = "error"


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    providers: list[Literal["remoteok", "wellfound"]] = Field(
        default_factory=lambda: ["remoteok", "wellfound"],  # type: ignore[arg-type]
        min_length=1,
        max_length=2,
        description="Existing job-discovery providers to query.",
    )
    query: str | None = Field(default=None, min_length=1, max_length=200)
    location: str | None = Field(default=None, min_length=1, max_length=200)
    remote_only: bool = False
    max_jobs: int = Field(default=50, ge=1, le=500)

    @field_validator("providers")
    @classmethod
    def unique_providers(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("providers must not contain duplicates")
        return value


class RunResponse(BaseModel):
    run_id: str
    status: Literal["completed", "partial", "failed"]
    providers: list[str]
    jobs_discovered: int = Field(ge=0)
    errors: dict[str, str] = Field(default_factory=dict)
    started_at: datetime
    completed_at: datetime


class JobResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    provider: str
    provider_job_id: str
    title: str
    company: str
    description: str = ""
    location: str | None = None
    apply_url: str | None = None
    source_url: str | None = None
    status: JobStatus = JobStatus.DISCOVERED
    discovered_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    approved_at: datetime | None = None
    rejected_at: datetime | None = None
    rejection_reason: str | None = None


class JobListResponse(BaseModel):
    items: list[JobResponse]
    total: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(ge=1)


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(min_length=1, max_length=128)
    approved_by: str = Field(min_length=1, max_length=128)
    approval_request_id: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=1000)


class RejectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(min_length=1, max_length=128)
    rejected_by: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=1000)


class DecisionResponse(BaseModel):
    job_id: str
    decision: Literal["approved", "rejected"]
    decided_by: str
    decided_at: datetime
    notes: str | None = None


class ApplicationResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    result_id: str
    job_id: str
    provider: str
    company: str
    title: str
    status: str
    message: str
    error: str | None = None
    confirmation_number: str | None = None
    confirmation_url: str | None = None
    completed_at: datetime | None = None


class ApplicationListResponse(BaseModel):
    items: list[ApplicationResponse]
    total: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(ge=1)


class LogEntry(BaseModel):
    timestamp: str | None = None
    level: str | None = None
    event: str | None = None
    message: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


class LogListResponse(BaseModel):
    items: list[LogEntry]
    total: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(ge=1)


class HealthResponse(BaseModel):
    status: Literal["healthy"]
    service: str
    version: str


class ErrorResponse(BaseModel):
    error: str
    message: str
    status_code: int
