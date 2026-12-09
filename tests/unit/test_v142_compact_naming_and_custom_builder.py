"""v1.4.2 Tests: Option A Compact Naming (YYMMDD, Dedupe, Omit Empty) & Personal Custom Template Builder."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    is_standardized_filename,
)
from pdf_doc_manager.config import AppConfig, AutoRenameConfig
from pdf_doc_manager.constants import (
    RENAME_DATE_FMT_DOT,
    RENAME_DATE_FMT_ISO,
    RENAME_DATE_FMT_YYMMDD,
    RENAME_DATE_FMT_YYYYMMDD,
    RENAME_TOKEN_DATE,
    RENAME_TOKEN_DOC_NUMBER,
    RENAME_TOKEN_ISSUER,
    RENAME_TOKEN_SUMMARY,
)
from pdf_doc_manager.ui.views.rename_view import CustomNamingBuilderDialog


def test_option_a_compact_naming_defaults() -> None:
    """Option A defaults: YYMMDD, '_' field sep, '-' summary sep, dedupe doc_type, omit empty placeholders."""
    # 1. Công văn (CV is NOT inside 2591-BQLDA-DA5 -> keep CV)
    cv_name = build_standardized_filename(
        "scan_01.pdf",
        issue_date="2026-07-22",
        doc_type="Công văn",
        doc_number="2591/BQLDA-DA5",
        summary="V/v tình hình GPMB bồi thường hỗ trợ tái định cư cầu Sông Hồng giai đoạn 1",
    )
    assert cv_name == "260722_CV_2591-BQLDA-DA5_Tinh hinh GPMB boi thuong ho tro tai dinh cu cau Song Hong.pdf"
    assert is_standardized_filename(cv_name) is True

    # 2. Quyết định (QD already inside 125-QD-UBND -> dedupe drops leading QD_)
    qd_name = build_standardized_filename(
        "scan_02.pdf",
        issue_date="2026-05-18",
        doc_type="Quyết định",
        doc_number="125/QĐ-UBND",
        summary="Phê duyệt hồ sơ thiết kế bản vẽ thi công gói thầu XL-01",
    )
    assert qd_name == "260518_125-QD-UBND_Phe duyet TKBVTC goi thau XL 01.pdf"
    assert "_QD_125-QD-" not in qd_name
    assert is_standardized_filename(qd_name) is True

    # 3. Bảng tiến độ without doc_number -> omits KhongSo cleanly!
    sched_name = build_standardized_filename(
        "tien_do.pdf",
        issue_date="2026-01-02",
        doc_type="Bảng tiến độ",
        doc_number=None,
        summary="Bảng tiến độ thi công tổng thể cầu Sông Hồng",
    )
    assert sched_name == "260102_BTD_Bang tien do thi cong tong the cau Song Hong.pdf"
    assert "KhongSo" not in sched_name
    assert is_standardized_filename(sched_name) is True

    # 4. Design dossier -> omits date & KhongSo cleanly, uses concise stage prefix (HSTKKT)!
    no_date = build_standardized_filename(
        "hstk.pdf",
        issue_date=None,
        doc_type="Hồ sơ thiết kế",
        doc_number=None,
        summary="Thuyết minh thiết kế kỹ thuật cầu mẫu",
    )
    assert no_date == "HSTKKT_Thuyet minh cau mau.pdf"
    assert "0000" not in no_date and "KhongSo" not in no_date
    assert is_standardized_filename(no_date) is True


def test_date_formats_and_separators_and_legacy_recognition() -> None:
    """Support YYMMDD, YYYYMMDD, YYYY-MM-DD, YY.MM.DD and all separator choices cleanly."""
    args = dict(
        original_name="raw.pdf",
        issue_date="2026-07-22",
        doc_type="Công văn",
        doc_number="2205/2025/VPB",
        issuer_name="NGÂN HÀNG TMCP MẪU",
        summary="V/v giải tỏa tiền thanh toán cho nhà thầu",
    )
    n_ym6 = build_standardized_filename(**args, date_format=RENAME_DATE_FMT_YYMMDD)
    n_ym8 = build_standardized_filename(**args, date_format=RENAME_DATE_FMT_YYYYMMDD)
    n_iso = build_standardized_filename(**args, date_format=RENAME_DATE_FMT_ISO)
    n_dot = build_standardized_filename(**args, date_format=RENAME_DATE_FMT_DOT)
    n_sp = build_standardized_filename(
        **args,
        date_format=RENAME_DATE_FMT_YYMMDD,
        field_separator=" ",
        summary_separator=" ",
    )

    assert n_ym6.startswith("260722_CV_2205-2025-VPB_")
    assert n_ym8.startswith("20260722_CV_2205-2025-VPB_")
    assert n_iso.startswith("2026-07-22_CV_2205-2025-VPB_")
    assert n_dot.startswith("26.07.22_CV_2205-2025-VPB_")
    assert n_sp.startswith("260722 CV 2205-2025-VPB ")

    for cand in (n_ym6, n_ym8, n_iso, n_dot, n_sp, "2026-05-18_QD_128-QD-BQLDA_Phe_duyet.pdf"):
        assert is_standardized_filename(cand) is True, f"Expected standardized: {cand}"


def test_personal_custom_template_engine_and_config_roundtrip(tmp_path: Path) -> None:
    """Custom templates support arbitrary token order, Vietnamese aliases, literal prefixes, and config persistence."""
    # 1. Custom template with literal prefix, Vietnamese aliases & split date tokens
    custom_cfg = AutoRenameConfig(
        date_format=RENAME_DATE_FMT_YYMMDD,
        field_separator="_",
        summary_separator="-",
        max_summary_words=6,
        dedupe_doc_type=True,
        omit_empty_placeholders=True,
        custom_template="[DA1] {ngay}_{co_quan}_{so}_{trich_yeu}",
    )
    rendered = build_standardized_filename(
        "doc.pdf",
        issue_date="2026-05-22",
        doc_type="Công văn",
        doc_number="2205/2025/VPB",
        issuer_name="NGÂN HÀNG TMCP MẪU",
        summary="V/v giải tỏa tiền thanh toán cho nhà thầu xây lắp",
        rename_config=custom_cfg,
    )
    assert rendered == "[DA1] 260522_NH_2205-2025-VPB_Giai-toa-tien-thanh-toan.pdf"

    # 2. Empty placeholder inside custom template collapses separators cleanly (no '__' or '--')
    rendered_no_num = build_standardized_filename(
        "doc.pdf",
        issue_date="2026-05-22",
        doc_type="Bảng tiến độ",
        doc_number=None,
        issuer_name="BAN QUẢN LÝ DỰ ÁN",
        summary="Tiến độ thi công tổng thể",
        rename_config=custom_cfg,
    )
    assert "__" not in rendered_no_num
    assert rendered_no_num == "[DA1] 260522_BQLDA_Tien-do-thi-cong-tong-the.pdf"

    # 3. Config save/load round-trip preserves all 6 personal naming fields
    app_cfg = AppConfig.create(base_dir=tmp_path / "cfg_rt", portable=True)
    app_cfg.auto_rename = AutoRenameConfig(
        tokens=[RENAME_TOKEN_DATE, RENAME_TOKEN_ISSUER, RENAME_TOKEN_DOC_NUMBER, RENAME_TOKEN_SUMMARY],
        date_format=RENAME_DATE_FMT_YYYYMMDD,
        field_separator=" ",
        summary_separator="_",
        max_summary_words=7,
        max_name_length=110,
        dedupe_doc_type=True,
        omit_empty_placeholders=False,
        custom_template="{yyyy}.{mm}.{dd}_{issuer}_{doc_number}_{summary}",
    )
    app_cfg.save()

    reloaded = AppConfig.load(base_dir=tmp_path / "cfg_rt", portable=True)
    ar = reloaded.auto_rename
    assert ar.date_format == RENAME_DATE_FMT_YYYYMMDD
    assert ar.field_separator == " "
    assert ar.summary_separator == "_"
    assert ar.max_summary_words == 7
    assert ar.max_name_length == 110
    assert ar.dedupe_doc_type is True
    assert ar.omit_empty_placeholders is False
    assert ar.custom_template == "{yyyy}.{mm}.{dd}_{issuer}_{doc_number}_{summary}"


def test_custom_naming_builder_dialog_live_preview_and_chips() -> None:
    """CustomNamingBuilderDialog renders live 3-doc preview and supports chip insertion + presets."""
    _app = QApplication.instance() or QApplication([])
    dlg = CustomNamingBuilderDialog(AutoRenameConfig())
    assert "260722_CV_2591-BQLDA-DA5_" in dlg.lbl_preview.text()
    assert "260518_125-QD-UBND_" in dlg.lbl_preview.text()
    assert "260102_BTD_" in dlg.lbl_preview.text()
    assert "KhongSo" not in dlg.lbl_preview.text()

    dlg._insert_token("{date}")
    dlg._insert_token("{issuer}")
    dlg._insert_token("{summary}")
    built = dlg.build_config()
    assert built.custom_template == "{date}_{issuer}_{summary}"
    assert "260722_BQLDA_" in dlg.lbl_preview.text()
    dlg.close()
