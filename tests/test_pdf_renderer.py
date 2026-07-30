from pathlib import Path

import pypdf

from app.resume.pdf_renderer import TextPdfRenderer


def test_renderer_creates_searchable_multipage_pdf(tmp_path: Path) -> None:
    output = tmp_path / "tailored-resume.pdf"
    text = "Candidate Name\n" + "\n".join(
        f"Experience line {index} with TypeScript and Angular" for index in range(80)
    )

    TextPdfRenderer(lines_per_page=20).render(text, output)

    reader = pypdf.PdfReader(output)
    extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert len(reader.pages) == 5
    assert "Candidate Name" in extracted
    assert "TypeScript and Angular" in extracted
