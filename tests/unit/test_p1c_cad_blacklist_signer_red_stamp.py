"""Unit tests for P1-C refinements: CAD A0/A1 clamp & fast-skip, 15s timeout, issuer blacklist, font checks, and red-stamp signer recovery."""

from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from pdf_doc_manager.config import OcrConfig
from pdf_doc_manager.domain.enums import OcrMode, OcrStatus, ReviewStatus, TextQualityStatus, TextSource
from pdf_doc_manager.domain.models import (
    BoundingBox,
    DocumentRecord,
    ExtractionResult,
    OcrPageResult,
    OcrRuntimeStatus,
    PageContent,
    PageTextBlock,
)
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.main_doc_ocr_orchestrator import MainDocumentOcrOrchestrator
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.issuer_parser import (
    extract_issuer,
    is_blacklisted_issuer,
)
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.non_admin_filter import (
    assess_page1_administrative,
    compute_garbage_or_single_char_ratio,
    is_large_format_cad_page,
)
from pdf_doc_manager.infrastructure.ocr.preprocessor import ImagePreprocessor
from pdf_doc_manager.infrastructure.ocr.signer_red_stamp_recovery import (
    isolate_red_channel_for_dark_ink,
    recover_signer_under_red_stamp,
)
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import (
    HARD_MAX_TIMEOUT_SECONDS,
    TesseractOcrEngine,
)
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import (
    DEFAULT_MAX_RENDER_DIMENSION,
    Pypdfium2Engine,
)
from pdf_doc_manager.infrastructure.pdf.text_quality import TextQualityChecker
from tests.fixtures.ocr_fixtures import create_clean_document_image_bytes


def _write_custom_page_pdf(
    path: Path,
    *,
    width_pt: float,
    height_pt: float,
    text_lines: list[str] | None = None,
) -> Path:
    """Create a valid minimal single-page PDF with exact MediaBox dimensions and optional text."""
    stream_parts = ["BT", "/F1 12 Tf", "36 100 Td"]
    for idx, line in enumerate(text_lines or []):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if idx > 0:
            stream_parts.append("0 -16 Td")
        stream_parts.append(f"({escaped}) Tj")
    stream_parts.append("ET")
    stream_bytes = "\n".join(stream_parts).encode("latin-1", errors="replace")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt:.0f} {height_pt:.0f}] "
            f"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ).encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        ),
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj_num, body in enumerate(objects, start=1):
        offsets.append(len(buf))
        buf.extend(f"{obj_num} 0 obj\n".encode("ascii"))
        buf.extend(body)
        buf.extend(b"\nendobj\n")
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    path.write_bytes(bytes(buf))
    return path


def test_a0_render_dimension_clamped_and_15s_hard_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-C #1: A0 PDF renders clamp longest edge <= 2800px; Tesseract enforces hard 15s cap."""
    a0_pdf = _write_custom_page_pdf(
        tmp_path / "sheet_a0.pdf",
        width_pt=2384.0,
        height_pt=3370.0,
        text_lines=["BAN VE A0 1:500"],
    )
    pdf_eng = Pypdfium2Engine()
    bgr = pdf_eng.render_page_bgr(a0_pdf, 1, dpi=300)
    h, w = bgr.shape[:2]
    assert max(h, w) <= DEFAULT_MAX_RENDER_DIMENSION == 2800
    assert h > w
    assert abs((w / h) - (2384.0 / 3370.0)) < 0.02

    # ImagePreprocessor enforces <= 2800px when max_dimension=2800 and <= 3600px by default
    pre = ImagePreprocessor(max_dimension=2800)
    huge = np.full((3600, 4200, 3), 255, dtype=np.uint8)
    clamped = pre._clamp_size(huge)
    assert max(clamped.shape[:2]) <= 2800
    assert max(ImagePreprocessor()._clamp_size(huge).shape[:2]) <= 3600

    # OcrConfig defaults to 15s and TesseractOcrEngine caps larger values to 15s
    assert OcrConfig().timeout_seconds == 15
    assert HARD_MAX_TIMEOUT_SECONDS == 15

    fake_exe = tmp_path / "tesseract.exe"
    fake_exe.write_bytes(b"stub")
    tessdata = tmp_path / "tessdata"
    tessdata.mkdir()
    (tessdata / "vie.traineddata").write_bytes(b"vie")
    (tessdata / "eng.traineddata").write_bytes(b"eng")

    ocr_eng = TesseractOcrEngine(
        tesseract_cmd=str(fake_exe),
        tessdata_dir=str(tessdata),
        timeout_seconds=120,
    )
    assert ocr_eng.timeout_seconds == 15

    seen_timeouts: list[int] = []

    def fake_run(args, *, input_bytes=None, timeout=15):
        if "--version" in args:
            return subprocess.CompletedProcess(args, 0, b"tesseract 5.5.3\n", b"")
        if "--list-langs" in args:
            return subprocess.CompletedProcess(args, 0, b"List of available languages (2):\nvie\neng\n", b"")
        seen_timeouts.append(timeout)
        raise subprocess.TimeoutExpired(cmd=args, timeout=timeout)

    monkeypatch.setattr(ocr_eng, "_run_subprocess", fake_run)
    res = ocr_eng.ocr_image(create_clean_document_image_bytes(), page_number=1, language="vie+eng")
    assert seen_timeouts == [15]
    assert res.status == OcrStatus.FAILED
    assert "15" in (res.error_message or "")


def test_a0_cad_and_high_garbage_skipped_before_corrupt_font_fallback_ocr(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    """P1-C #1: Oversized A0 CAD PDFs and >35% garbage CAD sheets skip to SKIPPED_NON_TEXT with 0 OCR."""
    a0_cad = _write_custom_page_pdf(
        tmp_path / "BDTK FULL DU AN-A0 DAI.pdf",
        width_pt=3370.0,
        height_pt=2384.0,
        text_lines=["Ngay 06 thang 01 nam 2026 | Ty le 1:500 | Km24+134 a b c \\ | ~"],
    )
    is_na_a0, reason_a0 = assess_page1_administrative(
        PageContent(
            page_number=1,
            raw_text="Ngay 06 thang 01 nam 2026 Ty le 1:500 Km24+134 a b c \\ | ~",
            page_width=3370.0,
            page_height=2384.0,
        ),
        pre_ocr=True,
    )
    assert is_na_a0 is True
    assert "large_format_cad_page" in reason_a0
    assert is_large_format_cad_page(PageContent(page_number=1, raw_text="", page_width=3370.0, page_height=2384.0)) is True
    assert compute_garbage_or_single_char_ratio("a b c \\ | ~ 1:500 Km1+200") > 0.35

    ScanService(initialized_db).scan_folder_path(tmp_path)
    doc = DocumentRepository(initialized_db).get_by_path(str(a0_cad.resolve()))
    assert doc is not None and doc.id is not None

    ocr_calls = {"count": 0}

    class _SpyOcr:
        engine_name = "tesseract"

        def check_status(self, *, force_refresh: bool = False) -> OcrRuntimeStatus:
            return OcrRuntimeStatus(
                engine_name="tesseract",
                is_installed=True,
                executable_path="tesseract.exe",
                tessdata_dir="tessdata",
                available_languages=["vie", "eng"],
                has_vie=True,
                has_eng=True,
                is_ready=True,
            )

        def is_available(self, language: str = "vie+eng") -> bool:
            return True

        def ocr_image(self, image_bytes: bytes, **kwargs) -> OcrPageResult:
            ocr_calls["count"] += 1
            return OcrPageResult(
                page_number=1,
                text="SHOULD NOT RUN",
                mean_confidence=0.9,
                engine_name="tesseract",
                language="vie+eng",
                status=OcrStatus.SUCCESS,
            )

    spy_ocr = _SpyOcr()
    res, run = ExtractionService(initialized_db).extract_document_with_main_doc_ocr(
        doc.id,
        ocr_engine=spy_ocr,  # type: ignore[arg-type]
        ocr_mode=OcrMode.AUTO,
    )
    assert ocr_calls["count"] == 0
    assert run is None
    assert res.review_status == ReviewStatus.SKIPPED_NON_TEXT
    assert res.doc_type == "Phi văn bản"


def test_issuer_blacklist_and_legitimate_vietnam_agencies() -> None:
    """P1-C #2: Block mottos/dates/CAD garbage as issuer while preserving legitimate Việt Nam agencies."""
    blocked_samples = [
        "Độc lập – Tự do – Hạnh phúc",
        "Độc lập - Tự do = Hạnh phúc",
        "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM",
        "Kính gửi: UBND tỉnh Bắc Ninh",
        "KM24+134 tuyến đường sắt kép",
        "Sr OW See re ee \\ WWwwAa",
        "an eS NS su :",
        "Tại bi. gon ail yd any i",
        "Ngày 06 tháng 01 năm 2026",
        "STT 12 Vướng mắc GPMB",
    ]
    for sample in blocked_samples:
        assert is_blacklisted_issuer(sample) is True, f"Expected blacklist hit for: {sample}"

    valid_samples = [
        "Cục Đường sắt Việt Nam",
        "Tổng công ty Đường sắt Việt Nam",
        "Ban Quản lý dự án Đường sắt",
        "Ủy ban nhân dân tỉnh Bắc Ninh",
        "Huyện Lục Nam",
    ]
    for valid in valid_samples:
        assert is_blacklisted_issuer(valid) is False, f"Unexpected blacklist hit for: {valid}"

    # Full layout extraction refuses motto-only header and returns None instead of Độc lập – Tự do – Hạnh phúc
    motto_only_page = PageContent(
        page_number=1,
        raw_text=(
            "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
            "Độc lập – Tự do – Hạnh phúc\n"
            "Ngày 06 tháng 01 năm 2026\n"
            "THÔNG BÁO KẾT LUẬN\n"
            "V/v Kiểm tra hiện trường dự án\n"
        ),
        text_source=TextSource.OCR,
    )
    tr_motto = extract_issuer(analyze_document_layout([motto_only_page]))
    assert tr_motto.current_value is None

    # Legitimate "Cục Đường sắt Việt Nam" extracts properly
    cuc_page = PageContent(
        page_number=1,
        raw_text=(
            "BỘ XÂY DỰNG\n"
            "CỤC ĐƯỜNG SẮT VIỆT NAM\n"
            "Số: 123/CĐSVN-QLXD\n"
        ),
        text_source=TextSource.PDF_TEXT,
    )
    tr_cuc = extract_issuer(analyze_document_layout([cuc_page]))
    assert tr_cuc.current_value is not None
    assert "ĐƯỜNG SẮT VIỆT NAM" in tr_cuc.current_value.upper()


def test_text_quality_catches_corrupt_font_admin_phrases() -> None:
    """P1-C #2: Detect mangled uppercase Vietnamese font text like 'BAN QUAN IS DV AN'."""
    checker = TextQualityChecker()
    corrupt_sample = (
        "BO GIAO THONG VAN TAI\n"
        "BAN QUAN IS DV AN DUONG SAT\n"
        "Kinh gui: UBND TINH BAC NINH va XA CAM LY ve tien do GPMB.\n"
    )
    report = checker.evaluate_text(corrupt_sample, page_count=1)
    assert report.status == TextQualityStatus.ENCODING_ERROR
    assert report.needs_ocr is True


def test_red_stamp_channel_isolates_ink_and_recovers_signer_name(
    tmp_path: Path,
) -> None:
    """P1-C #3: Red channel lifts red seal overlay and recovers signer_name under stamp."""
    dummy_pdf = _write_custom_page_pdf(
        tmp_path / "signed_doc.pdf",
        width_pt=595.0,
        height_pt=842.0,
        text_lines=["CONG VAN", "KT. GIAM DOC", "PHO GIAM DOC"],
    )

    # Synthetic white signature box: dark ink pixels (BGR 15,15,15) overlaid by deep red seal (BGR 20,20,225)
    bgr = np.full((300, 600, 3), 255, dtype=np.uint8)
    # Dark ink rectangle simulating text stroke
    bgr[100:120, 360:420] = (15, 15, 15)
    # Bright red stamp ring over adjacent area (pure red seal ink, not touching dark text center)
    bgr[70:95, 360:440] = (20, 20, 225)

    cleaned = isolate_red_channel_for_dark_ink(bgr, upscale_factor=1.0)
    # Red stamp pixels should be lifted close to white while dark text remains very dark
    red_region_mean = float(np.mean(cleaned[72:92, 365:435]))
    dark_region_mean = float(np.mean(cleaned[102:118, 365:415]))
    assert red_region_mean > 200.0
    assert dark_region_mean < 60.0

    # End-to-end recover_signer_under_red_stamp with mock OCR returning recovered name under red stamp
    class _SignerSpyOcr:
        engine_name = "tesseract"

        def is_available(self, language: str = "vie+eng") -> bool:
            return True

        def ocr_image(self, image_bytes: bytes, page_number: int = 2, **kwargs) -> OcrPageResult:
            assert image_bytes
            return OcrPageResult(
                page_number=page_number,
                text="KT. GIÁM ĐỐC\nPHÓ GIÁM ĐỐC\nNguyễn Văn An",
                mean_confidence=0.91,
                blocks=[
                    PageTextBlock(text="KT.", confidence=0.92, bbox=BoundingBox(50, 20, 90, 45, 500, 400)),
                    PageTextBlock(text="GIÁM", confidence=0.92, bbox=BoundingBox(95, 20, 150, 45, 500, 400)),
                    PageTextBlock(text="ĐỐC", confidence=0.92, bbox=BoundingBox(155, 20, 205, 45, 500, 400)),
                    PageTextBlock(text="PHÓ", confidence=0.91, bbox=BoundingBox(60, 55, 105, 80, 500, 400)),
                    PageTextBlock(text="GIÁM", confidence=0.91, bbox=BoundingBox(110, 55, 165, 80, 500, 400)),
                    PageTextBlock(text="ĐỐC", confidence=0.91, bbox=BoundingBox(170, 55, 220, 80, 500, 400)),
                    PageTextBlock(text="Nguyễn", confidence=0.89, bbox=BoundingBox(70, 180, 140, 210, 500, 400)),
                    PageTextBlock(text="Văn", confidence=0.89, bbox=BoundingBox(145, 180, 185, 210, 500, 400)),
                    PageTextBlock(text="An", confidence=0.89, bbox=BoundingBox(190, 180, 225, 210, 500, 400)),
                ],
                engine_name="tesseract",
                language="vie+eng",
                status=OcrStatus.SUCCESS,
            )

    last_page = PageContent(
        page_number=2,
        raw_text="Nơi nhận:\n- Như trên.\nKT. GIÁM ĐỐC\nPHÓ GIÁM ĐỐC\n",
        text_source=TextSource.OCR,
        page_width=595.0,
        page_height=842.0,
    )
    initial_res = ExtractionResult(
        doc_number="12/BQLDAĐS-DA5",
        issue_date="2026-01-06",
        doc_type="Công văn",
        issuer_name="Ban Quản lý dự án Đường sắt",
        summary="Về tình hình mặt bằng",
        signer_name=None,
        signer_title="PHÓ GIÁM ĐỐC",
        review_status=ReviewStatus.NEEDS_REVIEW,
    )
    full_page_bgr = np.full((1200, 800, 3), 255, dtype=np.uint8)
    recovered = recover_signer_under_red_stamp(
        dummy_pdf,
        last_page,
        initial_res,
        pdf_engine=Pypdfium2Engine(),
        ocr_engine=_SignerSpyOcr(),  # type: ignore[arg-type]
        ocr_config=OcrConfig(),
        pre_rendered_bgr=full_page_bgr,
    )
    assert recovered.signer_name == "Nguyễn Văn An"
    assert "signer_name" in recovered.field_traces
    assert recovered.field_traces["signer_name"].extraction_rule == "red_stamp_channel_recovery"
