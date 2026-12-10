"""Tests for v1.4.23: Windows Explorer right-click integration, loopback multi-file IPC,
and in-app right-click context menus across RenameView, ReviewView, and DocumentsView."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.infrastructure.watcher import win_context_menu as wcm
from pdf_doc_manager.ui.views.documents_view import DocumentsView
from pdf_doc_manager.ui.views.rename_view import RenameView
from pdf_doc_manager.ui.views.review_view import ReviewView
from pdf_doc_manager.ui.views.settings_view import SettingsView
from pdf_doc_manager.ui.widgets.adhoc_rename_dialog import AdHocRenameDialog


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_pdf(path: Path) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (240, 320), "white").save(path, "PDF")
    return path


def _make_db_env(tmp_path: Path) -> tuple[AppConfig, DatabaseManager, DocumentService, SettingsService]:
    cfg = AppConfig.load(base_dir=tmp_path / "app_data")
    cfg.ensure_directories()
    db = DatabaseManager(db_path=cfg.paths.db_path, config=cfg.database)
    db.initialize()
    return cfg, db, DocumentService(db), SettingsService(db, cfg)


# ---------------------------------------------------------------------------
# 1. Windows Explorer HKCU Registry integration (fully mocked winreg)
# ---------------------------------------------------------------------------
def test_windows_context_menu_install_check_uninstall_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    store: dict[str, dict[str, str]] = {}

    class _FakeKey:
        def __init__(self, path: str) -> None:
            self.path = path

        def __enter__(self) -> _FakeKey:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def _create_key(_root: object, subkey: str) -> _FakeKey:
        store.setdefault(subkey, {})
        return _FakeKey(subkey)

    def _open_key(_root: object, subkey: str, _res: int = 0, _access: int = 0) -> _FakeKey:
        if subkey not in store:
            raise FileNotFoundError(subkey)
        return _FakeKey(subkey)

    def _set_value(key: _FakeKey, name: str, _reserved: int, _kind: int, value: str) -> None:
        store[key.path][name] = value

    def _query_value(key: _FakeKey, name: str) -> tuple[str, int]:
        if name not in store[key.path]:
            raise FileNotFoundError(name)
        return store[key.path][name], 1

    def _delete_key(_root: object, subkey: str) -> None:
        if subkey not in store:
            raise FileNotFoundError(subkey)
        del store[subkey]

    def _delete_value(key: _FakeKey, name: str) -> None:
        if name not in store.get(key.path, {}):
            raise FileNotFoundError(name)
        del store[key.path][name]

    fake_winreg = SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        KEY_READ=1,
        KEY_SET_VALUE=2,
        REG_SZ=1,
        CreateKey=_create_key,
        OpenKey=_open_key,
        SetValueEx=_set_value,
        QueryValueEx=_query_value,
        DeleteKey=_delete_key,
        DeleteValue=_delete_value,
    )
    monkeypatch.setattr(wcm.os, "name", "nt")
    monkeypatch.setattr(wcm, "_notify_shell_assoc_changed", lambda: None)
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

    assert wcm.is_windows_context_menu_installed() is False

    ok, msg = wcm.install_windows_context_menu(
        command_prefix='"C:\\Apps\\PDFDocumentManager.exe"',
        icon_path="C:\\Apps\\PDFDocumentManager.exe",
    )
    assert ok is True
    assert "Windows Explorer" in msg
    assert wcm.is_windows_context_menu_installed() is True

    pdf_key = rf"Software\Classes\SystemFileAssociations\.pdf\shell\{wcm.VERB_KEY_NAME}"
    pdf_cmd_key = rf"{pdf_key}\command"
    dir_cmd_key = rf"Software\Classes\Directory\shell\{wcm.VERB_KEY_NAME}\command"
    bg_cmd_key = rf"Software\Classes\Directory\Background\shell\{wcm.VERB_KEY_NAME}\command"
    assert store[pdf_key]["MultiSelectModel"] == "Document"
    assert store[pdf_key]["MUIVerb"]
    assert store[pdf_cmd_key][""] == '"C:\\Apps\\PDFDocumentManager.exe" --adhoc-rename "%1"'
    assert store[dir_cmd_key][""] == '"C:\\Apps\\PDFDocumentManager.exe" --adhoc-rename "%1"'
    assert store[bg_cmd_key][""] == '"C:\\Apps\\PDFDocumentManager.exe" --adhoc-rename "%V"'
    assert wcm.get_installed_context_menu_command() == '"C:\\Apps\\PDFDocumentManager.exe" --adhoc-rename "%1"'

    # Frozen Portable auto-sync refreshes stale path unless opted_out=True
    monkeypatch.setattr(wcm.sys, "frozen", True, raising=False)
    monkeypatch.setattr(wcm.sys, "executable", "D:\\Portable\\PDFDocumentManager.exe", raising=False)
    assert wcm.sync_windows_context_menu_if_needed(opted_out=True) is False
    assert wcm.sync_windows_context_menu_if_needed(opted_out=False) is True
    assert "D:\\Portable\\PDFDocumentManager.exe" in (wcm.get_installed_context_menu_command() or "")
    # Second call is a no-op because command already matches
    assert wcm.sync_windows_context_menu_if_needed(opted_out=False) is False

    ok_u, _ = wcm.uninstall_windows_context_menu()
    assert ok_u is True
    assert wcm.is_windows_context_menu_installed() is False
    assert store == {}

    # HKCU Windows auto-start (enable, path refresh, disable)
    assert wcm.is_windows_autostart_enabled() is False
    ok_as, _ = wcm.set_windows_autostart(
        True, command_prefix='"C:\\Apps\\PDFDocumentManager.exe"', start_minimized=True
    )
    assert ok_as is True
    assert wcm.is_windows_autostart_enabled() is True
    assert wcm.get_windows_autostart_command() == '"C:\\Apps\\PDFDocumentManager.exe" --start-minimized'
    assert wcm.sync_windows_autostart_path_if_enabled() is True
    assert "D:\\Portable\\PDFDocumentManager.exe" in (wcm.get_windows_autostart_command() or "")
    assert wcm.sync_windows_autostart_path_if_enabled() is False
    ok_off, _ = wcm.set_windows_autostart(False)
    assert ok_off is True
    assert wcm.is_windows_autostart_enabled() is False


# ---------------------------------------------------------------------------
# 2. Loopback TCP IPC coalescing for multi-file Explorer right-click
# ---------------------------------------------------------------------------
def test_adhoc_ipc_coalesces_buffered_and_live_paths(tmp_path: Path) -> None:
    ipc_dir = tmp_path / "ipc"
    srv = wcm.acquire_or_forward_adhoc_ipc(["C:\\docs\\a.pdf"], state_dir=ipc_dir)
    assert srv is not None
    try:
        # Secondary Explorer invocations arrive BEFORE the dialog registers its callback
        res2 = wcm.acquire_or_forward_adhoc_ipc(["C:\\docs\\b.pdf"], state_dir=ipc_dir)
        res3 = wcm.acquire_or_forward_adhoc_ipc(["C:\\docs\\c.pdf", "C:\\docs\\d.pdf"], state_dir=ipc_dir)
        assert res2 is None
        assert res3 is None

        received: list[str] = []
        done_live = threading.Event()

        def _on_paths(items: list[str]) -> None:
            received.extend(items)
            if "C:\\docs\\live.pdf" in received:
                done_live.set()

        srv.set_callback(_on_paths)
        assert received == ["C:\\docs\\b.pdf", "C:\\docs\\c.pdf", "C:\\docs\\d.pdf"]

        # Live invocation after callback is active
        res4 = wcm.acquire_or_forward_adhoc_ipc(["C:\\docs\\live.pdf"], state_dir=ipc_dir)
        assert res4 is None
        assert done_live.wait(timeout=2.0)
        assert "C:\\docs\\live.pdf" in received
    finally:
        srv.close()

    # After server closes, a fresh invocation becomes the new primary server cleanly
    srv_next = wcm.acquire_or_forward_adhoc_ipc(["C:\\docs\\fresh.pdf"], state_dir=ipc_dir)
    assert srv_next is not None
    srv_next.close()


# ---------------------------------------------------------------------------
# 3. AdHocRenameDialog mixed folder + file loading & Explorer toggle button
# ---------------------------------------------------------------------------
def test_adhoc_dialog_load_mixed_paths_and_deduplicates(qapp: QApplication, tmp_path: Path) -> None:
    _cfg, db, doc_svc, settings_svc = _make_db_env(tmp_path)
    folder = tmp_path / "hs_folder"
    p1 = _make_pdf(folder / "doc1.pdf")
    p2 = _make_pdf(folder / "doc2.pdf")
    p3 = _make_pdf(tmp_path / "extra" / "doc3.pdf")

    dlg = AdHocRenameDialog(doc_svc, settings_svc)
    try:
        count = dlg.load_mixed_paths([folder, p1, p3], append=True)
        assert count == 3
        loaded_names = sorted(it.file_path.name for it in dlg._items)
        assert loaded_names == ["doc1.pdf", "doc2.pdf", "doc3.pdf"]
        assert dlg.tbl_files.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
        assert hasattr(dlg, "btn_win_context_menu")
        dlg._wait_preview_idle()
    finally:
        dlg.close()
        db.close(final=True)


# ---------------------------------------------------------------------------
# 4. In-app right-click context menus in RenameView, ReviewView, DocumentsView, SettingsView
# ---------------------------------------------------------------------------
def test_in_app_context_menus_and_settings_toggle(qapp: QApplication, tmp_path: Path) -> None:
    cfg, db, doc_svc, settings_svc = _make_db_env(tmp_path)
    folder_dir = tmp_path / "scan_root"
    p1 = _make_pdf(folder_dir / "a.pdf")
    p2 = _make_pdf(folder_dir / "b.pdf")

    folder_repo = FolderRepository(db)
    doc_repo = DocumentRepository(db)
    folder = folder_repo.ensure_folder(WatchedFolder(path=str(folder_dir), display_name="Scan Root"))
    assert folder.id is not None

    d1_id = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            file_path=str(p1),
            folder_path=str(folder_dir),
            relative_path="a.pdf",
            file_name="a.pdf",
            file_size=p1.stat().st_size,
            mtime_ns=p1.stat().st_mtime_ns,
            sha256="a" * 64,
            page_count=1,
            pdf_type=PdfType.SCANNED,
            file_sync_state=FileSyncState.READY,
            review_status=ReviewStatus.REVIEW_REQUIRED,
        )
    )
    d2_id = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            file_path=str(p2),
            folder_path=str(folder_dir),
            relative_path="b.pdf",
            file_name="b.pdf",
            file_size=p2.stat().st_size,
            mtime_ns=p2.stat().st_mtime_ns,
            sha256="b" * 64,
            page_count=1,
            pdf_type=PdfType.SCANNED,
            file_sync_state=FileSyncState.READY,
            review_status=ReviewStatus.NEEDS_REVIEW,
        )
    )
    d1 = doc_repo.get_by_id(d1_id)
    d2 = doc_repo.get_by_id(d2_id)
    assert d1 is not None and d2 is not None

    # RenameView
    rename_v = RenameView(doc_svc, settings_svc)
    assert rename_v.tbl_files.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
    rename_v._all_documents = [d1, d2]
    rename_v._documents = [d1, d2]
    rename_v._check_state = {int(d1.id): True, int(d2.id): False}
    assert [d.file_name for d in rename_v._context_target_documents(1)] == ["a.pdf"]
    rename_v._check_state = {int(d1.id): False, int(d2.id): False}
    assert [d.file_name for d in rename_v._context_target_documents(1)] == ["b.pdf"]
    rename_v.shutdown_async()
    rename_v.close()

    # ReviewView
    rev_v = ReviewView(doc_svc, ReviewService(db), settings_svc.list_projects)
    assert rev_v.list_queue.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
    rev_v._queue = [d1, d2]
    rev_v._checked_doc_ids = {int(d1.id), int(d2.id)}
    assert len(rev_v._context_target_docs(0)) == 2
    rev_v._checked_doc_ids.clear()
    assert [d.file_name for d in rev_v._context_target_docs(1)] == ["b.pdf"]
    emitted_paths: list[list[str]] = []
    rev_v.adhoc_rename_requested.connect(emitted_paths.append)
    rev_v.adhoc_rename_requested.emit([str(p1), str(p2)])
    assert emitted_paths == [[str(p1), str(p2)]]
    rev_v.shutdown_async()
    rev_v.close()

    # DocumentsView
    docs_v = DocumentsView(doc_svc)
    assert docs_v.table.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
    docs_emitted: list[list[str]] = []
    docs_v.adhoc_rename_requested.connect(docs_emitted.append)
    docs_v.adhoc_rename_requested.emit([str(p1)])
    assert docs_emitted == [[str(p1)]]
    docs_v.shutdown_async()
    docs_v.close()

    # SettingsView
    set_v = SettingsView(settings_svc)
    assert hasattr(set_v, "btn_toggle_win_context_menu")
    assert hasattr(set_v, "lbl_win_context_menu_status")
    assert hasattr(set_v, "chk_auto_start_windows")
    set_v.close()

    db.close(final=True)


# ---------------------------------------------------------------------------
# 5. Smart un-renamed filtering when opening a folder (skip already-standardized files)
# ---------------------------------------------------------------------------
def test_folder_load_skips_already_standardized_files_and_direct_subset_rename(
    qapp: QApplication, tmp_path: Path
) -> None:
    _cfg, db, doc_svc, settings_svc = _make_db_env(tmp_path)
    mix_dir = tmp_path / "MixedFolder"
    std1 = _make_pdf(mix_dir / "HSTKKT_QI_Thuyet-minh-chung.pdf")
    std2 = _make_pdf(mix_dir / "260722_CV_2591-BQLDA_Tinh-hinh-GPMB.pdf")
    raw1 = _make_pdf(mix_dir / "scan_chua_doi_01.pdf")
    raw2 = _make_pdf(mix_dir / "2024-11-01_HSTK_KhongSo_Cau_vuot.pdf")

    dlg = AdHocRenameDialog(doc_svc, settings_svc)
    try:
        total = dlg.load_mixed_paths([mix_dir], append=False)
        assert total == 4
        # Folder has both already-standardized & un-renamed files -> auto-filter ON!
        assert dlg.chk_only_unrenamed.isChecked() is True
        assert dlg.tbl_files.rowCount() == 2
        visible_names = {
            dlg.tbl_files.item(r, dlg.COL_ORIGINAL).text() for r in range(dlg.tbl_files.rowCount())
        }
        assert visible_names == {raw1.name, raw2.name}
        selected_names = {it.file_path.name for it in dlg._items if it.selected}
        assert selected_names == {raw1.name, raw2.name}

        # Unchecking filter shows all 4, while already-standardized files remain unchecked
        dlg.chk_only_unrenamed.setChecked(False)
        assert dlg.tbl_files.rowCount() == 4
        assert {it.file_path.name for it in dlg._items if it.already_standardized} == {
            std1.name,
            std2.name,
        }

        # Explicit individual file pick keeps all chosen files visible & selected
        dlg.load_mixed_paths([std1, raw1], append=False)
        assert dlg.chk_only_unrenamed.isChecked() is False
        assert dlg.tbl_files.rowCount() == 2
        assert all(it.selected for it in dlg._items)
        dlg._wait_preview_idle()
    finally:
        dlg.close()

    # RenameView direct subset rename renames ONLY explicitly targeted docs
    folder_repo = FolderRepository(db)
    doc_repo = DocumentRepository(db)
    wf = folder_repo.ensure_folder(WatchedFolder(path=str(mix_dir), display_name="Mix"))
    assert wf.id is not None
    id1 = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=wf.id,
            folder_path=str(mix_dir),
            relative_path=raw1.name,
            file_path=str(raw1),
            file_name=raw1.name,
            file_size=raw1.stat().st_size,
            mtime_ns=raw1.stat().st_mtime_ns,
            sha256="1" * 64,
            page_count=1,
            pdf_type=PdfType.SCANNED,
            file_sync_state=FileSyncState.READY,
            doc_type="Công văn",
            issue_date="2026-07-22",
            doc_number="101/CV-BQL",
            summary="Bao cao tien do",
        )
    )
    id2 = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=wf.id,
            folder_path=str(mix_dir),
            relative_path=raw2.name,
            file_path=str(raw2),
            file_name=raw2.name,
            file_size=raw2.stat().st_size,
            mtime_ns=raw2.stat().st_mtime_ns,
            sha256="2" * 64,
            page_count=1,
            pdf_type=PdfType.SCANNED,
            file_sync_state=FileSyncState.READY,
            doc_type="Thiết kế kỹ thuật",
            summary="Cau vuot song",
        )
    )
    rec1 = doc_repo.get_by_id(id1)
    rec2 = doc_repo.get_by_id(id2)
    assert rec1 is not None and rec2 is not None

    rv = RenameView(doc_svc, settings_svc)
    try:
        rv._all_documents = [rec1, rec2]
        rv._documents = [rec1, rec2]
        # Even if both are checked, passing docs=[rec1] renames ONLY rec1
        rv._check_state = {int(id1): True, int(id2): True}
        ok_n, skip_n, errs = rv.execute_selected(
            silent=True, confirm=False, docs=[rec1], include_protected=True
        )
        assert ok_n == 1 and skip_n == 0 and errs == []
        assert not raw1.exists()
        assert raw2.exists()
    finally:
        rv.shutdown_async()
        rv.close()

    db.close(final=True)
