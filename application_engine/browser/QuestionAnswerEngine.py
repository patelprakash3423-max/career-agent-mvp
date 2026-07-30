"""Deterministic form-question answering from the approved candidate profile."""

from __future__ import annotations

import re

from playwright.async_api import Locator, Page

from application_engine.base.ApplicationContext import CandidateProfile


class QuestionAnswerEngine:
    async def answer(self, page: Page, candidate: CandidateProfile) -> int:
        answered = 0
        controls = page.locator("input:not([type=file]):not([type=hidden]), textarea, select")
        for index in range(await controls.count()):
            control = controls.nth(index)
            try:
                if not await control.is_visible() or not await control.is_enabled():
                    continue
                if await control.input_value():
                    continue
                label = await self._label(control)
                value = self._resolve(label, candidate)
                if value is None:
                    continue
                tag = await control.evaluate("(element) => element.tagName.toLowerCase()")
                input_type = (await control.get_attribute("type") or "text").lower()
                if tag == "select":
                    await self._select(control, value)
                elif input_type in {"checkbox", "radio"}:
                    if value.lower() in {"yes", "true", "1"}:
                        await control.check()
                else:
                    await control.fill(value)
                answered += 1
            except Exception:
                continue
        return answered

    async def fill_identity(self, page: Page, candidate: CandidateProfile) -> int:
        fields = {
            "first_name": candidate.first_name,
            "last_name": candidate.last_name,
            "name": candidate.full_name,
            "email": candidate.email,
            "phone": candidate.phone,
            "linkedin": candidate.linkedin_url,
            "github": candidate.github_url,
            "portfolio": candidate.portfolio_url or candidate.website_url,
        }
        filled = 0
        for key, value in fields.items():
            if not value:
                continue
            selectors = (
                f'input[name*="{key}" i]',
                f'input[id*="{key}" i]',
                f'input[autocomplete="{key.replace("_", "-")}"]',
            )
            for selector in selectors:
                locator = page.locator(selector).first
                try:
                    if await locator.count() and await locator.is_visible():
                        if not await locator.input_value():
                            await locator.fill(str(value))
                            filled += 1
                        break
                except Exception:
                    continue
        return filled

    @staticmethod
    async def _label(control: Locator) -> str:
        label = await control.get_attribute("aria-label")
        if label:
            return label
        identifier = await control.get_attribute("id")
        if identifier:
            associated = control.page.locator(f'label[for="{identifier}"]').first
            if await associated.count():
                return await associated.inner_text()
        name = await control.get_attribute("name")
        placeholder = await control.get_attribute("placeholder")
        return placeholder or name or ""

    @staticmethod
    def _resolve(label: str, candidate: CandidateProfile) -> str | None:
        override = candidate.get_answer(label)
        if override:
            return override
        normalized = re.sub(r"[^a-z0-9]+", " ", label.lower())
        mappings = (
            (("authorized", "work authorization"), candidate.work_authorization),
            (("sponsor", "sponsorship"), "Yes" if candidate.requires_sponsorship else "No"),
            (("relocat",), "Yes" if candidate.open_to_relocation else "No"),
            (("years", "experience"), candidate.years_of_experience),
            (("current company",), candidate.current_company),
            (("current title",), candidate.current_title),
            (("city",), candidate.city),
            (("state",), candidate.state),
            (("country",), candidate.country),
            (("zip", "postal"), candidate.zip_code),
        )
        for terms, value in mappings:
            if value is not None and any(term in normalized for term in terms):
                return str(value)
        return None

    @staticmethod
    async def _select(control: Locator, value: str) -> None:
        try:
            await control.select_option(label=value)
        except Exception:
            await control.select_option(value=value)

