"""Pure-Python & Pillow PDF test fixture generator (isolated in temp directories)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image


def _pdf_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def create_text_pdf(
    output_path: Path,
    pages_text: list[list[str]],
    *,
    title: str = "Test Document",
    author: str = "PDF Document Manager Test",
    subject: str = "Phase 1 Verification",
    page_width: int = 595,
    page_height: int = 842,
) -> Path:
    """Create a valid PDF 1.4 file with native selectable text, multiple pages, and metadata."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if not pages_text:
        pages_text = [[""]]

    objects: list[bytes] = []

    # 1: Catalog, 2: Pages, 3: Helvetica Font, 4: Info
    num_pages = len(pages_text)
    page_obj_ids = [5 + i * 2 for i in range(num_pages)]
    kids_str = " ".join(f"{pid} 0 R" for pid in page_obj_ids)

    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(
        f"2 0 obj\n<< /Type /Pages /Kids [{kids_str}] /Count {num_pages} >>\nendobj\n".encode(
            "ascii"
        )
    )
    objects.append(
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
    )
    objects.append(
        (
            f"4 0 obj\n<< /Title ({_pdf_escape(title)}) "
            f"/Author ({_pdf_escape(author)}) "
            f"/Subject ({_pdf_escape(subject)}) "
            f"/Producer (PDFTestFactory) >>\nendobj\n"
        ).encode("latin-1", errors="replace")
    )

    for idx, lines in enumerate(pages_text):
        page_id = 5 + idx * 2
        content_id = page_id + 1

        stream_lines = ["BT", "/F1 12 Tf", "72 760 Td", "16 TL"]
        for line_idx, line in enumerate(lines):
            escaped = _pdf_escape(line)
            if line_idx == 0:
                stream_lines.append(f"({escaped}) Tj")
            else:
                stream_lines.append(f"T* ({escaped}) Tj")
        stream_lines.append("ET")
        stream_bytes = "\n".join(stream_lines).encode("latin-1", errors="replace")

        objects.append(
            (
                f"{page_id} 0 obj\n"
                f"<< /Type /Page /Parent 2 0 R "
                f"/MediaBox [0 0 {page_width} {page_height}] "
                f"/Resources << /Font << /F1 3 0 R >> >> "
                f"/Contents {content_id} 0 R >>\nendobj\n"
            ).encode("ascii")
        )
        objects.append(
            (
                f"{content_id} 0 obj\n<< /Length {len(stream_bytes)} >>\n"
                f"stream\n"
            ).encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        )

    header = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    body = bytearray(header)
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(body))
        body.extend(obj)

    xref_pos = len(body)
    total_objs = len(objects) + 1
    body.extend(f"xref\n0 {total_objs}\n".encode("ascii"))
    body.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        body.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    body.extend(
        (
            f"trailer\n<< /Size {total_objs} /Root 1 0 R /Info 4 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    output_path.write_bytes(bytes(body))
    return output_path


def create_image_only_pdf(output_path: Path, page_count: int = 1) -> Path:
    """Create a valid PDF whose pages contain only raster images (no text layer)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    images = [Image.new("RGB", (400, 560), color=(250, 250, 250)) for _ in range(page_count)]
    try:
        images[0].save(
            output_path,
            "PDF",
            save_all=True,
            append_images=images[1:],
            resolution=150.0,
        )
    finally:
        for img in images:
            img.close()
    return output_path


def create_corrupted_pdf(output_path: Path) -> Path:
    """Create a corrupted / non-valid PDF file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(b"%PDF-1.4\nCORRUPTED_BINARY_STREAM_NO_XREF")
    return output_path


def create_encrypted_stub_pdf(output_path: Path) -> Path:
    """Create a minimal PDF declaring a Standard /Encrypt handler so PDFium flags password required."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] >>\nendobj\n"
        b"4 0 obj\n<< /Filter /Standard /V 1 /R 2 /O (00000000000000000000000000000000) "
        b"/U (00000000000000000000000000000000) /P -4 >>\nendobj\n"
        b"xref\n0 5\n"
        b"0000000000 65535 f \n"
        b"0000000009 00000 n \n"
        b"0000000058 00000 n \n"
        b"0000000115 00000 n \n"
        b"0000000188 00000 n \n"
        b"trailer\n<< /Size 5 /Root 1 0 R /Encrypt 4 0 R /ID [<0123456789ABCDEF> <0123456789ABCDEF>] >>\n"
        b"startxref\n320\n%%EOF\n"
    )
    output_path.write_bytes(content)
    return output_path
