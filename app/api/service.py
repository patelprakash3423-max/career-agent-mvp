"""API-facing orchestration over existing domain services."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any, Literal
import uuid

from app.api.schemas import (
    ApprovalRequest,
    DecisionResponse,
    JobResponse,
    JobStatus,
    RejectionRequest,
    RunRequest,
    RunResponse,
)
from app.providers.base.config import ProviderConfig
from app.providers.base.factory import ProviderFactory
from application_engine.services.ApplicationHistory import ApplicationHistory


class ApiService:
    """State boundary used by REST handlers; dependencies remain injectable."""

    def __init__(
        self,
        *,
        provider_factory: ProviderFactory | None = None,
        application_history: ApplicationHistory | None = None,
        log_path: str | Path = "./logs/app.log",
    ) -> None:
        # Import implemented providers once so they self-register.
        import app.providers.remoteok
        import app.providers.wellfound  # noqa: F401

        self.provider_factory = provider_factory or ProviderFactory()
        self.application_history = application_history or ApplicationHistory()
        self.log_path = Path(log_path)
        self._jobs: dict[str, JobResponse] = {}
        self._runs: dict[str, RunResponse] = {}
        self._lock = asyncio.Lock()

    async def run(self, request: RunRequest) -> RunResponse:
        result, _ = await self.run_with_jobs(request)
        return result

    async def run_with_jobs(
        self,
        request: RunRequest,
    ) -> tuple[RunResponse, list[JobResponse]]:
        """Execute discovery and return this request's jobs with its run record."""
        run_id = str(uuid.uuid4())
        started_at = datetime.now(UTC)
        for slug in request.providers:
            if self.provider_factory.get_config(slug) is None:
                self.provider_factory.register_config(ProviderConfig(provider_name=slug))

        search_params = {
            "query": request.query,
            "location": request.location,
            "remote_only": request.remote_only,
            "remote": request.remote_only,
            "limit": request.max_jobs,
            "page_size": request.max_jobs,
        }
        responses: dict[str, Any] = {}
        for slug in request.providers:
            try:
                responses[slug] = await self.provider_factory.fetch(
                    slug,
                    search_params=search_params,
                )
            except Exception as exc:
                responses[slug] = exc

        errors: dict[str, str] = {}
        discovered: list[JobResponse] = []
        for response_slug, response in responses.items():
            if isinstance(response, Exception):
                errors[response_slug] = str(response)
                continue
            if response.errors:
                errors[response_slug] = "; ".join(
                    error.message for error in response.errors
                )
            for job in response.jobs[: request.max_jobs]:
                discovered.append(JobResponse(
                    id=job.id,
                    provider=job.provider_name,
                    provider_job_id=job.provider_job_id,
                    title=job.title,
                    company=job.company,
                    description=job.description_plain or job.description,
                    location=job.location,
                    apply_url=job.apply_url,
                    source_url=job.source_url,
                    discovered_at=job.fetched_at,
                ))

        async with self._lock:
            for job in discovered:
                self._jobs[job.id] = job
            run_status: Literal["completed", "partial", "failed"] = (
                "failed" if errors and not discovered
                else "partial" if errors
                else "completed"
            )
            result = RunResponse(
                run_id=run_id,
                status=run_status,
                providers=list(request.providers),
                jobs_discovered=len(discovered),
                errors=errors,
                started_at=started_at,
                completed_at=datetime.now(UTC),
            )
            self._runs[run_id] = result
            return result, discovered

    async def jobs(
        self,
        *,
        status: JobStatus | None,
        offset: int,
        limit: int,
    ) -> tuple[list[JobResponse], int]:
        async with self._lock:
            values = list(self._jobs.values())
        if status is not None:
            values = [job for job in values if job.status == status]
        values.sort(key=lambda item: item.discovered_at, reverse=True)
        return values[offset : offset + limit], len(values)

    async def job(self, job_id: str) -> JobResponse | None:
        async with self._lock:
            return self._jobs.get(job_id)

    async def approve(self, request: ApprovalRequest) -> DecisionResponse | None:
        async with self._lock:
            job = self._jobs.get(request.job_id)
            if job is None:
                return None
            decided_at = datetime.now(UTC)
            self._jobs[request.job_id] = job.model_copy(update={
                "status": JobStatus.APPROVED,
                "approved_at": decided_at,
                "rejected_at": None,
                "rejection_reason": None,
                "approval_request_id": request.approval_request_id,
                "approved_by": request.approved_by,
            })
        return DecisionResponse(
            job_id=request.job_id,
            decision="approved",
            decided_by=request.approved_by,
            decided_at=decided_at,
            notes=request.notes,
        )

    async def reject(self, request: RejectionRequest) -> DecisionResponse | None:
        async with self._lock:
            job = self._jobs.get(request.job_id)
            if job is None:
                return None
            decided_at = datetime.now(UTC)
            self._jobs[request.job_id] = job.model_copy(update={
                "status": JobStatus.REJECTED,
                "rejected_at": decided_at,
                "approved_at": None,
                "rejection_reason": request.reason,
                "rejected_by": request.rejected_by,
            })
        return DecisionResponse(
            job_id=request.job_id,
            decision="rejected",
            decided_by=request.rejected_by,
            decided_at=decided_at,
            notes=request.reason,
        )

    async def applications(self, *, offset: int, limit: int) -> tuple[list[Any], int]:
        values = await self.application_history.list()
        values.sort(key=lambda item: item.started_at, reverse=True)
        return values[offset : offset + limit], len(values)

    async def logs(
        self,
        *,
        level: str | None,
        offset: int,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int]:
        if not self.log_path.is_file():
            return [], 0
        text = await asyncio.to_thread(self.log_path.read_text, encoding="utf-8")
        records: list[dict[str, Any]] = []
        for line in reversed(text.splitlines()):
            try:
                parsed = json.loads(line)
                record = parsed if isinstance(parsed, dict) else {"message": line}
            except json.JSONDecodeError:
                record = {"message": line}
            record_level = str(record.get("level", "")).lower()
            if level is None or record_level == level.lower():
                records.append(record)
        return records[offset : offset + limit], len(records)

    async def shutdown(self) -> None:
        await self.provider_factory.shutdown()
