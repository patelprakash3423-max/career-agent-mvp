"""Explainable deterministic job scoring before any LLM request."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from app.resume.profile import ResumeProfile
from config.settings import Settings
from utils.logger import get_logger

_logger = get_logger(__name__)

_SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    "angular": ("angular", "angularjs"),
    "typescript": ("typescript",),
    "javascript": ("javascript", "js"),
    "python": ("python",),
    "fastapi": ("fastapi", "fast api"),
    "langchain": ("langchain",),
    "langgraph": ("langgraph",),
    "ai": ("artificial intelligence", "ai"),
    "ml": ("machine learning", "ml"),
    "llm": ("large language model", "llm"),
    "genai": ("genai", "generative ai"),
    "react": ("react.js", "reactjs", "react"),
    "react native": ("react native",),
    "next.js": ("next.js", "nextjs"),
    "node.js": ("node.js", "nodejs"),
    "java": ("java",),
    "spring boot": ("spring boot",),
    "html": ("html5", "html"),
    "css": ("css3", "css", "scss"),
    "rxjs": ("rxjs",),
    "ngrx": ("ngrx",),
    "php": ("php",),
    "laravel": ("laravel",),
    "flutter": ("flutter",),
    "wordpress": ("wordpress",),
    "django": ("django",),
    "flask": ("flask",),
    "vue": ("vue.js", "vuejs", "vue"),
    "svelte": ("svelte",),
    "golang": ("golang", "go"),
    "ruby": ("ruby", "rails"),
    "kotlin": ("kotlin",),
    "swift": ("swift",),
}

# A title seed expands into recruiter-style semantic role concepts.
_ROLE_SYNONYMS: dict[str, frozenset[str]] = {
    "angular": frozenset({
        "angular", "frontend", "typescript", "javascript", "web", "ui",
    }),
    "frontend": frozenset({"frontend", "typescript", "javascript", "web", "ui"}),
    "ui": frozenset({"frontend", "web", "ui"}),
    "web": frozenset({"frontend", "javascript", "web", "ui"}),
    "javascript": frozenset({"frontend", "typescript", "javascript", "web", "ui"}),
    "typescript": frozenset({"frontend", "typescript", "javascript", "web", "ui"}),
    "fullstack": frozenset({"fullstack", "frontend", "backend", "web", "api"}),
    "python": frozenset({"python", "backend", "api", "fastapi"}),
    "backend": frozenset({"backend", "api"}),
    "fastapi": frozenset({"python", "backend", "api", "fastapi"}),
    "django": frozenset({"python", "backend", "api", "django"}),
    "flask": frozenset({"python", "backend", "api", "flask"}),
    "ai": frozenset({"ai", "ml", "llm", "genai", "agent"}),
    "ml": frozenset({"ai", "ml"}),
    "genai": frozenset({"ai", "llm", "genai", "agent"}),
    "llm": frozenset({"ai", "llm", "genai", "agent"}),
    "langchain": frozenset({"ai", "llm", "genai", "agent", "langchain"}),
    "langgraph": frozenset({"ai", "llm", "genai", "agent", "langgraph"}),
    "software": frozenset({"software"}),
    "java": frozenset({"java", "jvm", "backend"}),
    "php": frozenset({"php", "backend", "web"}),
    "react": frozenset({"react", "frontend", "javascript", "web", "ui"}),
}

_TITLE_NORMALIZATIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bfront[\s-]?end\b", re.I), "frontend"),
    (re.compile(r"\bfull[\s-]?stack\b", re.I), "fullstack"),
    (re.compile(r"\bgenerative\s+ai\b", re.I), "genai"),
    (re.compile(r"\bmachine\s+learning\b", re.I), "ml"),
    (re.compile(r"\bartificial\s+intelligence\b", re.I), "ai"),
    (re.compile(r"\blarge\s+language\s+models?\b", re.I), "llm"),
)

_IGNORED_TITLE_TOKENS = {
    "and", "associate", "developer", "engineer", "engineering", "expert",
    "junior", "lead", "manager", "mid", "principal", "senior", "specialist",
    "staff", "the",
}


def build_search_queries(
    profile: ResumeProfile | None,
    extra_terms: list[str],
    fallback_query: str | None,
) -> list[str]:
    """Build stable, case-insensitive candidate-driven discovery queries."""
    values: list[str] = []
    if profile is not None:
        values.extend(profile.preferred_roles)
        values.extend(extra_terms)
        values.extend(profile.preferred_locations)
    elif fallback_query:
        values.append(fallback_query)
    seen: set[str] = set()
    queries: list[str] = []
    for raw in values:
        value = str(raw).strip()
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            queries.append(value)
    return queries


@dataclass(frozen=True)
class JobMatchDecision:
    accepted: bool
    score: float
    reason: str
    normalized_role: tuple[str, ...]
    matched_role_keywords: tuple[str, ...]
    missing_role_keywords: tuple[str, ...]
    role_score: float
    skill_score: float
    experience_score: float
    location_score: float
    matched_skills: tuple[str, ...] = ()
    required_skills: tuple[str, ...] = ()
    required_experience: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "score": self.score,
            "reason": self.reason,
            "normalized_role": list(self.normalized_role),
            "matched_role_keywords": list(self.matched_role_keywords),
            "missing_role_keywords": list(self.missing_role_keywords),
            "role_score": self.role_score,
            "skill_score": self.skill_score,
            "experience_score": self.experience_score,
            "location_score": self.location_score,
            "matched_skills": list(self.matched_skills),
            "required_skills": list(self.required_skills),
            "required_experience": self.required_experience,
        }


class DeterministicJobMatcher:
    """Score all matching dimensions; reject only on the final threshold."""

    def __init__(self, settings: Settings) -> None:
        self._threshold = settings.job_match_threshold
        self._experience_tolerance = settings.job_match_experience_tolerance_years
        self._role_mismatch_penalty = settings.job_match_role_mismatch_penalty
        raw_weights = {
            "role": settings.job_match_role_weight,
            "skill": settings.job_match_skill_weight,
            "experience": settings.job_match_experience_weight,
            "location": settings.job_match_location_weight,
        }
        total = sum(raw_weights.values())
        if total <= 0:
            raise ValueError("At least one deterministic job-match weight must be positive.")
        self._weights = {name: value / total for name, value in raw_weights.items()}

    def evaluate(
        self,
        job: dict[str, Any],
        profile: ResumeProfile,
    ) -> JobMatchDecision:
        title = str(job.get("title") or "").strip()
        description = str(job.get("description") or "")
        location = str(job.get("location") or "")
        searchable = f" {title} {description} ".lower()

        job_role = self.normalize_role(title)
        candidate_role = self._candidate_role(profile)
        matched_role = job_role & candidate_role
        role_score = self._role_score(matched_role, job_role)
        if job_role == {"software"}:
            # A generic "Software Engineer" title is relevant but provides
            # insufficient role evidence by itself. Skills and description
            # decide whether it clears the final threshold.
            role_score = 50.0

        required_skills = self._extract_skills(searchable)
        profile_skills = self._canonical_profile_skills(profile)
        matched_skills = required_skills & profile_skills
        skill_score = self._ratio(
            matched_skills,
            required_skills,
            empty_score=50.0,
        )

        required_experience = self._required_experience(searchable)
        experience_score = self._experience_score(
            profile.experience_years,
            required_experience,
        )
        location_score = self._location_score(location, profile)

        overall = round(
            role_score * self._weights["role"]
            + skill_score * self._weights["skill"]
            + experience_score * self._weights["experience"]
            + location_score * self._weights["location"],
            2,
        )
        accepted = overall >= self._threshold
        return JobMatchDecision(
            accepted=accepted,
            score=overall,
            reason="accepted" if accepted else "below_threshold",
            normalized_role=tuple(sorted(job_role)),
            matched_role_keywords=tuple(sorted(matched_role)),
            missing_role_keywords=tuple(sorted(job_role - candidate_role)),
            role_score=role_score,
            skill_score=skill_score,
            experience_score=experience_score,
            location_score=location_score,
            matched_skills=tuple(sorted(matched_skills)),
            required_skills=tuple(sorted(required_skills)),
            required_experience=required_experience,
        )

    @staticmethod
    def normalize_role(title: str) -> set[str]:
        normalized = title.lower()
        for pattern, replacement in _TITLE_NORMALIZATIONS:
            normalized = pattern.sub(replacement, normalized)
        seeds = {
            token
            for token in re.findall(r"[a-z][a-z0-9.+#]*", normalized)
            if token not in _IGNORED_TITLE_TOKENS
        }
        concepts = set(seeds)
        for seed in seeds:
            concepts.update(_ROLE_SYNONYMS.get(seed, ()))
        return concepts

    @classmethod
    def _candidate_role(cls, profile: ResumeProfile) -> set[str]:
        concepts: set[str] = set()
        for role in profile.preferred_roles:
            concepts.update(cls.normalize_role(role))
        return concepts

    @staticmethod
    def _ratio(
        matched: set[str],
        required: set[str],
        *,
        empty_score: float,
    ) -> float:
        if not required:
            return empty_score
        return round(len(matched) / len(required) * 100, 2)

    def _role_score(self, matched: set[str], normalized_role: set[str]) -> float:
        if not normalized_role:
            return 0.0
        missing_count = len(normalized_role - matched)
        denominator = len(matched) + missing_count * self._role_mismatch_penalty
        return round(len(matched) / denominator * 100, 2) if denominator else 0.0

    def _experience_score(
        self,
        candidate_years: float,
        required_years: float | None,
    ) -> float:
        if required_years is None:
            return 100.0
        if required_years <= candidate_years + self._experience_tolerance:
            return 100.0
        return round(min(100.0, candidate_years / required_years * 100), 2)

    @staticmethod
    def _location_score(location: str, profile: ResumeProfile) -> float:
        if not location:
            return 75.0
        lowered = location.lower()
        if "remote" in lowered:
            return 100.0 if "remote" in profile.preferred_locations else 25.0
        if any(preference in lowered for preference in profile.preferred_locations):
            return 100.0
        return 75.0 if profile.willing_to_relocate else 0.0

    @staticmethod
    def _required_experience(text: str) -> float | None:
        patterns = (
            r"(\d+(?:\.\d+)?)\s*(?:\+|plus)\s*years?",
            r"(\d+(?:\.\d+)?)\s*(?:-|\u2013|to)\s*\d+(?:\.\d+)?\s*years?",
            r"minimum(?:\s+of)?\s+(\d+(?:\.\d+)?)\s*years?",
            r"at least\s+(\d+(?:\.\d+)?)\s*years?",
        )
        values = [
            float(match.group(1))
            for pattern in patterns
            if (match := re.search(pattern, text, re.IGNORECASE))
        ]
        return max(values) if values else None

    @staticmethod
    def _extract_skills(text: str) -> set[str]:
        lowered = text.lower()
        return {
            canonical
            for canonical, aliases in _SKILL_ALIASES.items()
            if any(
                re.search(
                    rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])",
                    lowered,
                )
                for alias in aliases
            )
        }

    @staticmethod
    def _canonical_profile_skills(profile: ResumeProfile) -> set[str]:
        return DeterministicJobMatcher._extract_skills(
            " ".join(profile.technologies)
        )

    def filter_jobs(
        self,
        jobs: list[dict[str, Any]],
        profile: ResumeProfile,
    ) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, int]]:
        accepted: list[dict[str, Any]] = []
        rejected: dict[str, str] = {}
        stats = {
            "discovered": len(jobs),
            "filtered": 0,
            "rejected_below_threshold": 0,
        }
        for job in jobs:
            decision = self.evaluate(job, profile)
            job_id = str(job.get("id") or job.get("provider_job_id") or "")
            details = decision.as_dict()
            if decision.accepted:
                accepted_job = {
                    **job,
                    "deterministic_match": details,
                    "match_score": decision.score,
                }
                accepted.append(accepted_job)
                _logger.info(
                    "job_filter_accepted",
                    title=job.get("title"),
                    company=job.get("company"),
                    **details,
                )
            else:
                rejected[job_id] = decision.reason
                stats["rejected_below_threshold"] += 1
                _logger.info(
                    "job_filter_rejected",
                    title=job.get("title"),
                    company=job.get("company"),
                    **details,
                )

        accepted.sort(
            key=lambda item: item["deterministic_match"]["score"],
            reverse=True,
        )
        stats["filtered"] = len(accepted)
        for position, job in enumerate(accepted, start=1):
            score = job["deterministic_match"]
            _logger.info(
                "accepted_job_ranked",
                position=position,
                title=job.get("title"),
                company=job.get("company"),
                role_score=score["role_score"],
                skill_score=score["skill_score"],
                experience_score=score["experience_score"],
                location_score=score["location_score"],
                overall_score=score["score"],
            )
        _logger.info("deterministic_job_filter_complete", **stats)
        return accepted, rejected, stats
