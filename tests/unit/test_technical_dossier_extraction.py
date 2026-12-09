"""Regression tests for technical dossier / cover-page extraction (BCNCKT, Bản tính, Phụ lục, BCKS dedupe)."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    is_technical_dossier_doc,
)
from pdf_doc_manager.domain.enums import ReviewStatus, WarningCode
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    build_extraction_result_from_ai_payload,
    sanitize_filename_hint_for_ai,
)
from pdf_doc_manager.infrastructure.ai.scan_image_optimizer import (
    _enhance_red_stamp_readability,
)
from pdf_doc_manager.infrastructure.extraction.summary_parser import (
    clean_summary_ocr_artifacts,
)


def test_summary_cleaner_preserves_descriptive_phu_luc_titles_but_drops_bare_header() -> None:
    cleaned_cover = clean_summary_ocr_artifacts(
        "PHỤ LỤC 1: BẢN TÍNH KẾT CẤU CẦU SÔNG HỒNG (Bước: Báo cáo nghiên cứu khả thi)",
        allow_lowercase_start=True,
    )
    assert "PHỤ LỤC 1" in cleaned_cover
    assert "BẢN TÍNH KẾT CẤU CẦU SÔNG HỒNG" in cleaned_cover

    cleaned_plhd = clean_summary_ocr_artifacts(
        "Phụ lục hợp đồng số 02 về điều chỉnh tiến độ",
        allow_lowercase_start=True,
    )
    assert cleaned_plhd.startswith("Phụ lục hợp đồng")

    # Standalone bare appendix divider line inside multi-line text is still filtered out
    cleaned_multi = clean_summary_ocr_artifacts(
        "V/v phê duyệt dự toán gói thầu XL-01\nPHỤ LỤC I",
        allow_lowercase_start=True,
    )
    assert cleaned_multi == "V/v phê duyệt dự toán gói thầu XL-01"


def test_bcnckt_cover_reconciles_stale_bcks_and_avoids_30pct_penalty() -> None:
    stale_path = Path("BCKS_BCKS-BCKS-BCKS-BCKS-Tap-II-Phu-luc-1-Ban-tinh-cau.pdf")
    payload = {
        "is_administrative_document": True,
        "doc_number": None,
        "issue_date": None,
        "issue_date_raw": None,
        "doc_type": "Báo cáo khảo sát",
        "issuer_name": "Ban Quản lý dự án Đường sắt",
        "signer_name": None,
        "signer_title": None,
        "summary": "Phụ lục 1: Bản tính kết cấu cầu Sông Hồng (Bước: Báo cáo nghiên cứu khả thi)",
        "recipients_to": None,
        "document_group": "Khảo sát",
    }
    res = build_extraction_result_from_ai_payload(
        payload,
        file_path=stale_path,
        page_count=146,
    )
    assert res.doc_type == "Báo cáo nghiên cứu khả thi"
    assert res.document_group == "Thiết kế"
    assert res.summary is not None and "Bản tính kết cấu cầu Sông Hồng" in res.summary
    assert WarningCode.MISSING_DOC_NUMBER.value not in res.warning_codes
    assert WarningCode.MISSING_OR_INVALID_DATE.value not in res.warning_codes
    assert WarningCode.MISSING_SUMMARY.value not in res.warning_codes
    assert res.overall_confidence >= 0.90
    assert res.review_status == ReviewStatus.AUTO_VERIFIED


def test_genuine_geological_survey_stays_khao_sat() -> None:
    payload = {
        "is_administrative_document": True,
        "doc_number": None,
        "issue_date": None,
        "doc_type": "Báo cáo khảo sát",
        "issuer_name": "Công ty CP Tư vấn Thiết kế Giao thông",
        "summary": "Báo cáo khảo sát địa chất công trình hạng mục cầu chính",
        "document_group": "Khảo sát",
    }
    res = build_extraction_result_from_ai_payload(
        payload,
        file_path=Path("BCKS_Dia-chat-cau-chinh.pdf"),
        page_count=84,
    )
    assert res.doc_type == "Báo cáo khảo sát"
    assert res.document_group == "Khảo sát"
    assert res.review_status == ReviewStatus.AUTO_VERIFIED


def test_sanitize_filename_hint_and_renamer_strip_repeated_prefixes() -> None:
    broken = "BCKS_BCKS-BCKS-BCKS-BCKS-Tap-II-Phu-luc-1-Ban-tinh-cau.pdf"
    assert sanitize_filename_hint_for_ai(broken) == "Tap-II-Phu-luc-1-Ban-tinh-cau.pdf"
    assert sanitize_filename_hint_for_ai("VB 1322-DS-QLXD_Thong_bao.pdf") == "VB 1322-DS-QLXD_Thong_bao.pdf"

    # Even with summary=None, all 5 stale BCKS prefixes are stripped before prefixing BCNCKT
    renamed_fallback = build_standardized_filename(
        broken,
        doc_type="Báo cáo nghiên cứu khả thi",
        summary=None,
    )
    assert renamed_fallback.startswith("BCNCKT_")
    assert "BCKS" not in renamed_fallback
    assert "Tap II Phu luc 1" in renamed_fallback

    # With clean summary extracted from cover page
    renamed_full = build_standardized_filename(
        broken,
        doc_type="Báo cáo nghiên cứu khả thi",
        summary="Phụ lục 1: Bản tính kết cấu cầu Sông Hồng",
    )
    assert renamed_full == "BCNCKT_Phu luc 1 Ban tinh ket cau cau Song Hong.pdf" or (
        renamed_full.startswith("BCNCKT_Phu luc 1 Ban tinh ket cau")
        and "BCKS" not in renamed_full
    )


def test_is_technical_dossier_doc_detection() -> None:
    assert is_technical_dossier_doc("Báo cáo nghiên cứu khả thi", "doc.pdf") is True
    assert is_technical_dossier_doc(None, "BCKS_BCKS-Tap-II-Phu-luc-1-Ban-tinh-cau.pdf") is True
    assert is_technical_dossier_doc(None, "BV_Binh-do-thiet-ke.pdf") is True
    assert is_technical_dossier_doc("Công văn", "260518_CV_128-BQLDA_Bao-cao.pdf") is False


def test_pink_cover_page_preserves_contrast_in_red_stamp_enhancer() -> None:
    # Simulate a pink-tinted cover page (BGR ~ [195, 185, 245]) with dark text block
    pink_cover = np.full((240, 200, 3), (195, 185, 245), dtype=np.uint8)
    pink_cover[90:120, 40:160] = (25, 25, 25)
    out = _enhance_red_stamp_readability(pink_cover)
    assert out.shape == pink_cover.shape
    # Dark text ink stays dark while background stays bright
    assert float(out[100, 100].mean()) < 60.0
    assert float(out[20, 20].mean()) > 190.0
