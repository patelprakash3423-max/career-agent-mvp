"""Validated Playwright file uploads for application documents."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from playwright.async_api import Locator, Page


@dataclass(frozen=True)
class FileValidation:
    valid: bool
    error: str | None = None


class FileUploadService:
    DEFAULT_EXTENSIONS = {
        ".pdf", ".doc", ".docx", ".txt", ".rtf",
        ".png", ".jpg", ".jpeg", ".webp",
    }

    def __init__(
        self,
        *,
        max_size_bytes: int = 10 * 1024 * 1024,
        allowed_extensions: set[str] | None = None,
    ) -> None:
        self.max_size_bytes = max_size_bytes
        self.allowed_extensions = allowed_extensions or self.DEFAULT_EXTENSIONS

    def validate(self, path: str | Path) -> FileValidation:
        file_path = Path(path)
        if not file_path.is_file():
            return FileValidation(False, f"File does not exist: {file_path}")
        if file_path.suffix.lower() not in self.allowed_extensions:
            return FileValidation(False, f"Unsupported file extension: {file_path.suffix}")
        if file_path.stat().st_size > self.max_size_bytes:
            return FileValidation(False, f"File exceeds {self.max_size_bytes} bytes")
        if file_path.stat().st_size == 0:
            return FileValidation(False, "File is empty")
        return FileValidation(True)

    async def upload(
        self,
        page: Page,
        path: str | Path,
        selectors: tuple[str, ...],
        *,
        required: bool = False,
    ) -> bool:
        validation = self.validate(path)
        if not validation.valid:
            raise ValueError(validation.error)
        locator = await self._first_visible(page, selectors)
        if locator is None:
            if required:
                raise RuntimeError("Required file input was not found")
            return False
        await locator.set_input_files(str(Path(path).resolve()))
        return True

    @staticmethod
    async def _first_visible(page: Page, selectors: tuple[str, ...]) -> Locator | None:
        for selector in selectors:
            locator = page.locator(selector).first
            try:
                if await locator.count() and await locator.is_enabled():
                    return locator
            except Exception:
                continue
        return None
