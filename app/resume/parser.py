"""
app/resume/parser.py
=====================
ResumeParser — extracts clean plain text from PDF, DOCX, and TXT resumes.

Features
--------
- PDF extraction via ``pypdf`` (pure-Python, no system dependencies)
- DOCX extraction via ``python-docx``
- TXT/HTML with encoding auto-detection
- Section detection heuristics (experience, education, skills, etc.)
- Text normalisation: collapse whitespace, remove control characters
- Page count tracking
- Graceful fallbacks: partial extraction on corrupt pages

Usage
-----
    from app.resume.parser import ResumeParser
    from app.resume.models import ResumeData

    parser = ResumeParser()
    parsed = parser.parse(ResumeData(filename="resume.pdf", content=pdf_bytes))
    print(parsed.cleaned_text)
    print(parsed.sections)   # {"experience": "...", "education": "..."}
"""

from __future__ import annotations

import io
import re
from typing import Any
import unicodedata

from app.resume.models import ParsedResume, ResumeData, ResumeFormat
from utils.logger import get_logger

_logger = get_logger(__name__)

# ── Section header patterns ───────────────────────────────────────────────────
# Ordered by specificity; first match wins for each line.
_SECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("summary",       re.compile(r"^\s*(summary|profile|objective|about me)\s*:?\s*$", re.I)),
    ("experience",    re.compile(r"^\s*(work experience|experience|employment|career history|work history)\s*:?\s*$", re.I)),
    ("education",     re.compile(r"^\s*(education|academic background|qualifications)\s*:?\s*$", re.I)),
    ("skills",        re.compile(r"^\s*(skills|technical skills|core competencies|expertise|competencies)\s*:?\s*$", re.I)),
    ("projects",      re.compile(r"^\s*(projects|personal projects|side projects|portfolio)\s*:?\s*$", re.I)),
    ("certifications", re.compile(r"^\s*(certifications|licenses|credentials|certificates)\s*:?\s*$", re.I)),
    ("awards",        re.compile(r"^\s*(awards|honors|achievements|accomplishments)\s*:?\s*$", re.I)),
    ("languages",     re.compile(r"^\s*(languages|spoken languages)\s*:?\s*$", re.I)),
    ("publications",  re.compile(r"^\s*(publications|papers|research)\s*:?\s*$", re.I)),
    ("volunteer",     re.compile(r"^\s*(volunteer|volunteering|community service)\s*:?\s*$", re.I)),
    ("contact",       re.compile(r"^\s*(contact|contact information|personal information)\s*:?\s*$", re.I)),
]


class ResumeParser:
    """
    Extracts plain text from resume files in PDF, DOCX, and TXT formats.

    All extraction paths are non-destructive: if one page fails, the
    remaining pages are still extracted and a warning is appended.
    """

    def __init__(self) -> None:
        pass

    # ── Public API ────────────────────────────────────────────────────────────

    def parse(self, resume_data: ResumeData) -> ParsedResume:
        """
        Parse a ``ResumeData`` object into a ``ParsedResume``.

        Parameters
        ----------
        resume_data:
            The raw file upload to parse.

        Returns
        -------
        ParsedResume
            Always returned. Errors produce a ``ParsedResume`` with a
            non-empty ``parse_warnings`` list rather than raising.
        """
        warnings: list[str] = []
        fmt = resume_data.format

        try:
            if fmt == ResumeFormat.PDF:
                raw_text, page_count, meta = self._extract_pdf(resume_data.content, warnings)
            elif fmt == ResumeFormat.DOCX:
                raw_text, page_count, meta = self._extract_docx(resume_data.content, warnings)
            elif fmt in (ResumeFormat.TXT, ResumeFormat.HTML):
                raw_text, page_count, meta = self._extract_text(resume_data.content, warnings)
            else:
                # Try PDF first, then DOCX, then treat as text
                raw_text, page_count, meta = self._extract_unknown(resume_data.content, warnings)
        except Exception as exc:
            _logger.exception("resume_parse_failed", filename=resume_data.filename, error=str(exc))
            raw_text = ""
            page_count = 0
            meta = {}
            warnings.append(f"Extraction failed: {exc}")

        cleaned = self._clean_text(raw_text)
        sections = self._detect_sections(cleaned)

        _logger.info(
            "resume_parsed",
            filename=resume_data.filename,
            format=fmt.value,
            pages=page_count,
            words=len(cleaned.split()),
            sections=list(sections),
            warnings=len(warnings),
        )

        return ParsedResume(
            raw_text=raw_text,
            cleaned_text=cleaned,
            page_count=max(page_count, 1),
            format=fmt,
            sections=sections,
            metadata=meta,
            parse_warnings=warnings,
        )

    def parse_text(self, text: str, *, filename: str = "resume.txt") -> ParsedResume:
        """
        Parse a plain-text string directly (no file-format extraction needed).

        Convenience method for testing and pipelines that already have text.
        """
        cleaned = self._clean_text(text)
        sections = self._detect_sections(cleaned)
        return ParsedResume(
            raw_text=text,
            cleaned_text=cleaned,
            page_count=1,
            format=ResumeFormat.TXT,
            sections=sections,
            metadata={"source": "direct_text"},
        )

    # ── Extraction backends ───────────────────────────────────────────────────

    @staticmethod
    def _extract_pdf(
        content: bytes,
        warnings: list[str],
    ) -> tuple[str, int, dict[str, Any]]:
        """Extract text from PDF using pypdf."""
        try:
            import pypdf  # type: ignore[import]
        except ImportError as exc:
            raise ImportError(
                "pypdf is not installed. Run: pip install pypdf"
            ) from exc

        reader = pypdf.PdfReader(io.BytesIO(content))
        pages: list[str] = []
        page_count = len(reader.pages)

        for i, page in enumerate(reader.pages):
            try:
                text = page.extract_text() or ""
                pages.append(text)
            except Exception as exc:
                warnings.append(f"PDF page {i + 1} extraction failed: {exc}")
                pages.append("")

        meta: dict[str, Any] = {}
        if reader.metadata:
            for k in ("Author", "Title", "Creator", "Producer"):
                val = getattr(reader.metadata, k.lower(), None)
                if val:
                    meta[k.lower()] = str(val)

        return "\n\n".join(pages), page_count, meta

    @staticmethod
    def _extract_docx(
        content: bytes,
        warnings: list[str],
    ) -> tuple[str, int, dict[str, Any]]:
        """Extract text from DOCX using python-docx."""
        try:
            import docx  # type: ignore[import]
        except ImportError as exc:
            raise ImportError(
                "python-docx is not installed. Run: pip install python-docx"
            ) from exc

        doc = docx.Document(io.BytesIO(content))
        paragraphs: list[str] = []

        for para in doc.paragraphs:
            text = para.text.strip()
            if text:
                paragraphs.append(text)

        # Also extract text from tables
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(
                    cell.text.strip() for cell in row.cells if cell.text.strip()
                )
                if row_text:
                    paragraphs.append(row_text)

        meta: dict[str, Any] = {}
        try:
            core = doc.core_properties
            if core.author:
                meta["author"] = core.author
            if core.title:
                meta["title"] = core.title
        except Exception:
            pass

        # DOCX doesn't have a reliable page count; estimate from paragraph count
        estimated_pages = max(1, len(paragraphs) // 30)
        return "\n".join(paragraphs), estimated_pages, meta

    @staticmethod
    def _extract_text(
        content: bytes,
        warnings: list[str],
    ) -> tuple[str, int, dict[str, Any]]:
        """Extract plain text with encoding detection."""
        for encoding in ("utf-8", "latin-1", "windows-1252", "utf-16"):
            try:
                text = content.decode(encoding)
                return text, 1, {"encoding": encoding}
            except UnicodeDecodeError:
                continue
        # Last resort: decode with replacement
        warnings.append("Could not detect encoding; used UTF-8 with replacement.")
        return content.decode("utf-8", errors="replace"), 1, {"encoding": "utf-8-replace"}

    def _extract_unknown(
        self,
        content: bytes,
        warnings: list[str],
    ) -> tuple[str, int, dict[str, Any]]:
        """Try PDF → DOCX → text for unknown formats."""
        try:
            return self._extract_pdf(content, warnings)
        except Exception:
            pass
        try:
            return self._extract_docx(content, warnings)
        except Exception:
            pass
        warnings.append("Format unknown — treating as plain text.")
        return self._extract_text(content, warnings)

    # ── Text cleaning ─────────────────────────────────────────────────────────

    @staticmethod
    def _clean_text(raw: str) -> str:
        """
        Normalise raw extracted text:
        - Remove null bytes and non-printable control characters (keep \\n, \\t)
        - Unicode NFC normalisation
        - Collapse 3+ consecutive blank lines into 2
        - Trim leading/trailing whitespace per line
        - Remove hyphenation artefacts from PDF line breaks (e.g., "pro-\\ngramming")
        """
        if not raw:
            return ""

        # Unicode NFC
        text = unicodedata.normalize("NFC", raw)

        # Remove control chars except \n, \r, \t
        text = "".join(
            ch if (ch.isprintable() or ch in "\n\r\t") else " "
            for ch in text
        )

        # Fix PDF hyphenation: "pro-\ngramming" → "programming"
        text = re.sub(r"-\n(\w)", lambda m: m.group(1), text)

        # Trim per-line whitespace
        lines = [line.strip() for line in text.splitlines()]

        # Collapse 3+ blank lines into 2
        cleaned_lines: list[str] = []
        blank_run = 0
        for line in lines:
            if not line:
                blank_run += 1
                if blank_run <= 2:
                    cleaned_lines.append("")
            else:
                blank_run = 0
                cleaned_lines.append(line)

        return "\n".join(cleaned_lines).strip()

    # ── Section detection ─────────────────────────────────────────────────────

    @staticmethod
    def _detect_sections(text: str) -> dict[str, str]:
        """
        Identify major resume sections using header-line heuristics.

        Returns a dict mapping section name → section body text.
        """
        if not text:
            return {}

        lines = text.splitlines()
        sections: dict[str, str] = {}
        current_section: str | None = None
        current_lines: list[str] = []

        def _flush() -> None:
            if current_section and current_lines:
                body = "\n".join(current_lines).strip()
                if body:
                    sections[current_section] = body

        for line in lines:
            matched_section: str | None = None
            for section_name, pattern in _SECTION_PATTERNS:
                if pattern.match(line):
                    matched_section = section_name
                    break

            if matched_section:
                _flush()
                current_section = matched_section
                current_lines = []
            else:
                current_lines.append(line)

        _flush()

        # If no sections detected, put everything in a generic bucket
        if not sections and text.strip():
            sections["full_text"] = text.strip()

        return sections
