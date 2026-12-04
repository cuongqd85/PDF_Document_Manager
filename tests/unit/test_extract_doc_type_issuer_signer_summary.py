"""Unit tests for doc_type, issuer_name, signer, and summary extractors."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.domain.enums import ReviewStatus, TextSource, WarningCode
from pdf_doc_manager.domain.models import PageContent
from pdf_doc_manager.infrastructure.extraction.doc_type_classifier import classify_doc_type
from pdf_doc_manager.infrastructure.extraction.issuer_parser import extract_issuer
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)
from pdf_doc_manager.infrastructure.extraction.signer_parser import extract_signer
from pdf_doc_manager.infrastructure.extraction.summary_parser import extract_summary


def test_doc_type_and_issuer_with_ocr_accent_drops() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "UY BAN NHAN DAN\n"
                "THÀNH PHO HÀ NOI\n"
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Độc lập - Tự do - Hạnh phúc\n"
                "Số: 128/QD-UBND\n"
                "Hà Nội, ngày 10 tháng 04 năm 2026\n"
                "QUYÉT ĐỊNH\n"
                "Về việc phê duyệt báo cáo nghiên cứu khả thi tuyến đường sắt số 2\n"
            ),
            text_source=TextSource.OCR,
            ocr_confidence=0.90,
        )
    ]
    layout = analyze_document_layout(pages)

    summary_trace = extract_summary(layout)
    assert summary_trace.current_value is not None
    assert "phê duyệt báo cáo nghiên cứu khả thi" in summary_trace.current_value

    doc_type_trace, has_conflict = classify_doc_type(
        layout,
        doc_number_normalized="128/QĐ-UBND",
        summary_text=summary_trace.current_value,
    )
    assert doc_type_trace.current_value == "Quyết định"
    assert has_conflict is False

    issuer_trace = extract_issuer(layout)
    assert issuer_trace.current_value is not None
    assert "CỘNG HÒA" not in issuer_trace.current_value.upper()
    assert "ĐỘC LẬP" not in issuer_trace.current_value.upper()
    assert any(
        tok in issuer_trace.current_value
        for tok in ("ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI", "HÀ NOI", "THÀNH PHO")
    )


def test_doc_type_to_trinh_ocr_variant_and_cong_van_without_heading() -> None:
    pages_ttr = [
        PageContent(
            page_number=1,
            raw_text=(
                "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
                "Số: 18/TTr-BQLDA\n"
                "TO TRÌNH\n"
                "Về việc đề nghị thẩm định thiết kế kỹ thuật\n"
            ),
            text_source=TextSource.OCR,
            ocr_confidence=0.93,
        )
    ]
    layout_ttr = analyze_document_layout(pages_ttr)
    trace_ttr, conflict_ttr = classify_doc_type(layout_ttr, doc_number_normalized="18/TTR-BQLDA")
    assert trace_ttr.current_value == "Tờ trình"
    assert conflict_ttr is False

    pages_cv = [
        PageContent(
            page_number=1,
            raw_text=(
                "BỘ GIAO THÔNG VẬN TẢI\n"
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Số: 302/BGTVT-KHĐT\n"
                "Hà Nội, ngày 12 tháng 05 năm 2026\n"
                "V/v góp ý hồ sơ thiết kế cơ sở dự án đường sắt\n"
                "Kính gửi: Ủy ban nhân dân Thành phố Hà Nội.\n"
                "Bộ Giao thông vận tải có ý kiến như sau:\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    layout_cv = analyze_document_layout(pages_cv)
    summary_cv = extract_summary(layout_cv)
    trace_cv, conflict_cv = classify_doc_type(
        layout_cv,
        doc_number_normalized="302/BGTVT-KHĐT",
        summary_text=summary_cv.current_value,
    )
    assert trace_cv.current_value == "Công văn"
    assert conflict_cv is False
    assert summary_cv.current_value is not None
    assert "góp ý hồ sơ thiết kế cơ sở" in summary_cv.current_value


def test_doc_type_conflict_flags_review_required() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "BỘ XÂY DỰNG\n"
                "Số: 77/QĐ-BXD\n"
                "Hà Nội, ngày 15 tháng 03 năm 2026\n"
                "TỜ TRÌNH\n"
                "Về việc đề nghị phê duyệt quy chuẩn kỹ thuật\n"
                "Kính gửi: Thủ tướng Chính phủ.\n"
                "Nội dung trình duyệt.\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    pipeline = AdminDocumentExtractionPipeline()
    result = pipeline.extract(pages, Path("conflict.pdf"))

    assert WarningCode.DOC_TYPE_CONFLICT.value in result.warning_codes
    assert result.field_traces["doc_type"].review_status == ReviewStatus.REVIEW_REQUIRED
    assert result.review_status == ReviewStatus.REVIEW_REQUIRED


def test_extract_signer_name_and_title() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "CÔNG TY TƯ VẤN THIẾT KẾ ĐƯỜNG SẮT\n"
                "Số: 55/BC-TVĐS\n"
                "BÁO CÁO\n"
                "Về việc hoàn thành khảo sát địa hình.\n"
                "KT. GIÁM ĐỐC\n"
                "PHÓ GIÁM ĐỐC\n"
                "(Đã ký)\n"
                "Trần Minh Quân\n"
                "Nơi nhận:\n"
                "- Như trên;\n"
                "- Lưu: VT.\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    layout = analyze_document_layout(pages)
    signer_trace, signer_title = extract_signer(layout)

    assert signer_trace.current_value == "Trần Minh Quân"
    assert signer_title is not None
    assert "GIÁM ĐỐC" in signer_title.upper()
