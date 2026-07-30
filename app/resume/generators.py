"""
app/resume/generators.py
=========================
Two generation components:

- ResumeOptimizer        → OptimizedResume
- CoverLetterGenerator   → CoverLetter

Both consume full analysis context (keyword gaps, ATS issues) to produce
targeted, high-quality output. All prompts loaded from YAML registry.
"""

from __future__ import annotations

from typing import Any

from app.resume.ai_client import ResumeAIClient
from app.resume.models import (
    ATSReport,
    CoverLetter,
    KeywordAnalysis,
    OptimizedResume,
    ParsedResume,
    ResumeChange,
)
from app.resume.prompt_registry import PromptRegistry
from app.resume.prompt_registry import registry as _default_registry
from utils.logger import get_logger

_logger = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# ResumeOptimizer
# ─────────────────────────────────────────────────────────────────────────────

class ResumeOptimizer:
    """
    Rewrites and optimises a resume for a specific job description.

    Integrates keyword analysis and ATS issues to maximise ATS score
    while preserving truthfulness.

    Uses prompt key: ``optimize_resume``
    """

    def __init__(
        self,
        ai_client: ResumeAIClient,
        prompt_registry: PromptRegistry | None = None,
    ) -> None:
        self._ai = ai_client
        self._registry = prompt_registry or _default_registry

    async def optimize(
        self,
        parsed: ParsedResume,
        job_description: str,
        *,
        keyword_analysis: KeywordAnalysis | None = None,
        ats_report: ATSReport | None = None,
    ) -> OptimizedResume:
        """
        Optimise a resume for a target job description.

        Parameters
        ----------
        parsed:
            Parsed resume.
        job_description:
            Full job description text.
        keyword_analysis:
            Optional pre-computed keyword analysis (avoids redundant LLM call).
        ats_report:
            Optional pre-computed ATS report.

        Returns
        -------
        OptimizedResume
        """
        if not job_description or not job_description.strip():
            raise ValueError("job_description must be a non-empty string")

        resume_text = parsed.cleaned_text or parsed.raw_text

        # Build context strings for the prompt
        missing_keywords: list[str] = []
        if keyword_analysis:
            missing_keywords = keyword_analysis.high_priority_missing or keyword_analysis.missing_keywords

        ats_issues: list[str] = []
        if ats_report:
            for issue in ats_report.issues:
                ats_issues.append(f"[{issue.severity.value.upper()}] {issue.description}")

        prompt = self._registry.render(
            "optimize_resume",
            resume_text=resume_text,
            job_description=job_description,
            missing_keywords=missing_keywords,
            ats_issues=ats_issues,
        )

        _logger.info(
            "resume_optimizer_start",
            words=parsed.word_count,
            missing_keywords=len(missing_keywords),
            ats_issues=len(ats_issues),
        )

        raw_dict, metrics = await self._ai.complete_json(prompt)

        _logger.info(
            "resume_optimizer_done",
            tokens=metrics.usage.total_tokens,
            latency_ms=round(metrics.latency_ms, 1),
        )

        return self._parse_response(raw_dict)

    @staticmethod
    def _parse_response(data: dict[str, Any]) -> OptimizedResume:
        """Convert raw LLM JSON into a typed ``OptimizedResume``."""

        def _make_change(raw: Any) -> ResumeChange | None:
            if not isinstance(raw, dict):
                return None
            optimized = str(raw.get("optimized") or "").strip()
            if not optimized:
                return None
            try:
                return ResumeChange(
                    section=str(raw.get("section") or "general"),
                    original=str(raw.get("original") or ""),
                    optimized=optimized,
                    reason=str(raw.get("reason") or ""),
                    impact=str(raw.get("impact") or "medium").lower(),
                )
            except Exception:
                return None

        changes = [
            c for c in (_make_change(r) for r in data.get("changes", []))
            if c
        ]

        keywords_added = [str(k).strip() for k in (data.get("keywords_added") or []) if k]
        sections_improved = [str(s).strip() for s in (data.get("sections_improved") or []) if s]

        try:
            improvement = min(100.0, max(0.0, float(data.get("estimated_ats_improvement") or 0.0)))
        except (TypeError, ValueError):
            improvement = 0.0

        optimized_text = str(data.get("optimized_text") or "").strip()
        if not optimized_text:
            _logger.warning("resume_optimizer_empty_text")

        return OptimizedResume(
            optimized_text=optimized_text,
            changes=changes,
            keywords_added=keywords_added,
            sections_improved=sections_improved,
            estimated_ats_improvement=improvement,
            optimization_summary=str(data.get("optimization_summary") or ""),
            raw_response=data,
        )


# ─────────────────────────────────────────────────────────────────────────────
# CoverLetterGenerator
# ─────────────────────────────────────────────────────────────────────────────

class CoverLetterGenerator:
    """
    Generates a personalised, tailored cover letter for a specific job.

    Uses prompt key: ``generate_cover_letter``
    """

    def __init__(
        self,
        ai_client: ResumeAIClient,
        prompt_registry: PromptRegistry | None = None,
    ) -> None:
        self._ai = ai_client
        self._registry = prompt_registry or _default_registry

    async def generate(
        self,
        parsed: ParsedResume,
        job_description: str,
        *,
        company_name: str | None = None,
        hiring_manager: str | None = None,
        tone: str = "professional",
        additional_instructions: str | None = None,
    ) -> CoverLetter:
        """
        Generate a personalised cover letter.

        Parameters
        ----------
        parsed:
            Parsed resume.
        job_description:
            Full job description text.
        company_name:
            Company name for personalisation.
        hiring_manager:
            Hiring manager name (e.g. "Sarah Johnson").
        tone:
            Desired tone: "professional" | "enthusiastic" | "formal".
        additional_instructions:
            Any extra instructions for the LLM (e.g. "keep it under 300 words").

        Returns
        -------
        CoverLetter
        """
        if not job_description or not job_description.strip():
            raise ValueError("job_description must be a non-empty string")

        _valid_tones = {"professional", "enthusiastic", "formal"}
        if tone not in _valid_tones:
            _logger.warning("cover_letter_invalid_tone", tone=tone)
            tone = "professional"

        resume_text = parsed.cleaned_text or parsed.raw_text
        prompt = self._registry.render(
            "generate_cover_letter",
            resume_text=resume_text,
            job_description=job_description,
            company_name=company_name or "",
            hiring_manager=hiring_manager or "",
            tone=tone,
            additional_instructions=additional_instructions or "",
        )

        _logger.info(
            "cover_letter_start",
            words=parsed.word_count,
            company=company_name,
            tone=tone,
        )

        raw_dict, metrics = await self._ai.complete_json(prompt)

        _logger.info(
            "cover_letter_done",
            tokens=metrics.usage.total_tokens,
            latency_ms=round(metrics.latency_ms, 1),
        )

        return self._parse_response(raw_dict)

    @staticmethod
    def _parse_response(data: dict[str, Any]) -> CoverLetter:
        """Convert raw LLM JSON into a typed ``CoverLetter``."""
        content = str(data.get("content") or "").strip()
        if not content:
            _logger.warning("cover_letter_empty_content")

        tone_raw = str(data.get("tone") or "professional").lower()
        valid_tones = {"professional", "enthusiastic", "formal"}
        tone = tone_raw if tone_raw in valid_tones else "professional"

        key_points = [str(p).strip() for p in (data.get("key_points_addressed") or []) if p]
        personal = [str(p).strip() for p in (data.get("personalization_elements") or []) if p]

        return CoverLetter(
            content=content,
            subject_line=str(data.get("subject_line") or ""),
            tone=tone,
            key_points_addressed=key_points,
            personalization_elements=personal,
            raw_response=data,
        )
