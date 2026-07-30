"""
app/providers/base/parser.py
=============================
``JobParser`` — the bridge between raw provider payloads and the canonical
:class:`~app.providers.base.models.NormalizedJob` schema.

Design
------
``JobParser`` is an abstract base class.  Every provider must subclass it and
implement exactly two methods:

    ``_extract_fields(raw: RawJob) -> dict``
        Extract all relevant fields from the provider-specific payload and
        return them as a plain dict with keys matching those accepted by
        :meth:`~app.providers.base.normalizer.NormalizationLayer.normalize_job`.

    ``_required_fields() -> list[str]``
        Return the list of field names that **must** be present and non-empty
        in the extracted dict (e.g., ``["title", "company"]``).

``JobParser.parse()`` then:
1. Calls :meth:`_extract_fields` to get the raw dict.
2. Validates required fields are present.
3. Pipes the dict through :class:`~app.providers.base.normalizer.NormalizationLayer`.
4. Constructs and returns a :class:`~app.providers.base.models.JobParseResult`.

Errors at any stage are captured and returned in
:class:`~app.providers.base.models.JobParseResult` rather than raised, so
the pipeline keeps processing the remaining jobs.
"""

from __future__ import annotations

import abc
from typing import Any

from app.providers.base.exceptions import JobParseError
from app.providers.base.models import JobParseResult, NormalizedJob, RawJob
from app.providers.base.normalizer import NormalizationLayer
from utils.logger import get_logger

_logger = get_logger(__name__)


class JobParser(abc.ABC):
    """
    Abstract base class for provider-specific job parsers.

    Subclasses must implement:
    - :meth:`_extract_fields` — pull fields from the raw payload.
    - :meth:`_required_fields` — declare which fields are mandatory.

    Optionally override:
    - :meth:`_post_process` — apply provider-specific post-processing to the
      ``NormalizedJob`` after the core pipeline runs.

    Parameters
    ----------
    provider_name:
        The slug of the provider this parser belongs to.
    normalizer:
        An instance of :class:`~app.providers.base.normalizer.NormalizationLayer`.
        If not provided, the class-level default is used.
    """

    def __init__(
        self,
        provider_name: str,
        normalizer: NormalizationLayer | None = None,
    ) -> None:
        self.provider_name = provider_name
        self.normalizer = normalizer or NormalizationLayer()

    # ── Abstract Interface ────────────────────────────────────────────────────

    @abc.abstractmethod
    def _extract_fields(self, raw: RawJob) -> dict[str, Any]:
        """
        Extract all relevant fields from the provider-specific payload.

        Parameters
        ----------
        raw:
            The :class:`~app.providers.base.models.RawJob` to parse.

        Returns
        -------
        dict[str, Any]
            A dict with keys that map to
            :meth:`~app.providers.base.normalizer.NormalizationLayer.normalize_job`
            parameters.  At minimum: ``title``, ``company``, ``provider_job_id``.

        Raises
        ------
        JobParseError
            When the payload is malformed and field extraction is impossible.
        """

    @abc.abstractmethod
    def _required_fields(self) -> list[str]:
        """
        Return the list of field names that must be non-empty after extraction.

        Example: ``["title", "company", "provider_job_id"]``
        """

    # ── Optional Hook ─────────────────────────────────────────────────────────

    def _post_process(self, job: NormalizedJob, raw: RawJob) -> NormalizedJob:
        """
        Provider-specific post-processing hook.

        Called after the core normalisation pipeline completes.
        Override in subclasses to set provider-specific fields or apply
        corrections that the generic normaliser cannot handle.

        The default implementation is a no-op.
        """
        return job

    # ── Core Pipeline ─────────────────────────────────────────────────────────

    def parse(self, raw: RawJob) -> JobParseResult:
        """
        Run the full parse pipeline for a single raw job.

        Steps
        -----
        1. Extract fields via :meth:`_extract_fields`.
        2. Validate required fields are present and non-empty.
        3. Run :meth:`~NormalizationLayer.normalize_job`.
        4. Construct the :class:`~app.providers.base.models.NormalizedJob`.
        5. Call :meth:`_post_process` for provider-specific corrections.

        Returns
        -------
        JobParseResult
            Always returns a result — never raises.  Failures are captured
            in ``JobParseResult.error``.
        """
        try:
            # Step 1: Extract
            fields = self._extract_fields(raw)
        except JobParseError as exc:
            _logger.warning(
                "job_parse_extract_failed",
                provider=self.provider_name,
                job_id=raw.provider_job_id,
                error=str(exc),
            )
            return JobParseResult.fail(
                error=str(exc),
                raw_job=raw,
                error_field=exc.field,
            )
        except Exception as exc:
            _logger.exception(
                "job_parse_extract_unexpected",
                provider=self.provider_name,
                job_id=raw.provider_job_id,
            )
            return JobParseResult.fail(
                error=f"Unexpected extraction error: {exc}",
                raw_job=raw,
            )

        # Step 2: Validate required fields
        violations = self._check_required(fields)
        if violations:
            msg = f"Missing required fields: {violations}"
            _logger.warning(
                "job_parse_required_fields_missing",
                provider=self.provider_name,
                job_id=raw.provider_job_id,
                violations=violations,
            )
            return JobParseResult.fail(
                error=msg,
                raw_job=raw,
                error_field=violations[0] if violations else None,
            )

        # Step 3 & 4: Normalise and construct NormalizedJob
        try:
            normalised_fields = NormalizationLayer.normalize_job(
                provider_name=self.provider_name,
                provider_job_id=raw.provider_job_id,
                **fields,
            )
            # Preserve raw payload for audit
            normalised_fields["raw_data"] = raw.data
            normalised_fields["fetched_at"] = raw.fetched_at

            job = NormalizedJob(**normalised_fields)
        except Exception as exc:
            _logger.exception(
                "job_parse_normalize_failed",
                provider=self.provider_name,
                job_id=raw.provider_job_id,
            )
            return JobParseResult.fail(
                error=f"Normalisation failed: {exc}",
                raw_job=raw,
            )

        # Step 5: Post-process
        try:
            job = self._post_process(job, raw)
        except Exception as exc:
            _logger.warning(
                "job_parse_postprocess_failed",
                provider=self.provider_name,
                job_id=raw.provider_job_id,
                error=str(exc),
            )
            # Post-process failures are non-fatal — return with a warning
            return JobParseResult.ok(
                job=job,
                raw_job=raw,
                warnings=[f"Post-processing failed (non-fatal): {exc}"],
            )

        _logger.debug(
            "job_parse_success",
            provider=self.provider_name,
            job_id=raw.provider_job_id,
            title=job.title,
            company=job.company,
        )
        return JobParseResult.ok(job=job, raw_job=raw)

    def parse_many(self, raws: list[RawJob]) -> list[JobParseResult]:
        """
        Parse a list of raw jobs and return all results (successes and failures).

        Parameters
        ----------
        raws:
            List of :class:`~app.providers.base.models.RawJob` objects.

        Returns
        -------
        list[JobParseResult]
            One result per input job.
        """
        return [self.parse(raw) for raw in raws]

    # ── Internal ─────────────────────────────────────────────────────────────

    def _check_required(self, fields: dict[str, Any]) -> list[str]:
        """Return a list of required field names that are missing or blank."""
        missing = []
        for field in self._required_fields():
            value = fields.get(field)
            if value is None or (isinstance(value, str) and not value.strip()):
                missing.append(field)
        return missing

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(provider={self.provider_name!r})"
