"""PySide6 / pytest-qt integration tests for Phase 4 Desktop UI and UiJobManager."""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import Qt

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import FileSyncState, ReviewStatus
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    ProjectRepository,
)
from pdf_doc_manager.domain.models import Project
from pdf_doc_manager.infrastructure.watcher.file_readiness import FileReadinessChecker
from pdf_doc_manager.infrastructure.watcher.scanner import FolderScanner
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
)
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.document_detail_dialog import DocumentDetailDialog
from pdf_doc_manager.ui.workers.job_manager import JobRequest, JobType
from tests.fixtures.pdf_factory import create_text_pdf


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_mainwindow_navigation_catalog_search_detail_review_and_folders(
    qtbot,
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    pdf_dir = tmp_path / "HoSoDuAn"
    pdf_dir.mkdir()
    pdf1 = create_text_pdf(
        pdf_dir / "125_QD_UBND.pdf",
        [
            [
                "UY BAN NHAN DAN THANH PHO HA NOI",
                "So: 125/QD-UBND",
                "Ha Noi, ngay 15 thang 05 nam 2026",
                "QUYET DINH",
                "Ve viec phe duyet ho so thiet ke tuyen duong sat metro 2",
                "Kinh gui: Bo Giao thong van tai; Ban Quan ly du an.",
                "CHU TICH",
                "Nguyen Van An",
            ]
        ],
    )
    orig_hash = _sha256(pdf1)
    orig_mtime = pdf1.stat().st_mtime_ns

    ProjectRepository(initialized_db).upsert_project(
        Project(code="M2", name="Tuyến Metro 2")
    )
    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc = DocumentRepository(initialized_db).get_by_path(str(pdf1.resolve()))
    assert doc is not None and doc.id is not None
    ExtractionService(initialized_db).extract_document(doc.id)

    win = MainWindow(initialized_db, tmp_config)
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    # 1. Dashboard KPIs reflect real DB
    assert win.dashboard_view.card_total.lbl_value.text() == "1"
    assert "Tổng số văn bản: 1" in win.lbl_status_summary.text()

    # 2. Navigate through all 7 screens cleanly
    for idx in (
        MainWindow.IDX_DOCUMENTS,
        MainWindow.IDX_SEARCH,
        MainWindow.IDX_REVIEW,
        MainWindow.IDX_FOLDERS,
        MainWindow.IDX_STATS,
        MainWindow.IDX_SETTINGS,
        MainWindow.IDX_DASHBOARD,
    ):
        win.navigate_to(idx)
        assert win.stack.currentIndex() == idx

    # 3. Document Catalog displays 17 columns (including [✓] & v1.1.0 AI summary columns) and applies filters
    win.navigate_to(MainWindow.IDX_DOCUMENTS)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.documents_view.model.columnCount() == 17
    assert win.documents_view.model.rowCount() == 1
    idx_filter = win.documents_view.cmb_doc_type.findData("Quyết định")
    assert idx_filter >= 0
    win.documents_view.cmb_doc_type.setCurrentIndex(idx_filter)
    win.documents_view._on_apply_filters()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.documents_view.model.rowCount() == 1
    win.documents_view.clear_filters()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    # 4. Unified Search FTS5 Vietnamese (without accents) inside Danh mục văn bản finds result
    win.navigate_to(MainWindow.IDX_SEARCH)
    win.documents_view.run_fts_query("phe duyet ho so thiet ke")
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.documents_view.model.rowCount() == 1
    win.documents_view.clear_filters()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    # 5. Document Detail Dialog opens 4 tabs & renders read-only PDF page
    dlg = DocumentDetailDialog(win.doc_service, doc.id, initial_page=1, parent=win)
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: not dlg.pdf_viewer.is_rendering(), timeout=5000)
    assert dlg.tabs.count() == 4
    assert dlg.tbl_traces.rowCount() >= 8
    assert dlg.pdf_viewer._last_pixmap is not None
    dlg.close()

    # 6. Review Queue edits, locks, verifies, and logs AuditLog
    win.navigate_to(MainWindow.IDX_REVIEW)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.review_view.list_queue.count() == 1
    win.review_view._field_editors["doc_number"].setText("125/QĐ-UBND-ĐÃ-SỬA")  # type: ignore[attr-defined]
    win.review_view._mark_verified()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    updated = win.doc_service.get_document_detail(doc.id)
    assert updated is not None
    assert updated.document.doc_number == "125/QĐ-UBND-ĐÃ-SỬA"
    assert updated.document.review_status == ReviewStatus.HUMAN_VERIFIED

    # 7. Statistics & Settings screens reflect real DB
    win.navigate_to(MainWindow.IDX_STATS)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.statistics_view.k_total.lbl_value.text() == "1"
    win.navigate_to(MainWindow.IDX_SETTINGS)
    assert win.settings_view.list_projects.count() == 1

    win.close()
    assert _sha256(pdf1) == orig_hash
    assert pdf1.stat().st_mtime_ns == orig_mtime


def test_ui_job_manager_background_scan_extract_cancel_and_online_only(
    qtbot,
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    folder = tmp_path / "BackgroundFolder"
    folder.mkdir()
    f1 = create_text_pdf(
        folder / "cv_10.pdf",
        [
            [
                "BO GIAO THONG VAN TAI",
                "So: 10/CV-BGTVT",
                "Ha Noi, ngay 05 thang 05 nam 2026",
                "V/v kiem tra hien truong",
                "Kinh gui: Ban Quan ly du an.",
            ]
        ],
    )
    h1 = _sha256(f1)

    win = MainWindow(initialized_db, tmp_config)
    qtbot.addWidget(win)
    win.show()

    with qtbot.waitSignal(win.job_manager.job_finished, timeout=15000):
        win.job_manager.enqueue(
            JobRequest(
                job_type=JobType.SCAN_AND_EXTRACT_FOLDER,
                title="Quét & trích xuất thử",
                folder_path=folder,
                auto_ocr_main=False,
            )
        )
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    assert win.dashboard_view.card_total.lbl_value.text() == "1"
    win.navigate_to(MainWindow.IDX_DOCUMENTS)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.documents_view.model.rowCount() == 1

    # Add an ONLINE_ONLY Google Drive folder and confirm FoldersView shows it safely (not error)
    gd_dir = tmp_path / "GoogleDrive"
    gd_dir.mkdir()
    cloud_pdf = create_text_pdf(gd_dir / "remote.pdf", [["Cloud"]])
    checker = FileReadinessChecker(
        attr_getter=lambda p: FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    )
    ScanService(initialized_db, scanner=FolderScanner(checker)).scan_folder_path(gd_dir)

    win.navigate_to(MainWindow.IDX_FOLDERS)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.folders_view.tbl_folders.rowCount() == 2
    doc_cloud = DocumentRepository(initialized_db).get_by_path(str(cloud_pdf.resolve()))
    assert doc_cloud is not None and doc_cloud.file_sync_state == FileSyncState.ONLINE_ONLY

    # Cancel call when idle or active must remain safe
    win.job_manager.cancel_current()
    win.close()
    assert _sha256(f1) == h1
