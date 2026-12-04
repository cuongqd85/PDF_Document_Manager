"""Unit tests for Vietnamese administrative document number and issue date extractors."""

from __future__ import annotations

from datetime import date

from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import ReviewStatus, TextSource, WarningCode
from pdf_doc_manager.domain.models import PageContent
from pdf_doc_manager.domain.validation import DocumentCrossValidator
from pdf_doc_manager.infrastructure.extraction.date_parser import extract_issue_date
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    extract_doc_number,
    normalize_doc_number,
)
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)


def test_extract_doc_number_labeled_and_normalized() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI\n"
                "Số: 125/QĐ-UBND\n"
                "QUYẾT ĐỊNH\n"
                "Về việc phê duyệt dự án\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    layout = analyze_document_layout(pages)
    trace = extract_doc_number(layout)

    assert trace.raw_extracted_value == "125/QĐ-UBND"
    assert trace.normalized_value == "125/QĐ-UBND"
    assert trace.current_value == "125/QĐ-UBND"
    assert trace.extraction_rule == "regex_doc_number_labeled"
    assert trace.source_page == 1
    assert trace.review_status == ReviewStatus.AUTO_VERIFIED


def test_extract_doc_number_ocr_qd_preserves_raw_and_normalizes() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "BO GIAO THONG VAN TAI\n"
                "SỐ: 268/QD-BGTVT\n"
                "Ha Noi, ngay 05 thang 03 nam 2026\n"
                "QUYÉT ĐỊNH\n"
            ),
            text_source=TextSource.OCR,
            ocr_confidence=0.92,
        )
    ]
    layout = analyze_document_layout(pages)
    trace = extract_doc_number(layout)

    assert trace.raw_extracted_value == "268/QD-BGTVT"
    assert trace.normalized_value == "268/QĐ-BGTVT"
    assert trace.confidence_breakdown is not None
    assert trace.confidence_breakdown.ocr_confidence == 0.92


def test_normalize_doc_number_variants() -> None:
    assert normalize_doc_number(" 12 / 2026 / HĐ - BQL ") == "12/2026/HĐ-BQL"
    assert normalize_doc_number("O45/qd-ubnd") == "045/QĐ-UBND"


def test_missing_or_blank_doc_number_requires_review() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text="BAN QUẢN LÝ DỰ ÁN\nSố: ..../CV-BQLDA\nKính gửi: Sở Kế hoạch\n",
            text_source=TextSource.PDF_TEXT,
        )
    ]
    layout = analyze_document_layout(pages)
    trace = extract_doc_number(layout)

    assert trace.raw_extracted_value is None
    assert trace.normalized_value is None
    assert trace.review_status == ReviewStatus.REVIEW_REQUIRED
    assert trace.extraction_rule == "blank_doc_number_placeholder"


def test_extract_issue_date_vietnamese_and_ocr_lost_accents() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
                "Số: 45/CV-BQLDAĐS\n"
                "Ha Noi, ngay 5 thang 3 nam 2026\n"
                "V/v triển khai khảo sát\n"
            ),
            text_source=TextSource.OCR,
            ocr_confidence=0.91,
        )
    ]
    layout = analyze_document_layout(pages)
    trace = extract_issue_date(layout)

    assert trace.normalized_value == "2026-03-05"
    assert trace.current_value == "2026-03-05"
    assert trace.raw_extracted_value == "ngay 5 thang 3 nam 2026"


def test_extract_issue_date_missing_returns_review_required() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text="BAN QUẢN LÝ DỰ ÁN\nSố: 10/BC-BQL\nBÁO CÁO\nNội dung báo cáo tiến độ.\n",
            text_source=TextSource.PDF_TEXT,
        )
    ]
    layout = analyze_document_layout(pages)
    trace = extract_issue_date(layout)

    assert trace.normalized_value is None
    assert trace.review_status == ReviewStatus.REVIEW_REQUIRED


def test_future_issue_date_keeps_value_and_flags_warning() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI\n"
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Độc lập - Tự do - Hạnh phúc\n"
                "Số: 99/2026/CV-UBND\n"
                "Hà Nội, ngày 20 tháng 12 năm 2027\n"
                "V/v chuẩn bị hồ sơ tuyến đường sắt đô thị\n"
                "Kính gửi: Ban Quản lý dự án Đường sắt.\n"
                "Đề nghị triển khai theo quy định.\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    validator = DocumentCrossValidator(
        ConfidenceScorer(),
        reference_today=date(2026, 6, 1),
    )
    pipeline = AdminDocumentExtractionPipeline(cross_validator=validator)
    from pathlib import Path

    result = pipeline.extract(pages, Path("doc.pdf"))

    assert result.issue_date == "2027-12-20"
    assert result.issue_date_raw is not None
    assert WarningCode.FUTURE_DATE_WARNING.value in result.warning_codes
    assert result.review_status in (ReviewStatus.NEEDS_REVIEW, ReviewStatus.REVIEW_REQUIRED)
