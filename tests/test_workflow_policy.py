from types import SimpleNamespace

import pytest

from app.agents.workflow import CareerAgentWorkflow


def test_cover_letter_is_generated_only_when_requested() -> None:
    assert CareerAgentWorkflow._cover_letter_beneficial(
        "Please include a cover letter explaining your interest."
    )
    assert not CareerAgentWorkflow._cover_letter_beneficial(
        "Submit your resume and portfolio."
    )
    assert not CareerAgentWorkflow._cover_letter_beneficial(
        "No cover letter is required."
    )


@pytest.mark.asyncio
async def test_match_stage_never_calls_ai() -> None:
    workflow = CareerAgentWorkflow.__new__(CareerAgentWorkflow)
    workflow.settings = SimpleNamespace(job_match_max_ai_jobs=5)
    workflow.resume_profile = object()
    workflow.resume_service = SimpleNamespace(
        calculate_match_score=lambda *_: pytest.fail("AI matching must not run")
    )
    job = {
        "id": "job-1",
        "title": "Frontend Developer",
        "deterministic_match": {
            "score": 82.0,
            "role_score": 90.0,
            "skill_score": 80.0,
            "experience_score": 75.0,
            "location_score": 100.0,
            "matched_skills": ["angular"],
            "required_skills": ["angular", "typescript"],
        },
    }

    result = await workflow.analyze_matches({"filtered_jobs": [job]})

    assert result["matched_jobs"][0]["match_score"] == 82.0
    assert "ai_score" not in result["match_scores"]["job-1"]
