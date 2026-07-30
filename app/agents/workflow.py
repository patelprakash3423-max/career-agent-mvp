"""Executable LangGraph composition of the repository's existing MVP services."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
import uuid

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.state import AgentState
from app.api.schemas import RunRequest
from app.api.service import ApiService
from app.database.models import JobRecord
from app.resume.pdf_renderer import TextPdfRenderer
from app.resume.profile import ResumeProfile
from app.resume.service import ResumeIntelligenceService
from app.services.job_matching import DeterministicJobMatcher, build_search_queries
from application_engine.services.ApplicationWorkflow import ApplicationWorkflow
from config.settings import Settings
from notification.base_provider import ApprovalDecision, JobPayload
from notification.notification_service import NotificationService
from utils.logger import get_logger

_logger = get_logger(__name__)


class CareerAgentWorkflow:
    """Build the graph from real discovery, resume, approval, and apply services."""

    def __init__(
        self,
        *,
        api_service: ApiService,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        resume_profile: ResumeProfile | None = None,
        resume_service: ResumeIntelligenceService | None = None,
        job_matcher: DeterministicJobMatcher | None = None,
        notification_service: NotificationService | None = None,
        application_workflow: ApplicationWorkflow | None = None,
        pdf_renderer: TextPdfRenderer | None = None,
    ) -> None:
        self.api_service = api_service
        self.session_factory = session_factory
        self.settings = settings
        self.resume_profile = resume_profile
        self.resume_service = resume_service
        self.job_matcher = job_matcher or DeterministicJobMatcher(settings)
        self.notifications = notification_service
        self.application_workflow = application_workflow
        self.pdf_renderer = pdf_renderer or TextPdfRenderer()
        graph = StateGraph(AgentState)
        graph.add_node("discover", self.discover)
        graph.add_node("filter", self.filter_jobs)
        graph.add_node("match", self.analyze_matches)
        graph.add_node("approval", self.request_approval)
        graph.add_node("documents", self.prepare_documents)
        graph.add_node("application", self.apply)
        graph.add_node("complete", self.complete)
        graph.add_edge(START, "discover")
        graph.add_edge("discover", "filter")
        graph.add_edge("filter", "match")
        graph.add_edge("match", "approval")
        graph.add_edge("approval", "documents")
        graph.add_edge("documents", "application")
        graph.add_edge("application", "complete")
        graph.add_edge("complete", END)
        self.graph = graph.compile()

    async def run(self) -> AgentState:
        run_id = str(uuid.uuid4())
        config = {
            "providers": self.settings.scheduler_providers,
            "query": self.settings.scheduler_query,
            "location": self.settings.scheduler_location,
            "max_jobs": self.settings.scheduler_max_jobs,
            "candidate_profile": (
                dict(self.resume_profile.candidate_data)
                if self.resume_profile is not None else {}
            ),
        }
        result = await self.graph.ainvoke({
            "run_id": run_id,
            "schedule_config": config,
            "run_started_at": datetime.now(UTC).isoformat(),
        })
        return cast(AgentState, result)

    async def discover(self, state: AgentState) -> dict[str, Any]:
        cfg = state["schedule_config"]
        queries = self._discovery_queries(cfg.get("query"))
        merged: dict[tuple[str, str], Any] = {}
        discovery_errors: dict[str, str] = {}
        total_results = 0
        for query in queries:
            remote_query = query.casefold() == "remote"
            request = RunRequest(
                providers=cfg["providers"],
                query=query,
                location=None if remote_query else cfg.get("location"),
                remote_only=remote_query,
                max_jobs=cfg["max_jobs"],
            )
            result, query_jobs = await self.api_service.run_with_jobs(request)
            total_results += len(query_jobs)
            for provider, error in result.errors.items():
                discovery_errors[f"{query}:{provider}"] = error
            for job in query_jobs:
                merged[(job.provider, job.provider_job_id)] = job

        jobs = list(merged.values())
        normalized = [job.model_dump(mode="json") for job in jobs]
        _logger.info(
            "jobs_discovered",
            count=len(normalized),
            queries=queries,
            providers=cfg["providers"],
            duplicates_removed=total_results - len(normalized),
        )
        async with self.session_factory() as session:
            for job in jobs:
                existing = await session.scalar(
                    select(JobRecord).where(
                        JobRecord.provider == job.provider,
                        JobRecord.provider_job_id == job.provider_job_id,
                    )
                )
                values = {
                    "title": job.title,
                    "company": job.company,
                    "location": job.location,
                    "description": job.description,
                    "apply_url": job.apply_url,
                    "source_url": job.source_url,
                    "status": job.status.value,
                    "raw_data": job.model_dump(mode="json"),
                }
                if existing is None:
                    session.add(JobRecord(
                        id=job.id,
                        provider=job.provider,
                        provider_job_id=job.provider_job_id,
                        **values,
                    ))
                else:
                    for field, value in values.items():
                        setattr(existing, field, value)
            await session.commit()
        return {
            "current_node": "discover",
            "raw_jobs": normalized,
            "normalized_jobs": normalized,
            "providers_queried": cfg["providers"],
            "discovery_errors": discovery_errors,
        }

    def _discovery_queries(self, fallback_query: str | None) -> list[str]:
        return build_search_queries(
            self.resume_profile,
            self.settings.job_search_terms,
            fallback_query,
        )

    async def filter_jobs(self, state: AgentState) -> dict[str, Any]:
        if self.resume_profile is None:
            reason = "The cached resume profile is unavailable."
            return {
                "current_node": "filter",
                "filtered_jobs": [],
                "filter_reasons": {"prerequisites": reason},
                "filter_stats": {"discovered": len(state.get("normalized_jobs", []))},
            }
        filtered, reasons, stats = self.job_matcher.filter_jobs(
            state.get("normalized_jobs", []),
            self.resume_profile,
        )
        return {
            "current_node": "filter",
            "filtered_jobs": filtered,
            "filter_reasons": reasons,
            "filter_stats": stats,
        }

    async def analyze_matches(self, state: AgentState) -> dict[str, Any]:
        candidates = state.get("filtered_jobs", [])[
            :self.settings.job_match_max_ai_jobs
        ]
        if self.resume_profile is None:
            return {"current_node": "match", "matched_jobs": [], "match_scores": {}}

        matched: list[dict[str, Any]] = []
        scores: dict[str, Any] = {}
        for job in candidates:
            job_id = str(job["id"])
            deterministic = job.get("deterministic_match", {})
            final_score = float(deterministic.get("score") or 0.0)
            score_data: dict[str, Any] = {
                "deterministic_score": final_score,
                "matched_skills": deterministic.get("matched_skills", []),
                "required_skills": deterministic.get("required_skills", []),
                "role_score": deterministic.get("role_score", 0.0),
                "skill_score": deterministic.get("skill_score", 0.0),
                "experience_score": deterministic.get("experience_score", 0.0),
                "location_score": deterministic.get("location_score", 0.0),
            }
            score_data["overall_score"] = final_score
            scores[job_id] = score_data
            matched.append({**job, "match_score": final_score})

        matched.sort(key=lambda job: float(job.get("match_score") or 0.0), reverse=True)
        _logger.info(
            "deterministic_match_stage_complete",
            filtered_jobs=len(state.get("filtered_jobs", [])),
            evaluated=len(candidates),
            matched_jobs=len(matched),
            ai_calls=0,
        )
        return {
            "current_node": "match",
            "matched_jobs": matched,
            "match_scores": scores,
        }

    async def prepare_documents(self, state: AgentState) -> dict[str, Any]:
        approved = state.get("approved_jobs", [])
        if not approved or self.resume_profile is None or self.resume_service is None:
            return {
                "current_node": "documents",
                "optimized_resumes": {},
                "cover_letters": {},
            }

        resumes: dict[str, Any] = {}
        letters: dict[str, Any] = {}
        errors = dict(state.get("optimization_errors", {}))
        output_dir = Path(self.settings.local_storage_path) / "generated"
        output_dir.mkdir(parents=True, exist_ok=True)
        for job in approved:
            job_id = str(job["id"])
            description = str(job.get("description") or job.get("title") or "")
            if self.settings.feature_resume_tailoring:
                try:
                    optimized = await self.resume_service.optimize_resume(
                        self.resume_profile.parsed_resume,
                        description,
                    )
                    path = output_dir / f"{job_id}-resume.pdf"
                    self.pdf_renderer.render(optimized.optimized_text, path)
                    resumes[job_id] = {"path": str(path)}
                except Exception as exc:
                    errors[f"{job_id}:optimization"] = str(exc)
            if (
                self.settings.feature_cover_letter_generation
                and self._cover_letter_beneficial(description)
            ):
                try:
                    letter = await self.resume_service.generate_cover_letter(
                        self.resume_profile.parsed_resume,
                        description,
                        company_name=str(job.get("company") or ""),
                    )
                    path = output_dir / f"{job_id}-cover-letter.txt"
                    path.write_text(letter.content, encoding="utf-8")
                    letters[job_id] = {"path": str(path)}
                except Exception as exc:
                    errors[f"{job_id}:cover_letter"] = str(exc)
        _logger.info(
            "approved_documents_complete",
            approved=len(approved),
            resumes=len(resumes),
            cover_letters=len(letters),
            ai_usage=self.resume_service.ai_metrics(),
        )
        return {
            "current_node": "documents",
            "optimized_resumes": resumes,
            "cover_letters": letters,
            "optimization_errors": errors,
        }

    async def request_approval(self, state: AgentState) -> dict[str, Any]:
        if self.notifications is None or not self.settings.telegram_chat_id:
            return {
                "current_node": "approval",
                "pending_approval": state.get("matched_jobs", []),
                "approved_jobs": [],
                "approval_decision": "pending",
                "approval_notes": "Telegram is not configured.",
            }
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        for job in state.get("matched_jobs", []):
            result = await self.notifications.request_approval(
                run_id=state["run_id"],
                recipient_id=self.settings.telegram_chat_id,
                timeout_seconds=self.settings.telegram_approval_timeout_seconds,
                job=JobPayload(
                    job_id=str(job["id"]),
                    title=str(job["title"]),
                    company=str(job["company"]),
                    location=job.get("location"),
                    provider=job.get("provider"),
                    apply_url=job.get("apply_url"),
                    source_url=job.get("source_url"),
                    match_score=job.get("match_score"),
                    resume_updated=str(job["id"]) in state.get("optimized_resumes", {}),
                    cover_letter_ready=str(job["id"]) in state.get("cover_letters", {}),
                ),
            )
            target = approved if result.decision == ApprovalDecision.APPROVED else rejected
            target.append({
                **job,
                "approval_request_id": result.request_id,
                "approved_at": result.decided_at,
                "approved_by": result.decided_by,
            })
        _logger.info(
            "approval_stage_complete",
            requested=len(state.get("matched_jobs", [])),
            approved=len(approved),
            rejected=len(rejected),
        )
        return {
            "current_node": "approval",
            "approved_jobs": approved,
            "rejected_jobs": rejected,
            "approval_decision": "approved" if approved else "rejected",
        }

    async def apply(self, state: AgentState) -> dict[str, Any]:
        if self.application_workflow is None or not state.get("approved_jobs"):
            _logger.info("application_stage_complete", approved=0, applied=0)
            return {"current_node": "application", "applications_submitted": 0}
        output = await self.application_workflow(state)
        if self.notifications is not None and self.settings.telegram_chat_id:
            jobs = {
                str(job["id"]): job for job in state.get("approved_jobs", [])
            }
            for result in output.get("application_results", []):
                job = jobs.get(str(result.get("job_id")))
                if job is None:
                    continue
                payload = JobPayload(
                    job_id=str(job["id"]),
                    title=str(job["title"]),
                    company=str(job["company"]),
                    location=job.get("location"),
                    provider=job.get("provider"),
                    apply_url=job.get("apply_url"),
                )
                notifier = (
                    self.notifications.notify_application_successful
                    if result.get("status") == "success"
                    else self.notifications.notify_application_failed
                )
                await notifier(
                    payload,
                    recipient_id=self.settings.telegram_chat_id,
                    run_id=state["run_id"],
                )
        _logger.info(
            "application_stage_complete",
            approved=len(state.get("approved_jobs", [])),
            applied=output.get("applications_submitted", 0),
            errors=len(output.get("application_errors", {})),
        )
        return output

    async def complete(self, state: AgentState) -> dict[str, Any]:
        errors = {
            **state.get("discovery_errors", {}),
            **state.get("optimization_errors", {}),
            **state.get("application_errors", {}),
        }
        status = "partial" if errors else "success"
        return {
            "current_node": "complete",
            "final_status": status,
            "run_finished_at": datetime.now(UTC).isoformat(),
            "run_summary": {
                "run_id": state["run_id"],
                "jobs_discovered": len(state.get("normalized_jobs", [])),
                "jobs_filtered": len(state.get("filtered_jobs", [])),
                "jobs_matched": len(state.get("matched_jobs", [])),
                "jobs_approved": len(state.get("approved_jobs", [])),
                "applications_submitted": state.get("applications_submitted", 0),
                "filter_stats": state.get("filter_stats", {}),
                "ai_usage": (
                    self.resume_service.ai_metrics()
                    if self.resume_service is not None
                    else {}
                ),
                "errors": errors,
            },
        }

    @staticmethod
    def _cover_letter_beneficial(description: str) -> bool:
        lowered = description.casefold()
        return "cover letter" in lowered and not any(
            phrase in lowered
            for phrase in ("no cover letter", "cover letter not required")
        )
