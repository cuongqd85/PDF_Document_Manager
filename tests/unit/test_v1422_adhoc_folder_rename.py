"""Unit & UI tests for v1.4.22: Ad-hoc folder/file picker, re-extraction proposal, in-place rename & Undo."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.adhoc_rename_service import (
    AdHocRenameService,
    discover_pdfs_in_folder,
)
from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AiConfig, AppConfig, AutoRenameConfig
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.ui.views.rename_view import RenameView
from pdf_doc_manager.ui.widgets.adhoc_rename_dialog import AdHocRenameDialog


class _StubVisionAiClient:
    def __init__(self, payloads_by_name: dict[str, dict[str, Any]]) -> None:
        self._payloads = payloads_by_name

    def is_configured(self) -> bool:
        return True

    def extract_metadata_from_image(
        self,
        image_bytes: bytes,
        *,
        file_name: str,
        page_count: int = 1,
    ) -> dict[str, Any]:
        del image_bytes, page_count
        return self._payloads[file_name]


def _write_real_pdf(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (240, 320), "white").save(path, "PDF")


def test_adhoc_service_discover_extract_propose_rename_and_undo(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    """AdHocRenameService discovers arbitrary folders, proposes fresh AI names, renames & undoes both external & DB-tracked PDFs."""
    # 1. Untracked external folder (not in WatchedFolders) with subfolder
    ext_root = tmp_path / "ExternalFolder"
    f_ext = ext_root / "241105_HSTK_24-HECO-045-H.C_Quyen-ii-1.pdf"
    f_sub = ext_root / "Sub" / "240422_BCKS_KhongSo_Dia_chat.pdf"
    f_other = ext_root / "notes.txt"
    _write_real_pdf(f_ext)
    _write_real_pdf(f_sub)
    f_other.write_text("ignore", encoding="utf-8")

    assert discover_pdfs_in_folder(ext_root, recursive=False) == [f_ext]
    assert discover_pdfs_in_folder(ext_root, recursive=True) == [f_ext, f_sub]

    # 2. Also create a DB-tracked PDF in a watched folder
    folder_repo = FolderRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)
    watched_dir = tmp_path / "TrackedProject"
    f_db = watched_dir / "scan_cv_raw.pdf"
    _write_real_pdf(f_db)
    wf = folder_repo.ensure_folder(WatchedFolder(path=str(watched_dir), display_name="Tracked"))
    assert wf.id is not None
    db_doc_id = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=wf.id,
            folder_path=str(watched_dir),
            relative_path=f_db.name,
            file_path=str(f_db),
            file_name=f_db.name,
            file_size=f_db.stat().st_size,
            mtime_ns=f_db.stat().st_mtime_ns,
            sha256="a" * 64,
            page_count=1,
            pdf_type=PdfType.SCANNED,
            file_sync_state=FileSyncState.READY,
            doc_type="Công văn",
            issue_date="2026-07-22",
            doc_number="2591/BQLDA-DA5",
            summary="V/v tình hình GPMB cầu vượt sông",
            review_status=ReviewStatus.AUTO_VERIFIED,
        )
    )

    svc = AdHocRenameService(initialized_db)
    rcfg = AutoRenameConfig()
    items = svc.load_items([f_ext, f_sub, f_db], rcfg)
    assert len(items) == 3

    # Tracked doc gets instant proposal from DB without needing AI
    db_item = next(it for it in items if it.db_doc_id == db_doc_id)
    assert db_item.proposed_name == "260722_CV_2591-BQLDA-DA5_Tinh-hinh-GPMB-cau-vuot-song.pdf"

    # Run stub AI Vision on the 2 untracked external files
    stub_ai = _StubVisionAiClient(
        {
            f_ext.name: {
                "is_administrative_document": True,
                "doc_type": "Thiết kế kỹ thuật",
                "doc_number": "24-HECO-045-H.C",
                "issue_date": "2024-11-05",
                "issuer_name": "Tư vấn thiết kế HECO",
                "summary": "Quyển II.1: Bản vẽ thiết kế cầu vượt sông (Bước Thiết kế kỹ thuật)",
                "document_group": "Thiết kế",
            },
            f_sub.name: {
                "is_administrative_document": True,
                "doc_type": "Báo cáo khảo sát",
                "doc_number": None,
                "issue_date": "2024-04-22",
                "issuer_name": "Tư vấn khảo sát",
                "summary": "Báo cáo khảo sát địa chất công trình cầu đường sắt",
                "document_group": "Khảo sát",
            },
        }
    )
    ext_item = next(it for it in items if it.file_path == f_ext)
    sub_item = next(it for it in items if it.file_path == f_sub)
    svc.extract_and_propose_item(
        ext_item, rename_config=rcfg, ai_config=AiConfig(), use_ai=True, ai_client=stub_ai
    )
    svc.extract_and_propose_item(
        sub_item, rename_config=rcfg, ai_config=AiConfig(), use_ai=True, ai_client=stub_ai
    )
    assert ext_item.proposed_name == "HSTKKT_QII-1_Cau-vuot-song.pdf"
    assert sub_item.proposed_name == "BCKS_Dia-chat-cong-trinh-cau-duong-sat.pdf"

    # Execute renames on all 3 items
    renamed_pairs, skipped, errors = svc.execute_renames(items)
    assert errors == [] and skipped == 0 and len(renamed_pairs) == 3
    assert (ext_root / "HSTKKT_QII-1_Cau-vuot-song.pdf").is_file()
    assert (ext_root / "Sub" / "BCKS_Dia-chat-cong-trinh-cau-duong-sat.pdf").is_file()
    assert (watched_dir / "260722_CV_2591-BQLDA-DA5_Tinh-hinh-GPMB-cau-vuot-song.pdf").is_file()
    # DB row for tracked doc is updated in sync!
    updated_db_doc = doc_repo.get_by_id(db_doc_id)
    assert updated_db_doc is not None
    assert updated_db_doc.file_name == "260722_CV_2591-BQLDA-DA5_Tinh-hinh-GPMB-cau-vuot-song.pdf"

    # Undo restores ALL 3 files (both external and tracked DB) back to original names
    restored, undo_errors = svc.undo_renames(renamed_pairs)
    assert restored == 3 and undo_errors == []
    assert f_ext.is_file() and f_sub.is_file() and f_db.is_file()
    restored_db_doc = doc_repo.get_by_id(db_doc_id)
    assert restored_db_doc is not None and restored_db_doc.file_name == f_db.name


def test_adhoc_rename_dialog_and_rename_view_button(
    tmp_path: Path,
    initialized_db: DatabaseManager,
    tmp_config: AppConfig,
) -> None:
    """AdHocRenameDialog loads any folder, supports editing target names, renames & undoes cleanly."""
    app = QApplication.instance() or QApplication([])
    doc_svc = DocumentService(initialized_db)
    settings_svc = SettingsService(initialized_db, tmp_config)

    rv = RenameView(doc_svc, settings_svc)
    assert hasattr(rv, "btn_adhoc_rename")
    assert "thư mục / file bất kỳ" in rv.btn_adhoc_rename.text().lower()

    ad_dir = tmp_path / "AnyFolder"
    pdf = ad_dir / "241105_HSTK_24-HECO-045-H.C_Quyen-ii-4-ban-ve-tuong-chan.pdf"
    _write_real_pdf(pdf)

    dlg = AdHocRenameDialog(doc_svc, settings_svc, initial_dir=ad_dir)
    loaded = dlg.load_folder(ad_dir, recursive=False)
    assert loaded == 1
    assert dlg.tbl_files.rowCount() == 1
    assert dlg.tbl_files.item(0, dlg.COL_TARGET).text() == "HSTK_QII-4_Tuong-chan.pdf"

    # User edits target filename directly in the table
    dlg.tbl_files.item(0, dlg.COL_TARGET).setText("HSTKKT_QII-4_Tuong-chan-dau-cau.pdf")
    app.processEvents()
    assert dlg._items[0].proposed_name == "HSTKKT_QII-4_Tuong-chan-dau-cau.pdf"

    # Execute & Undo directly inside dialog
    renamed_n, skipped_n, errs = dlg.execute_selected_renames(silent=True, confirm=False)
    assert renamed_n == 1 and skipped_n == 0 and errs == []
    assert (ad_dir / "HSTKKT_QII-4_Tuong-chan-dau-cau.pdf").is_file()
    assert dlg.btn_undo_last.isEnabled() is True

    restored_n, undo_errs = dlg.undo_last_batch(silent=True)
    assert restored_n == 1 and undo_errs == []
    assert pdf.is_file()

    dlg.close()
    rv.shutdown_async()
    rv.close()
    app.processEvents()
