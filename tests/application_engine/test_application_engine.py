from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from application_engine.base.ApplicationContext import (
    ApplicationContext,
    ApplicationDocuments,
    CandidateProfile,
    JobApplicationInfo,
)
from application_engine.base.ApplicationProviderFactory import registry
from application_engine.base.ApplicationResult import ApplicationResult
from application_engine.providers import *  # noqa: F403
from application_engine.services.ApplicationHistory import ApplicationHistory
from application_engine.services.ApplicationValidator import ApplicationValidator
from application_engine.services.ApplicationWorkflow import ApplicationWorkflow


def context(resume: Path, *, approved: bool = True) -> ApplicationContext:
    return ApplicationContext(
        candidate=CandidateProfile(
            first_name="Ada",
            last_name="Lovelace",
            email="ada@example.com",
        ),
        documents=ApplicationDocuments(resume_path=resume),
        job=JobApplicationInfo(
            job_id="job-1",
            provider="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/1",
            company="Acme",
            title="Engineer",
        ),
        approved=approved,
        approval_request_id="approval-1" if approved else None,
        approved_at=datetime.now(UTC) if approved else None,
    )


def test_all_supported_providers_are_registered() -> None:
    assert registry.registered_slugs() == [
        "ashby",
        "greenhouse",
        "lever",
        "teamtailor",
        "workday",
    ]
    assert registry.get_by_url(
        "https://boards.greenhouse.io/acme/jobs/1"
    ) is registry.get_by_slug("greenhouse")


def test_validator_requires_approval_and_valid_resume(tmp_path: Path) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"resume")
    assert ApplicationValidator().validate(context(resume)).valid
    outcome = ApplicationValidator().validate(context(resume, approved=False))
    assert not outcome.valid
    assert "application has not been approved" in outcome.errors


@pytest.mark.asyncio
async def test_history_prevents_duplicate_submission(tmp_path: Path) -> None:
    history = ApplicationHistory(tmp_path / "history.jsonl")
    result = ApplicationResult.success(
        context_id="context-1",
        job_id="job-1",
        provider="greenhouse",
        company="Acme",
        title="Engineer",
        apply_url="https://example.com/apply",
    )
    await history.record(result)
    assert await history.was_submitted("job-1")
    assert not await history.was_submitted("job-2")


class FakeApplicationService:
    def __init__(self) -> None:
        self.contexts: list[ApplicationContext] = []

    async def apply(self, app_context: ApplicationContext) -> ApplicationResult:
        self.contexts.append(app_context)
        return ApplicationResult.success(
            context_id=app_context.context_id,
            job_id=app_context.job.job_id,
            provider=app_context.provider_slug,
            company=app_context.job.company,
            title=app_context.job.title,
            apply_url=app_context.job.apply_url,
        )


@pytest.mark.asyncio
async def test_workflow_processes_only_approved_jobs(tmp_path: Path) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"resume")
    service = FakeApplicationService()

    def builder(job: dict[str, Any], _: Any) -> ApplicationContext:
        return context(resume)

    workflow = ApplicationWorkflow(service, context_builder=builder)  # type: ignore[arg-type]
    output = await workflow.run({
        "approved_jobs": [{"job_id": "job-1"}],
        "rejected_jobs": [{"job_id": "job-2"}],
    })
    assert len(service.contexts) == 1
    assert output["applications_submitted"] == 1
    assert output["application_errors"] == {}


def test_workflow_normalises_cached_candidate_profile(tmp_path: Path) -> None:
    resume = tmp_path / "tailored-resume.pdf"
    resume.write_bytes(b"resume")
    state = {
        "run_id": "run-1",
        "schedule_config": {
            "candidate_profile": {
                "name": "Abhishek Kumar Patel",
                "email": "candidate@example.com",
                "phone": "+91-1234567890",
                "location": "Gurgaon, Haryana, India",
                "experience": 3.6,
                "notice_period": "30 days",
                "willing_to_relocate": False,
                "visa_required": False,
            }
        },
        "optimized_resumes": {"job-1": {"path": str(resume)}},
        "approved_jobs": [],
    }
    job = {
        "id": "job-1",
        "provider": "greenhouse",
        "apply_url": "https://boards.greenhouse.io/acme/jobs/1",
        "company": "Acme",
        "title": "Frontend Engineer",
        "approval_request_id": "approval-1",
        "approved_at": datetime.now(UTC).isoformat(),
        "approved_by": "telegram-user-1",
    }

    app_context = ApplicationWorkflow._build_context(job, state)  # type: ignore[arg-type]

    assert app_context.candidate.first_name == "Abhishek"
    assert app_context.candidate.last_name == "Kumar Patel"
    assert app_context.candidate.city == "Gurgaon"
    assert app_context.candidate.state == "Haryana"
    assert app_context.candidate.country == "India"
    assert app_context.candidate.years_of_experience == 3.6
    assert app_context.candidate.notice_period_days == 30
    assert app_context.documents.resume_path == resume
    assert app_context.approved_by == "telegram-user-1"
