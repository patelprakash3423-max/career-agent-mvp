"""
app/resume/models.py
====================
Pydantic v2 data models for the Resume Intelligence system.

All models use ``model_config = {"extra": "forbid"}`` where appropriate to
catch unexpected fields early. Components return these typed objects; nothing
passes raw dicts between layers.

Model hierarchy
---------------
ResumeData          Raw upload: bytes + mime_type + filename
ParsedResume        Plain-text extraction result from ResumeParser
Experience          One work-history entry
Project             One project entry
Education           One education entry
ExtractedSkills     Output of SkillExtractor
ExperienceResult    Output of ExperienceExtractor
ProjectResult       Output of ProjectExtractor
ATSReport           Output of ATSAnalyzer
MatchScore          Output of MatchScoreEngine
KeywordAnalysis     Output of KeywordExtractor
OptimizedResume     Output of ResumeOptimizer
CoverLetter         Output of CoverLetterGenerator
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, model_validator

# ─────────────────────────────────────────────────────────────────────────────
# Enumerations
# ─────────────────────────────────────────────────────────────────────────────

class ResumeFormat(str, Enum):
    PDF  = "pdf"
    DOCX = "docx"
    TXT  = "txt"
    HTML = "html"
    UNKNOWN = "unknown"


class SkillLevel(str, Enum):
    BEGINNER     = "beginner"
    INTERMEDIATE = "intermediate"
    ADVANCED     = "advanced"
    EXPERT       = "expert"
    UNKNOWN      = "unknown"


class SkillCategory(str, Enum):
    TECHNICAL    = "technical"
    SOFT         = "soft"
    LANGUAGE     = "language"
    TOOL         = "tool"
    FRAMEWORK    = "framework"
    DOMAIN       = "domain"
    CERTIFICATION = "certification"
    OTHER        = "other"


class ATSSeverity(str, Enum):
    CRITICAL  = "critical"
    HIGH      = "high"
    MEDIUM    = "medium"
    LOW       = "low"
    INFO      = "info"


# ─────────────────────────────────────────────────────────────────────────────
# Input models
# ─────────────────────────────────────────────────────────────────────────────

class ResumeData(BaseModel):
    """Raw resume upload — file bytes, name, and detected format."""

    model_config = {"arbitrary_types_allowed": True}

    filename: str = Field(..., description="Original filename of the uploaded resume.")
    content: bytes = Field(..., description="Raw binary content of the file.")
    mime_type: str = Field(default="application/octet-stream")
    format: ResumeFormat = Field(default=ResumeFormat.UNKNOWN)
    size_bytes: int = Field(default=0, ge=0)
    uploaded_at: datetime = Field(default_factory=datetime.utcnow)

    @model_validator(mode="after")
    def _infer_format_and_size(self) -> ResumeData:
        if self.size_bytes == 0:
            object.__setattr__(self, "size_bytes", len(self.content))
        if self.format == ResumeFormat.UNKNOWN:
            ext = self.filename.lower().rsplit(".", 1)[-1] if "." in self.filename else ""
            fmt = {
                "pdf":  ResumeFormat.PDF,
                "docx": ResumeFormat.DOCX,
                "doc":  ResumeFormat.DOCX,
                "txt":  ResumeFormat.TXT,
                "html": ResumeFormat.HTML,
            }.get(ext, ResumeFormat.UNKNOWN)
            object.__setattr__(self, "format", fmt)
        return self


# ─────────────────────────────────────────────────────────────────────────────
# Parser output
# ─────────────────────────────────────────────────────────────────────────────

class ParsedResume(BaseModel):
    """Plain-text extraction result produced by ResumeParser."""

    model_config = {"extra": "forbid"}

    raw_text: str = Field(..., description="Full extracted plain text of the resume.")
    cleaned_text: str = Field(..., description="Normalised, whitespace-collapsed text.")
    page_count: int = Field(default=1, ge=1)
    word_count: int = Field(default=0, ge=0)
    char_count: int = Field(default=0, ge=0)
    format: ResumeFormat = Field(default=ResumeFormat.UNKNOWN)
    sections: dict[str, str] = Field(
        default_factory=dict,
        description="Section name → raw section text (e.g. 'experience', 'education').",
    )
    metadata: dict[str, Any] = Field(default_factory=dict)
    parse_warnings: list[str] = Field(default_factory=list)
    parsed_at: datetime = Field(default_factory=datetime.utcnow)

    @model_validator(mode="after")
    def _fill_counts(self) -> ParsedResume:
        if self.word_count == 0 and self.cleaned_text:
            object.__setattr__(self, "word_count", len(self.cleaned_text.split()))
        if self.char_count == 0 and self.cleaned_text:
            object.__setattr__(self, "char_count", len(self.cleaned_text))
        return self


# ─────────────────────────────────────────────────────────────────────────────
# Extraction sub-models
# ─────────────────────────────────────────────────────────────────────────────

class Skill(BaseModel):
    """A single extracted skill with optional metadata."""

    model_config = {"extra": "forbid"}

    name: str = Field(..., min_length=1, max_length=200)
    category: SkillCategory = Field(default=SkillCategory.OTHER)
    level: SkillLevel = Field(default=SkillLevel.UNKNOWN)
    years_of_experience: float | None = Field(default=None, ge=0)
    mentioned_count: int = Field(default=1, ge=1)
    context: str | None = Field(default=None, description="Short quote showing usage context.")


class Experience(BaseModel):
    """One work-history entry extracted from a resume."""

    model_config = {"extra": "forbid"}

    company: str = Field(..., min_length=1, max_length=500)
    title: str = Field(..., min_length=1, max_length=500)
    location: str | None = Field(default=None)
    start_date: str | None = Field(default=None, description="e.g. 'Jan 2020' or '2020-01'")
    end_date: str | None = Field(default=None, description="e.g. 'Present' or '2023-06'")
    is_current: bool = Field(default=False)
    duration_months: int | None = Field(default=None, ge=0)
    description: str = Field(default="")
    achievements: list[str] = Field(default_factory=list)
    skills_used: list[str] = Field(default_factory=list)
    employment_type: str | None = Field(default=None, description="Full-time, Contract, etc.")


class Education(BaseModel):
    """One education entry extracted from a resume."""

    model_config = {"extra": "forbid"}

    institution: str = Field(..., min_length=1, max_length=500)
    degree: str | None = Field(default=None)
    field_of_study: str | None = Field(default=None)
    start_date: str | None = Field(default=None)
    end_date: str | None = Field(default=None)
    gpa: float | None = Field(default=None, ge=0.0, le=10.0)
    honors: list[str] = Field(default_factory=list)
    is_current: bool = Field(default=False)


class Project(BaseModel):
    """One project entry extracted from a resume."""

    model_config = {"extra": "forbid"}

    name: str = Field(..., min_length=1, max_length=500)
    description: str = Field(default="")
    technologies: list[str] = Field(default_factory=list)
    url: str | None = Field(default=None)
    start_date: str | None = Field(default=None)
    end_date: str | None = Field(default=None)
    is_current: bool = Field(default=False)
    achievements: list[str] = Field(default_factory=list)
    role: str | None = Field(default=None)


class Certification(BaseModel):
    """One certification entry."""

    model_config = {"extra": "forbid"}

    name: str = Field(..., min_length=1)
    issuer: str | None = Field(default=None)
    date_obtained: str | None = Field(default=None)
    expiry_date: str | None = Field(default=None)
    credential_id: str | None = Field(default=None)


# ─────────────────────────────────────────────────────────────────────────────
# Extractor outputs
# ─────────────────────────────────────────────────────────────────────────────

class ExtractedSkills(BaseModel):
    """Output of SkillExtractor."""

    model_config = {"extra": "forbid"}

    technical_skills: list[Skill] = Field(default_factory=list)
    soft_skills: list[Skill] = Field(default_factory=list)
    tools: list[Skill] = Field(default_factory=list)
    frameworks: list[Skill] = Field(default_factory=list)
    languages: list[Skill] = Field(default_factory=list)
    certifications: list[Certification] = Field(default_factory=list)
    all_skill_names: list[str] = Field(default_factory=list)
    total_skills_count: int = Field(default=0, ge=0)
    extraction_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    raw_response: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _fill_all_names_and_count(self) -> ExtractedSkills:
        if not self.all_skill_names:
            names: list[str] = []
            for bucket in (
                self.technical_skills,
                self.soft_skills,
                self.tools,
                self.frameworks,
                self.languages,
            ):
                names.extend(s.name for s in bucket)
            object.__setattr__(self, "all_skill_names", names)
        if self.total_skills_count == 0:
            object.__setattr__(self, "total_skills_count", len(self.all_skill_names))
        return self


class ExperienceResult(BaseModel):
    """Output of ExperienceExtractor."""

    model_config = {"extra": "forbid"}

    experiences: list[Experience] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    total_years_experience: float = Field(default=0.0, ge=0.0)
    most_recent_title: str | None = Field(default=None)
    most_recent_company: str | None = Field(default=None)
    career_summary: str = Field(default="")
    industries: list[str] = Field(default_factory=list)
    extraction_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    raw_response: dict[str, Any] = Field(default_factory=dict)


class ProjectResult(BaseModel):
    """Output of ProjectExtractor."""

    model_config = {"extra": "forbid"}

    projects: list[Project] = Field(default_factory=list)
    total_projects: int = Field(default=0, ge=0)
    technology_frequency: dict[str, int] = Field(default_factory=dict)
    extraction_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    raw_response: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _fill_total(self) -> ProjectResult:
        if self.total_projects == 0:
            object.__setattr__(self, "total_projects", len(self.projects))
        return self


# ─────────────────────────────────────────────────────────────────────────────
# ATS Analyzer output
# ─────────────────────────────────────────────────────────────────────────────

class ATSIssue(BaseModel):
    """A single ATS compatibility issue."""

    model_config = {"extra": "forbid"}

    severity: ATSSeverity = Field(...)
    category: str = Field(..., description="e.g. 'formatting', 'keywords', 'contact_info'")
    description: str = Field(...)
    recommendation: str = Field(...)
    section: str | None = Field(default=None)


class ATSReport(BaseModel):
    """Output of ATSAnalyzer — full ATS compatibility report."""

    model_config = {"extra": "forbid"}

    ats_score: float = Field(..., ge=0.0, le=100.0, description="Overall ATS compatibility score 0–100.")
    issues: list[ATSIssue] = Field(default_factory=list)
    passed_checks: list[str] = Field(default_factory=list)
    critical_issues_count: int = Field(default=0, ge=0)
    high_issues_count: int = Field(default=0, ge=0)
    summary: str = Field(default="")
    is_ats_friendly: bool = Field(default=False)
    format_score: float = Field(default=0.0, ge=0.0, le=100.0)
    keyword_score: float = Field(default=0.0, ge=0.0, le=100.0)
    structure_score: float = Field(default=0.0, ge=0.0, le=100.0)
    raw_response: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _compute_counts(self) -> ATSReport:
        critical = sum(1 for i in self.issues if i.severity == ATSSeverity.CRITICAL)
        high = sum(1 for i in self.issues if i.severity == ATSSeverity.HIGH)
        object.__setattr__(self, "critical_issues_count", critical)
        object.__setattr__(self, "high_issues_count", high)
        object.__setattr__(self, "is_ats_friendly", self.ats_score >= 70.0 and critical == 0)
        return self


# ─────────────────────────────────────────────────────────────────────────────
# Match Score output
# ─────────────────────────────────────────────────────────────────────────────

class SkillGap(BaseModel):
    """One missing/mismatched skill between resume and job."""

    model_config = {"extra": "forbid"}

    skill: str
    importance: str = Field(default="medium", description="critical | high | medium | low")
    in_resume: bool = Field(default=False)
    suggestion: str = Field(default="")


class MatchScore(BaseModel):
    """Output of MatchScoreEngine — resume ↔ job description match analysis."""

    model_config = {"extra": "forbid"}

    overall_score: float = Field(..., ge=0.0, le=100.0, description="Overall match score 0–100.")
    skills_score: float = Field(default=0.0, ge=0.0, le=100.0)
    experience_score: float = Field(default=0.0, ge=0.0, le=100.0)
    education_score: float = Field(default=0.0, ge=0.0, le=100.0)
    keyword_score: float = Field(default=0.0, ge=0.0, le=100.0)
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    skill_gaps: list[SkillGap] = Field(default_factory=list)
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)
    recommendation: str = Field(default="")
    should_apply: bool = Field(default=False)
    raw_response: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _set_should_apply(self) -> MatchScore:
        if self.overall_score >= 60.0:
            object.__setattr__(self, "should_apply", True)
        return self


# ─────────────────────────────────────────────────────────────────────────────
# Keyword Extractor output
# ─────────────────────────────────────────────────────────────────────────────

class KeywordAnalysis(BaseModel):
    """Output of KeywordExtractor."""

    model_config = {"extra": "forbid"}

    resume_keywords: list[str] = Field(default_factory=list)
    job_keywords: list[str] = Field(default_factory=list)
    matching_keywords: list[str] = Field(default_factory=list)
    missing_keywords: list[str] = Field(default_factory=list)
    keyword_density: dict[str, float] = Field(
        default_factory=dict,
        description="keyword → density ratio in resume",
    )
    high_priority_missing: list[str] = Field(
        default_factory=list,
        description="Missing keywords that are critical for ATS.",
    )
    keyword_match_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    raw_response: dict[str, Any] = Field(default_factory=dict)


# ─────────────────────────────────────────────────────────────────────────────
# Optimizer output
# ─────────────────────────────────────────────────────────────────────────────

class ResumeChange(BaseModel):
    """One suggested change to a resume."""

    model_config = {"extra": "forbid"}

    section: str
    original: str = Field(default="")
    optimized: str = Field(...)
    reason: str = Field(default="")
    impact: str = Field(default="medium", description="high | medium | low")


class OptimizedResume(BaseModel):
    """Output of ResumeOptimizer."""

    model_config = {"extra": "forbid"}

    optimized_text: str = Field(..., description="Full optimized resume text.")
    changes: list[ResumeChange] = Field(default_factory=list)
    keywords_added: list[str] = Field(default_factory=list)
    sections_improved: list[str] = Field(default_factory=list)
    estimated_ats_improvement: float = Field(
        default=0.0, ge=0.0, le=100.0,
        description="Estimated ATS score improvement after optimization.",
    )
    optimization_summary: str = Field(default="")
    raw_response: dict[str, Any] = Field(default_factory=dict)


# ─────────────────────────────────────────────────────────────────────────────
# Cover Letter output
# ─────────────────────────────────────────────────────────────────────────────

class CoverLetter(BaseModel):
    """Output of CoverLetterGenerator."""

    model_config = {"extra": "forbid"}

    content: str = Field(..., description="Full cover letter text, ready to send.")
    subject_line: str = Field(default="", description="Suggested email subject line.")
    tone: str = Field(default="professional", description="professional | enthusiastic | formal")
    word_count: int = Field(default=0, ge=0)
    key_points_addressed: list[str] = Field(default_factory=list)
    personalization_elements: list[str] = Field(default_factory=list)
    raw_response: dict[str, Any] = Field(default_factory=dict)
    generated_at: datetime = Field(default_factory=datetime.utcnow)

    @model_validator(mode="after")
    def _fill_word_count(self) -> CoverLetter:
        if self.word_count == 0 and self.content:
            object.__setattr__(self, "word_count", len(self.content.split()))
        return self
