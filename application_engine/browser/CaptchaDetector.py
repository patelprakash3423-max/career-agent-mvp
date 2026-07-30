"""Detection only: CAPTCHAs are never bypassed."""

from __future__ import annotations

from dataclasses import dataclass

from playwright.async_api import Page


@dataclass(frozen=True)
class CaptchaMatch:
    detected: bool
    kind: str | None = None


class CaptchaDetector:
    _SELECTORS = {
        "recaptcha": 'iframe[src*="recaptcha"], .g-recaptcha',
        "hcaptcha": 'iframe[src*="hcaptcha"], .h-captcha',
        "turnstile": 'iframe[src*="challenges.cloudflare.com"], .cf-turnstile',
        "arkose": 'iframe[src*="arkoselabs"], iframe[src*="funcaptcha"]',
    }

    async def detect(self, page: Page) -> CaptchaMatch:
        for kind, selector in self._SELECTORS.items():
            try:
                if await page.locator(selector).count():
                    return CaptchaMatch(True, kind)
            except Exception:
                continue
        try:
            text = (await page.locator("body").inner_text()).lower()
            if "verify you are human" in text or "security challenge" in text:
                return CaptchaMatch(True, "challenge")
        except Exception:
            pass
        return CaptchaMatch(False)

