"""Dependency-free ATS-friendly PDF rendering for generated documents."""

from __future__ import annotations

from pathlib import Path
import textwrap


class TextPdfRenderer:
    """Render plain text into a searchable, single-column PDF."""

    def __init__(self, *, line_width: int = 92, lines_per_page: int = 52) -> None:
        self.line_width = line_width
        self.lines_per_page = lines_per_page

    def render(self, text: str, output_path: Path) -> Path:
        lines = self._wrap(text)
        pages = [
            lines[index:index + self.lines_per_page]
            for index in range(0, len(lines), self.lines_per_page)
        ] or [[""]]
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(self._build_pdf(pages))
        return output_path

    def _wrap(self, text: str) -> list[str]:
        lines: list[str] = []
        for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            if not raw_line.strip():
                lines.append("")
                continue
            lines.extend(textwrap.wrap(
                raw_line.strip(),
                width=self.line_width,
                break_long_words=False,
                break_on_hyphens=False,
            ) or [""])
        return lines

    @classmethod
    def _build_pdf(cls, pages: list[list[str]]) -> bytes:
        objects: list[bytes] = []
        page_ids = [4 + index * 2 for index in range(len(pages))]
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
        objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

        for index, lines in enumerate(pages):
            page_id = page_ids[index]
            content_id = page_id + 1
            objects.append(
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
                ).encode()
            )
            commands = ["BT", "/F1 10 Tf", "12 TL", "54 738 Td"]
            for line_number, line in enumerate(lines):
                if line_number:
                    commands.append("T*")
                commands.append(f"({cls._escape(line)}) Tj")
            commands.append("ET")
            stream = "\n".join(commands).encode("latin-1", errors="replace")
            objects.append(
                f"<< /Length {len(stream)} >>\nstream\n".encode()
                + stream
                + b"\nendstream"
            )

        output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]
        for object_id, body in enumerate(objects, start=1):
            offsets.append(len(output))
            output.extend(f"{object_id} 0 obj\n".encode())
            output.extend(body)
            output.extend(b"\nendobj\n")
        xref_offset = len(output)
        output.extend(f"xref\n0 {len(objects) + 1}\n".encode())
        output.extend(b"0000000000 65535 f \n")
        for offset in offsets[1:]:
            output.extend(f"{offset:010d} 00000 n \n".encode())
        output.extend(
            (
                f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
                f"startxref\n{xref_offset}\n%%EOF\n"
            ).encode()
        )
        return bytes(output)

    @staticmethod
    def _escape(value: str) -> str:
        return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
