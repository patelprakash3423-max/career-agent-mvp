"""
app/resume/extractors.py
=========================
Three extractors that analyse a parsed resume using the LLM:

- SkillExtractor      → ExtractedSkills
- ExperienceExtractor → ExperienceResult
- ProjectExtractor    → ProjectResult

All prompts are loaded from the YAML prompt registry — none hardcoded here.
All AI calls go through ResumeAIClient so tests can inject mocks.
"""

from __future__ import annotations

from typing import Any

from app.resume.ai_client import ResumeAIClient
from app.resume.models import (
    Certification,
    Education,
    Experience,
    ExperienceResult,
    ExtractedSkills,
    ParsedResume,
    Project,
    ProjectResult,
    Skill,
    SkillCategory,
    SkillLevel,
)
from app.resume.prompt_registry import PromptRegistry
from app.resume.prompt_registry import registry as _default_registry
from utils.logger import get_logger

_logger = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# SkillExtractor
# ─────────────────────────────────────────────────────────────────────────────

class SkillExtractor:
    """
    Extracts technical skills, soft skills, tools, frameworks,
    certifications, and programming languages from a parsed resume.

    Uses prompt key: ``extract_skills``

    Parameters
    ----------
    ai_client:
        ResumeAIClient instance. Pass a mock in tests.
    prompt_registry:
        PromptRegistry instance. Defaults to the module-level singleton.
    """

    def __init__(
        self,
        ai_client: ResumeAIClient,
        prompt_registry: PromptRegistry | None = None,
    ) -> None:
        self._ai = ai_client
        self._registry = prompt_registry or _default_registry

    async def extract(self, parsed: ParsedResume) -> ExtractedSkills:
        """
        Extract skills from a parsed resume.

        Parameters
        ----------
        parsed:
            Output of :class:`~app.resume.parser.ResumeParser`.

        Returns
        -------
        ExtractedSkills
        """
        resume_text = parsed.cleaned_text or parsed.raw_text
        prompt = self._registry.render("extract_skills", resume_text=resume_text)

        _logger.info("skill_extractor_start", words=parsed.word_count)

        raw_dict, metrics = await self._ai.complete_json(prompt)

        _logger.info(
            "skill_extractor_done",
            tokens=metrics.usage.total_tokens,
            latency_ms=round(metrics.latency_ms, 1),
        )

        return self._parse_response(raw_dict)

    # ── Response parsing ──────────────────────────────────────────────────────

    @staticmethod
    def _parse_response(data: dict[str, Any]) -> ExtractedSkills:
        """Convert raw LLM JSON into a typed ``ExtractedSkills``."""

        def _make_skill(raw: Any) -> Skill | None:
            if not isinstance(raw, dict):
                return None
            try:
                return Skill(
                    name=str(raw.get("name", "") or "").strip(),
                    category=SkillCategory(
                        (raw.get("category") or "other").lower()
                    ),
                    level=SkillLevel(
                        (raw.get("level") or "unknown").lower()
                    ),
                    years_of_experience=_safe_float(raw.get("years_of_experience")),
                    mentioned_count=max(1, int(raw.get("mentioned_count") or 1)),
                    context=raw.get("context"),
                )
            except Exception:
                return None

        def _safe_float(val: Any) -> float | None:
            try:
                return float(val) if val is not None else None
            except (TypeError, ValueError):
                return None

        def _make_cert(raw: Any) -> Certification | None:
            if not isinstance(raw, dict):
                return None
            try:
                return Certification(
                    name=str(raw.get("name", "") or "").strip(),
                    issuer=raw.get("issuer"),
                    date_obtained=raw.get("date_obtained"),
                    expiry_date=raw.get("expiry_date"),
                    credential_id=raw.get("credential_id"),
                )
            except Exception:
                return None

        technical   = [s for s in (_make_skill(r) for r in data.get("technical_skills", [])) if s and s.name]
        soft        = [s for s in (_make_skill(r) for r in data.get("soft_skills", [])) if s and s.name]
        tools       = [s for s in (_make_skill(r) for r in data.get("tools", [])) if s and s.name]
        frameworks  = [s for s in (_make_skill(r) for r in data.get("frameworks", [])) if s and s.name]
        languages   = [s for s in (_make_skill(r) for r in data.get("languages", [])) if s and s.name]
        certs       = [c for c in (_make_cert(r) for r in data.get("certifications", [])) if c and c.name]

        confidence = float(data.get("extraction_confidence") or 0.8)

        return ExtractedSkills(
            technical_skills=technical,
            soft_skills=soft,
            tools=tools,
            frameworks=frameworks,
            languages=languages,
            certifications=certs,
            extraction_confidence=min(1.0, max(0.0, confidence)),
            raw_response=data,
        )


# ─────────────────────────────────────────────────────────────────────────────
# ExperienceExtractor
# ─────────────────────────────────────────────────────────────────────────────

class ExperienceExtractor:
    """
    Extracts work history, education, and career summary from a parsed resume.

    Uses prompt key: ``extract_experience``
    """

    def __init__(
        self,
        ai_client: ResumeAIClient,
        prompt_registry: PromptRegistry | None = None,
    ) -> None:
        self._ai = ai_client
        self._registry = prompt_registry or _default_registry

    async def extract(self, parsed: ParsedResume) -> ExperienceResult:
        """Extract work history and education from a parsed resume."""
        resume_text = parsed.cleaned_text or parsed.raw_text
        prompt = self._registry.render("extract_experience", resume_text=resume_text)

        _logger.info("experience_extractor_start", words=parsed.word_count)

        raw_dict, metrics = await self._ai.complete_json(prompt)

        _logger.info(
            "experience_extractor_done",
            tokens=metrics.usage.total_tokens,
            latency_ms=round(metrics.latency_ms, 1),
        )

        return self._parse_response(raw_dict)

    @staticmethod
    def _parse_response(data: dict[str, Any]) -> ExperienceResult:
        """Convert raw LLM JSON into a typed ``ExperienceResult``."""

        def _make_experience(raw: Any) -> Experience | None:
            if not isinstance(raw, dict):
                return None
            try:
                return Experience(
                    company=str(raw.get("company") or "").strip(),
                    title=str(raw.get("title") or "").strip(),
                    location=raw.get("location"),
                    start_date=raw.get("start_date"),
                    end_date=raw.get("end_date"),
                    is_current=bool(raw.get("is_current", False)),
                    duration_months=_safe_int(raw.get("duration_months")),
                    description=str(raw.get("description") or ""),
                    achievements=_str_list(raw.get("achievements")),
                    skills_used=_str_list(raw.get("skills_used")),
                    employment_type=raw.get("employment_type"),
                )
            except Exception:
                return None

        def _make_education(raw: Any) -> Education | None:
            if not isinstance(raw, dict):
                return None
            try:
                return Education(
                    institution=str(raw.get("institution") or "").strip(),
                    degree=raw.get("degree"),
                    field_of_study=raw.get("field_of_study"),
                    start_date=raw.get("start_date"),
                    end_date=raw.get("end_date"),
                    gpa=_safe_float(raw.get("gpa")),
                    honors=_str_list(raw.get("honors")),
                    is_current=bool(raw.get("is_current", False)),
                )
            except Exception:
                return None

        def _safe_int(val: Any) -> int | None:
            try:
                return int(val) if val is not None else None
            except (TypeError, ValueError):
                return None

        def _safe_float(val: Any) -> float | None:
            try:
                return float(val) if val is not None else None
            except (TypeError, ValueError):
                return None

        def _str_list(val: Any) -> list[str]:
            if not isinstance(val, list):
                return []
            return [str(v).strip() for v in val if v]

        experiences = [
            e for e in (_make_experience(r) for r in data.get("experiences", []))
            if e and e.company and e.title
        ]
        education = [
            e for e in (_make_education(r) for r in data.get("education", []))
            if e and e.institution
        ]

        confidence = float(data.get("extraction_confidence") or 0.8)

        return ExperienceResult(
            experiences=experiences,
            education=education,
            total_years_experience=float(data.get("total_years_experience") or 0.0),
            most_recent_title=data.get("most_recent_title"),
            most_recent_company=data.get("most_recent_company"),
            career_summary=str(data.get("career_summary") or ""),
            industries=_str_list(data.get("industries")),
            extraction_confidence=min(1.0, max(0.0, confidence)),
            raw_response=data,
        )


# ─────────────────────────────────────────────────────────────────────────────
# ProjectExtractor
# ─────────────────────────────────────────────────────────────────────────────

class ProjectExtractor:
    """
    Extracts project entries (personal, academic, professional) from a resume.

    Uses prompt key: ``extract_projects``
    """

    def __init__(
        self,
        ai_client: ResumeAIClient,
        prompt_registry: PromptRegistry | None = None,
    ) -> None:
        self._ai = ai_client
        self._registry = prompt_registry or _default_registry

    async def extract(self, parsed: ParsedResume) -> ProjectResult:
        """Extract projects from a parsed resume."""
        resume_text = parsed.cleaned_text or parsed.raw_text
        prompt = self._registry.render("extract_projects", resume_text=resume_text)

        _logger.info("project_extractor_start", words=parsed.word_count)

        raw_dict, metrics = await self._ai.complete_json(prompt)

        _logger.info(
            "project_extractor_done",
            tokens=metrics.usage.total_tokens,
            latency_ms=round(metrics.latency_ms, 1),
        )

        return self._parse_response(raw_dict)

    @staticmethod
    def _parse_response(data: dict[str, Any]) -> ProjectResult:
        """Convert raw LLM JSON into a typed ``ProjectResult``."""

        def _make_project(raw: Any) -> Project | None:
            if not isinstance(raw, dict):
                return None
            try:
                return Project(
                    name=str(raw.get("name") or "").strip(),
                    description=str(raw.get("description") or ""),
                    technologies=[str(t).strip() for t in (raw.get("technologies") or []) if t],
                    url=raw.get("url"),
                    start_date=raw.get("start_date"),
                    end_date=raw.get("end_date"),
                    is_current=bool(raw.get("is_current", False)),
                    achievements=[str(a).strip() for a in (raw.get("achievements") or []) if a],
                    role=raw.get("role"),
                )
            except Exception:
                return None

        projects = [
            p for p in (_make_project(r) for r in data.get("projects", []))
            if p and p.name
        ]

        raw_freq = data.get("technology_frequency") or {}
        tech_freq: dict[str, int] = {}
        if isinstance(raw_freq, dict):
            for k, v in raw_freq.items():
                try:
                    tech_freq[str(k)] = int(v)
                except (TypeError, ValueError):
                    pass

        confidence = float(data.get("extraction_confidence") or 0.8)

        return ProjectResult(
            projects=projects,
            technology_frequency=tech_freq,
            extraction_confidence=min(1.0, max(0.0, confidence)),
            raw_response=data,
        )
