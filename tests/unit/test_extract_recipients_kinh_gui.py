"""Strict unit tests for 'Kính gửi' extraction rules (never substituting 'Nơi nhận')."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.domain.enums import ReviewStatus, TextSource, WarningCode
from pdf_doc_manager.domain.models import PageContent
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)
from pdf_doc_manager.infrastructure.extraction.recipients_parser import (
    extract_recipients_kinh_gui,
)


def test_kinh_gui_preserves_commas_semicolons_multiline_and_order() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
                "Số: 88/CV-BQLDA\n"
                "Hà Nội, ngày 18 tháng 04 năm 2026\n"
                "V/v phối hợp giải phóng mặt bằng gói thầu CP01\n"
                "Kính gửi: Bộ Giao thông vận tải, Bộ Tài chính;\n"
                "- Ủy ban nhân dân Thành phố Hà Nội;\n"
                "- Sở Tài nguyên và Môi trường Hà Nội.\n"
                "Thực hiện chỉ đạo của Thủ tướng Chính phủ, Ban Quản lý báo cáo.\n"
                "Nơi nhận:\n"
                "- Như trên;\n"
                "- Lưu VT, KH.\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    layout = analyze_document_layout(pages)
    trace, end_uncertain = extract_recipients_kinh_gui(layout)

    assert end_uncertain is False
    expected = (
        "Bộ Giao thông vận tải, Bộ Tài chính;\n"
        "- Ủy ban nhân dân Thành phố Hà Nội;\n"
        "- Sở Tài nguyên và Môi trường Hà Nội."
    )
    assert trace.current_value == expected
    assert trace.raw_extracted_value == expected
    assert "Nơi nhận" not in trace.current_value
    assert "Lưu VT" not in trace.current_value


def test_kinh_gui_handles_ocr_accent_drop() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "SO XAY DUNG\n"
                "Số: 12/CV-SXD\n"
                "Kinh gửi: Ủy ban nhân dân Quận Cầu Giấy; Phòng Quản lý đô thị.\n"
                "Căn cứ Luật Đường sắt năm 2017.\n"
            ),
            text_source=TextSource.OCR,
            ocr_confidence=0.91,
        )
    ]
    layout = analyze_document_layout(pages)
    trace, end_uncertain = extract_recipients_kinh_gui(layout)

    assert end_uncertain is False
    assert trace.current_value == "Ủy ban nhân dân Quận Cầu Giấy; Phòng Quản lý đô thị."


def test_only_noi_nhan_without_kinh_gui_returns_empty() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI\n"
                "Số: 400/QĐ-UBND\n"
                "Hà Nội, ngày 02 tháng 05 năm 2026\n"
                "QUYẾT ĐỊNH\n"
                "Về việc ban hành quy chế phối hợp\n"
                "Điều 1. Ban hành kèm theo Quyết định này quy chế.\n"
                "Nơi nhận:\n"
                "- Văn phòng Chính phủ;\n"
                "- Các Sở, ban, ngành;\n"
                "- Lưu: VT.\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    layout = analyze_document_layout(pages)
    trace, end_uncertain = extract_recipients_kinh_gui(layout)

    assert end_uncertain is False
    assert trace.raw_extracted_value is None
    assert trace.current_value is None
    assert trace.extraction_rule == "absent_kinh_gui"


def test_kinh_gui_uncertain_end_boundary_marks_review_required() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "CÔNG TY ĐƯỜNG SẮT\n"
                "Số: 19/CV-CTY\n"
                "Hà Nội, ngày 03 tháng 05 năm 2026\n"
                "V/v đề nghị cấp phép\n"
                "Kính gửi: Cục Đường sắt Việt Nam\n"
                "Phòng Kết cấu hạ tầng\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    pipeline = AdminDocumentExtractionPipeline()
    result = pipeline.extract(pages, Path("uncertain_recipients.pdf"))

    assert WarningCode.RECIPIENTS_END_UNCERTAIN.value in result.warning_codes
    assert result.field_traces["recipients_to"].review_status == ReviewStatus.REVIEW_REQUIRED
    assert result.review_status == ReviewStatus.REVIEW_REQUIRED
