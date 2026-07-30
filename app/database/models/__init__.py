"""ORM model exports; importing this module registers all metadata."""

from app.database.models.workflow import (
    ApplicationRecord,
    ApprovalRecord,
    JobRecord,
    WorkflowRunRecord,
)

__all__ = [
    "ApplicationRecord",
    "ApprovalRecord",
    "JobRecord",
    "WorkflowRunRecord",
]
