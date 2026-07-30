from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

from app.api.router import get_api_service
from app.api.schemas import (
    DecisionResponse,
    JobResponse,
    JobStatus,
    RunResponse,
)
from application_engine.base.ApplicationResult import ApplicationResult
from main import create_application


class FakeApiService:
    def __init__(self) -> None:
        self.job_value = JobResponse(
            id="job-1",
            provider="remoteok",
            provider_job_id="remote-1",
            title="Python Engineer",
            company="Acme",
            apply_url="https://example.com/apply",
        )
        self.application = ApplicationResult.success(
            context_id="context-1",
            job_id="job-1",
            provider="greenhouse",
            company="Acme",
            title="Python Engineer",
            apply_url="https://example.com/apply",
        )

    async def run(self, request: Any) -> RunResponse:
        now = datetime.now(UTC)
        return RunResponse(
            run_id="run-1",
            status="completed",
            providers=list(request.providers),
            jobs_discovered=1,
            started_at=now,
            completed_at=now,
        )

    async def jobs(
        self, *, status: JobStatus | None, offset: int, limit: int
    ) -> tuple[list[JobResponse], int]:
        if status is not None and self.job_value.status != status:
            return [], 0
        return [self.job_value][offset : offset + limit], 1

    async def job(self, job_id: str) -> JobResponse | None:
        return self.job_value if job_id == self.job_value.id else None

    async def approve(self, request: Any) -> DecisionResponse | None:
        if request.job_id != self.job_value.id:
            return None
        return DecisionResponse(
            job_id=request.job_id,
            decision="approved",
            decided_by=request.approved_by,
            decided_at=datetime.now(UTC),
            notes=request.notes,
        )

    async def reject(self, request: Any) -> DecisionResponse | None:
        if request.job_id != self.job_value.id:
            return None
        return DecisionResponse(
            job_id=request.job_id,
            decision="rejected",
            decided_by=request.rejected_by,
            decided_at=datetime.now(UTC),
            notes=request.reason,
        )

    async def applications(self, *, offset: int, limit: int) -> tuple[list[Any], int]:
        return [self.application][offset : offset + limit], 1

    async def logs(
        self, *, level: str | None, offset: int, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        record = {
            "timestamp": "2026-07-27T12:00:00Z",
            "level": level or "info",
            "event": "test_event",
            "job_id": "job-1",
        }
        return [record][offset : offset + limit], 1


def client() -> TestClient:
    app = create_application()
    service = FakeApiService()
    app.dependency_overrides[get_api_service] = lambda: service
    return TestClient(app)


def test_run_and_request_validation() -> None:
    with client() as api:
        response = api.post("/run", json={"providers": ["remoteok"], "max_jobs": 10})
        assert response.status_code == 200
        assert response.json()["jobs_discovered"] == 1

        invalid = api.post("/run", json={"providers": ["unsupported"]})
        assert invalid.status_code == 422
        assert invalid.json()["error"] == "validation_error"


def test_jobs_list_detail_and_not_found() -> None:
    with client() as api:
        listing = api.get("/jobs?limit=10")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1

        detail = api.get("/jobs/job-1")
        assert detail.status_code == 200
        assert detail.json()["title"] == "Python Engineer"

        missing = api.get("/jobs/missing")
        assert missing.status_code == 404


def test_approve_and_reject() -> None:
    with client() as api:
        approved = api.post(
            "/approve",
            json={"job_id": "job-1", "approved_by": "user-1"},
        )
        assert approved.status_code == 200
        assert approved.json()["decision"] == "approved"

        rejected = api.post(
            "/reject",
            json={"job_id": "job-1", "rejected_by": "user-1", "reason": "Not suitable"},
        )
        assert rejected.status_code == 200
        assert rejected.json()["decision"] == "rejected"


def test_applications_logs_and_health() -> None:
    with client() as api:
        applications = api.get("/applications")
        assert applications.status_code == 200
        assert applications.json()["items"][0]["status"] == "success"

        logs = api.get("/logs?level=info")
        assert logs.status_code == 200
        assert logs.json()["items"][0]["data"]["job_id"] == "job-1"

        health = api.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "healthy"


def test_openapi_contains_all_contracts() -> None:
    app = create_application()
    schema = app.openapi()
    required = {
        "/run",
        "/jobs",
        "/jobs/{job_id}",
        "/approve",
        "/reject",
        "/applications",
        "/logs",
        "/health",
    }
    assert required <= set(schema["paths"])
    assert schema["paths"]["/run"]["post"]["operationId"] == "runCareerAgent"
    assert "RunRequest" in schema["components"]["schemas"]
    assert "JobResponse" in schema["components"]["schemas"]
    assert "ApplicationListResponse" in schema["components"]["schemas"]

