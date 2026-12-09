"""Unit & UI tests for optimized Design Dossier naming (HSTKKT / TKBVTC / TKCS, no date, no KhongSo,
compact volume tags QI/QII-1/Tap-I, core item titles like Cầu vượt sông, Cầu đường sắt, Chỉ dẫn kỹ thuật, Bảng tính)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.file_renamer import (
    FileOperationPlanItem,
    _is_file_safe,
    build_standardized_filename,
    execute_file_operation,
    is_design_dossier_doc,
    is_design_or_survey_dossier_doc,
    is_standardized_filename,
    is_survey_dossier_doc,
    resolve_ban_qlda_archive_subfolder,
)
from pdf_doc_manager.application.notification_service import (
    describe_document_for_notification,
)
from pdf_doc_manager.application.rename_history_service import RenameHistoryService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AppConfig, AutoRenameConfig
from pdf_doc_manager.constants import SAVE_MODE_IN_PLACE
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    build_extraction_result_from_ai_payload,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import to_windows_long_path
from pdf_doc_manager.ui.views.rename_view import CustomNamingBuilderDialog, RenameView


def test_design_dossier_naming_omits_date_khongso_and_consultant_code() -> None:
    """Design dossiers omit dates, KhongSo, and consultant project codes; lead with HSTKKT/TKBVTC + volume + item."""
    # 1. HSTKKT Quyển I: Thuyết minh chung
    n_qi = build_standardized_filename(
        "241101_HSTK_24-HECO-045-H.C_Ho-so-thiet-ke-buoc-thiet-ke-ky-thuat.pdf",
        issue_date="2024-11-01",
        doc_type="Thiết kế kỹ thuật",
        doc_number="24-HECO-045-H.C",
        summary="Hồ sơ thiết kế bước thiết kế kỹ thuật - Quyển I: Thuyết minh chung",
    )
    assert n_qi == "HSTKKT_QI_Thuyet minh chung.pdf"
    assert is_standardized_filename(n_qi) is True

    # 2. HSTKKT Quyển II.1: Cầu vượt sông (re-standardizing from legacy dated file)
    n_qii1 = build_standardized_filename(
        "241105_HSTK_HECO-045-H.C_Quyen-ii-1-ban-ve-cau-vuot-song.pdf",
        issue_date="2024-11-05",
        doc_type="Hồ sơ thiết kế",
        doc_number="HECO-045-H.C",
        summary="Quyển II.1: Bản vẽ thiết kế cầu vượt sông (Bước Thiết kế kỹ thuật)",
    )
    assert n_qii1 == "HSTKKT_QII-1_Cau vuot song.pdf"
    assert is_standardized_filename(n_qii1) is True

    # 3. TKBVTC Tập II + Quyển II.2 -> deduplicates Tap II into QII-2 + Cầu đường sắt
    n_qii2 = build_standardized_filename(
        "241105_HSTK_24-THCO-045-HC_Tap-ii-ban-ve-thiet-ke-quyen-ii-2.pdf",
        issue_date="2024-11-05",
        doc_type="Thiết kế bản vẽ thi công",
        doc_number="24-THCO-045-HC",
        summary="Tập II: Bản vẽ thiết kế - Quyển II.2: Bản vẽ thiết kế cầu đường sắt",
    )
    assert n_qii2 == "TKBVTC_QII-2_Cau duong sat.pdf"
    assert is_standardized_filename(n_qii2) is True

    # 4. Drawing (doc_type="Bản vẽ") belonging to TKBVTC volume II.6 -> unified under TKBVTC_QII-6
    n_bv = build_standardized_filename(
        "241105_BV_24-HECO-045-HC_Quyen-ii-6-ban-ve-thiet-ke-duong-dau-cau.pdf",
        issue_date="2024-11-05",
        doc_type="Bản vẽ",
        doc_number="24-HECO-045-HC",
        summary="Quyển II.6: Bản vẽ thiết kế đường đầu cầu (Bước TKBVTC)",
    )
    assert n_bv == "TKBVTC_QII-6_Duong dau cau.pdf"
    assert is_standardized_filename(n_bv) is True

    # 5. Chỉ dẫn kỹ thuật under HSTKKT & TKBVTC
    n_cdkt_kt = build_standardized_filename(
        "2024-11-01_HSTK_KhongSo_CHI_DAN_KY_THUAT.pdf",
        issue_date="2024-11-01",
        doc_type="Chỉ dẫn kỹ thuật",
        doc_number=None,
        summary="Chỉ dẫn kỹ thuật - Bước Thiết kế kỹ thuật",
    )
    assert n_cdkt_kt == "HSTKKT_Chi dan ky thuat.pdf"
    assert is_standardized_filename(n_cdkt_kt) is True

    n_cdkt_bvtc = build_standardized_filename(
        "cdkt.pdf",
        issue_date="2025-02-10",
        doc_type="Chỉ dẫn kỹ thuật",
        doc_number="24-HECO-045-H.C",
        summary="Quyển III: Chỉ dẫn kỹ thuật cầu đường sắt (Thiết kế bản vẽ thi công)",
    )
    assert n_cdkt_bvtc == "TKBVTC_QIII_Chi dan ky thuat cau duong sat.pdf"
    assert is_standardized_filename(n_cdkt_bvtc) is True

    # 6. Bảng tính / Bản tính under HSTKKT & TKBVTC
    n_bt_kt = build_standardized_filename(
        "bang_tinh.pdf",
        issue_date="2024-11-01",
        doc_type="Bản tính",
        doc_number=None,
        summary="Bảng tính kết cấu cầu vượt sông (Bước TKKT)",
    )
    assert n_bt_kt == "HSTKKT_Bang tinh ket cau cau vuot song.pdf"
    assert is_standardized_filename(n_bt_kt) is True

    n_bt_bvtc = build_standardized_filename(
        "bang_tinh_bvtc.pdf",
        issue_date="2025-03-01",
        doc_type="Hồ sơ thiết kế",
        doc_number=None,
        summary="Quyển IV: Bảng tính kết cấu cầu đường sắt (TKBVTC)",
    )
    assert n_bt_bvtc == "TKBVTC_QIV_Bang tinh ket cau cau duong sat.pdf"
    assert is_standardized_filename(n_bt_bvtc) is True

    # 7. Tập I without Quyển
    n_tapi = build_standardized_filename(
        "2024-11-01_HSTK_KhongSo_TAP_I_THUYET_MINH_CHUNG.pdf",
        issue_date="2024-11-01",
        doc_type="Thiết kế kỹ thuật",
        doc_number=None,
        summary="Tập I: Thuyết minh chung",
    )
    assert n_tapi == "HSTKKT_Tap-I_Thuyet minh chung.pdf"
    assert is_standardized_filename(n_tapi) is True

    # 8. Even with legacy_iso preset (omit_empty_placeholders=False), design dossiers NEVER emit date or KhongSo
    legacy_cfg = AutoRenameConfig(
        date_format="YYYY-MM-DD",
        omit_empty_placeholders=False,
        dedupe_doc_type=False,
    )
    n_legacy_cfg = build_standardized_filename(
        "2024-11-01_HS_KhongSo_HO_SO_THIET_KE_BUOC_THIET_KE_KY_THUAT.pdf",
        issue_date="2024-11-01",
        doc_type="Hồ sơ",
        doc_number=None,
        summary="Hồ sơ thiết kế bước thiết kế kỹ thuật - Quyển I: Cầu vượt sông",
        rename_config=legacy_cfg,
    )
    assert n_legacy_cfg == "HSTKKT_QI_Cau vuot song.pdf"
    assert "KhongSo" not in n_legacy_cfg
    assert "2024" not in n_legacy_cfg


def test_legacy_screenshot_filenames_fallback_cleanup_and_restandardize_detection() -> None:
    """Legacy dated/KhongSo/consultant-code design files are NOT treated as standardized and clean up cleanly even when summary is empty."""
    legacy_names = (
        "2024-01-01_HSTK_KhongSo_DU_AN_CAU_DUONG_SAT_CAM_LY.pdf",
        "2024-11-01_HS_KhongSo_HO_SO_THIET_KE_BUOC_THIET_KE.pdf",
        "241101_HSTK_24-HECO-045-H.C_Ho-so-thiet-ke-buoc-thiet-ke.pdf",
        "241105_BV_24-HECO-045-HC_Quyen-ii-6-ban-ve-thiet-ke.pdf",
        "241105_HSTK_HECO-045-H.C_Quyen-ii-1-ban-ve-cau-cam-ly.pdf",
        "HSTK_24-HECO-045-H.C_Quyen-ii-4-ban-ve-tuong-chan.pdf",
        "PLHD_24-HECO-045-H.C_Ban_PVB-KhongSo-Phu-Luc-2.pdf",
    )
    for bad in legacy_names:
        assert is_standardized_filename(bad) is False, f"Legacy filename must be flagged for rename: {bad}"

    # Fallback stem cleaning (summary=None) strips date, HSTK, HECO-045-H.C, and normalizes Quyen-ii-4 -> QII-4
    n_fb1 = build_standardized_filename(
        "HSTK_24-HECO-045-H.C_Quyen-ii-4-ban-ve-tuong-chan.pdf",
        issue_date=None,
        doc_type="Hồ sơ thiết kế",
        doc_number="24-HECO-045-H.C",
        summary=None,
    )
    assert n_fb1 == "HSTK_QII-4_Tuong chan.pdf"
    assert is_standardized_filename(n_fb1) is True

    n_fb2 = build_standardized_filename(
        "241105_HSTK_HECO-045-H.C_Quyen-ii-5-ban-ve-dien-chieu-sang.pdf",
        issue_date="2024-11-05",
        doc_type="Hồ sơ thiết kế",
        doc_number="HECO-045-H.C",
        summary=None,
    )
    assert n_fb2 == "HSTK_QII-5_Dien chieu sang.pdf"
    assert is_standardized_filename(n_fb2) is True

    # Legacy PLHD with leaked PVB-KhongSo in stem strips PVB and KhongSo cleanly
    n_plhd = build_standardized_filename(
        "0000-00-00_PVB_KhongSo_Phu_Luc_2_Bo_sung_khoi_luong.pdf",
        issue_date=None,
        doc_type="Phụ lục hợp đồng",
        doc_number="24-HECO-045-H.C",
        issuer_name="Ban QLDA",
        summary=None,
    )
    assert "PVB" not in n_plhd and "KhongSo" not in n_plhd
    assert n_plhd.startswith("PLHD_24-HECO-045-H.C_Ban_")


def test_ai_reconciliation_archive_routing_and_undated_design_recommendations(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    """AI payload upgrades generic HSTK to TKKT/TKBVTC, routes to 02_Thiet_ke_Du_toan, and recommends renames without issue_date."""
    res_kt = build_extraction_result_from_ai_payload(
        {
            "is_administrative_document": True,
            "doc_number": None,
            "issue_date": None,
            "doc_type": "Hồ sơ thiết kế",
            "issuer_name": "Tư vấn thiết kế HECO",
            "summary": "Quyển II.1: Bản vẽ thiết kế cầu vượt sông (Bước: Thiết kế kỹ thuật)",
            "document_group": "Thiết kế",
        },
        file_path=Path("241105_HSTK_24-HECO-045-H.C_Quyen-ii-1.pdf"),
        page_count=48,
    )
    assert res_kt.doc_type == "Thiết kế kỹ thuật"
    assert res_kt.document_group == "Thiết kế"
    assert res_kt.review_status == ReviewStatus.AUTO_VERIFIED
    assert resolve_ban_qlda_archive_subfolder(doc_type=res_kt.doc_type) == "02_Thiet_ke_Du_toan"

    res_bvtc = build_extraction_result_from_ai_payload(
        {
            "is_administrative_document": True,
            "doc_number": None,
            "issue_date": None,
            "doc_type": "Bản vẽ",
            "issuer_name": "Tư vấn thiết kế HECO",
            "summary": "Quyển II.2: Cầu đường sắt (Bước: Thiết kế bản vẽ thi công)",
            "document_group": "Khác",
        },
        file_path=Path("scan.pdf"),
        page_count=32,
    )
    assert res_bvtc.doc_type == "Thiết kế bản vẽ thi công"
    assert res_bvtc.document_group == "Thiết kế"

    # Undated design dossier gets rename proposal in both DocumentService & notification preview
    folder_repo = FolderRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)
    fdir = tmp_path / "TK"
    fdir.mkdir()
    folder = folder_repo.ensure_folder(WatchedFolder(path=str(fdir), display_name="TK"))
    assert folder.id is not None

    pdf_file = fdir / "2024-11-01_HSTK_KhongSo_TAP_I_THUYET_MINH_CHUNG.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 dummy")
    doc_id = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(fdir),
            relative_path=pdf_file.name,
            file_path=str(pdf_file),
            file_name=pdf_file.name,
            file_size=14,
            mtime_ns=1,
            sha256="d" * 64,
            page_count=10,
            pdf_type=PdfType.TEXT,
            file_sync_state=FileSyncState.READY,
            doc_type="Thiết kế kỹ thuật",
            issue_date=None,
            summary="Quyển I: Thuyết minh chung",
            review_status=ReviewStatus.AUTO_VERIFIED,
        )
    )
    doc = doc_repo.get_by_id(doc_id)
    assert doc is not None
    _headline, proposal = describe_document_for_notification(doc)
    assert proposal == "HSTKKT_QI_Thuyet minh chung.pdf"

    doc_svc = DocumentService(initialized_db)
    recs = doc_svc.build_rename_recommendations([doc_id])
    assert len(recs) == 1
    assert recs[0].new_name == "HSTKKT_QI_Thuyet minh chung.pdf"


def test_rename_view_quick_select_design_dossiers_and_builder_preview(
    tmp_path: Path,
    initialized_db: DatabaseManager,
    tmp_config: AppConfig,
) -> None:
    """RenameView quick-select isolates design dossiers and CustomNamingBuilderDialog previews HSTKKT format."""
    app = QApplication.instance() or QApplication([])

    # Builder dialog 4-sample preview shows optimized HSTKKT naming
    dlg = CustomNamingBuilderDialog(AutoRenameConfig())
    assert "HSTKKT_QII-1_Cau vuot song.pdf" in dlg.lbl_preview.text()
    dlg.close()

    folder_repo = FolderRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)
    fdir = tmp_path / "Mixed"
    fdir.mkdir()
    folder = folder_repo.ensure_folder(WatchedFolder(path=str(fdir), display_name="Mixed"))
    assert folder.id is not None

    f_design = fdir / "241105_HSTK_24-HECO-045-H.C_Quyen-ii-1.pdf"
    f_design.write_bytes(b"%PDF-1.4 design")
    f_cv = fdir / "260518_CV_128-BQLDA_Thong-bao.pdf"
    f_cv.write_bytes(b"%PDF-1.4 cv")

    id_design = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(fdir),
            relative_path=f_design.name,
            file_path=str(f_design),
            file_name=f_design.name,
            file_size=15,
            mtime_ns=1,
            sha256="1" * 64,
            page_count=5,
            pdf_type=PdfType.TEXT,
            file_sync_state=FileSyncState.READY,
            doc_type="Thiết kế kỹ thuật",
            issue_date="2024-11-05",
            doc_number="24-HECO-045-H.C",
            summary="Quyển II.1: Cầu vượt sông",
            review_status=ReviewStatus.AUTO_VERIFIED,
        )
    )
    id_cv = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(fdir),
            relative_path=f_cv.name,
            file_path=str(f_cv),
            file_name=f_cv.name,
            file_size=11,
            mtime_ns=2,
            sha256="2" * 64,
            page_count=2,
            pdf_type=PdfType.TEXT,
            file_sync_state=FileSyncState.READY,
            doc_type="Công văn",
            issue_date="2026-05-18",
            doc_number="128/BQLDA",
            summary="V/v thẩm định hồ sơ thiết kế bản vẽ thi công",
            review_status=ReviewStatus.AUTO_VERIFIED,
        )
    )

    assert is_design_dossier_doc("Thiết kế kỹ thuật", "Quyển II.1: Cầu vượt sông", f_design.name) is True
    assert is_design_dossier_doc("Công văn", "V/v thẩm định hồ sơ thiết kế bản vẽ thi công", f_cv.name) is False

    doc_svc = DocumentService(initialized_db)
    settings_svc = SettingsService(initialized_db, tmp_config)
    rv = RenameView(doc_svc, settings_svc)
    rv._all_documents = [doc_repo.get_by_id(id_design), doc_repo.get_by_id(id_cv)]  # type: ignore[list-item]
    rv._apply_page()
    app.processEvents()

    selected_cnt = rv.select_design_dossiers_all_pages()
    assert selected_cnt == 1
    sel_ids = [d.id for d in rv.selected_documents_all_pages()]
    assert sel_ids == [id_design]

    rv.shutdown_async()
    rv.close()
    app.processEvents()


def test_survey_and_feasibility_dossiers_omit_date_and_screenshot2_patterns() -> None:
    """BCKS/KS and BCNCKT/BCKTKT omit dates & consultant codes; Screenshot 2 legacy HSTK patterns are detected & cleaned."""
    # 1. Survey (KS / BCKS) omits date prefix (even with THẨM TRA stamp date + consultant code)
    ks_name = build_standardized_filename(
        "240422_BCKS_24-HECO-045-H.C_Bao-cao-khao-sat-dia-chat-cau-Cam-Ly.pdf",
        issue_date="2024-04-22",
        doc_type="Báo cáo khảo sát",
        doc_number="24-HECO-045-H.C",
        summary="Báo cáo khảo sát địa chất công trình cầu Cẩm Lý (Bước Thiết kế kỹ thuật)",
    )
    assert ks_name == "BCKS_Dia chat cong trinh cau Cam Ly.pdf"
    assert "240422" not in ks_name and "2024" not in ks_name and "HECO" not in ks_name
    assert is_standardized_filename(ks_name) is True
    assert is_survey_dossier_doc("Báo cáo khảo sát", None, None) is True
    assert is_design_or_survey_dossier_doc("Báo cáo khảo sát", None, None) is True

    ks_vol = build_standardized_filename(
        "ks_dia_hinh.pdf",
        issue_date="2024-05-01",
        doc_type="Hồ sơ khảo sát",
        doc_number=None,
        summary="Tập I: Khảo sát địa hình cầu vượt sông",
    )
    assert ks_vol == "BCKS_Tap-I_Khao sat dia hinh cau vuot song.pdf"
    assert is_standardized_filename(ks_vol) is True

    # 2. BCNCKT omits date prefix & consultant code while preserving Phu-luc wording
    fs_name = build_standardized_filename(
        "240422_BCNCKT_24-HECO-045-H.C_Tap-I.pdf",
        issue_date="2024-04-22",
        doc_type="Báo cáo nghiên cứu khả thi",
        doc_number="24-HECO-045-H.C",
        summary="Phụ lục 1: Bản tính kết cấu cầu Sông Hồng",
    )
    assert fs_name.startswith("BCNCKT_Phu luc 1 Ban tinh ket cau")
    assert "240422" not in fs_name and "HECO" not in fs_name
    assert is_standardized_filename(fs_name) is True

    # 3. Screenshot 2 legacy filenames MUST be flagged as NOT standardized
    screenshot2_legacy = (
        "HSTK_24-HECO-005-H.C_Quyen-ii-2-ban-ve-cau.pdf",
        "HSTK_CTTH01-16_Quyen-ii-5-ban-ve-dien-chieu-sang.pdf",
        "HSTK_Ho-so-thiet-ke-buoc-thiet-ke-ky-thuat.pdf",
        "HSTK_Quyen-ii-4-ban-ve-tuong-chan-cau.pdf",
        "HSTK_Thiet-ke-ky-thuat-thiet-ke-cong-hop.pdf",
        "250922_BV_PVB_Binh-do-du-an.pdf",
        "240422_BCKS_24-HECO-045-H.C_Dia-chat.pdf",
    )
    for legacy in screenshot2_legacy:
        assert is_standardized_filename(legacy) is False, f"Expected legacy to need rename: {legacy}"

    # 4. CTTH01-16 stripped cleanly & Tap-viii Roman numeral preserved uppercase
    n_ctth = build_standardized_filename(
        "HSTK_CTTH01-16_Quyen-ii-5-ban-ve-dien-chieu-sang.pdf",
        issue_date=None,
        doc_type="Hồ sơ thiết kế",
        doc_number="CTTH01-16",
        summary=None,
    )
    assert n_ctth == "HSTK_QII-5_Dien chieu sang.pdf"
    assert "CTTH" not in n_ctth

    n_tkkt = build_standardized_filename(
        "HSTK_Thiet-ke-ky-thuat-thiet-ke-cong-hop.pdf",
        issue_date=None,
        doc_type="Hồ sơ thiết kế",
        doc_number=None,
        summary=None,
    )
    assert n_tkkt == "HSTKKT_Thiet ke cong hop.pdf"
    assert is_standardized_filename(n_tkkt) is True

    n_hsdt_roman = build_standardized_filename(
        "HSDT_24-HECO-045-H.C_Tap-viii-chi-dan-ky-thuat.pdf",
        issue_date=None,
        doc_type="Hồ sơ dự thầu",
        doc_number=None,
        summary=None,
    )
    assert "Tap VIII " in n_hsdt_roman


def test_rename_succeeds_for_over_260_char_source_path_and_recovers_stale_db_path(
    tmp_path: Path,
    initialized_db: DatabaseManager,
    tmp_config: AppConfig,
) -> None:
    """Files whose source path exceeds Windows MAX_PATH (260 chars) rename & undo cleanly; stale DB paths recover via SHA-256."""
    app = QApplication.instance() or QApplication([])

    # 1. Build a real > 265-char source path (reproducing Windows MAX_PATH failure)
    deep_dir = tmp_path
    seg_idx = 0
    while len(str(deep_dir)) < 228:
        deep_dir = deep_dir / f"Ho_so_de_xuat_Phan_III_Thau_phu_dac_biet_{seg_idx:02d}"
        seg_idx += 1
    os.makedirs(to_windows_long_path(deep_dir), exist_ok=True)
    long_src = deep_dir / "2. XN TGDA + QD 2352 CLVH (DUNG CHUNG).pdf"
    assert len(str(long_src)) > 260
    with open(to_windows_long_path(long_src), "wb") as fh:
        fh.write(b"%PDF-1.4 ultra-long-path-content")

    # Direct execute_file_operation MUST find & rename the >260-char file cleanly!
    outcome = execute_file_operation(
        FileOperationPlanItem(
            doc_id=101,
            source_path=long_src,
            target_filename="HSDT_XN-TGDA-QD-2352-CLVH.pdf",
        ),
        save_mode=SAVE_MODE_IN_PLACE,
    )
    assert outcome.action == "RENAMED", outcome.message
    assert outcome.dest_path is not None
    assert _is_file_safe(outcome.dest_path) is True
    assert _is_file_safe(long_src) is False

    # 2. RenameView recovers a file whose path in DB was stale (externally renamed with same SHA-256)
    folder_repo = FolderRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)
    fdir = tmp_path / "RecoveryDir"
    fdir.mkdir()
    folder = folder_repo.ensure_folder(WatchedFolder(path=str(fdir), display_name="RecoveryDir"))
    assert folder.id is not None

    pdf_bytes = b"%PDF-1.4 unique-recovery-content-999"
    sha = hashlib.sha256(pdf_bytes).hexdigest()
    # Disk already has the externally-renamed file, while DB still holds the stale legacy filename
    actual_on_disk = fdir / "BC_Nguon_tien_cap_cho_du_an_external.pdf"
    actual_on_disk.write_bytes(pdf_bytes)
    stale_db_path = fdir / "0000-00-00_BC_KhongSo_BAO_CAO_NGUON_TIEN_CAP_CHO_DU_AN.pdf"

    doc_id = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(fdir),
            relative_path=stale_db_path.name,
            file_path=str(stale_db_path),
            file_name=stale_db_path.name,
            file_size=len(pdf_bytes),
            mtime_ns=1,
            sha256=sha,
            page_count=2,
            pdf_type=PdfType.TEXT,
            file_sync_state=FileSyncState.READY,
            doc_type="Báo cáo",
            issue_date="2025-11-20",
            summary="Báo cáo nguồn tiền cấp cho dự án",
            review_status=ReviewStatus.AUTO_VERIFIED,
        )
    )

    doc_svc = DocumentService(initialized_db)
    settings_svc = SettingsService(initialized_db, tmp_config)
    rv = RenameView(doc_svc, settings_svc)
    doc = doc_repo.get_by_id(doc_id)
    assert doc is not None
    rv._all_documents = [doc]
    rv._check_state[doc_id] = True
    rv._apply_page()
    app.processEvents()

    succeeded, skipped, errors = rv.execute_selected(silent=True, confirm=False)
    assert errors == [], errors
    assert succeeded == 1 and skipped == 0

    updated = doc_repo.get_by_id(doc_id)
    assert updated is not None
    assert updated.file_name == "251120_BC_Nguon tien cap cho du an.pdf"
    assert _is_file_safe(updated.file_path) is True

    # Undo batch also works cleanly
    hist = RenameHistoryService(initialized_db)
    batches = hist.list_batches()
    assert len(batches) >= 1
    undo_res = hist.undo_batch(batches[0])
    assert undo_res.restored == 1 and not undo_res.errors

    rv.shutdown_async()
    rv.close()
    app.processEvents()
