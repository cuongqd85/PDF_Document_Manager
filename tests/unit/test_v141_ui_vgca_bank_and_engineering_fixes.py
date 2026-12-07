"""v1.4.1 Regression Tests: ReviewView layout, VGCA Tier1 fix, Design/Schedule classification, and Bank letters."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.file_renamer import _slug_doc_type
from pdf_doc_manager.core.project_organizer import DEFAULT_SUBFOLDER_ROUTING_RULES
from pdf_doc_manager.domain.enums import PdfType, ReviewStatus, TextQualityStatus, TextSource
from pdf_doc_manager.domain.models import DocumentRecord, PageContent
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    build_extraction_result_from_ai_payload,
)
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    extract_doc_number,
    is_valid_doc_number_structure,
)
from pdf_doc_manager.infrastructure.extraction.document_classifier import (
    classify_engineering_document,
)
from pdf_doc_manager.infrastructure.extraction.header_field_gate import (
    Tier1Verdict,
    evaluate_stage1_needs_header_zoom,
    has_nd30_header_markers,
    is_signature_overlay_only_text,
)
from pdf_doc_manager.infrastructure.extraction.issuer_parser import extract_issuer
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.non_admin_filter import (
    assess_page1_administrative,
)
from pdf_doc_manager.infrastructure.extraction.summary_parser import (
    clean_summary_ocr_artifacts,
    extract_summary,
)
from pdf_doc_manager.infrastructure.pdf.text_quality import TextQualityChecker
from pdf_doc_manager.ui.widgets.collapsible_box import CollapsibleBox


def _make_page(text: str, *, width: float = 595.0, height: float = 842.0) -> PageContent:
    return PageContent(
        page_number=1,
        raw_text=text,
        text_source=TextSource.PDF_TEXT,
        page_width=width,
        page_height=height,
    )


def test_vgca_signature_overlay_only_triggers_ocr_and_rejects_tier1_native() -> None:
    """Scanned PDF with ONLY VGCA digital signature text must NOT be tagged TIER1_NON_ADMIN_NATIVE."""
    vgca_only_text = (
        "Người ký: BAN QUẢN LÝ DỰ ÁN HẠ TẦNG MẪU\n"
        "Email: demo@example.gov.vn\n"
        "Cơ quan: BỘ XÂY DỰNG\n"
        "Thời gian ký: 22/07/2026 11:13:02\n"
    )
    report = TextQualityChecker().evaluate_text(vgca_only_text, page_count=1)
    assert report.needs_ocr is True
    assert report.status == TextQualityStatus.LOW_TEXT
    assert is_signature_overlay_only_text(vgca_only_text) is True

    # Even if a legacy DB row has pdf_type=TEXT and needs_ocr=False, _evaluate_tier1 must REJECT to Vision AI
    legacy_doc = DocumentRecord(
        id=61,
        folder_id=1,
        folder_path="C:/demo",
        file_name="2026-07-22_VB_2591-BQLDA-DA5_Gui_UBND_Tinh.pdf",
        file_path="C:/demo/2026-07-22_VB_2591-BQLDA-DA5_Gui_UBND_Tinh.pdf",
        relative_path="2026-07-22_VB_2591-BQLDA-DA5_Gui_UBND_Tinh.pdf",
        file_size=102400,
        mtime_ns=1,
        sha256="a" * 64,
        pdf_type=PdfType.TEXT,
        needs_ocr=False,
    )
    verdict, reasons = ExtractionService._evaluate_tier1(
        legacy_doc,
        [_make_page(vgca_only_text)],
        SimpleNamespace(),  # type: ignore[arg-type]
    )
    assert verdict is Tier1Verdict.REJECT
    assert "TIER1_NON_ADMIN_NATIVE" not in reasons


def test_design_dossier_and_schedule_classification_and_routing() -> None:
    """Hồ sơ thiết kế (HSTK) and Bảng tiến độ (BTD) must classify cleanly instead of Phi văn bản."""
    # 1. Hồ sơ thiết kế (TKKT / Thuyết minh thiết kế)
    design_text = (
        "DỰ ÁN CẦU SÔNG HỒNG\n"
        "HỒ SƠ THIẾT KẾ BẢN VẼ THI CÔNG\n"
        "THUYẾT MINH THIẾT KẾ KẾT CẤU NHỊP CHÍNH\n"
        "Gói thầu XL-01 — Bước: TKBVTC\n"
    )
    p_design = _make_page(design_text)
    is_non_admin_d, _ = assess_page1_administrative(p_design, pre_ocr=False)
    assert is_non_admin_d is False

    hit_design = classify_engineering_document(
        [p_design], Path("2026-03-10_TKBVTC_Thuyet_minh_thiet_ke_cau_Song_Hong.pdf")
    )
    assert hit_design is not None
    assert hit_design.doc_type == "Hồ sơ thiết kế"
    assert hit_design.doc_type_code == "HSTK"
    assert hit_design.document_group == "Thiết kế"
    assert hit_design.summary and "THIẾT KẾ" in hit_design.summary.upper()
    assert _slug_doc_type(hit_design.doc_type) == "HSTK"

    # 2. Bảng tiến độ (Construction / Master Schedule)
    schedule_text = (
        "BẢNG TIẾN ĐỘ THI CÔNG TỔNG THỂ\n"
        "Gói thầu XL-01: Xây lắp cầu mẫu Km10+200\n"
        "Thời gian thực hiện: 18 tháng (Quý I/2026 - Quý II/2027)\n"
    )
    p_sched = _make_page(schedule_text, width=842.0, height=595.0)
    is_non_admin_s, _ = assess_page1_administrative(p_sched, pre_ocr=False)
    assert is_non_admin_s is False

    hit_sched = classify_engineering_document(
        [p_sched], Path("2026-01-02_Tien_do_thi_cong_tong_the_XL01.pdf")
    )
    assert hit_sched is not None
    assert hit_sched.doc_type == "Bảng tiến độ"
    assert hit_sched.doc_type_code == "BTD"
    assert hit_sched.document_group == "Thi công"
    assert hit_sched.summary and "TIẾN ĐỘ" in hit_sched.summary.upper()
    assert _slug_doc_type(hit_sched.doc_type) == "BTD"

    # 3. Verify Smart Project 9-folder default routing rules include both new types
    rules_by_folder = {r["subfolder_name"]: r for r in DEFAULT_SUBFOLDER_ROUTING_RULES}
    assert "Hồ sơ thiết kế" in rules_by_folder["02_Thiet_ke_Du_toan_Tham_dinh"]["doc_types"]
    assert "Bảng tiến độ" in rules_by_folder["06_Tien_do_Bao_cao_Giao_ban"]["doc_types"]


def test_bank_corporate_letter_issuer_number_and_lowercase_ai_summary() -> None:
    """Bank letters ('NGÂN HÀNG TMCP' 2 lines, 'Số 2205/2025/VPB', italic 'V/v ...') must extract cleanly."""
    bank_text = (
        "NGÂN HÀNG TMCP\n"
        "THỊNH VƯỢNG MẪU\n"
        "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
        "Độc lập - Tự do - Hạnh phúc\n"
        "Số 2205/2025/VPB\n"
        "V/v nhanh chóng khắc phục sai phạm, chuyển tiền về ngân hàng để giải tỏa thanh toán    Hà Nội, ngày 22 tháng 05 năm 2025\n"
        "Kính gửi: Công ty CP Tập đoàn Xây dựng Mẫu\n"
    )
    assert has_nd30_header_markers(bank_text) is True

    layout = analyze_document_layout([_make_page(bank_text)])
    dn_trace = extract_doc_number(layout)
    assert dn_trace.normalized_value == "2205/2025/VPB"
    ok_struct, score_struct = is_valid_doc_number_structure("2205/2025/VPB")
    assert ok_struct is True and score_struct >= 0.90

    iss_trace = extract_issuer(layout)
    assert iss_trace.current_value is not None
    assert "NGÂN HÀNG TMCP" in iss_trace.current_value.upper()
    assert "THỊNH VƯỢNG MẪU" in iss_trace.current_value.upper()

    sum_trace = extract_summary(layout)
    assert sum_trace.current_value is not None
    assert "khắc phục sai phạm" in sum_trace.current_value.lower()
    assert "Hà Nội" not in sum_trace.current_value

    # Clean AI Vision JSON returning lowercase summary (model stripped 'V/v ') must NEVER be erased!
    ai_payload = {
        "is_administrative_document": True,
        "doc_number": "2205/2025/VPB",
        "issue_date": "2025-05-22",
        "issue_date_raw": "Hà Nội, ngày 22 tháng 05 năm 2025",
        "doc_type": "Công văn",
        "issuer_name": "NGÂN HÀNG TMCP THỊNH VƯỢNG MẪU",
        "summary": "nhanh chóng khắc phục sai phạm, chuyển tiền về ngân hàng để giải tỏa tiền thanh toán cho nhà thầu",
        "recipients_to": "Công ty CP Tập đoàn Xây dựng Mẫu",
        "document_group": "Tài chính/Thanh toán",
    }
    ai_res = build_extraction_result_from_ai_payload(
        ai_payload,
        file_path=Path("2025-05-22_CV_2205-2025-VPB_Ngan_hang_phan_hoi.pdf"),
        page_count=2,
    )
    assert ai_res.summary is not None
    assert ai_res.summary.startswith("Nhanh chóng khắc phục sai phạm")
    assert "MISSING_SUMMARY" not in ai_res.warning_codes

    # Broken mid-sentence OCR fragment with inline '— Căn cứ...' is STILL rejected cleanly
    assert (
        clean_summary_ocr_artifacts(
            "hướng dẫn có liên quan. — Căn cứ Luật Xây dựng năm 2014;",
            allow_lowercase_start=True,
        )
        == ""
    )

    # Stage 2 Header Zoom MUST escalate when Stage 1 missed summary or issuer_name
    missing_summary_res = SimpleNamespace(
        review_status=ReviewStatus.REVIEW_REQUIRED,
        doc_number="2205/2025/VPB",
        issue_date="2025-05-22",
        issuer_name="NGÂN HÀNG TMCP THỊNH VƯỢNG MẪU",
        doc_type="Công văn",
        summary=None,
        field_traces={},
    )
    should_zoom, zoom_reasons = evaluate_stage1_needs_header_zoom(missing_summary_res)
    assert should_zoom is True
    assert "STAGE1_MISSING_SUMMARY" in zoom_reasons


def test_collapsible_box_escapes_single_ampersand() -> None:
    """CollapsibleBox must escape '&' -> '&&' so Qt never renders mnemonic '_' underlines."""
    _app = QApplication.instance() or QApplication([])
    box = CollapsibleBox("Cây Thư mục & Lịch sử Hoàn tác", collapsed=True)
    assert "&&" in box.toggle_button.text()
    assert box.toggle_button.text().endswith("Cây Thư mục && Lịch sử Hoàn tác")
