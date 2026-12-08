"""v1.4.9: New documents in watched folders → popup with info + PDF preview + rename proposal."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.folder_watcher_service import FolderWatcherService
from pdf_doc_manager.application.rename_history_service import RenameHistoryService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import FileSyncState, PdfType
from pdf_doc_manager.domain.models import DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.widgets.new_document_dialog import NewDocumentArrivalDialog
from tests.fixtures.pdf_factory import create_text_pdf


def _seed(db: DatabaseManager, root: Path) -> tuple[int, int, int]:
    root.mkdir(parents=True, exist_ok=True)
    fid = FolderRepository(db).add_folder(
        WatchedFolder(path=str(root), display_name="Dự án Mẫu", project_name="Dự án Mẫu")
    )
    repo = DocumentRepository(db)
    ids: list[int] = []
    for idx, (name, meta) in enumerate(
        (
            (
                "scan moi 0012.pdf",
                dict(doc_type="Công văn", doc_number="128/BQLDA-KT", issue_date="2026-05-18",
                     issuer_name="BAN QUẢN LÝ DỰ ÁN", summary="V/v thẩm định hồ sơ thiết kế bản vẽ thi công"),
            ),
            (
                "260520_QD_55-QD-UBND_Phe-duyet.pdf",
                dict(doc_type="Quyết định", doc_number="55/QĐ-UBND", issue_date="2026-05-20",
                     summary="Phê duyệt dự toán"),
            ),
        ),
        start=1,
    ):
        p = create_text_pdf(root / name, pages_text=[["UBND TINH MAU", "So 128/BQLDA-KT", "Noi dung mau"]])
        ids.append(
            repo.upsert_document(
                DocumentRecord(
                    folder_id=fid, file_path=str(p), folder_path=str(root), relative_path=name,
                    file_name=name, file_size=p.stat().st_size, mtime_ns=p.stat().st_mtime_ns,
                    sha256=f"{idx:064x}", page_count=1, pdf_type=PdfType.TEXT,
                    file_sync_state=FileSyncState.READY, **meta,
                ),
                pages=None,
                sync_fts=False,
            )
        )
    return fid, ids[0], ids[1]


def test_arrival_dialog_shows_info_preview_and_renames_on_click(
    qtbot, tmp_path: Path, initialized_db: DatabaseManager
) -> None:
    _, raw_id, std_id = _seed(initialized_db, tmp_path / "Watch")
    svc = DocumentService(initialized_db)
    dlg = NewDocumentArrivalDialog(svc)
    qtbot.addWidget(dlg)
    assert dlg.add_documents([raw_id, std_id, raw_id]) == 2  # deduplicated
    dlg.show()

    # 1. First (non-standard) document: info + preview + rename proposal
    assert dlg.current_document_id() == raw_id
    assert "2 văn bản mới" in dlg.lbl_header.text()
    assert dlg._info_labels["doc_number"].text() == "128/BQLDA-KT"
    assert dlg._info_labels["issue_date"].text() == "18/05/2026"
    assert "thẩm định" in dlg._info_labels["summary"].text()
    assert dlg.rename_box.isVisible()
    assert dlg.txt_proposed.text().startswith("260518_CV_128-BQLDA-KT_")
    qtbot.waitUntil(lambda: not dlg.pdf_viewer.is_rendering(), timeout=8000)
    assert dlg.pdf_viewer._last_pixmap is not None

    # 2. Rename only happens on explicit click; DB + audit (undoable batch) updated
    old_path = Path(svc.doc_repo.get_by_id(raw_id).file_path)  # type: ignore[union-attr]
    assert old_path.exists()
    assert dlg.rename_current() is True
    doc = svc.doc_repo.get_by_id(raw_id)
    assert doc is not None and doc.file_name.startswith("260518_CV_128-BQLDA-KT_")
    assert Path(doc.file_path).is_file() and not old_path.exists()
    assert not dlg.rename_box.isVisible()
    assert "Đã đổi tên" in dlg.lbl_rename_state.text()
    batches = RenameHistoryService(initialized_db).list_batches()
    assert batches and batches[0].undoable_count == 1

    # 3. Already-standardized document: no rename proposal
    dlg._step(1)
    assert dlg.current_document_id() == std_id
    assert not dlg.rename_box.isVisible()
    assert "đúng mẫu" in dlg.lbl_rename_state.text()
    dlg.close()


def test_main_window_pops_up_arrival_dialog_on_watcher_batch(
    qtbot, tmp_path: Path, initialized_db: DatabaseManager
) -> None:
    _, raw_id, std_id = _seed(initialized_db, tmp_path / "Watch2")
    cfg = AppConfig.create(base_dir=tmp_path / "cfg", portable=False)
    cfg.tray.minimize_to_tray = False
    assert cfg.watcher.popup_on_new_docs is True
    win = MainWindow(initialized_db, cfg)
    qtbot.addWidget(win)
    win.show()
    win.watcher_batch_completed.emit([raw_id])
    qtbot.waitUntil(lambda: getattr(win, "_new_docs_dialog", None) is not None, timeout=5000)
    dlg = win._new_docs_dialog
    assert dlg.isVisible() and dlg.document_ids() == [raw_id]
    # A second batch appends into the same open window
    win.watcher_batch_completed.emit([std_id])
    qtbot.waitUntil(lambda: dlg.document_ids() == [raw_id, std_id], timeout=5000)
    # "Don't show again" persists the preference
    dlg.chk_dont_popup.setChecked(True)
    dlg.close()
    assert cfg.watcher.popup_on_new_docs is False
    win.close()


def test_watch_targets_include_scan_folders_and_dedupe(
    tmp_path: Path, initialized_db: DatabaseManager
) -> None:
    parent = tmp_path / "watch_targets" / "ProjectRoot"
    child = parent / "SubFolder"
    other = tmp_path / "watch_targets" / "ScanFolder"
    for d in (child, other):
        d.mkdir(parents=True)
    FolderRepository(initialized_db).add_folder(WatchedFolder(path=str(other), display_name="Scan"))
    FolderRepository(initialized_db).add_folder(WatchedFolder(path=str(child), display_name="Child"))
    cfg = AppConfig.create(base_dir=tmp_path / "cfgw", portable=False)
    cfg.automation.inbox_dir = str(parent)  # inbox == project → watched once (project mode)
    cfg.automation.project_dirs = [str(parent)]
    svc = FolderWatcherService(initialized_db, cfg)
    targets = svc._resolve_watch_targets()
    paths = {(str(p), mode) for p, mode, _ in targets}
    assert (str(parent), "project") in paths
    assert (str(other), "project") in paths  # scan folder now watched
    assert all(str(p) != str(child) for p, _, _ in targets)  # covered by recursive parent
    assert all(mode != "inbox" for _, mode, _ in targets)
    cfg.watcher.watch_scan_folders = False
    assert all(str(p) != str(other) for p, _, _ in svc._resolve_watch_targets())
