"""Load and cache the candidate's resume and deterministic matching profile."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from app.resume.models import ParsedResume, ResumeData
from app.resume.parser import ResumeParser
from config.settings import Settings
from utils.logger import get_logger

_logger = get_logger(__name__)


@dataclass(frozen=True)
class ResumeProfile:
    """Reusable, process-lifetime candidate profile."""

    resume_path: Path
    resume_data: ResumeData
    parsed_resume: ParsedResume
    skills: frozenset[str]
    experience_years: float
    education: tuple[str, ...]
    keywords: frozenset[str]
    preferred_roles: tuple[str, ...]
    preferred_locations: tuple[str, ...]
    seniority: str
    technologies: frozenset[str]
    willing_to_relocate: bool
    candidate_data: dict[str, Any]


class ResumeProfileService:
    """Build a resume profile once and return the cached object thereafter."""

    def __init__(self, settings: Settings, parser: ResumeParser | None = None) -> None:
        self._settings = settings
        self._parser = parser or ResumeParser()
        self._profile: ResumeProfile | None = None

    def load(self) -> ResumeProfile | None:
        if self._profile is not None:
            _logger.info("resume_profile_cache_hit")
            return self._profile

        project_root = Path(__file__).resolve().parents[2]
        resume_path = self._resolve_path(self._settings.base_resume_path, project_root)
        profile_path = self._resolve_path(
            self._settings.candidate_profile_path,
            project_root,
        )
        exists = bool(resume_path and resume_path.is_file())
        _logger.info(
            "resume_file_check",
            path=str(resume_path) if resume_path else None,
            exists=exists,
        )
        if not exists or resume_path is None:
            _logger.warning("resume_profile_unavailable", reason="resume_file_not_found")
            return None

        content = resume_path.read_bytes()
        _logger.info(
            "resume_file_loaded",
            path=str(resume_path),
            bytes=len(content),
        )
        resume_data = ResumeData(filename=resume_path.name, content=content)
        parsed = self._parser.parse(resume_data)
        _logger.info(
            "resume_text_extracted",
            path=str(resume_path),
            characters=parsed.char_count,
            words=parsed.word_count,
            pages=parsed.page_count,
            warnings=parsed.parse_warnings,
        )
        if not parsed.cleaned_text:
            _logger.error("resume_profile_unavailable", reason="empty_extracted_text")
            return None

        candidate = self._load_candidate(profile_path)
        skills = self._normalise(candidate.get("skills", []))
        keywords = skills | self._resume_keywords(parsed.cleaned_text, skills)
        roles = candidate.get("preferred_roles") or self._settings.job_match_preferred_roles
        locations = (
            candidate.get("preferred_locations")
            or self._settings.job_match_preferred_locations
        )
        education = candidate.get("education") or []
        if isinstance(education, str):
            education = [education]

        self._profile = ResumeProfile(
            resume_path=resume_path,
            resume_data=resume_data,
            parsed_resume=parsed,
            skills=frozenset(skills),
            experience_years=float(candidate.get("experience") or 0.0),
            education=tuple(str(item) for item in education),
            keywords=frozenset(keywords),
            preferred_roles=tuple(str(role).lower() for role in roles),
            preferred_locations=tuple(str(location).lower() for location in locations),
            seniority=str(candidate.get("seniority") or "unknown").lower(),
            technologies=frozenset(skills),
            willing_to_relocate=bool(candidate.get("willing_to_relocate", False)),
            candidate_data=dict(candidate),
        )
        _logger.info(
            "resume_profile_ready",
            skills=len(self._profile.skills),
            experience_years=self._profile.experience_years,
            preferred_roles=list(self._profile.preferred_roles),
            preferred_locations=list(self._profile.preferred_locations),
            seniority=self._profile.seniority,
        )
        return self._profile

    @staticmethod
    def _resolve_path(value: str | None, project_root: Path) -> Path | None:
        if not value:
            return None
        path = Path(value)
        return path if path.is_absolute() else project_root / path

    @staticmethod
    def _load_candidate(path: Path | None) -> dict[str, Any]:
        if path is None or not path.is_file():
            _logger.warning(
                "candidate_profile_unavailable",
                path=str(path) if path else None,
            )
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError) as exc:
            _logger.error("candidate_profile_load_failed", path=str(path), error=str(exc))
            return {}

    @staticmethod
    def _normalise(values: object) -> set[str]:
        if not isinstance(values, list):
            return set()
        return {
            str(value).strip().lower()
            for value in values
            if str(value).strip()
        }

    @staticmethod
    def _resume_keywords(text: str, known_skills: set[str]) -> set[str]:
        lowered = text.lower()
        return {skill for skill in known_skills if skill in lowered}
