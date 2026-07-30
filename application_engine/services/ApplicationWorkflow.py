"""LangGraph-facing workflow adapter for approved jobs only."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
import re
from typing import Any

from app.agents.state import AgentState
from application_engine.base.ApplicationContext import (
    ApplicationContext,
    ApplicationDocuments,
    CandidateProfile,
    JobApplicationInfo,
)
from application_engine.base.ApplicationResult import ApplicationStatus
from application_engine.services.ApplicationService import ApplicationService

ContextBuilder = Callable[[dict[str, Any], AgentState], ApplicationContext]


class ApplicationWorkflow:
    """Callable LangGraph node that processes only ``state['approved_jobs']``."""

    def __init__(
        self,
        service: ApplicationService,
        *,
        context_builder: ContextBuilder | None = None,
    ) -> None:
        self.service = service
        self.context_builder = context_builder or self._build_context

    async def __call__(self, state: AgentState) -> dict[str, Any]:
        return await self.run(state)

    async def run(self, state: AgentState) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        submitted = 0
        for job in state.get("approved_jobs", []):
            job_id = str(job.get("job_id") or job.get("id") or "")
            try:
                context = self.context_builder(job, state)
                result = await self.service.apply(context)
                results.append(result.model_dump(mode="json"))
                if result.status == ApplicationStatus.SUCCESS:
                    submitted += 1
                elif result.error:
                    errors[job_id] = result.error
            except Exception as exc:
                errors[job_id] = str(exc)
        return {
            "current_node": "application",
            "application_results": results,
            "application_errors": errors,
            "applications_submitted": submitted,
        }

    @staticmethod
    def _build_context(job: dict[str, Any], state: AgentState) -> ApplicationContext:
        schedule = state.get("schedule_config", {})
        candidate_data = schedule.get("candidate_profile") or state.get("candidate_profile")
        if not isinstance(candidate_data, dict):
            raise ValueError("schedule_config.candidate_profile is required")

        job_id = str(job.get("job_id") or job.get("id") or "")
        if not job_id:
            raise ValueError("Approved job has no job_id")
        optimized = state.get("optimized_resumes", {}).get(job_id, {})
        cover = state.get("cover_letters", {}).get(job_id, {})
        approval = state.get("approval_metadata", {})
        approval_request_id = (
            job.get("approval_request_id")
            or approval.get("request_id")
            or approval.get("approval_request_id")
        )
        approved_at = (
            job.get("approved_at")
            or approval.get("approved_at")
            or approval.get("decided_at")
        )
        approved_by = (
            job.get("approved_by")
            or approval.get("approved_by")
            or approval.get("decided_by")
        )

        return ApplicationContext(
            candidate=CandidateProfile.model_validate(
                ApplicationWorkflow._normalise_candidate(candidate_data)
            ),
            documents=ApplicationDocuments(
                resume_path=ApplicationWorkflow._document_path(
                    optimized, ("path", "file_path", "resume_path")
                ),
                cover_letter_path=ApplicationWorkflow._document_path(
                    cover, ("path", "file_path", "cover_letter_path")
                ),
                portfolio_path=candidate_data.get("portfolio_path"),
                additional_files=candidate_data.get("additional_files", []),
            ),
            job=JobApplicationInfo(
                job_id=job_id,
                provider=str(job.get("provider") or job.get("ats_provider") or ""),
                apply_url=str(job.get("apply_url") or job.get("url") or ""),
                company=str(job.get("company") or job.get("company_name") or ""),
                title=str(job.get("title") or ""),
                location=job.get("location"),
                run_id=state.get("run_id"),
            ),
            approved=True,
            approval_request_id=str(approval_request_id) if approval_request_id else None,
            approved_by=str(approved_by) if approved_by else None,
            approved_at=ApplicationWorkflow._parse_datetime(approved_at),
            extra={"user_id": schedule.get("user_id")},
        )

    @staticmethod
    def _normalise_candidate(data: dict[str, Any]) -> dict[str, Any]:
        candidate = dict(data)
        full_name = str(candidate.get("name") or "").strip()
        name_parts = full_name.split()
        candidate.setdefault("first_name", name_parts[0] if name_parts else "")
        candidate.setdefault("last_name", " ".join(name_parts[1:]) if len(name_parts) > 1 else "")

        location = str(candidate.get("location") or "").strip()
        location_parts = [part.strip() for part in location.split(",") if part.strip()]
        if location_parts:
            candidate.setdefault("city", location_parts[0])
        if len(location_parts) > 1:
            candidate.setdefault("state", location_parts[1])
        if len(location_parts) > 2:
            candidate.setdefault("country", location_parts[-1])

        candidate.setdefault("years_of_experience", candidate.get("experience"))
        candidate.setdefault("linkedin_url", candidate.get("linkedin") or None)
        candidate.setdefault("github_url", candidate.get("github") or None)
        candidate.setdefault("portfolio_url", candidate.get("portfolio") or None)
        candidate.setdefault(
            "open_to_relocation",
            bool(candidate.get("willing_to_relocate", False)),
        )
        candidate.setdefault("requires_sponsorship", bool(candidate.get("visa_required", False)))

        notice = str(candidate.get("notice_period") or "")
        if match := re.search(r"\d+", notice):
            candidate.setdefault("notice_period_days", int(match.group()))
        return candidate

    @staticmethod
    def _document_path(data: Any, keys: tuple[str, ...]) -> Path | None:
        if isinstance(data, (str, Path)):
            return Path(data)
        if isinstance(data, dict):
            for key in keys:
                if data.get(key):
                    return Path(data[key])
        return None

    @staticmethod
    def _parse_datetime(value: Any) -> datetime | None:
        if isinstance(value, datetime):
            return value
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        return None
