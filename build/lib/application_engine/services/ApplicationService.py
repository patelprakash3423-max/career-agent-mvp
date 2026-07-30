"""Reusable application orchestrator called by workflow layers."""

from __future__ import annotations

import time

from application_engine import providers as _providers  # noqa: F401
from application_engine.base.ApplicationContext import ApplicationContext
from application_engine.base.ApplicationProviderFactory import (
    ApplicationProviderRegistry,
    registry,
)
from application_engine.base.ApplicationResult import (
    ApplicationResult,
    ApplicationStatus,
    ApplicationStepResult,
    StepName,
)
from application_engine.browser.BrowserContextManager import BrowserContextManager
from application_engine.browser.BrowserManager import BrowserManager
from application_engine.browser.CaptchaDetector import CaptchaDetector
from application_engine.browser.RetryManager import RetryManager
from application_engine.browser.ScreenshotService import ScreenshotService
from application_engine.services.ApplicationHistory import (
    ApplicationHistory,
    ApplicationHistoryStore,
)
from application_engine.services.ApplicationValidator import ApplicationValidator


class ApplicationService:
    def __init__(
        self,
        *,
        browser_manager: BrowserManager | None = None,
        context_manager: BrowserContextManager | None = None,
        provider_registry: ApplicationProviderRegistry = registry,
        validator: ApplicationValidator | None = None,
        history: ApplicationHistoryStore | None = None,
        screenshots: ScreenshotService | None = None,
        captcha: CaptchaDetector | None = None,
        retry: RetryManager | None = None,
    ) -> None:
        self.browser_manager = browser_manager or BrowserManager()
        self.context_manager = context_manager or BrowserContextManager(self.browser_manager)
        self.provider_registry = provider_registry
        self.validator = validator or ApplicationValidator()
        self.history = history or ApplicationHistory()
        self.screenshots = screenshots or ScreenshotService()
        self.captcha = captcha or CaptchaDetector()
        self.retry = retry or RetryManager()

    async def apply(self, context: ApplicationContext) -> ApplicationResult:
        started = time.monotonic()
        validation = self.validator.validate(context)
        if not validation.valid:
            result = self._result(
                context,
                ApplicationStatus.VALIDATION_ERROR,
                "; ".join(validation.errors),
                [ApplicationStepResult.fail(
                    StepName.VALIDATE_REQUEST,
                    "; ".join(validation.errors),
                )],
            )
            await self.history.record(result)
            return result

        if await self.history.was_submitted(context.job.job_id):
            result = self._result(
                context,
                ApplicationStatus.ALREADY_APPLIED,
                "A successful application is already recorded for this job.",
                [ApplicationStepResult.skip(
                    StepName.VALIDATE_REQUEST,
                    "Duplicate application prevented.",
                )],
            )
            await self.history.record(result)
            return result

        try:
            provider = self.provider_registry.create(
                slug=context.provider_slug,
                url=context.job.apply_url,
            )
        except (KeyError, ValueError) as exc:
            result = self._result(context, ApplicationStatus.SKIPPED, str(exc))
            await self.history.record(result)
            return result
        if not provider.can_handle(context.job.apply_url):
            result = self._result(
                context,
                ApplicationStatus.SKIPPED,
                f"URL is not recognized as a {context.provider_slug} application.",
            )
            await self.history.record(result)
            return result

        try:
            async with self.context_manager.open(context) as (_, page):
                await self.retry.run(
                    lambda: page.goto(
                        context.job.apply_url,
                        wait_until="domcontentloaded",
                        timeout=context.browser.navigation_timeout_ms,
                    ),
                    attempts=context.max_retries,
                    delay_seconds=context.retry_delay_seconds,
                )
                captcha = await self.captcha.detect(page)
                if captcha.detected:
                    screenshot = await self.screenshots.capture(page, context, "captcha")
                    result = ApplicationResult.pending_manual(
                        context_id=context.context_id,
                        job_id=context.job.job_id,
                        provider=context.provider_slug,
                        company=context.job.company,
                        title=context.job.title,
                        apply_url=context.job.apply_url,
                        reason=f"CAPTCHA detected ({captcha.kind}).",
                        run_id=context.job.run_id,
                        screenshots=[screenshot],
                    )
                else:
                    result = await provider.apply(context, page)
                    label = "submitted" if result.is_success else "failed"
                    try:
                        screenshot = await self.screenshots.capture(page, context, label)
                        result.screenshots.append(screenshot)
                        if result.is_success:
                            result.confirmation_screenshot = screenshot
                    except Exception:
                        pass
        except Exception as exc:
            result = self._result(
                context,
                ApplicationStatus.FAILED,
                str(exc),
                [ApplicationStepResult.fail(StepName.LAUNCH_BROWSER, str(exc))],
            )

        result.duration_ms = (time.monotonic() - started) * 1000
        await self.history.record(result)
        return result

    async def start(self) -> None:
        await self.browser_manager.start()

    async def stop(self) -> None:
        await self.browser_manager.stop()

    @staticmethod
    def _result(
        context: ApplicationContext,
        status: ApplicationStatus,
        message: str,
        steps: list[ApplicationStepResult] | None = None,
    ) -> ApplicationResult:
        return ApplicationResult(
            context_id=context.context_id,
            run_id=context.job.run_id,
            job_id=context.job.job_id,
            provider=context.provider_slug,
            company=context.job.company,
            title=context.job.title,
            apply_url=context.job.apply_url,
            status=status,
            message=message,
            error=message if status in {
                ApplicationStatus.FAILED,
                ApplicationStatus.VALIDATION_ERROR,
            } else None,
            steps=steps or [],
        )
