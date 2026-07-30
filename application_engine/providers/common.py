"""Shared ATS form pipeline; concrete adapters contain selectors only."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time

from playwright.async_api import Locator, Page

from application_engine.base.ApplicationContext import ApplicationContext
from application_engine.base.ApplicationResult import (
    ApplicationResult,
    ApplicationStepResult,
    StepName,
)
from application_engine.base.BaseApplicationProvider import BaseApplicationProvider
from application_engine.browser.CaptchaDetector import CaptchaDetector
from application_engine.browser.FileUploadService import FileUploadService
from application_engine.browser.QuestionAnswerEngine import QuestionAnswerEngine


@dataclass(frozen=True)
class ProviderSelectors:
    form: tuple[str, ...]
    resume: tuple[str, ...]
    cover_letter: tuple[str, ...]
    portfolio: tuple[str, ...]
    attachments: tuple[str, ...]
    submit: tuple[str, ...]
    confirmation: tuple[str, ...]


class FormApplicationProvider(BaseApplicationProvider):
    selectors: ProviderSelectors

    def __init__(
        self,
        uploads: FileUploadService | None = None,
        questions: QuestionAnswerEngine | None = None,
        captcha: CaptchaDetector | None = None,
    ) -> None:
        self.uploads = uploads or FileUploadService()
        self.questions = questions or QuestionAnswerEngine()
        self.captcha = captcha or CaptchaDetector()

    async def apply(self, context: ApplicationContext, page: Page) -> ApplicationResult:
        started = time.monotonic()
        steps: list[ApplicationStepResult] = []
        try:
            if not context.approved:
                return self._failed(
                    context,
                    steps,
                    error="Submission refused: application has no approval.",
                )

            if not await self._has_any(page, self.selectors.form):
                steps.append(ApplicationStepResult.fail(
                    StepName.VALIDATE_PAGE,
                    "Application form was not found.",
                ))
                return self._failed(context, steps, error="Application form was not found.")
            steps.append(ApplicationStepResult.ok(StepName.VALIDATE_PAGE))

            captcha = await self.captcha.detect(page)
            if captcha.detected:
                return self._pending_manual(
                    context,
                    steps,
                    reason=f"CAPTCHA detected ({captcha.kind}); manual completion required.",
                )

            documents = context.documents
            await self._upload_document(
                page, documents.resume_path, self.selectors.resume,
                StepName.UPLOAD_RESUME, steps, required=True,
            )
            await self._upload_document(
                page, documents.cover_letter_path, self.selectors.cover_letter,
                StepName.UPLOAD_COVER, steps,
            )
            await self._upload_document(
                page, documents.portfolio_path, self.selectors.portfolio,
                StepName.UPLOAD_COVER, steps,
            )
            for attachment in documents.additional_files:
                await self.uploads.upload(page, attachment, self.selectors.attachments)

            filled = await self.questions.fill_identity(page, context.candidate)
            steps.append(ApplicationStepResult.ok(
                StepName.FILL_FIELDS, f"Filled {filled} standard fields.",
            ))
            answered = await self.questions.answer(page, context.candidate)
            steps.append(ApplicationStepResult.ok(
                StepName.ANSWER_QUESTIONS, f"Answered {answered} supported questions.",
            ))

            captcha = await self.captcha.detect(page)
            if captcha.detected:
                return self._pending_manual(
                    context,
                    steps,
                    reason=f"CAPTCHA detected ({captcha.kind}); manual completion required.",
                )

            submit = await self._first_actionable(page, self.selectors.submit)
            if submit is None:
                raise RuntimeError("Submit button was not found or is disabled.")
            await submit.click()
            steps.append(ApplicationStepResult.ok(StepName.SUBMIT_FORM))

            await page.wait_for_load_state("domcontentloaded")
            confirmed = await self._wait_for_confirmation(page)
            if not confirmed:
                raise RuntimeError("Submission confirmation was not detected.")
            steps.append(ApplicationStepResult.ok(StepName.CONFIRM_SUBMIT))
            return self._success(
                context,
                steps,
                confirmation_url=page.url,
                duration_ms=(time.monotonic() - started) * 1000,
            )
        except Exception as exc:
            steps.append(ApplicationStepResult.fail(StepName.SUBMIT_FORM, str(exc)))
            return self._failed(
                context,
                steps,
                error=str(exc),
                retryable=self._is_retryable(exc),
                duration_ms=(time.monotonic() - started) * 1000,
            )

    async def _upload_document(
        self,
        page: Page,
        path: str | Path | None,
        selectors: tuple[str, ...],
        step: StepName,
        steps: list[ApplicationStepResult],
        *,
        required: bool = False,
    ) -> None:
        if path is None:
            if required:
                raise ValueError("A resume is required.")
            steps.append(ApplicationStepResult.skip(step, "Document not provided."))
            return
        uploaded = await self.uploads.upload(page, path, selectors, required=required)
        if uploaded:
            steps.append(ApplicationStepResult.ok(step))
        else:
            steps.append(ApplicationStepResult.skip(step, "Upload field not present."))

    async def _wait_for_confirmation(self, page: Page) -> bool:
        for selector in self.selectors.confirmation:
            try:
                await page.locator(selector).first.wait_for(state="visible", timeout=10_000)
                return True
            except Exception:
                continue
        body = (await page.locator("body").inner_text()).lower()
        return any(
            phrase in body
            for phrase in ("application submitted", "thank you for applying", "received your application")
        )

    @staticmethod
    async def _has_any(page: Page, selectors: tuple[str, ...]) -> bool:
        return any([await page.locator(selector).count() > 0 for selector in selectors])

    @staticmethod
    async def _first_actionable(
        page: Page,
        selectors: tuple[str, ...],
    ) -> Locator | None:
        for selector in selectors:
            locator = page.locator(selector).first
            if await locator.count() and await locator.is_visible() and await locator.is_enabled():
                return locator
        return None

    @staticmethod
    def _is_retryable(exc: Exception) -> bool:
        text = str(exc).lower()
        return any(word in text for word in ("timeout", "navigation", "connection", "detached"))
