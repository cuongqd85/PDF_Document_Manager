"""Tests for v1.4.13: watcher never auto-creates bogus subfolder rows & smart parent-child subfolder merge."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.folder_service import FolderService
from pdf_doc_manager.application.folder_watcher_service import FolderWatcherService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.ui.views.folders_view import FoldersView
from pdf_doc_manager.ui.workers.async_runner import wait_ui_thread_pool_done
from tests.fixtures.pdf_factory import create_text_pdf


def _pump(app: QApplication, rounds: int = 8) -> None:
    wait_ui_thread_pool_done(5000)
    for _ in range(rounds):
        app.processEvents()


def _init_env(tmp_path: Path):
    cfg = AppConfig.create(base_dir=tmp_path / "appdata", portable=False)
    cfg.ai.enabled = False
    cfg.auto_rename.mode = "OFF"
    cfg.automation.watch_enabled = True
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    return cfg, db


def test_watcher_new_file_in_nested_subfolder_stays_in_parent_watched_folder(tmp_path: Path) -> None:
    """Dropping a new PDF into a deep nested subfolder must NOT create a bogus watched_folders entry."""
    cfg, db = _init_env(tmp_path)
    try:
        parent_dir = tmp_path / "DuAn_Mau"
        nested_dir = parent_dir / "Buoc_THDA" / "Thi_cong" / "Giai_ngan"
        nested_dir.mkdir(parents=True)

        p_old = create_text_pdf(
            nested_dir / "old_giai_ngan.pdf",
            [["BAN QUAN LY DU AN", "So: 10/CV-BQLDA", "Ngay 01 thang 05 nam 2026", "V/v giai ngan dot 1"]],
        )
        fsvc = FolderService(db)
        parent_fld = fsvc.add_folder(parent_dir, project_name="Dự án Mẫu", project_code="DA-MAU")
        assert parent_fld.id is not None
        ScanService(db).scan_folder(parent_fld)

        frepo = FolderRepository(db)
        drepo = DocumentRepository(db)
        assert len(frepo.list_all()) == 1
        old_doc = drepo.get_by_path(str(p_old.resolve()))
        assert old_doc is not None and old_doc.folder_id == parent_fld.id

        # Now a brand-new PDF arrives inside `.../Giai_ngan` and FolderWatcherService processes it
        p_new = create_text_pdf(
            nested_dir / "new_giai_ngan.pdf",
            [["BAN QUAN LY DU AN", "So: 99/CV-BQLDA", "Ngay 15 thang 05 nam 2026", "V/v giai ngan dot 2"]],
        )
        watcher = FolderWatcherService(db, cfg)
        res = watcher.process_project_file(p_new)
        assert res is not None and res.document_id is not None

        # ZERO bogus `Giai_ngan` watched folder created!
        all_folders = frepo.list_all()
        assert len(all_folders) == 1
        assert all_folders[0].id == parent_fld.id

        # Both old and new docs belong to parent_fld with proper relative paths
        new_doc = drepo.get_by_id(res.document_id)
        old_doc_after = drepo.get_by_path(str(p_old.resolve()))
        assert new_doc is not None and old_doc_after is not None
        assert new_doc.folder_id == parent_fld.id
        assert old_doc_after.folder_id == parent_fld.id
        assert "Giai_ngan" in new_doc.relative_path
    finally:
        db.close(final=True)


def test_smart_subfolder_merge_handles_parent_child_and_preserves_selective_siblings(tmp_path: Path) -> None:
    """Merge cleans up subfolders covered by an active parent, while keeping selective sibling scans intact."""
    _, db = _init_env(tmp_path)
    try:
        # 1. Selective sibling subfolders WITHOUT a parent folder -> NEVER flagged for merge
        proj_b = tmp_path / "DuAn_ChonLoc"
        sub_a = proj_b / "01_Phap_ly"
        sub_b = proj_b / "02_Thi_cong"
        sub_a.mkdir(parents=True)
        sub_b.mkdir(parents=True)
        create_text_pdf(sub_a / "a.pdf", [["Phap ly"]])
        create_text_pdf(sub_b / "b.pdf", [["Thi cong"]])

        fsvc = FolderService(db)
        fa = fsvc.add_folder(sub_a, project_name="Dự án Chọn Lọc")
        fb = fsvc.add_folder(sub_b, project_name="Dự án Chọn Lọc")
        ScanService(db).scan_folder(fa)
        ScanService(db).scan_folder(fb)
        assert fsvc.find_redundant_subfolders() == []

        # 2. Parent + empty child + bogus nested child with docs -> BOTH detected & merged cleanly
        proj_a = tmp_path / "DuAn_Chinh"
        child_empty = proj_a / "Buoc_THDA"
        child_nested = child_empty / "Thi_cong" / "Giai_ngan"
        child_nested.mkdir(parents=True)
        p_root = create_text_pdf(proj_a / "root_doc.pdf", [["Root"]])
        p_gn1 = create_text_pdf(child_nested / "gn1.pdf", [["GN 1"]])
        p_gn2 = create_text_pdf(child_nested / "gn2.pdf", [["GN 2"]])

        f_parent = fsvc.add_folder(proj_a, project_name="Dự án Chính")
        f_empty = fsvc.add_folder(child_empty, project_name="Dự án Chính")
        f_gn = fsvc.add_folder(child_nested, project_name="Giai_ngan")
        ScanService(db).scan_folder(f_parent)
        # Re-scan nested child directly to simulate legacy bogus watcher folder owning those 2 docs
        ScanService(db).scan_folder(f_gn)

        drepo = DocumentRepository(db)
        assert len(drepo.list_by_folder(int(f_gn.id))) == 2  # type: ignore[arg-type]
        assert len(drepo.list_by_folder(int(f_empty.id))) == 0  # type: ignore[arg-type]

        cands = fsvc.find_redundant_subfolders()
        cand_child_ids = {int(c.child.id) for c in cands if c.child.id is not None}
        assert cand_child_ids == {int(f_empty.id), int(f_gn.id)}  # type: ignore[arg-type]

        merged_folders, moved_docs = fsvc.merge_redundant_subfolders()
        assert merged_folders == 2
        assert moved_docs == 2

        # Only f_parent + selective siblings fa, fb remain; all 3 proj_a docs now live under f_parent
        remaining_ids = {int(f.id) for f in FolderRepository(db).list_all() if f.id is not None}
        assert remaining_ids == {int(fa.id), int(fb.id), int(f_parent.id)}  # type: ignore[arg-type]
        parent_docs = drepo.list_by_folder(int(f_parent.id))  # type: ignore[arg-type]
        assert {d.file_name for d in parent_docs} == {p_root.name, p_gn1.name, p_gn2.name}
        gn1_doc = drepo.get_by_path(str(p_gn1.resolve()))
        assert gn1_doc is not None and "Giai_ngan" in gn1_doc.relative_path
    finally:
        db.close(final=True)


def test_folders_view_merge_button_badge_and_action(tmp_path: Path) -> None:
    """FoldersView updates merge button badge count and merges redundant subfolders cleanly."""
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    _, db = _init_env(tmp_path)
    try:
        parent_dir = tmp_path / "DuAn_UI"
        child_dir = parent_dir / "Sub_Child"
        child_dir.mkdir(parents=True)
        create_text_pdf(child_dir / "doc1.pdf", [["Doc 1"]])

        fsvc = FolderService(db)
        f_parent = fsvc.add_folder(parent_dir, project_name="Dự án UI")
        f_child = fsvc.add_folder(child_dir, project_name="Sub_Child")
        ScanService(db).scan_folder(f_child)

        fv = FoldersView(fsvc)
        fv.reload()
        _pump(app)
        assert fv.btn_merge_subfolders.isEnabled() is True
        assert "(1)" in fv.btn_merge_subfolders.text()

        merged, moved = fv.prompt_merge_redundant_subfolders(silent=True)
        _pump(app)
        assert merged == 1 and moved == 1
        assert fv.btn_merge_subfolders.isEnabled() is False
        assert fv.tbl_folders.rowCount() == 1
        assert len(DocumentRepository(db).list_by_folder(int(f_parent.id))) == 1  # type: ignore[arg-type]

        fv.shutdown_async()
        fv.close()
    finally:
        db.close(final=True)
