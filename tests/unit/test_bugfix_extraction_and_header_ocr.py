"""Unit tests for Bug Fix: structured doc_number/date/issuer/summary, cross-validation & Review UI."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import ReviewStatus, TextSource, WarningCode
from pdf_doc_manager.domain.models import BoundingBox, PageContent
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.date_parser import (
    extract_issue_date,
    format_date_ddmmyyyy,
    parse_user_date_input,
)
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    extract_doc_number,
    has_confusable_digit_diff,
    is_valid_doc_number_structure,
)
from pdf_doc_manager.infrastructure.extraction.issuer_parser import extract_issuer
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)
from pdf_doc_manager.infrastructure.extraction.summary_parser import (
    clean_summary_ocr_artifacts,
    extract_summary,
)
from pdf_doc_manager.infrastructure.ocr.header_ocr_analyzer import (
    FieldCandidate,
    reconcile_candidates,
)
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.document_detail_dialog import DocumentDetailDialog
from tests.fixtures.pdf_factory import create_text_pdf


def test_doc_number_ignores_body_citations_and_supports_agency_split_line() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "ỦY BAN NHÂN DÂN\n"
                "TỈNH BẮC NINH\n"
                "Số:\n"
                "8291/UBND-KTN\n"
                "Bắc Ninh, ngày 29 tháng 7 năm 2026\n"
                "V/v khẩn trương hoàn thành công tác bồi thường GPMB dự án cầu đường sắt Cẩm Lý.\n"
                "Kính gửi: Sở Tài chính; Ban QLDA.\n"
                "Thực hiện Công văn số 2591/UBND-KTN ngày 22/7/2026 của Chủ tịch UBND tỉnh.\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    layout = analyze_document_layout(pages)
    dn = extract_doc_number(layout)
    assert dn.normalized_value == "8291/UBND-KTN"
    assert dn.extraction_rule == "regex_doc_number_split_line"
    assert is_valid_doc_number_structure("8291/UBND-KTN") == (True, 0.96)
    assert has_confusable_digit_diff("8291/UBND-KTN", "8221/UBND-KTN") is True


def test_doc_number_excludes_cited_2591_when_header_number_blank() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "ỦY BAN NHÂN DÂN TỈNH BẮC NINH\n"
                "Số:     /UBND-KTN\n"
                "V/v bồi thường GPMB.\n"
                "Kính gửi: Sở Tài chính.\n"
                "Căn cứ Công văn số 2591/UBND-KTN ngày 22/7/2026 của UBND tỉnh.\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    layout = analyze_document_layout(pages)
    dn = extract_doc_number(layout)
    assert dn.normalized_value is None
    assert dn.review_status == ReviewStatus.REVIEW_REQUIRED


def test_date_parser_header_formats_and_excludes_signature_and_body_dates() -> None:
    formats = [
        ("Bắc Ninh, ngày 29 tháng 7 năm 2026", "2026-07-29"),
        ("ngày 29 tháng 07 năm 2026", "2026-07-29"),
        ("29 tháng 7 năm 2026", "2026-07-29"),
        ("29/07/2026", "2026-07-29"),
        ("29/7/2026", "2026-07-29"),
    ]
    for line, expected_iso in formats:
        pages = [
            PageContent(
                page_number=1,
                raw_text=(
                    "ỦY BAN NHÂN DÂN TỈNH BẮC NINH\n"
                    "Số: 8291/UBND-KTN\n"
                    f"{line}\n"
                    "V/v hoàn thành GPMB.\n"
                    "Kính gửi: Sở Tài chính.\n"
                    "Thực hiện Công văn số 2591/UBND-KTN ngày 22/7/2026.\n"
                    "Ký bởi: UBND tỉnh Bắc Ninh\n"
                    "Thời gian ký: 30/07/2026 16:45:00\n"
                ),
                text_source=TextSource.PDF_TEXT,
            )
        ]
        tr = extract_issue_date(analyze_document_layout(pages))
        assert tr.normalized_value == expected_iso
        assert format_date_ddmmyyyy(tr.normalized_value) == "29/07/2026"

    assert parse_user_date_input("29/07/2026") == "2026-07-29"
    assert parse_user_date_input("2026-07-29") == "2026-07-29"


def test_date_parser_never_picks_digital_signature_or_cited_date() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "ỦY BAN NHÂN DÂN TỈNH BẮC NINH\n"
                "Số: .../UBND-KTN\n"
                "Bắc Ninh, ngày ... tháng ... năm 2026\n"
                "V/v khẩn trương hoàn thành GPMB\n"
                "Kính gửi: Sở Tài chính.\n"
                "Căn cứ Công văn số 2591/UBND-KTN ngày 22/7/2026.\n"
                "Ký bởi: Văn phòng UBND\n"
                "Thời gian ký: 30/07/2026 09:12:00\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    tr = extract_issue_date(analyze_document_layout(pages))
    assert tr.normalized_value is None
    assert tr.review_status == ReviewStatus.REVIEW_REQUIRED


def test_issuer_and_summary_clean_ocr_preserving_traceability() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "ỦY BAN NHÂN DÂN\n"
                "TỈNH BẮC NINH\n"
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Số: 8291/UBND-KTN\n"
                "V/v: khẩn trương hoàn thành công tác bồi thường\n"
                "GPMB dự án cầu đường sắt Cẩm Lý.\n"
                "Kính gửi: Sở Tài chính.\n"
                "Nơi nhận:\n- Lưu VT.\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    layout = analyze_document_layout(pages)
    iss = extract_issuer(layout)
    summ = extract_summary(layout)
    assert iss.current_value is not None
    assert iss.current_value.upper() == "ỦY BAN NHÂN DÂN TỈNH BẮC NINH"
    assert summ.current_value == "V/v khẩn trương hoàn thành công tác bồi thường GPMB dự án cầu đường sắt Cẩm Lý."
    assert summ.raw_extracted_value != summ.normalized_value
    assert "Nơi nhận" not in (summ.current_value or "")
    assert clean_summary_ocr_artifacts("V/v: test văn bản  , xong . Bắc Ninh, ngày 29 tháng 7 năm 2026") == "V/v test văn bản, xong."


def test_cross_validation_reconcile_resolves_8221_to_8291_and_flags_ties() -> None:
    # Case 1: full-page OCR misread 8221, focused high-DPI header OCR consensus reads 8291
    res_fixed = reconcile_candidates(
        [
            FieldCandidate("8221/UBND-KTN", "8221/UBND-KTN", "OCR_FULL_PAGE", "full", 0.78, 0.96),
            FieldCandidate("8291/UBND-KTN", "8291/UBND-KTN", "OCR_HEADER", "left:upscale", 0.93, 0.96),
            FieldCandidate("8291/UBND-KTN", "8291/UBND-KTN", "OCR_FOCUSED_STRIP", "strip_psm7", 0.96, 0.96),
        ],
        field_name="doc_number",
    )
    assert res_fixed is not None
    assert res_fixed.winning_normalized == "8291/UBND-KTN"
    assert res_fixed.has_conflict is False
    assert len(res_fixed.candidates_summary) == 2

    # Case 2: unresolved conflict between PDF_TEXT and header OCR -> must flag conflict
    res_conflict = reconcile_candidates(
        [
            FieldCandidate("8221/UBND-KTN", "8221/UBND-KTN", "PDF_TEXT", "native", 1.0, 0.96),
            FieldCandidate("8291/UBND-KTN", "8291/UBND-KTN", "OCR_HEADER", "left:none", 0.94, 0.96),
            FieldCandidate("8291/UBND-KTN", "8291/UBND-KTN", "OCR_FOCUSED_STRIP", "strip", 0.95, 0.96),
        ],
        field_name="doc_number",
    )
    assert res_conflict is not None
    assert res_conflict.has_conflict is True


def test_review_ui_per_field_status_bbox_highlight_and_ddmmyyyy_edit(
    qtbot,
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    pdf_dir = tmp_path / "docs"
    pdf_dir.mkdir()
    pdf1 = create_text_pdf(
        pdf_dir / "bac_ninh.pdf",
        [
            [
                "UY BAN NHAN DAN TINH BAC NINH",
                "So: .../UBND-KTN",
                "Bac Ninh, ngay ... thang ... nam 2026",
                "V/v khan truong hoan thanh cong tac boi thuong GPMB du an cau duong sat Cam Ly",
                "Kinh gui: So Tai chinh.",
            ]
        ],
    )
    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc = DocumentRepository(initialized_db).get_by_path(str(pdf1.resolve()))
    assert doc is not None and doc.id is not None
    ExtractionService(initialized_db).extract_document(doc.id, enable_header_ocr=False)

    win = MainWindow(initialized_db, tmp_config)
    qtbot.addWidget(win)
    win.navigate_to(MainWindow.IDX_REVIEW)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    rv = win.review_view
    assert "Bắt buộc kiểm tra" in rv._raw_labels["doc_number"].text()
    assert "Bắt buộc kiểm tra" in rv._raw_labels["issue_date"].text()

    # Jump to page with bbox highlight
    rv._field_traces["doc_number"].bbox = BoundingBox(10, 10, 200, 40, 595, 842)
    rv._jump_to_field_page("doc_number")
    qtbot.waitUntil(lambda: not rv.pdf_viewer.is_rendering(), timeout=5000)
    assert rv.pdf_viewer._last_pixmap is not None

    # User edits date in dd/mm/yyyy and doc_number, saves (locks automatically)
    rv._field_editors["doc_number"].setText("8291/UBND-KTN")  # type: ignore[attr-defined]
    rv._field_editors["issue_date"].setText("29/07/2026")  # type: ignore[attr-defined]
    assert rv._save_edits() is True

    updated = win.doc_service.get_document_detail(doc.id)
    assert updated is not None
    assert updated.document.doc_number == "8291/UBND-KTN"
    assert updated.document.issue_date == "2026-07-29"
    assert "doc_number" in updated.document.locked_fields
    assert "issue_date" in updated.document.locked_fields

    # Detail dialog 11 traceability columns
    dlg = DocumentDetailDialog(win.doc_service, doc.id, parent=win)
    qtbot.addWidget(dlg)
    assert dlg.tbl_traces.columnCount() == 11
    dlg.close()
    win.close()
