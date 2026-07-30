"""
app/resume/service.py
======================
ResumeIntelligenceService — the single public facade for all resume analysis.

Orchestrates:
  ResumeParser → ParsedResume
  SkillExtractor → ExtractedSkills
  ExperienceExtractor → ExperienceResult
  ProjectExtractor → ProjectResult
  ATSAnalyzer → ATSReport
  MatchScoreEngine → MatchScore
  KeywordExtractor → KeywordAnalysis
  ResumeOptimizer → OptimizedResume
  CoverLetterGenerator → CoverLetter

Callers only need this one class. Everything else is wired internally.

Usage
-----
    from app.resume.service import ResumeIntelligenceService
    from app.resume.models import ResumeData

    service = ResumeIntelligenceService(api_key="sk-...")

    # Parse only
    parsed = service.parse(ResumeData(filename="resume.pdf", content=pdf_bytes))

    # Full analysis against a job description
    result = await service.analyze(
        resume_data=ResumeData(filename="resume.pdf", content=pdf_bytes),
        job_description="We are looking for a Senior Python Engineer...",
        company_name="Acme Corp",
    )
    print(result.match_score.overall_score)
    print(result.cover_letter.content)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
from typing import Any

from app.resume.ai_client import AIRateLimitError, ResumeAIClient, RetryConfig
from app.resume.analyzers import ATSAnalyzer, KeywordExtractor, MatchScoreEngine
from app.resume.extractors import ExperienceExtractor, ProjectExtractor, SkillExtractor
from app.resume.generators import CoverLetterGenerator, ResumeOptimizer
from app.resume.models import (
    ATSReport,
    CoverLetter,
    ExperienceResult,
    ExtractedSkills,
    KeywordAnalysis,
    MatchScore,
    OptimizedResume,
    ParsedResume,
    ProjectResult,
    ResumeData,
)
from app.resume.parser import ResumeParser
from app.resume.prompt_registry import PromptRegistry
from utils.logger import get_logger

_logger = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Full analysis result
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ResumeAnalysisResult:
    """Complete result from a full resume analysis pipeline run."""
    parsed: ParsedResume
    skills: ExtractedSkills | None = None
    experience: ExperienceResult | None = None
    projects: ProjectResult | None = None
    ats_report: ATSReport | None = None
    match_score: MatchScore | None = None
    keyword_analysis: KeywordAnalysis | None = None
    optimized_resume: OptimizedResume | None = None
    cover_letter: CoverLetter | None = None
    errors: dict[str, str] = field(default_factory=dict)
    analyzed_at: datetime = field(default_factory=datetime.utcnow)

    @property
    def has_errors(self) -> bool:
        return bool(self.errors)

    def summary(self) -> dict[str, Any]:
        return {
            "word_count": self.parsed.word_count,
            "sections": list(self.parsed.sections),
            "skills_count": self.skills.total_skills_count if self.skills else 0,
            "experiences_count": len(self.experience.experiences) if self.experience else 0,
            "projects_count": self.projects.total_projects if self.projects else 0,
            "ats_score": self.ats_report.ats_score if self.ats_report else None,
            "match_score": self.match_score.overall_score if self.match_score else None,
            "keyword_match_rate": (
                round(self.keyword_analysis.keyword_match_rate * 100, 1)
                if self.keyword_analysis else None
            ),
            "errors": self.errors,
            "analyzed_at": self.analyzed_at.isoformat(),
        }


# ─────────────────────────────────────────────────────────────────────────────
# Service
# ─────────────────────────────────────────────────────────────────────────────

class ResumeIntelligenceService:
    """
    Facade that orchestrates all resume intelligence components.

    Parameters
    ----------
    api_key:
        Groq API key. If None, reads from GROQ_API_KEY.
    ai_client:
        Pre-built ResumeAIClient (useful for testing with a mock).
    prompt_registry:
        Custom PromptRegistry (useful for testing with overridden prompts).
    retry_config:
        Retry configuration for AI calls.
    timeout:
        HTTP timeout for Groq requests (seconds).
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        ai_client: ResumeAIClient | None = None,
        prompt_registry: PromptRegistry | None = None,
        retry_config: RetryConfig | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._ai = ai_client or ResumeAIClient(
            api_key=api_key,
            retry_config=retry_config,
            timeout=timeout,
        )
        self._registry = prompt_registry

        # Instantiate all components
        self._parser            = ResumeParser()
        self._skill_extractor   = SkillExtractor(self._ai, self._registry)
        self._exp_extractor     = ExperienceExtractor(self._ai, self._registry)
        self._proj_extractor    = ProjectExtractor(self._ai, self._registry)
        self._ats_analyzer      = ATSAnalyzer(self._ai, self._registry)
        self._match_engine      = MatchScoreEngine(self._ai, self._registry)
        self._kw_extractor      = KeywordExtractor(self._ai, self._registry)
        self._optimizer         = ResumeOptimizer(self._ai, self._registry)
        self._cover_letter_gen  = CoverLetterGenerator(self._ai, self._registry)
        self._base_extraction_cache: dict[
            str,
            tuple[ExtractedSkills, ExperienceResult, ProjectResult],
        ] = {}

    # ── Parser (sync, no AI) ──────────────────────────────────────────────────

    def parse(self, resume_data: ResumeData) -> ParsedResume:
        """
        Extract and clean text from a resume file.

        This is synchronous — no AI call needed.

        Parameters
        ----------
        resume_data:
            Raw file upload.

        Returns
        -------
        ParsedResume
        """
        return self._parser.parse(resume_data)

    def parse_text(self, text: str) -> ParsedResume:
        """Parse a plain-text resume string directly."""
        return self._parser.parse_text(text)

    # ── Individual async extractors ───────────────────────────────────────────

    async def extract_skills(self, parsed: ParsedResume) -> ExtractedSkills:
        """Run only the SkillExtractor."""
        return await self._skill_extractor.extract(parsed)

    async def extract_experience(self, parsed: ParsedResume) -> ExperienceResult:
        """Run only the ExperienceExtractor."""
        return await self._exp_extractor.extract(parsed)

    async def extract_projects(self, parsed: ParsedResume) -> ProjectResult:
        """Run only the ProjectExtractor."""
        return await self._proj_extractor.extract(parsed)

    async def analyze_ats(
        self,
        parsed: ParsedResume,
        job_description: str | None = None,
    ) -> ATSReport:
        """Run only the ATSAnalyzer."""
        return await self._ats_analyzer.analyze(parsed, job_description=job_description)

    async def calculate_match_score(
        self,
        parsed: ParsedResume,
        job_description: str,
    ) -> MatchScore:
        """Run only the MatchScoreEngine."""
        return await self._match_engine.score(parsed, job_description)

    async def extract_keywords(
        self,
        parsed: ParsedResume,
        job_description: str,
    ) -> KeywordAnalysis:
        """Run only the KeywordExtractor."""
        return await self._kw_extractor.analyze(parsed, job_description)

    async def optimize_resume(
        self,
        parsed: ParsedResume,
        job_description: str,
        *,
        keyword_analysis: KeywordAnalysis | None = None,
        ats_report: ATSReport | None = None,
    ) -> OptimizedResume:
        """Run only the ResumeOptimizer."""
        return await self._optimizer.optimize(
            parsed,
            job_description,
            keyword_analysis=keyword_analysis,
            ats_report=ats_report,
        )

    async def generate_cover_letter(
        self,
        parsed: ParsedResume,
        job_description: str,
        *,
        company_name: str | None = None,
        hiring_manager: str | None = None,
        tone: str = "professional",
        additional_instructions: str | None = None,
    ) -> CoverLetter:
        """Run only the CoverLetterGenerator."""
        return await self._cover_letter_gen.generate(
            parsed,
            job_description,
            company_name=company_name,
            hiring_manager=hiring_manager,
            tone=tone,
            additional_instructions=additional_instructions,
        )

    # ── Full pipeline ─────────────────────────────────────────────────────────

    async def analyze(
        self,
        resume_data: ResumeData,
        job_description: str,
        *,
        company_name: str | None = None,
        hiring_manager: str | None = None,
        tone: str = "professional",
        run_optimization: bool = True,
        run_cover_letter: bool = True,
        extraction_concurrency: int = 3,
    ) -> ResumeAnalysisResult:
        """
        Run the complete Resume Intelligence pipeline.

        Execution order:
        1. Parse (sync)
        2. Concurrent: SkillExtractor, ExperienceExtractor, ProjectExtractor,
                        ATSAnalyzer, MatchScoreEngine, KeywordExtractor
        3. Sequential (use outputs from step 2): ResumeOptimizer, CoverLetterGenerator

        Parameters
        ----------
        resume_data:
            Raw resume file.
        job_description:
            Full job description text.
        company_name:
            Company name for cover letter personalisation.
        hiring_manager:
            Hiring manager name.
        tone:
            Cover letter tone.
        run_optimization:
            Whether to run ResumeOptimizer (can be slow/expensive).
        run_cover_letter:
            Whether to generate a cover letter.
        extraction_concurrency:
            Number of concurrent AI extraction tasks.

        Returns
        -------
        ResumeAnalysisResult
        """
        result = ResumeAnalysisResult(parsed=self._parser.parse(resume_data))
        errors: dict[str, str] = {}
        rate_limited = False

        _logger.info(
            "resume_analysis_start",
            filename=resume_data.filename,
            word_count=result.parsed.word_count,
            has_jd=bool(job_description),
        )

        # ── Stage 2: concurrent extractions ──────────────────────────────────
        async def _run(name: str, coro: Any) -> Any:
            nonlocal rate_limited
            try:
                return await coro
            except Exception as exc:
                if isinstance(exc, AIRateLimitError):
                    rate_limited = True
                _logger.error(f"resume_analysis_{name}_failed", error=str(exc))
                errors[name] = str(exc)
                return None

        sem = asyncio.Semaphore(extraction_concurrency)

        async def _guarded(name: str, coro: Any) -> Any:
            async with sem:
                return await _run(name, coro)

        resume_fingerprint = hashlib.sha256(
            result.parsed.cleaned_text.encode("utf-8")
        ).hexdigest()
        cached = self._base_extraction_cache.get(resume_fingerprint)

        async def _value(value: Any) -> Any:
            return value

        if cached is not None:
            _logger.info("resume_base_extractions_cache_hit")
            base_tasks = [
                _value(cached[0]),
                _value(cached[1]),
                _value(cached[2]),
            ]
        else:
            base_tasks = [
                _guarded("skills", self._skill_extractor.extract(result.parsed)),
                _guarded(
                    "experience",
                    self._exp_extractor.extract(result.parsed),
                ),
                _guarded("projects", self._proj_extractor.extract(result.parsed)),
            ]

        tasks = [
            *base_tasks,
            _guarded(
                "ats",
                self._ats_analyzer.analyze(
                    result.parsed,
                    job_description=job_description,
                ),
            ),
            _guarded(
                "match",
                self._match_engine.score(result.parsed, job_description),
            ),
            _guarded(
                "keywords",
                self._kw_extractor.analyze(result.parsed, job_description),
            ),
        ]

        (
            result.skills,
            result.experience,
            result.projects,
            result.ats_report,
            result.match_score,
            result.keyword_analysis,
        ) = await asyncio.gather(*tasks)

        if (
            cached is None
            and result.skills is not None
            and result.experience is not None
            and result.projects is not None
        ):
            self._base_extraction_cache[resume_fingerprint] = (
                result.skills,
                result.experience,
                result.projects,
            )

        # ── Stage 3: sequential generation ───────────────────────────────────
        if run_optimization and not rate_limited:
            result.optimized_resume = await _run(
                "optimization",
                self._optimizer.optimize(
                    result.parsed,
                    job_description,
                    keyword_analysis=result.keyword_analysis,
                    ats_report=result.ats_report,
                ),
            )
        elif run_optimization:
            errors["optimization"] = "Skipped because Groq rate limit is active."

        if run_cover_letter and not rate_limited:
            result.cover_letter = await _run(
                "cover_letter",
                self._cover_letter_gen.generate(
                    result.parsed,
                    job_description,
                    company_name=company_name,
                    hiring_manager=hiring_manager,
                    tone=tone,
                ),
            )
        elif run_cover_letter:
            errors["cover_letter"] = "Skipped because Groq rate limit is active."

        result.errors = errors

        _logger.info(
            "resume_analysis_done",
            **result.summary(),
        )

        return result

    # ── Metrics ───────────────────────────────────────────────────────────────

    def ai_metrics(self) -> dict[str, Any]:
        """Return cumulative Groq usage metrics."""
        return self._ai.metrics_snapshot()

    def __repr__(self) -> str:
        return (
            f"ResumeIntelligenceService("
            f"calls={self._ai.total_calls}, "
            f"tokens={self._ai.total_tokens})"
        )
