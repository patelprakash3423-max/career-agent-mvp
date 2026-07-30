"""Documented public REST endpoints."""

from __future__ import annotations

from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.api.schemas import (
    ApplicationListResponse,
    ApplicationResponse,
    ApprovalRequest,
    DecisionResponse,
    ErrorResponse,
    JobListResponse,
    JobResponse,
    JobStatus,
    LogEntry,
    LogListResponse,
    RejectionRequest,
    RunRequest,
    RunResponse,
)
from app.api.service import ApiService

router = APIRouter()
ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "Resource not found"},
    422: {"model": ErrorResponse, "description": "Request validation failed"},
}


def get_api_service(request: Request) -> ApiService:
    return cast(ApiService, request.app.state.api_service)


Service = Annotated[ApiService, Depends(get_api_service)]


@router.post(
    "/run",
    response_model=RunResponse,
    operation_id="runCareerAgent",
    summary="Run job discovery",
    status_code=status.HTTP_200_OK,
    responses={422: ERRORS[422]},
    tags=["Runs"],
)
async def run_agent(payload: RunRequest, service: Service) -> RunResponse:
    return await service.run(payload)


@router.get(
    "/jobs",
    response_model=JobListResponse,
    operation_id="listJobs",
    summary="List discovered jobs",
    tags=["Jobs"],
)
async def list_jobs(
    service: Service,
    job_status: Annotated[JobStatus | None, Query(alias="status")] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> JobListResponse:
    items, total = await service.jobs(status=job_status, offset=offset, limit=limit)
    return JobListResponse(items=items, total=total, offset=offset, limit=limit)


@router.get(
    "/jobs/{job_id}",
    response_model=JobResponse,
    operation_id="getJob",
    summary="Get a discovered job",
    responses=ERRORS,
    tags=["Jobs"],
)
async def get_job(job_id: str, service: Service) -> JobResponse:
    job = await service.job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post(
    "/approve",
    response_model=DecisionResponse,
    operation_id="approveJob",
    summary="Approve a job application",
    responses=ERRORS,
    tags=["Approvals"],
)
async def approve_job(payload: ApprovalRequest, service: Service) -> DecisionResponse:
    result = await service.approve(payload)
    if result is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return result


@router.post(
    "/reject",
    response_model=DecisionResponse,
    operation_id="rejectJob",
    summary="Reject a job application",
    responses=ERRORS,
    tags=["Approvals"],
)
async def reject_job(payload: RejectionRequest, service: Service) -> DecisionResponse:
    result = await service.reject(payload)
    if result is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return result


@router.get(
    "/applications",
    response_model=ApplicationListResponse,
    operation_id="listApplications",
    summary="List application attempts",
    tags=["Applications"],
)
async def list_applications(
    service: Service,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ApplicationListResponse:
    results, total = await service.applications(offset=offset, limit=limit)
    items = [ApplicationResponse.model_validate(item.model_dump()) for item in results]
    return ApplicationListResponse(items=items, total=total, offset=offset, limit=limit)


@router.get(
    "/logs",
    response_model=LogListResponse,
    operation_id="listLogs",
    summary="List structured application logs",
    tags=["Logs"],
)
async def list_logs(
    service: Service,
    level: Annotated[str | None, Query(pattern="^(debug|info|warning|error|critical)$")] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> LogListResponse:
    values, total = await service.logs(level=level, offset=offset, limit=limit)
    entries = [
        LogEntry(
            timestamp=value.get("timestamp"),
            level=value.get("level"),
            event=value.get("event"),
            message=value.get("message"),
            data={
                key: item
                for key, item in value.items()
                if key not in {"timestamp", "level", "event", "message"}
            },
        )
        for value in values
    ]
    return LogListResponse(items=entries, total=total, offset=offset, limit=limit)
