"""Pre-flight validation and the approval safety boundary."""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlparse

from application_engine.base.ApplicationContext import ApplicationContext
from application_engine.browser.FileUploadService import FileUploadService


@dataclass(frozen=True)
class ValidationOutcome:
    valid: bool
    errors: tuple[str, ...] = field(default_factory=tuple)


class ApplicationValidator:
    def __init__(self, file_uploads: FileUploadService | None = None) -> None:
        self.file_uploads = file_uploads or FileUploadService()

    def validate(self, context: ApplicationContext) -> ValidationOutcome:
        errors: list[str] = []
        parsed = urlparse(context.job.apply_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            errors.append("apply_url must be an absolute HTTP(S) URL")
        if not context.approved:
            errors.append("application has not been approved")
        if not context.approval_request_id:
            errors.append("approval_request_id is required")
        if not context.approved_at:
            errors.append("approved_at is required")
        if not context.candidate.first_name or not context.candidate.last_name:
            errors.append("candidate name is required")
        if "@" not in context.candidate.email:
            errors.append("candidate email is invalid")
        if context.documents.resume_path is None:
            errors.append("resume is required")

        paths = [
            context.documents.resume_path,
            context.documents.cover_letter_path,
            context.documents.portfolio_path,
            *context.documents.additional_files,
        ]
        for path in (value for value in paths if value is not None):
            validation = self.file_uploads.validate(path)
            if not validation.valid:
                errors.append(validation.error or f"invalid document: {path}")
        return ValidationOutcome(not errors, tuple(errors))

