"""Unit and integration tests for the 4 P1-A real-world accuracy & fast-skip rules."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.main_doc_ocr_orchestrator import (
    MainDocumentOcrOrchestrator,
)
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import (
    OcrMode,
    OcrStatus,
    ReviewStatus,
    TextQualityStatus,
    TextSource,
    WarningCode,
)
from pdf_doc_manager.domain.models import (
    BoundingBox,
    OcrPageResult,
    OcrRuntimeStatus,
    PageContent,
    PageTextBlock,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    extract_blank_doc_number_suffix,
    extract_doc_number,
)
from pdf_doc_manager.infrastructure.extraction.issuer_parser import extract_issuer
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.non_admin_filter import (
    assess_page1_administrative,
)
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)
from pdf_doc_manager.infrastructure.ocr.header_ocr_analyzer import HeaderOcrAnalyzer
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine
from pdf_doc_manager.infrastructure.pdf.text_quality import TextQualityChecker
from tests.fixtures.pdf_factory import create_image_only_pdf, create_text_pdf


class _FakeOcrEngine:
    """Deterministic fake OCR engine tracking which pages/regions were OCR'd."""

    def __init__(self, page_texts: dict[int, str], header_text: str = "") -> None:
        self.engine_name = "fake-tesseract"
        self.page_texts = page_texts
        self.header_text = header_text
        self.calls: list[int] = []

    def check_status(self) -> OcrRuntimeStatus:
        return OcrRuntimeStatus(
            engine_name=self.engine_name,
            is_installed=True,
            is_ready=True,
            version="5.5.3",
            has_vie=True,
            has_eng=True,
        )

    def is_available(self, language: str = "vie+eng") -> bool:
        return True

    def ocr_image(
        self,
        image_bytes: bytes,
        *,
        page_number: int = 1,
        psm: int | None = None,
        **kwargs,
    ) -> OcrPageResult:
        self.calls.append(page_number)
        txt = self.header_text if (psm in (6, 7) and self.header_text) else self.page_texts.get(page_number, "")
        blocks = [
            PageTextBlock(
                text=line,
                confidence=0.95,
                bbox=BoundingBox(100, 100 + idx * 30, 500, 125 + idx * 30, 1654, 2339),
            )
            for idx, line in enumerate(txt.splitlines())
            if line.strip()
        ]
        return OcrPageResult(
            page_number=page_number,
            text=txt,
            mean_confidence=0.95,
            status=OcrStatus.SUCCESS,
            engine_name=self.engine_name,
            blocks=blocks,
        )


def test_rule1_corrupt_tcvn3_vni_font_detection_and_ocr_fallback(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rule 1: Text layers with TCVN3/VNI font corruption (e.g. BANQUANLYDI/, B~c) force OCR fallback."""
    checker = TextQualityChecker()

    corrupt_tcvn3 = (
        "BO XAY DUNG BANQUANLYDI/ DUONG SAT\n"
        "UBND Tinh B~c Ninh\n"
        "So: 12/BQLDADS-DA5\n"
        "V/v trien khai du an\n"
    )
    rep1 = checker.evaluate_text(corrupt_tcvn3, page_count=1)
    assert rep1.status == TextQualityStatus.ENCODING_ERROR
    assert rep1.needs_ocr is True

    corrupt_vni = (
        "CO6NG HO2A XA4 HO6I CHU3 NGHI4A VIE6T NAM\n"
        "Ban Qua3n ly1 du7 a1n d9u7o72ng sa81t\n"
        "Co6ng va8n so61 12/BQLDADS-DA5\n"
    )
    rep2 = checker.evaluate_text(corrupt_vni, page_count=1)
    assert rep2.status == TextQualityStatus.ENCODING_ERROR
    assert rep2.needs_ocr is True

    # Low UTF-8 accent density in a substantial Vietnamese administrative text also triggers ENCODING_ERROR
    partial_unaccented = (
        "ỦY BAN NHÂN DÂN\n"
        + " ".join(
            ["Cong van so 12 ngay thang nam ve viec trien khai ke hoach du an xay dung tinh thanh pho"]
            * 4
        )
    )
    rep3 = checker.evaluate_text(partial_unaccented, page_count=1)
    assert rep3.status == TextQualityStatus.ENCODING_ERROR
    assert rep3.needs_ocr is True

    # End-to-end: PDF whose native text layer contains corrupt font symbols must NOT use Fast Path
    pdf_dir = tmp_path / "corrupt_font_pdf"
    pdf_dir.mkdir()
    pdf_path = create_text_pdf(
        pdf_dir / "corrupt_tcvn3.pdf",
        [
            [
                "BO XAY DUNG",
                "BANQUANLYDI/",
                "UBND Tinh B~c Ninh",
                "So: 12/BQLDADS-DA5",
                "Ha Noi, ngay 06 thang 01 nam 2026",
            ]
        ],
    )
    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc = DocumentRepository(initialized_db).get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    # Even if a caller directly invokes HeaderOcrAnalyzer check on corrupt PDF_TEXT, it forces OCR
    corrupt_p1 = PageContent(page_number=1, raw_text=corrupt_tcvn3, text_source=TextSource.PDF_TEXT)
    dummy_res = AdminDocumentExtractionPipeline().extract([corrupt_p1], pdf_path)
    should_hdr, reasons_hdr = HeaderOcrAnalyzer.should_run_header_ocr(corrupt_p1, dummy_res)
    assert should_hdr is True
    assert "CORRUPT_TEXT_LAYER_FONT" in reasons_hdr

    clean_utf8_p1 = (
        "BỘ XÂY DỰNG\n"
        "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
        "Số: 12/BQLDAĐS-DA5\n"
        "Hà Nội, ngày 06 tháng 01 năm 2026\n"
        "V/v triển khai công tác giải phóng mặt bằng\n"
        "Kính gửi: UBND tỉnh Bắc Ninh.\n"
    )
    fake_ocr = _FakeOcrEngine({1: clean_utf8_p1}, header_text=clean_utf8_p1)
    orch = MainDocumentOcrOrchestrator(
        initialized_db,
        ocr_config=tmp_config.ocr,
        pdf_engine=Pypdfium2Engine(),
        ocr_engine=fake_ocr,
    )
    pages, _, run = orch.prepare_main_document_pages(doc, mode=OcrMode.AUTO)
    assert run is not None
    assert fake_ocr.calls == [1]
    assert pages[0].text_source == TextSource.OCR
    assert "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT" in pages[0].raw_text


def test_rule2_handwritten_doc_number_blank_gap_and_header_ocr(tmp_path: Path) -> None:
    """Rule 2: Handwritten prefix + printed suffix ('Số: 12 /BQLDAĐS-DA5' or 'Số:   /BQLDAĐS-DA5')."""
    # Direct parsing of spaced handwritten prefix before '/'
    p_spaced = PageContent(
        page_number=1,
        raw_text="BỘ XÂY DỰNG\nBAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\nSố:   12 /BQLDAĐS-DA5\nV/v giải phóng mặt bằng\n",
        text_source=TextSource.OCR,
        ocr_confidence=0.92,
    )
    tr_spaced = extract_doc_number(analyze_document_layout([p_spaced]))
    assert tr_spaced.normalized_value == "12/BQLDAĐS-DA5"
    assert tr_spaced.current_value == "12/BQLDAĐS-DA5"

    p_dots = PageContent(
        page_number=1,
        raw_text="Số: ..12.. / BQLDAĐS - DA5\n",
        text_source=TextSource.OCR,
        ocr_confidence=0.90,
    )
    tr_dots = extract_doc_number(analyze_document_layout([p_dots]))
    assert tr_dots.normalized_value == "12/BQLDAĐS-DA5"
    assert tr_dots.current_value == "12/BQLDAĐS-DA5"

    # Blank text layer "Số:   /BQLDAĐS-DA5" must force Header OCR on top-left and recover handwritten "12/BQLDAĐS-DA5"
    pdf_path = create_text_pdf(
        tmp_path / "handwritten_blank.pdf",
        [
            [
                "BO XAY DUNG",
                "BAN QUAN LY DU AN DUONG SAT",
                "So:        /BQLDADS-DA5",
                "Ha Noi, ngay 06 thang 01 nam 2026",
                "V/v de nghi phoi hop thuc hien du an",
            ]
        ],
    )
    p_blank = PageContent(
        page_number=1,
        raw_text=(
            "BỘ XÂY DỰNG\n"
            "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
            "Số:       /BQLDAĐS-DA5\n"
            "Hà Nội, ngày 06 tháng 01 năm 2026\n"
            "V/v đề nghị phối hợp thực hiện dự án.\n"
        ),
        text_source=TextSource.PDF_TEXT,
    )
    assert extract_blank_doc_number_suffix(p_blank.raw_text) == "BQLDAĐS-DA5"
    init_res = AdminDocumentExtractionPipeline().extract([p_blank], pdf_path)
    should_hdr, reasons = HeaderOcrAnalyzer.should_run_header_ocr(p_blank, init_res)
    assert should_hdr is True
    assert any(r in reasons for r in ("BLANK_DOC_NUMBER_PLACEHOLDER", "MISSING_DOC_NUMBER"))

    fake_ocr = _FakeOcrEngine(
        {1: ""},
        header_text="BỘ XÂY DỰNG\nBAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\nSố: 12 /BQLDAĐS-DA5\n",
    )
    analyzer = HeaderOcrAnalyzer(pdf_engine=Pypdfium2Engine(), ocr_engine=fake_ocr)
    reconciled = analyzer.analyze_and_reconcile(pdf_path, p_blank, init_res)
    assert reconciled.doc_number_normalized == "12/BQLDAĐS-DA5"
    assert reconciled.doc_number == "12/BQLDAĐS-DA5"
    assert fake_ocr.calls


def test_rule3_decree30_two_level_issuing_agency() -> None:
    """Rule 3: Prefer line-2 direct issuing agency under Decree 30/2020/ND-CP instead of governing ministry."""
    # Case A: Ministry + Subordinate BQLDA in dictionary
    pages_bqlda = [
        PageContent(
            page_number=1,
            raw_text=(
                "BỘ XÂY DỰNG\n"
                "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Độc lập - Tự do - Hạnh phúc\n"
                "Số: 12/BQLDAĐS-DA5\n"
                "Hà Nội, ngày 06 tháng 01 năm 2026\n"
            ),
            text_source=TextSource.OCR,
            ocr_confidence=0.94,
        )
    ]
    tr_a = extract_issuer(analyze_document_layout(pages_bqlda))
    assert tr_a.current_value == "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"
    assert tr_a.review_status == ReviewStatus.AUTO_VERIFIED

    # Case B: Ministry + wrapped 2-line direct issuing agency
    pages_wrapped = [
        PageContent(
            page_number=1,
            raw_text=(
                "BỘ GIAO THÔNG VẬN TẢI\n"
                "BAN QUẢN LÝ DỰ ÁN\n"
                "ĐƯỜNG SẮT\n"
                "Số: 12/BQLDAĐS-DA5\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    tr_b = extract_issuer(analyze_document_layout(pages_wrapped))
    assert tr_b.current_value == "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"

    # Case C: Governing UBND province + non-dictionary subordinate Chi cục -> keep line 2/3 Chi cục
    pages_sub_non_dict = [
        PageContent(
            page_number=1,
            raw_text=(
                "ỦY BAN NHÂN DÂN TỈNH BẮC NINH\n"
                "CHI CỤC QUẢN LÝ ĐẤT ĐAI\n"
                "Số: 15/CCQLĐĐ-NV\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    tr_c = extract_issuer(analyze_document_layout(pages_sub_non_dict))
    assert tr_c.current_value == "CHI CỤC QUẢN LÝ ĐẤT ĐAI"
    assert tr_c.extraction_rule == "decree30_subordinate_issuer"

    # Case D: Two-line single UBND + locality must still combine properly
    pages_ubnd_bn = [
        PageContent(
            page_number=1,
            raw_text=(
                "ỦY BAN NHÂN DÂN\n"
                "TỈNH BẮC NINH\n"
                "Số: 8291/UBND-KTN\n"
            ),
            text_source=TextSource.OCR,
            ocr_confidence=0.95,
        )
    ]
    tr_d = extract_issuer(analyze_document_layout(pages_ubnd_bn))
    assert tr_d.current_value == "ỦY BAN NHÂN DÂN TỈNH BẮC NINH"


def test_rule4_non_administrative_page1_fast_skip_and_manual_override(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rule 4: Non-administrative PDFs (drawings/photos) stop on Page 1 with SKIPPED_NON_TEXT and skip later runs."""
    is_non_admin_draw, _ = assess_page1_administrative(
        PageContent(
            page_number=1,
            raw_text="MAT BANG TONG THE TUYEN A-A B-B TY LE 1:500 KM12+500 D300",
            text_source=TextSource.OCR,
        )
    )
    assert is_non_admin_draw is True

    is_non_admin_doc, _ = assess_page1_administrative(
        PageContent(
            page_number=1,
            raw_text="Kính gửi: Sở Xây dựng",
            text_source=TextSource.OCR,
        )
    )
    assert is_non_admin_doc is False

    # Build a 5-page scanned/image PDF (no native text layer -> triggers OCR on page 1)
    pdf_dir = tmp_path / "non_admin_docs"
    pdf_dir.mkdir()
    pdf_path = create_image_only_pdf(pdf_dir / "site_drawing_5p.pdf", page_count=5)

    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc_repo = DocumentRepository(initialized_db)
    doc = doc_repo.get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    fake_ocr = _FakeOcrEngine(
        {
            1: "A-A B-B 1:500 KM12+500 MAT BANG",
            2: "Page 2 image",
            3: "Page 3 image",
            4: "Page 4 image",
            5: "Page 5 image",
        }
    )
    hdr_calls = {"count": 0}
    orig_analyze = HeaderOcrAnalyzer.analyze_and_reconcile

    def _spy_hdr(self, *args, **kwargs):
        hdr_calls["count"] += 1
        return orig_analyze(self, *args, **kwargs)

    monkeypatch.setattr(HeaderOcrAnalyzer, "analyze_and_reconcile", _spy_hdr)

    ext_svc = ExtractionService(initialized_db)
    res, run = ext_svc.extract_document_with_main_doc_ocr(
        doc.id,
        ocr_config=tmp_config.ocr,
        pdf_engine=Pypdfium2Engine(),
        ocr_engine=fake_ocr,
        ocr_mode=OcrMode.AUTO,
    )

    # Stopped immediately after Page 1 without OCRing pages 2..5 or running HeaderOcrAnalyzer
    assert fake_ocr.calls == [1]
    assert hdr_calls["count"] == 0
    assert run is not None and run.ocr_pages_count == 1
    assert res.review_status == ReviewStatus.SKIPPED_NON_TEXT
    assert res.doc_type == "Phi văn bản"
    assert WarningCode.NON_ADMINISTRATIVE_PDF.value in res.warning_codes

    saved = doc_repo.get_by_id(doc.id)
    assert saved is not None
    assert saved.review_status == ReviewStatus.SKIPPED_NON_TEXT
    assert saved.needs_ocr is False

    # Subsequent automatic extraction run skips completely (0 OCR calls, 0 runs)
    fake_ocr.calls.clear()
    res_again, run_again = ext_svc.extract_document_with_main_doc_ocr(
        doc.id,
        ocr_config=tmp_config.ocr,
        pdf_engine=Pypdfium2Engine(),
        ocr_engine=fake_ocr,
        ocr_mode=OcrMode.AUTO,
    )
    assert run_again is None
    assert fake_ocr.calls == []
    assert res_again.review_status == ReviewStatus.SKIPPED_NON_TEXT

    # Manual override (OCR_ALL / FORCE_ALL) bypasses fast-skip when user explicitly requests full OCR
    res_forced, run_forced = ext_svc.extract_document_with_main_doc_ocr(
        doc.id,
        ocr_config=tmp_config.ocr,
        pdf_engine=Pypdfium2Engine(),
        ocr_engine=fake_ocr,
        ocr_mode=OcrMode.FORCE_ALL,
        force_reextract=True,
    )
    assert run_forced is not None
    assert set(fake_ocr.calls) >= {1, 2, 3, 4, 5}
    assert res_forced.review_status != ReviewStatus.SKIPPED_NON_TEXT
