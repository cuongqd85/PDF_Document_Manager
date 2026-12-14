"""Unit tests for Technical Standard / Norm (Tiêu chuẩn / Quy chuẩn / Quy phạm) classification & smart naming."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    is_standard_doc,
    is_standardized_filename,
    resolve_ban_qlda_archive_subfolder,
)
from pdf_doc_manager.domain.enums import TextSource
from pdf_doc_manager.domain.models import ExtractionResult, PageContent
from pdf_doc_manager.domain.validation import DocumentCrossValidator, is_technical_dossier_doc_type
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    _reconcile_technical_dossier_fields,
    build_extraction_result_from_ai_payload,
)
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    extract_doc_number,
    extract_standard_code,
    format_standard_code_for_filename,
    is_standard_code,
    is_valid_doc_number_structure,
)
from pdf_doc_manager.infrastructure.extraction.doc_type_classifier import classify_doc_type
from pdf_doc_manager.infrastructure.extraction.filename_cross_checker import (
    apply_filename_cross_check,
    parse_filename_metadata,
)
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout


def test_standard_code_parser_and_formatter() -> None:
    """Standard codes (TB, TB/T, Q/CR, GB, TCVN, QCVN, 22 TCN, ISO, EN) are recognized without colliding with Thông báo."""
    assert extract_standard_code("TB 10001-2016") == "TB 10001-2016"
    assert extract_standard_code("TB10001-2016") == "TB 10001-2016"
    assert extract_standard_code("TB/T 3193-2016") == "TB/T 3193-2016"
    assert extract_standard_code("Q/CR 9211-2015") == "Q/CR 9211-2015"
    assert extract_standard_code("GB/T 50010-2010") == "GB/T 50010-2010"
    assert extract_standard_code("TCVN 11823-1:2017") == "TCVN 11823-1:2017"
    assert extract_standard_code("QCVN 02:2022/BXD") == "QCVN 02:2022/BXD"
    assert extract_standard_code("22 TCN 272-05") == "22 TCN 272-05"
    assert extract_standard_code("ISO 9001:2015") == "ISO 9001:2015"
    assert extract_standard_code("EN 50126-1:2017") == "EN 50126-1:2017"

    assert is_standard_code("TB 10001-2016") is True
    assert is_standard_code("TCVN 9362:2012") is True
    assert is_standard_code("QCVN 02:2022/BXD") is True

    # Must NEVER confuse Vietnamese Thông báo / Quyết định with a technical standard code!
    assert is_standard_code("1/TB") is False
    assert is_standard_code("125/TB-UBND") is False
    assert is_standard_code("TB 125-UBND") is False
    assert is_standard_code("125/QĐ-BGTVT") is False
    assert extract_standard_code("Số: 125/TB-BQLDAĐS về việc họp") is None

    # Valid doc_number structure accepts standards with colons/spaces
    ok, score = is_valid_doc_number_structure("TB 10001-2016")
    assert ok and score >= 0.90
    ok2, score2 = is_valid_doc_number_structure("QCVN 02:2022/BXD")
    assert ok2 and score2 >= 0.90

    # Windows-safe filename code formatting
    assert format_standard_code_for_filename("TB 10001-2016") == "TB 10001-2016"
    assert format_standard_code_for_filename("TB/T 3193-2016") == "TB-T 3193-2016"
    assert format_standard_code_for_filename("Q/CR 9211-2015") == "Q-CR 9211-2015"
    assert format_standard_code_for_filename("TCVN 11823-1:2017") == "TCVN 11823-1-2017"
    assert format_standard_code_for_filename("QCVN 02:2022/BXD") == "QCVN 02-2022-BXD"


def test_tb_10001_2016_smart_naming_exact_format() -> None:
    """TB 10001-2016 Quy phạm thiết kế nền đường sắt renames to exact requested format without date prefix."""
    name = build_standardized_filename(
        "1. TB 10001-2016 Quy pham thiet ke nen duong sat.pdf",
        issue_date="2026-12-20",
        doc_type="Tiêu chuẩn",
        doc_number="TB 10001-2016",
        issuer_name="CỤC ĐƯỜNG SẮT QUỐC GIA",
        summary="QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT",
    )
    assert name == "TB 10001-2016 Quy pham thiet ke nen duong sat.pdf"
    assert is_standardized_filename(name) is True

    # Duplicate code in summary is not repeated
    name_dedup = build_standardized_filename(
        "scan_001.pdf",
        issue_date="2016-12-20",
        doc_type="Tiêu chuẩn",
        doc_number="TB 10001-2016",
        summary="TB 10001-2016 Quy phạm thiết kế nền đường sắt",
    )
    assert name_dedup == "TB 10001-2016 Quy pham thiet ke nen duong sat.pdf"

    # Legacy DB record recovery: doc_number was garbled as "1/TB" and doc_type as "Quyết định",
    # but filename still contains "TB 10001-2016" and summary is "QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT"
    name_recovered = build_standardized_filename(
        "1_TB 10001-2016_Quy_pham.pdf",
        issue_date="2026-12-20",
        doc_type="Quyết định",
        doc_number="1/TB",
        summary="QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT",
    )
    assert name_recovered == "TB 10001-2016 Quy pham thiet ke nen duong sat.pdf"


def test_other_standards_smart_naming_and_standardized_check() -> None:
    """Vietnamese (TCVN/QCVN), Chinese (TB/T, Q/CR, GB/T), and International (ISO) standards format cleanly."""
    tcvn = build_standardized_filename(
        "tcvn11823.pdf",
        doc_type="Tiêu chuẩn",
        doc_number="TCVN 11823-1:2017",
        summary="Thiết kế cầu đường bộ - Phần 1: Yêu cầu chung",
    )
    assert tcvn == "TCVN 11823-1-2017 Thiet ke cau duong bo Phan 1 Yeu cau chung.pdf"
    assert is_standardized_filename(tcvn) is True

    qcvn = build_standardized_filename(
        "qcvn02.pdf",
        doc_type="Quy chuẩn",
        doc_number="QCVN 02:2022/BXD",
        summary="Quy chuẩn kỹ thuật quốc gia về số liệu điều kiện tự nhiên dùng trong xây dựng",
    )
    assert qcvn.startswith("QCVN 02-2022-BXD Quy chuan ky thuat quoc gia")
    assert is_standardized_filename(qcvn) is True

    tbt = build_standardized_filename(
        "tbt3193.pdf",
        doc_type="Tiêu chuẩn",
        doc_number="TB/T 3193-2016",
        summary="Điều kiện kỹ thuật thi công đường sắt",
    )
    assert tbt == "TB-T 3193-2016 Dieu kien ky thuat thi cong duong sat.pdf"
    assert is_standardized_filename(tbt) is True

    qcr = build_standardized_filename(
        "qcr9211.pdf",
        doc_type="Tiêu chuẩn",
        doc_number="Q/CR 9211-2015",
        summary="Quy phạm thiết kế kết cấu bê tông đường sắt",
    )
    assert qcr == "Q-CR 9211-2015 Quy pham thiet ke ket cau be tong duong sat.pdf"
    assert is_standardized_filename(qcr) is True

    # Vietnamese diacritics in filename must still be flagged as NOT standardized so it gets renamed to ASCII
    assert is_standardized_filename("TB 10001-2016 Quy phạm thiết kế nền đường sắt.pdf") is False

    # Regular Thông báo (administrative notice) is NOT hijacked into standard naming
    tb_admin = build_standardized_filename(
        "scan_tb.pdf",
        issue_date="2026-07-22",
        doc_type="Thông báo",
        doc_number="125/TB-BQLDAĐS",
        summary="Thông báo kết luận cuộc họp tiến độ dự án",
    )
    assert tb_admin.startswith("260722_125-TB-BQLDADS_")
    assert is_standard_doc("Thông báo", "125/TB-BQLDAĐS", "Thông báo kết luận cuộc họp") is False

    # Archive subfolder routing for standards
    assert resolve_ban_qlda_archive_subfolder(doc_type="Tiêu chuẩn", summary="Quy phạm thiết kế nền đường sắt") == "02_Thiet_ke_Du_toan"
    assert resolve_ban_qlda_archive_subfolder(doc_type="Quy chuẩn", summary="Quy chuẩn kỹ thuật quốc gia") == "02_Thiet_ke_Du_toan"


def test_filename_cross_checker_preserves_standard_codes() -> None:
    """filename_cross_checker recognizes TB 10001-2016 as Tiêu chuẩn and never overwrites it with 1/TB."""
    meta = parse_filename_metadata("TB 10001-2016 Quy pham thiet ke nen duong sat.pdf")
    assert meta.doc_number == "TB 10001-2016"
    assert meta.doc_type_hint == "Tiêu chuẩn"
    assert meta.style == "standard_code"

    meta_idx = parse_filename_metadata("1_TB 10001-2016 Quy pham thiet ke nen duong sat.pdf")
    assert meta_idx.doc_number == "TB 10001-2016"
    assert meta_idx.doc_type_hint == "Tiêu chuẩn"
    assert meta_idx.style == "standard_code"

    meta_qcvn = parse_filename_metadata("QCVN 02-2022-BXD So lieu dieu kien tu nhien.pdf")
    assert meta_qcvn.doc_number == "QCVN 02-2022-BXD"
    assert meta_qcvn.doc_type_hint == "Quy chuẩn"

    # Never overwrite an AI-extracted standard code with a bogus non-standard filename guess
    res = ExtractionResult(
        doc_number="TB 10001-2016",
        doc_number_normalized="TB10001-2016",
        doc_type="Tiêu chuẩn",
        summary="Quy phạm thiết kế nền đường sắt",
    )
    res_out, _ = apply_filename_cross_check(res, "1-TB-Quy-pham.pdf")
    assert res_out.doc_number == "TB 10001-2016"


def test_offline_and_ai_reconciliation_for_standards() -> None:
    """Offline extractor & AI reconciler classify TB 10001-2016 as Tiêu chuẩn while preserving real Quyết định."""
    # 1. Offline extraction on cover page text matching user's screenshot
    cover_text = (
        "UDC Tiêu chuẩn công nghiệp của Cộng hoà Nhân Dân Trung Hoa TB\n"
        "TB 10001-2016\n"
        "J447-2016\n"
        "QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT\n"
        "Ban hành ngày 20/12/2016   Thực hiện ngày 01/04/2017\n"
    )
    layout = analyze_document_layout(
        [PageContent(page_number=1, raw_text=cover_text, text_source=TextSource.PDF_TEXT)]
    )
    dn_trace = extract_doc_number(layout)
    assert dn_trace.current_value == "TB 10001-2016"

    dt_trace, has_conflict = classify_doc_type(
        layout,
        doc_number_normalized=dn_trace.normalized_value,
        summary_text="QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT",
    )
    assert dt_trace.current_value == "Tiêu chuẩn"
    assert has_conflict is False

    # 2. AI Vision reconciler repairs misclassified "Quyết định" on TB 10001-2016 -> "Tiêu chuẩn"
    rec_type, rec_grp = _reconcile_technical_dossier_fields(
        "Quyết định",
        "Pháp lý",
        "QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT",
        doc_number="TB 10001-2016",
    )
    assert rec_type == "Tiêu chuẩn"

    # Real Quyết định promulgating a standard MUST remain Quyết định
    qd_type, _ = _reconcile_technical_dossier_fields(
        "Quyết định",
        "Pháp lý",
        "Quy phạm thiết kế nền đường sắt",
        doc_number="1234/QĐ-BGTVT",
    )
    assert qd_type == "Quyết định"

    # 3. Full AI payload conversion + validation (optional issue_date/signer for standards)
    assert is_technical_dossier_doc_type("Tiêu chuẩn") is True
    assert is_technical_dossier_doc_type("Quy chuẩn") is True
    ai_res = build_extraction_result_from_ai_payload(
        {
            "is_administrative_document": True,
            "doc_number": "TB10001-2016",
            "issue_date": None,
            "doc_type": "Quyết định",
            "issuer_name": "Cục Đường sắt Quốc gia",
            "summary": "QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT",
            "document_group": "Khác",
        },
        file_path=Path("TB 10001-2016.pdf"),
        page_count=277,
    )
    assert ai_res.doc_number == "TB 10001-2016"
    assert ai_res.doc_type == "Tiêu chuẩn"
    assert ai_res.document_group == "Thiết kế"
    validated = DocumentCrossValidator().validate(ai_res)
    assert "MISSING_OR_INVALID_DATE" not in validated.warning_codes
    assert "MISSING_DOC_NUMBER" not in validated.warning_codes
