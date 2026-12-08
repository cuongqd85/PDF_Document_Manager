"""Unit & UI tests for v1.4.16: BBLV/BBNT naming, concise stakeholder tags (Ban-VPB-Contractor-TVGS),
word-boundary truncation, ALL-CAPS normalization, RenameView PDF preview & unclipped Smart Project Filing."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    fit_filename_to_path_limit,
    is_standardized_filename,
)
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.ui.views.rename_view import RenameView


def test_bblv_and_stakeholder_naming_dedupes_redundant_type_and_project_tail() -> None:
    """Biên bản làm việc uses BBLV (no redundant 'Bien-ban-lam-viec'), concise Ban/VPB/TVGS/Contractor tags."""
    # 1. Minutes with Ban + VPBank + Contractor (3 stakeholders)
    name_3 = build_standardized_filename(
        "0000-00-00_BB_KhongSo_Lam_viec_voi_VPBANK.pdf",
        issue_date="2025-04-28",
        doc_type="Biên bản",
        doc_number=None,
        issuer_name="Ban Quản lý dự án Đường sắt - Ngân hàng TMCP Việt Nam Thịnh Vượng - Công ty CP Tập đoàn Xây dựng Sông Hồng",
        summary="Biên bản làm việc về thống nhất thủ tục giải ngân đợt 3 thuộc dự án Cầu đường sắt mẫu",
    )
    assert name_3 == "250428_BBLV_Ban-VPB-SongHong_Thong-nhat-thu-tuc-giai-ngan-dot-3.pdf"
    assert is_standardized_filename(name_3) is True

    # 2. Acceptance minutes with Ban + TVGS + Alpha contractor
    name_nt = build_standardized_filename(
        "bien_ban_nghiem_thu.pdf",
        issue_date="2026-08-22",
        doc_type="Biên bản nghiệm thu",
        doc_number=None,
        issuer_name="Ban QLDA - Tư vấn giám sát - Công ty CP Alpha",
        summary="Biên bản nghiệm thu cọc khoan nhồi trụ T2 thuộc dự án cầu mẫu",
    )
    assert name_nt == "260822_BBNT_Ban-TVGS-Alpha_Coc-khoan-nhoi-tru-T2.pdf"
    assert is_standardized_filename(name_nt) is True

    # 3. Legacy file with only "Lam_viec_voi_VPBANK" in filename still picks BBLV + VPB
    name_legacy = build_standardized_filename(
        "0000-00-00_BB_KhongSo_Lam_viec_voi_VPBANK.pdf",
        issue_date="2025-04-28",
        doc_type="Biên bản",
        doc_number=None,
        issuer_name=None,
        summary="Biên bản làm việc về giải tỏa thanh toán",
    )
    assert name_legacy.startswith("250428_BBLV_VPB_Giai-toa-thanh-toan")


def test_all_caps_normalization_dangling_words_and_word_boundary_trim() -> None:
    """Normalizes noisy ALL-CAPS, preserves technical acronyms, drops dangling tail words, never splits numbers."""
    # 1. ALL CAPS normalized to readable Sentence case
    name_caps = build_standardized_filename(
        "BCTC 2023.pdf",
        issue_date="2024-05-18",
        doc_type="Hồ sơ dự thầu",
        doc_number=None,
        summary="BÁO CÁO TÀI CHÍNH HỢP NHẤT ĐÃ ĐƯỢC KIỂM TOÁN CHO NĂM TÀI CHÍNH 2023",
    )
    assert "Bao-cao-tai-chinh-hop-nhat-da-duoc" in name_caps
    assert "BAO-CAO-TAI-CHINH" not in name_caps

    # Technical acronyms stay uppercase (TKBVTC, GPMB, TVGS)
    name_tech = build_standardized_filename(
        "cv.pdf",
        issue_date="2026-06-10",
        doc_type="Công văn",
        doc_number="120/BQLDA",
        summary="PHÊ DUYỆT TKBVTC VÀ GPMB GÓI THẦU XL01",
    )
    assert "TKBVTC" in name_tech and "GPMB" in name_tech and "XL01" in name_tech

    # 2. Word-boundary path-limit trim NEVER slices '2352' into '235'
    long_dir = Path("E:/" + "A" * 218)  # dir_len = 222 -> avail = 250 - 222 - 4 - 4 = 20
    fitted = fit_filename_to_path_limit(long_dir, "HSDT_2-XN-TGDA-QD-2352-CLVH.pdf")
    assert "235." not in fitted  # never cut off last digit of 2352!
    assert fitted == "HSDT_2-XN-TGDA-QD.pdf" or fitted.endswith("2352.pdf")


def test_rename_view_pdf_preview_and_unclipped_smart_filing_expansion(
    tmp_path: Path,
    initialized_db: DatabaseManager,
    tmp_config: AppConfig,
) -> None:
    """RenameView supports live PDF preview on row click/check AND unclipped Smart Project Filing when expanded."""
    app = QApplication.instance() or QApplication([])
    folder_repo = FolderRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)

    fdir = tmp_path / "DuAnMau"
    fdir.mkdir()
    folder = folder_repo.ensure_folder(WatchedFolder(path=str(fdir), display_name="Dự án mẫu"))
    assert folder.id is not None

    pdf_file = fdir / "0000-00-00_BB_KhongSo_Lam_viec_voi_VPBANK.pdf"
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
            sha256="f" * 64,
            page_count=2,
            pdf_type=PdfType.TEXT,
            file_sync_state=FileSyncState.READY,
            doc_type="Biên bản",
            issue_date="2025-04-28",
            issuer_name="Ban QLDA - VPBank - Công ty CP Alpha",
            summary="Biên bản làm việc về giải ngân đợt 3",
            review_status=ReviewStatus.AUTO_VERIFIED,
        )
    )

    doc_svc = DocumentService(initialized_db)
    settings_svc = SettingsService(initialized_db, tmp_config)
    rv = RenameView(doc_svc, settings_svc)
    rv.resize(1280, 720)
    rv.show()
    app.processEvents()

    # 1. Smart filing collapsed by default; when expanded inside QScrollArea it keeps full >= 340px height!
    assert rv.smart_filing_collapsible.is_collapsed() is True
    assert rv.tbl_files.height() >= 250
    rv.smart_filing_collapsible.set_collapsed(False)
    app.processEvents()
    assert rv.smart_filing_panel.height() >= 300
    assert rv.smart_filing_panel.btn_open_wizard.height() >= rv.smart_filing_panel.btn_open_wizard.sizeHint().height()

    # 2. Live PDF preview loads when checking / selecting a row, and toggles cleanly
    doc = doc_repo.get_by_id(doc_id)
    assert doc is not None
    rv._all_documents = [doc]
    rv._apply_page()
    app.processEvents()

    assert rv.btn_toggle_preview.isChecked() is True
    assert rv.pdf_viewer.isVisible() is True

    # Preview triggered on check state change
    chk_item = rv.tbl_files.item(0, RenameView.COL_CHECK)
    assert chk_item is not None
    chk_item.setCheckState(Qt.CheckState.Checked)
    app.processEvents()
    assert rv._last_previewed_doc_id == doc_id

    # Toggle preview off hides pdf_viewer
    rv.btn_toggle_preview.setChecked(False)
    app.processEvents()
    assert rv.pdf_viewer.isVisible() is False

    rv.shutdown_async()
    rv.close()
    app.processEvents()
