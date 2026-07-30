"""
app/resume/analyzers.py
========================
Three analysis components:

- ATSAnalyzer     → ATSReport
- MatchScoreEngine → MatchScore
- KeywordExtractor → KeywordAnalysis

All prompts loaded from YAML registry. All AI calls through ResumeAIClient.
"""

from __future__ import annotations

from typing import Any

from app.resume.ai_client import ResumeAIClient
from app.resume.models import (
    ATSIssue,
    ATSReport,
    ATSSeverity,
    KeywordAnalysis,
    MatchScore,
    ParsedResume,
    SkillGap,
)
from app.resume.prompt_registry import PromptRegistry
from app.resume.prompt_registry import registry as _default_registry
from utils.logger import get_logger

_logger = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# ATSAnalyzer
# ─────────────────────────────────────────────────────────────────────────────

class ATSAnalyzer:
    """
    Evaluates a resume for ATS (Applicant Tracking System) compatibility.

    Produces a scored report with categorised issues and actionable recommendations.
    Optionally cross-references a job description for keyword analysis.

    Uses prompt key: ``analyze_ats``
    """

    def __init__(
        self,
        ai_client: ResumeAIClient,
        prompt_registry: PromptRegistry | None = None,
    ) -> None:
        self._ai = ai_client
        self._registry = prompt_registry or _default_registry

    async def analyze(
        self,
        parsed: ParsedResume,
        *,
        job_description: str | None = None,
    ) -> ATSReport:
        """
        Analyze ATS compatibility.

        Parameters
        ----------
        parsed:
            Parsed resume output.
        job_description:
            Optional job description for keyword-match scoring.

        Returns
        -------
        ATSReport
        """
        resume_text = parsed.cleaned_text or parsed.raw_text
        prompt = self._registry.render(
            "analyze_ats",
            resume_text=resume_text,
            job_description=job_description or "",
        )

        _logger.info(
            "ats_analyzer_start",
            words=parsed.word_count,
            has_jd=bool(job_description),
        )

        raw_dict, metrics = await self._ai.complete_json(prompt)

        _logger.info(
            "ats_analyzer_done",
            tokens=metrics.usage.total_tokens,
            latency_ms=round(metrics.latency_ms, 1),
        )

        return self._parse_response(raw_dict)

    @staticmethod
    def _parse_response(data: dict[str, Any]) -> ATSReport:
        """Convert raw LLM JSON into a typed ``ATSReport``."""

        def _make_issue(raw: Any) -> ATSIssue | None:
            if not isinstance(raw, dict):
                return None
            try:
                sev_raw = str(raw.get("severity") or "medium").lower()
                try:
                    severity = ATSSeverity(sev_raw)
                except ValueError:
                    severity = ATSSeverity.MEDIUM
                return ATSIssue(
                    severity=severity,
                    category=str(raw.get("category") or "general"),
                    description=str(raw.get("description") or ""),
                    recommendation=str(raw.get("recommendation") or ""),
                    section=raw.get("section"),
                )
            except Exception:
                return None

        issues = [
            i for i in (_make_issue(r) for r in data.get("issues", []))
            if i
        ]
        passed = [str(p) for p in data.get("passed_checks", []) if p]

        def _score(key: str) -> float:
            try:
                return min(100.0, max(0.0, float(data.get(key) or 0.0)))
            except (TypeError, ValueError):
                return 0.0

        return ATSReport(
            ats_score=_score("ats_score"),
            format_score=_score("format_score"),
            keyword_score=_score("keyword_score"),
            structure_score=_score("structure_score"),
            issues=issues,
            passed_checks=passed,
            summary=str(data.get("summary") or ""),
            raw_response=data,
        )


# ─────────────────────────────────────────────────────────────────────────────
# MatchScoreEngine
# ─────────────────────────────────────────────────────────────────────────────

class MatchScoreEngine:
    """
    Scores how well a resume matches a job description across four dimensions:
    skills, experience, education, and keywords.

    Uses prompt key: ``calculate_match_score``
    """

    def __init__(
        self,
        ai_client: ResumeAIClient,
        prompt_registry: PromptRegistry | None = None,
    ) -> None:
        self._ai = ai_client
        self._registry = prompt_registry or _default_registry

    async def score(
        self,
        parsed: ParsedResume,
        job_description: str,
    ) -> MatchScore:
        """
        Calculate the match score between resume and job description.

        Parameters
        ----------
        parsed:
            Parsed resume.
        job_description:
            Full job description text.

        Returns
        -------
        MatchScore
        """
        if not job_description or not job_description.strip():
            raise ValueError("job_description must be a non-empty string")

        resume_text = parsed.cleaned_text or parsed.raw_text
        prompt = self._registry.render(
            "calculate_match_score",
            resume_text=resume_text,
            job_description=job_description,
        )

        _logger.info(
            "match_score_start",
            resume_words=parsed.word_count,
            jd_words=len(job_description.split()),
        )

        raw_dict, metrics = await self._ai.complete_json(prompt)

        _logger.info(
            "match_score_done",
            tokens=metrics.usage.total_tokens,
            latency_ms=round(metrics.latency_ms, 1),
        )

        return self._parse_response(raw_dict)

    @staticmethod
    def _parse_response(data: dict[str, Any]) -> MatchScore:
        """Convert raw LLM JSON into a typed ``MatchScore``."""

        def _score(key: str) -> float:
            try:
                return min(100.0, max(0.0, float(data.get(key) or 0.0)))
            except (TypeError, ValueError):
                return 0.0

        def _str_list(key: str) -> list[str]:
            return [str(v).strip() for v in (data.get(key) or []) if v]

        def _make_gap(raw: Any) -> SkillGap | None:
            if not isinstance(raw, dict):
                return None
            try:
                return SkillGap(
                    skill=str(raw.get("skill") or "").strip(),
                    importance=str(raw.get("importance") or "medium").lower(),
                    in_resume=bool(raw.get("in_resume", False)),
                    suggestion=str(raw.get("suggestion") or ""),
                )
            except Exception:
                return None

        skill_gaps = [
            g for g in (_make_gap(r) for r in data.get("skill_gaps", []))
            if g and g.skill
        ]

        return MatchScore(
            overall_score=_score("overall_score"),
            skills_score=_score("skills_score"),
            experience_score=_score("experience_score"),
            education_score=_score("education_score"),
            keyword_score=_score("keyword_score"),
            matched_skills=_str_list("matched_skills"),
            missing_skills=_str_list("missing_skills"),
            skill_gaps=skill_gaps,
            strengths=_str_list("strengths"),
            weaknesses=_str_list("weaknesses"),
            recommendation=str(data.get("recommendation") or ""),
            raw_response=data,
        )


# ─────────────────────────────────────────────────────────────────────────────
# KeywordExtractor
# ─────────────────────────────────────────────────────────────────────────────

class KeywordExtractor:
    """
    Compares keywords in a resume against a job description and identifies
    what's present, what's missing, and which missing keywords are high-priority.

    Uses prompt key: ``extract_keywords``
    """

    def __init__(
        self,
        ai_client: ResumeAIClient,
        prompt_registry: PromptRegistry | None = None,
    ) -> None:
        self._ai = ai_client
        self._registry = prompt_registry or _default_registry

    async def analyze(
        self,
        parsed: ParsedResume,
        job_description: str,
    ) -> KeywordAnalysis:
        """
        Analyze keyword overlap between resume and job description.

        Parameters
        ----------
        parsed:
            Parsed resume.
        job_description:
            Full job description text.

        Returns
        -------
        KeywordAnalysis
        """
        if not job_description or not job_description.strip():
            raise ValueError("job_description must be a non-empty string")

        resume_text = parsed.cleaned_text or parsed.raw_text
        prompt = self._registry.render(
            "extract_keywords",
            resume_text=resume_text,
            job_description=job_description,
        )

        _logger.info("keyword_extractor_start", resume_words=parsed.word_count)

        raw_dict, metrics = await self._ai.complete_json(prompt)

        _logger.info(
            "keyword_extractor_done",
            tokens=metrics.usage.total_tokens,
            latency_ms=round(metrics.latency_ms, 1),
        )

        return self._parse_response(raw_dict)

    @staticmethod
    def _parse_response(data: dict[str, Any]) -> KeywordAnalysis:
        """Convert raw LLM JSON into a typed ``KeywordAnalysis``."""

        def _str_list(key: str) -> list[str]:
            return [str(v).strip() for v in (data.get(key) or []) if v]

        raw_density = data.get("keyword_density") or {}
        density: dict[str, float] = {}
        if isinstance(raw_density, dict):
            for k, v in raw_density.items():
                try:
                    density[str(k)] = float(v)
                except (TypeError, ValueError):
                    pass

        try:
            match_rate = min(1.0, max(0.0, float(data.get("keyword_match_rate") or 0.0)))
        except (TypeError, ValueError):
            match_rate = 0.0

        return KeywordAnalysis(
            resume_keywords=_str_list("resume_keywords"),
            job_keywords=_str_list("job_keywords"),
            matching_keywords=_str_list("matching_keywords"),
            missing_keywords=_str_list("missing_keywords"),
            high_priority_missing=_str_list("high_priority_missing"),
            keyword_density=density,
            keyword_match_rate=match_rate,
            raw_response=data,
        )
