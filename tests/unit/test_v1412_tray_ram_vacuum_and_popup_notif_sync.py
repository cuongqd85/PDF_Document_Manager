"""Tests for v1.4.12: tray RAM trim, SQLite VACUUM button, and auto-dismissing notifications after popup rename."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.backup_service import BackupService
from pdf_doc_manager.application.folder_service import FolderService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import FileSyncState, ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord, PageContent
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.settings_view import SettingsView
from pdf_doc_manager.ui.workers.async_runner import wait_ui_thread_pool_done
from tests.fixtures.pdf_factory import create_text_pdf


def _pump(app: QApplication, rounds: int = 8) -> None:
    wait_ui_thread_pool_done(5000)
    for _ in range(rounds):
        app.processEvents()


def test_compact_database_reclaims_space_and_settings_button_respects_busy(tmp_path: Path) -> None:
    """SQLite VACUUM reclaims deleted-page bloat safely and refuses while background jobs are busy."""
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)

    cfg = AppConfig.create(base_dir=tmp_path / "appdata", portable=False)
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    try:
        docs_dir = tmp_path / "Docs"
        docs_dir.mkdir()
        fl = FolderService(db).add_folder(docs_dir, project_name="Du An Mau")
        drepo = DocumentRepository(db)

        # Insert bulky text pages then delete them to create reclaimable free pages
        big_text = "Noi dung ho so cong trinh mau " * 4000
        ids: list[int] = []
        for i in range(6):
            p = create_text_pdf(docs_dir / f"doc_{i}.pdf", [[f"Doc {i}"]])
            did = drepo.upsert_document(
                DocumentRecord(
                    folder_id=int(fl.id),  # type: ignore[arg-type]
                    file_path=str(p.resolve()),
                    folder_path=str(docs_dir.resolve()),
                    relative_path=p.name,
                    file_name=p.name,
                    file_size=p.stat().st_size,
                    mtime_ns=p.stat().st_mtime_ns,
                    sha256=f"sha-{i}",
                    file_sync_state=FileSyncState.READY,
                    page_count=1,
                    review_status=ReviewStatus.AUTO_VERIFIED,
                    content_extracted_at="2026-06-01T00:00:00Z",
                ),
                pages=[PageContent(page_number=1, raw_text=big_text, normalized_text=big_text)],
            )
            ids.append(did)
        drepo.delete_documents(ids)

        busy_flag = {"busy": True}
        sv = SettingsView(
            SettingsService(db, cfg),
            BackupService(db, cfg),
            is_busy_provider=lambda: busy_flag["busy"],
        )
        # While busy -> safely returns None
        assert sv.compact_database(silent=True) is None

        # When idle -> compacts cleanly & reduces total DB footprint
        busy_flag["busy"] = False
        res = sv.compact_database(silent=True)
        assert res is not None
        before_b, after_b = res
        assert before_b > after_b
        ok, msgs = db.check_integrity()
        assert ok is True and msgs == ["ok"]
        assert db.check_fts5_support() is True
        sv.close()
    finally:
        db.close(final=True)


def test_tray_minimize_trims_pdf_cache_and_sqlite_memory(tmp_path: Path) -> None:
    """Hiding to tray / calling trim_background_memory clears PDF image cache & shrinks SQLite cleanly."""
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)

    cfg = AppConfig.create(base_dir=tmp_path / "appdata", portable=False)
    cfg.tray.enabled = True
    cfg.tray.minimize_to_tray = True
    cfg.automation.watch_enabled = False
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    win = MainWindow(db, cfg)
    try:
        img = QImage(32, 32, QImage.Format.Format_ARGB32)
        img.fill(0xFFFFFFFF)
        win.pdf_page_cache.put((1, "demo.pdf", 1, 150), img)
        assert win.pdf_page_cache.size() == 1

        # Simulate active tray hide via closeEvent
        win._tray_enabled_active = True
        win.show()
        _pump(app, 3)
        win.close()  # ignored & hidden to tray -> triggers trim_background_memory() silently (no toast spam)
        assert win.isVisible() is False
        assert win.pdf_page_cache.size() == 0
        assert win._tray_toast_history == []

        # DB remains healthy and queryable after shrink_memory
        ok, _ = db.check_integrity()
        assert ok is True
    finally:
        win._force_quit = True
        win.close()
        db.close(final=True)


def test_popup_rename_and_keep_auto_dismisses_main_banners_and_notifications(tmp_path: Path) -> None:
    """Handling docs in NewDocumentArrivalDialog auto-clears main rename banners & unread notification badge."""
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)

    cfg = AppConfig.create(base_dir=tmp_path / "appdata", portable=False)
    cfg.tray.minimize_to_tray = False
    cfg.automation.watch_enabled = False
    cfg.watcher.suggest_rename_on_new = True
    cfg.watcher.popup_on_new_docs = True
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    win = MainWindow(db, cfg)
    try:
        docs_dir = tmp_path / "DuAn"
        docs_dir.mkdir()
        fl = FolderService(db).add_folder(docs_dir, project_name="Dự án Cầu Sông Hồng", project_code="DA-SH")
        drepo = DocumentRepository(db)

        p1 = create_text_pdf(docs_dir / "scan_01.pdf", [["Cong van 101"]])
        p2 = create_text_pdf(docs_dir / "scan_02.pdf", [["Cong van 102"]])
        d1 = drepo.upsert_document(
            DocumentRecord(
                folder_id=int(fl.id),  # type: ignore[arg-type]
                file_path=str(p1.resolve()),
                folder_path=str(docs_dir.resolve()),
                relative_path=p1.name,
                file_name=p1.name,
                file_size=p1.stat().st_size,
                mtime_ns=p1.stat().st_mtime_ns,
                sha256="sha-scan-01",
                file_sync_state=FileSyncState.READY,
                page_count=1,
                doc_type="Công văn",
                doc_number="101/CV-BQL",
                issue_date="2026-06-10",
                summary="V/v trinh duyet ho so dot 1",
                review_status=ReviewStatus.AUTO_VERIFIED,
                content_extracted_at="2026-06-10T08:00:00Z",
            )
        )
        d2 = drepo.upsert_document(
            DocumentRecord(
                folder_id=int(fl.id),  # type: ignore[arg-type]
                file_path=str(p2.resolve()),
                folder_path=str(docs_dir.resolve()),
                relative_path=p2.name,
                file_name=p2.name,
                file_size=p2.stat().st_size,
                mtime_ns=p2.stat().st_mtime_ns,
                sha256="sha-scan-02",
                file_sync_state=FileSyncState.READY,
                page_count=1,
                doc_type="Công văn",
                doc_number="102/CV-BQL",
                issue_date="2026-06-11",
                summary="V/v trinh duyet ho so dot 2",
                review_status=ReviewStatus.AUTO_VERIFIED,
                content_extracted_at="2026-06-11T08:00:00Z",
            )
        )

        # Open DocumentsView so its banner is also instantiated
        win.navigate_to(MainWindow.IDX_DOCUMENTS)
        win.show()
        _pump(app, 6)

        # Simulate watcher batch arrival of 2 new non-standard documents
        win._on_watcher_batch_completed([d1, d2])
        _pump(app, 8)

        assert win.watcher_recommend_banner.isVisible() is True
        assert win.documents_view.rename_recommend_banner.isVisible() is True
        assert len(win._pending_rename_recommendations) == 2
        assert win.notification_drawer.unread_count() == 1
        assert "Thông báo (1)" in win.btn_notification_center.text()

        dlg = getattr(win, "_new_docs_dialog", None)
        assert dlg is not None
        assert dlg.document_ids() == [d1, d2]

        # 1. Rename first doc in popup -> banner narrows to 1 doc, notification still has d2
        dlg.list_docs.setCurrentRow(0)
        _pump(app, 3)
        assert dlg.rename_current(confirm=False) is True
        _pump(app, 6)
        assert [it.doc_id for it in win._pending_rename_recommendations] == [d2]
        assert win.watcher_recommend_banner.isVisible() is True
        assert win.notification_drawer.unread_count() == 1

        # 2. Handle second doc (rename it too) -> ALL main banners hide & unread count drops to 0!
        dlg.list_docs.setCurrentRow(1)
        _pump(app, 3)
        assert dlg.rename_current(confirm=False) is True
        _pump(app, 6)
        assert win._pending_rename_recommendations == []
        assert win.watcher_recommend_banner.isVisible() is False
        assert win.documents_view.rename_recommend_banner.isVisible() is False
        assert win.notification_drawer.unread_count() == 0
        assert "Thông báo (0)" in win.btn_notification_center.text()

        # Persisted notification in SQLite is also marked read
        persisted = win.notification_service.load_persisted_project_notifications(db, limit=10)
        assert all(it.is_read for it in persisted)
        dlg.close()
    finally:
        win._force_quit = True
        win.close()
        db.close(final=True)
