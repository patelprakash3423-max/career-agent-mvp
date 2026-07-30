"""Tests for cached resume loading and deterministic pre-AI job filtering."""

from pathlib import Path

import pytest

from app.resume.profile import ResumeProfile, ResumeProfileService
from app.services.job_matching import DeterministicJobMatcher, build_search_queries
from config.settings import Settings


def _profile_and_matcher() -> tuple[ResumeProfile, DeterministicJobMatcher]:
    root = Path(__file__).resolve().parents[1]
    settings = Settings(
        base_resume_path=str(
            root / "data" / "Abhishek_Kumar_Frontend_Developer_CV.pdf"
        ),
        candidate_profile_path=str(root / "data" / "candidate.json"),
        _env_file=None,
    )
    profile = ResumeProfileService(settings).load()
    assert profile is not None
    return profile, DeterministicJobMatcher(settings)


def test_relevant_angular_job_passes() -> None:
    profile, matcher = _profile_and_matcher()
    decision = matcher.evaluate(
        {
            "title": "Angular Frontend Developer",
            "description": "Build Angular applications with TypeScript. 3-5 years.",
            "location": "Remote",
        },
        profile,
    )
    assert decision.accepted
    assert decision.score == 100.0


def test_unrelated_role_is_rejected_by_final_score() -> None:
    profile, matcher = _profile_and_matcher()
    decision = matcher.evaluate(
        {
            "title": "Digital Marketing Manager",
            "description": "Marketing and sales role using WordPress.",
            "location": "India",
        },
        profile,
    )
    assert not decision.accepted
    assert decision.reason == "below_threshold"
    assert decision.role_score == 0.0


def test_excessive_experience_reduces_final_score() -> None:
    profile, matcher = _profile_and_matcher()
    decision = matcher.evaluate(
        {
            "title": "Senior Python Developer",
            "description": "Requires 8+ years of Python and FastAPI.",
            "location": "Remote",
        },
        profile,
    )
    assert decision.required_experience == 8.0
    assert decision.experience_score < 50.0


def test_low_skill_ratio_is_rejected() -> None:
    profile, matcher = _profile_and_matcher()
    decision = matcher.evaluate(
        {
            "title": "Software Engineer",
            "description": "Work with Python, PHP, Laravel and WordPress.",
            "location": "Remote",
        },
        profile,
    )
    assert not decision.accepted
    assert decision.reason == "below_threshold"
    assert decision.skill_score == 25.0


def test_non_preferred_location_reduces_final_score_without_hard_rejection() -> None:
    profile, matcher = _profile_and_matcher()
    decision = matcher.evaluate(
        {
            "title": "Angular Developer",
            "description": "Angular and TypeScript development.",
            "location": "New York, USA",
        },
        profile,
    )
    assert decision.location_score == 0.0
    assert decision.score < 100.0


@pytest.mark.parametrize(
    "title",
    [
        "Senior Angular Developer",
        "Frontend Angular Engineer",
        "Angular UI Developer",
        "Frontend Developer",
        "Software Engineer (Angular)",
        "Full Stack Developer (Angular)",
        "JavaScript Engineer",
        "TypeScript Engineer",
        "UI Engineer",
        "Web Engineer",
        "Frontend Software Engineer",
        "Backend Engineer",
        "Python Engineer",
        "AI Engineer",
        "ML Engineer",
        "GenAI Engineer",
        "FastAPI Developer",
        "Backend Python Developer",
        "LLM Engineer",
    ],
)
def test_semantic_role_synonyms_match(title: str) -> None:
    profile, matcher = _profile_and_matcher()
    decision = matcher.evaluate(
        {
            "title": title,
            "description": (
                "Angular TypeScript JavaScript Python FastAPI AI LangGraph role."
            ),
            "location": "Remote",
        },
        profile,
    )
    assert decision.role_score > 0.0
    assert decision.accepted


def test_candidate_driven_search_queries_are_deduplicated() -> None:
    profile, _ = _profile_and_matcher()
    queries = build_search_queries(
        profile,
        ["LangChain", "LangGraph", "FastAPI", "langgraph"],
        "ignored fallback",
    )
    assert "angular developer" in queries
    assert "LangChain" in queries
    assert "LangGraph" in queries
    assert "FastAPI" in queries
    assert "remote" in queries
    assert "india" in queries
    assert sum(query.casefold() == "langgraph" for query in queries) == 1
