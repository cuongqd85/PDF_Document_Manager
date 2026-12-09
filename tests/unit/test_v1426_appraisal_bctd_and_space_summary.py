"""Unit tests for v1.4.26:
1. Appraisal reports & notices (Báo cáo / Thông báo kết quả thẩm định -> BCTD-CQLXD) KEEP date prefix
   and are NEVER hijacked into BCNCKT even when the appraised subject is a BCNCKT.
2. Space-separated summaries by default (easier search in Windows Explorer) + one-time config migration.
"""

from __future__ import annotations

import json
from pathlib import Path

from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    is_appraisal_doc,
    is_design_or_survey_dossier_doc,
    is_standardized_filename,
)
from pdf_doc_manager.config import AppConfig, AutoRenameConfig
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    _reconcile_technical_dossier_fields,
)


def test_appraisal_report_and_notice_keep_date_and_use_bctd_agency_never_bcnckt() -> None:
    """Báo cáo / Thông báo kết quả thẩm định BCNCKT must stay BCTD with date prefix, never BCNCKT."""
    summary_raw = (
        "Báo cáo kết quả thẩm định Báo cáo nghiên cứu khả thi "
        "Dự án cầu đường sắt Cẩm Lý Km24+134 tuyến đường sắt Kép - Hạ Long"
    )
    rec_type, rec_group = _reconcile_technical_dossier_fields("Báo cáo", "Báo cáo", summary_raw)
    assert rec_type == "Báo cáo thẩm định"
    assert rec_group == "Thẩm tra/Thẩm định"

    # Even if AI mistakenly returned "Báo cáo nghiên cứu khả thi", reconciler repairs it back to Báo cáo thẩm định
    rec_type2, rec_group2 = _reconcile_technical_dossier_fields(
        "Báo cáo nghiên cứu khả thi", "Thiết kế", summary_raw
    )
    assert rec_type2 == "Báo cáo thẩm định"
    assert rec_group2 == "Thẩm tra/Thẩm định"

    assert is_appraisal_doc(rec_type, summary_raw) is True
    assert is_design_or_survey_dossier_doc(rec_type, summary_raw) is False
    # Defense in depth: even a stale DB record with doc_type="Báo cáo nghiên cứu khả thi" is caught
    assert is_appraisal_doc("Báo cáo nghiên cứu khả thi", summary_raw) is True
    assert is_design_or_survey_dossier_doc("Báo cáo nghiên cứu khả thi", summary_raw) is False

    # 1. With document number 43/CQLXD-DAĐT1
    name_num = build_standardized_filename(
        "2024-04-26_BC_43-CQLXD-DADT1.pdf",
        issue_date="2024-04-26",
        doc_type=rec_type,
        doc_number="43/CQLXD-DAĐT1",
        issuer_name="Cục Quản lý đầu tư xây dựng",
        summary=summary_raw,
    )
    assert name_num.startswith("240426_43-BCTD-CQLXD_Tham dinh BCNCKT Du an cau duong sat Cam Ly")
    assert not name_num.startswith("BCNCKT_")
    assert is_standardized_filename(name_num) is True

    # 2. Without document number -> BCTD-CQLXD
    name_no_num = build_standardized_filename(
        "scan_tb_tham_dinh.pdf",
        issue_date="2024-04-26",
        doc_type="Thông báo kết quả thẩm định",
        doc_number=None,
        issuer_name="Cục Quản lý đầu tư xây dựng",
        summary="Thông báo kết quả thẩm định Báo cáo nghiên cứu khả thi Dự án cầu đường sắt Cẩm Lý",
    )
    assert name_no_num.startswith("240426_BCTD-CQLXD_Tham dinh BCNCKT Du an cau duong sat Cam Ly")
    assert is_standardized_filename(name_no_num) is True


def test_space_separated_summary_defaults_and_config_v2_migration(tmp_path: Path) -> None:
    """Summaries use spaces by default for searchability, and legacy v1 config.json migrates '-' -> ' ' once."""
    qd_name = build_standardized_filename(
        "2024-04-26_QD_491-QD-BGTVT.pdf",
        issue_date="2024-04-26",
        doc_type="Quyết định",
        doc_number="491/QĐ-BGTVT",
        issuer_name="Bộ Giao thông vận tải",
        summary="Phê duyệt Dự án cầu đường sắt Cẩm Lý",
    )
    assert qd_name == "240426_491-QD-BGTVT_Phe duyet Du an cau duong sat Cam Ly.pdf"
    assert is_standardized_filename(qd_name) is True
    # Backward compatibility: previously renamed hyphenated files remain recognized as standardized
    assert is_standardized_filename("240426_491-QD-BGTVT_Phe-duyet-Du-an-cau-duong-sat-Cam.pdf") is True

    # Legacy v1 config.json (no naming_schema_version, summary_separator="-", max_summary_words=8) auto-migrates
    app_dir = tmp_path / "legacy_portable"
    data_dir = app_dir / "data"
    data_dir.mkdir(parents=True)
    cfg_path = data_dir / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "auto_rename": {
                    "enabled": False,
                    "mode": "MANUAL_ONLY",
                    "summary_separator": "-",
                    "max_summary_words": 8,
                    "custom_template": "",
                }
            }
        ),
        encoding="utf-8",
    )
    loaded = AppConfig.load(base_dir=app_dir)
    assert loaded.auto_rename.summary_separator == " "
    assert loaded.auto_rename.max_summary_words == 14
    assert loaded.auto_rename.naming_schema_version == 3

    # Explicit user choice after migration (naming_schema_version=3, summary_separator="-") is preserved!
    loaded.auto_rename = AutoRenameConfig(
        mode="MANUAL_ONLY",
        summary_separator="-",
        max_summary_words=8,
        naming_schema_version=3,
    )
    loaded.save()
    reloaded = AppConfig.load(base_dir=app_dir)
    assert reloaded.auto_rename.summary_separator == "-"
    assert reloaded.auto_rename.max_summary_words == 8


def test_shorthand_compression_preserves_full_person_name_and_gpmb_meaning() -> None:
    """Verbose Vietnamese titles/phrases compress to TT BXD / GPMB so full person names & meaning are never chopped."""
    # Example 1: Thứ trưởng Bộ Xây dựng Lê Hồng Vinh -> TT BXD Le Hong Vinh + kiểm tra hiện trường
    tb_bxd = build_standardized_filename(
        "scan_677.pdf",
        issue_date="2026-11-16",
        doc_type="Thông báo",
        doc_number="677/TB-BXD",
        issuer_name="Bộ Xây dựng",
        summary=(
            "Kết luận của Thứ trưởng Bộ Xây dựng Lê Hồng Vinh tại buổi kiểm tra hiện trường "
            "Dự án cầu đường sắt Cẩm Lý Km24+134 tuyến đường sắt Kép - Hạ Long"
        ),
    )
    assert "TT BXD Le Hong Vinh" in tb_bxd
    assert "kiem tra hien truong" in tb_bxd
    assert is_standardized_filename(tb_bxd) is True

    # Example 2: trong phạm vi giải phóng mặt bằng -> trong pham vi GPMB (never chopped at "trong pham")
    tb_ubnd = build_standardized_filename(
        "scan_59.pdf",
        issue_date="2026-11-12",
        doc_type="Thông báo",
        doc_number="59/TB-UBND",
        issuer_name="UBND xã Cẩm Lý",
        summary=(
            "Về việc tháo dỡ, di chuyển tài sản trên đất trong phạm vi giải phóng mặt bằng "
            "bàn giao đất cho Nhà nước để thi công thực hiện Dự án: Cầu đường sắt Cẩm Lý"
        ),
    )
    assert "trong pham vi GPMB" in tb_ubnd
    assert not tb_ubnd.endswith("trong pham.pdf")
    assert is_standardized_filename(tb_ubnd) is True
