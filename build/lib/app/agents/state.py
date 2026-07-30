"""
app/agents/state.py
====================
Typed AgentState for the Career Agent LangGraph pipeline.

Every field that any node reads or writes is declared here with a precise type.
This is the single source of truth for the graph's state schema.

Node → fields it primarily writes
───────────────────────────────────────────────────────────────────────────
Scheduler          run_id, schedule_config, run_started_at, node_attempts
DiscoverJobs       raw_jobs, discovery_errors, providers_queried
Normalize          normalized_jobs, normalization_stats
Filter             filtered_jobs, filter_stats, filter_reasons
Match              matched_jobs, match_scores, match_stats
ResumeOptimization optimized_resumes, cover_letters, optimization_errors
Approval           approved_jobs, rejected_jobs, pending_approval,
                   approval_decision, approval_notes
Application        application_results, application_errors, applications_submitted
Tracking           tracking_updates, applications_tracked
Complete           run_summary, run_finished_at, final_status
───────────────────────────────────────────────────────────────────────────

Shared fields used by all nodes:
    current_node     : str      — name of the node currently executing
    error            : str|None — last fatal error message
    error_node       : str|None — node that produced the last error
    retry_count      : int      — global retry counter across nodes
    node_attempts    : dict     — per-node attempt counter for retry logic
"""

from __future__ import annotations

from typing import Any, TypedDict

# ─────────────────────────────────────────────────────────────────────────────
# Supporting sub-types (plain dicts — serialisable by LangGraph checkpointer)
# ─────────────────────────────────────────────────────────────────────────────

# A RawJob dict representation (mirrors app.providers.base.models.NormalizedJob)
JobDict = dict[str, Any]

# Per-job match score dict
MatchScoreDict = dict[str, Any]   # job_id → score fields

# Per-job optimized resume dict
OptimizedResumeDict = dict[str, Any]

# Per-job cover letter dict
CoverLetterDict = dict[str, Any]

# Application result dict
ApplicationResultDict = dict[str, Any]

# Tracking update dict
TrackingUpdateDict = dict[str, Any]


# ─────────────────────────────────────────────────────────────────────────────
# Main typed state
# ─────────────────────────────────────────────────────────────────────────────

class AgentState(TypedDict, total=False):
    """
    Complete typed state for the Career Agent LangGraph pipeline.

    ``total=False`` means every field is optional (can be absent) so nodes
    only need to return the keys they actually modify.  LangGraph merges
    partial state dicts automatically.
    """

    # ── Run identity ──────────────────────────────────────────────────────────
    run_id: str
    """Unique identifier for this pipeline run (UUID4)."""

    # ── Schedule configuration ────────────────────────────────────────────────
    schedule_config: dict[str, Any]
    """
    Configuration emitted by the Scheduler node. Contains:
      providers      : list[str]  — provider slugs to query
      search_params  : dict       — search/filter params forwarded to providers
      filter_config  : dict       — filter thresholds (min_match_score, etc.)
      max_jobs       : int        — cap on total jobs to process
      auto_apply     : bool       — whether to auto-submit applications
      resume_text    : str        — candidate resume text
      user_id        : str        — identifies whose run this is
    """

    run_started_at: str
    """ISO-8601 timestamp when the run started."""

    run_finished_at: str
    """ISO-8601 timestamp when the run completed."""

    # ── Routing & control flow ────────────────────────────────────────────────
    current_node: str
    """Name of the most recently completed node."""

    next_node: str
    """Override for the next node (used by retry routing)."""

    error: str | None
    """Last fatal/unrecoverable error message, or None."""

    error_node: str | None
    """Node that raised the last error."""

    retry_count: int
    """Global retry counter."""

    node_attempts: dict[str, int]
    """Per-node attempt counter — ``{node_name: attempt_number}``."""

    should_abort: bool
    """Set to True by any node to halt the pipeline immediately."""

    # ── DiscoverJobs outputs ──────────────────────────────────────────────────
    raw_jobs: list[JobDict]
    """
    Raw, un-normalised job dicts as returned by provider fetch pipelines.
    Each dict is a serialised NormalizedJob (already normalised by the
    provider framework; 'raw' here means 'before agent-level filtering').
    """

    discovery_errors: dict[str, str]
    """Provider slug → error message for providers that failed."""

    providers_queried: list[str]
    """List of provider slugs that were queried."""

    discovery_stats: dict[str, Any]
    """Aggregate discovery metrics: total_fetched, per_provider counts, etc."""

    # ── Normalize outputs ─────────────────────────────────────────────────────
    normalized_jobs: list[JobDict]
    """Jobs after agent-level deduplication and field normalisation."""

    normalization_stats: dict[str, Any]
    """Stats: duplicates_removed, fields_enriched, total_normalized."""

    # ── Filter outputs ────────────────────────────────────────────────────────
    filtered_jobs: list[JobDict]
    """Jobs that passed all filter criteria."""

    filter_stats: dict[str, Any]
    """Stats: total_before, total_after, jobs_removed."""

    filter_reasons: dict[str, str]
    """job_id → reason why the job was filtered out."""

    # ── Match outputs ─────────────────────────────────────────────────────────
    matched_jobs: list[JobDict]
    """Jobs that meet the minimum match score threshold."""

    match_scores: dict[str, MatchScoreDict]
    """job_id → detailed match score dict."""

    match_stats: dict[str, Any]
    """Stats: avg_score, max_score, min_score, below_threshold_count."""

    # ── ResumeOptimization outputs ────────────────────────────────────────────
    optimized_resumes: dict[str, OptimizedResumeDict]
    """job_id → optimized resume dict."""

    cover_letters: dict[str, CoverLetterDict]
    """job_id → cover letter dict."""

    optimization_errors: dict[str, str]
    """job_id → error message for jobs that failed optimization."""

    # ── Approval outputs ──────────────────────────────────────────────────────
    pending_approval: list[JobDict]
    """Jobs waiting for human (or automated) approval."""

    approved_jobs: list[JobDict]
    """Jobs approved for application submission."""

    rejected_jobs: list[JobDict]
    """Jobs rejected (not to apply)."""

    approval_decision: str
    """'approved' | 'rejected' | 'pending' — overall approval decision."""

    approval_notes: str
    """Human-readable notes from the approval step."""

    approval_metadata: dict[str, Any]
    """Extra approval context (timestamp, approver_id, channel used, etc.)."""

    # ── Application outputs ───────────────────────────────────────────────────
    applications_submitted: int
    """Count of successfully submitted applications."""

    application_results: list[ApplicationResultDict]
    """Per-job application attempt results."""

    application_errors: dict[str, str]
    """job_id → error for failed application submissions."""

    # ── Tracking outputs ──────────────────────────────────────────────────────
    tracking_updates: list[TrackingUpdateDict]
    """Status update records for all tracked applications."""

    applications_tracked: int
    """Count of applications successfully registered for tracking."""

    # ── Complete outputs ──────────────────────────────────────────────────────
    final_status: str
    """'success' | 'partial' | 'failed' | 'aborted'."""

    run_summary: dict[str, Any]
    """
    Final human-readable summary dict. Contains:
      run_id, duration_seconds, jobs_discovered, jobs_filtered,
      jobs_matched, applications_submitted, applications_tracked,
      errors, timestamp.
    """
