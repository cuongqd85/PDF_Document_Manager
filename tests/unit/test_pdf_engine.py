"""Unit tests for Pypdfium2Engine (IPdfEngine) and factory."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pdf_doc_manager.domain.enums import PdfType, TextSource
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine
from tests.fixtures.pdf_factory import (
    create_corrupted_pdf,
    create_encrypted_stub_pdf,
    create_image_only_pdf,
    create_text_pdf,
)


def test_pdf_engine_factory_default_and_invalid() -> None:
    engine = create_pdf_engine("pypdfium2")
    assert isinstance(engine, Pypdfium2Engine)
    assert engine.engine_name == "pypdfium2"

    with pytest.raises(ValueError):
        create_pdf_engine("non_existent_engine")


def test_inspect_and_extract_multipage_text_pdf(tmp_path: Path) -> None:
    pdf_path = create_text_pdf(
        tmp_path / "sample_multipage.pdf",
        pages_text=[
            ["Page 1: Quyet dinh phe duyet du an", "So 125/QD-UBND"],
            ["Page 2: Kinh gui Bo Xay dung", "Noi dung chi tiet trang 2"],
            ["Page 3: Nguoi ky Nguyen Van A"],
        ],
        title="Quyet dinh 125",
        author="Van Thu",
        page_width=595,
        page_height=842,
    )
    original_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    original_mtime = pdf_path.stat().st_mtime_ns

    engine = Pypdfium2Engine()
    info = engine.inspect_document(pdf_path)

    assert info.page_count == 3
    assert info.pdf_type == PdfType.TEXT
    assert info.is_encrypted is False
    assert info.has_extractable_text is True
    assert len(info.page_sizes) == 3
    assert info.page_sizes[0] == pytest.approx((595.0, 842.0), abs=1.0)
    assert info.metadata.get("Title") == "Quyet dinh 125"
    assert info.metadata.get("Author") == "Van Thu"

    p2 = engine.extract_page_text(pdf_path, 2)
    assert p2.page_number == 2
    assert p2.text_source == TextSource.PDF_TEXT
    assert "Kinh gui Bo Xay dung" in p2.raw_text
    assert p2.page_width == pytest.approx(595.0, abs=1.0)

    all_pages = engine.extract_all_pages(pdf_path)
    assert len(all_pages) == 3
    assert "Quyet dinh phe duyet du an" in all_pages[0].raw_text
    assert "Nguoi ky Nguyen Van A" in all_pages[2].raw_text

    # Source PDF must remain untouched (strictly read-only)
    assert hashlib.sha256(pdf_path.read_bytes()).hexdigest() == original_sha
    assert pdf_path.stat().st_mtime_ns == original_mtime


def test_render_page_image_returns_png_bytes(tmp_path: Path) -> None:
    pdf_path = create_text_pdf(
        tmp_path / "render.pdf",
        pages_text=[["Render Test"]],
    )
    engine = Pypdfium2Engine()
    png_bytes = engine.render_page_image(pdf_path, 1, dpi=150)
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(png_bytes) > 100


def test_image_only_pdf_has_no_text(tmp_path: Path) -> None:
    pdf_path = create_image_only_pdf(tmp_path / "scanned.pdf", page_count=2)
    engine = Pypdfium2Engine()

    info = engine.inspect_document(pdf_path)
    assert info.page_count == 2
    assert info.pdf_type == PdfType.SCANNED
    assert info.has_extractable_text is False

    pages = engine.extract_all_pages(pdf_path)
    assert len(pages) == 2
    assert all(p.raw_text.strip() == "" for p in pages)


def test_corrupted_and_encrypted_pdf_handling(tmp_path: Path) -> None:
    corrupted = create_corrupted_pdf(tmp_path / "broken.pdf")
    encrypted = create_encrypted_stub_pdf(tmp_path / "locked.pdf")
    engine = Pypdfium2Engine()

    corrupted_info = engine.inspect_document(corrupted)
    assert corrupted_info.pdf_type == PdfType.CORRUPTED
    assert corrupted_info.error_message is not None

    encrypted_info = engine.inspect_document(encrypted)
    assert encrypted_info.pdf_type == PdfType.ENCRYPTED
    assert encrypted_info.is_encrypted is True
    assert encrypted_info.error_message is not None


def test_resource_cleanup_many_sequential_opens(tmp_path: Path) -> None:
    pdf_path = create_text_pdf(
        tmp_path / "cleanup.pdf",
        pages_text=[["Resource cleanup verification text."]],
    )
    engine = Pypdfium2Engine()
    for _ in range(25):
        info = engine.inspect_document(pdf_path)
        assert info.page_count == 1
        _ = engine.extract_all_pages(pdf_path)

    # On Windows, if any file handle leaked, unlink() would fail with PermissionError
    pdf_path.unlink()
    assert not pdf_path.exists()
