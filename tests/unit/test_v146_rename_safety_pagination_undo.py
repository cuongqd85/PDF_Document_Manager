"""v1.4.6: Rename tab safety (no hidden auto-rename, confirm, protect standardized names),
full-list pagination (no 100-file cap), batch history & Undo, and related fixes."""

from __future__ import annotations

import os
from pathlib import Path

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    is_standardized_filename,
)
from pdf_doc_manager.application.rename_history_service import RenameHistoryService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import (
    RENAME_MODE_AUTO,
    RENAME_MODE_OFF,
    AppConfig,
)
from pdf_doc_manager.constants import SAVE_MODE_COPY_TO_FOLDER
from pdf_doc_manager.domain.enums import AuditActionType, FileSyncState, PdfType
from pdf_doc_manager.domain.models import AuditLogEntry, DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    AuditRepository,
    DocumentRepository,
    FolderRepository,
)
from pdf_doc_manager.ui.views.rename_view import RenameView

N_RAW = 125
N_STD = 10


def _seed(db: DatabaseManager, root: Path) -> tuple[int, list[Path], list[Path]]:
    root.mkdir(parents=True, exist_ok=True)
    folder_id = FolderRepository(db).add_folder(
        WatchedFolder(path=str(root), display_name=root.name)
    )
    repo = DocumentRepository(db)
    raw_paths: list[Path] = []
    std_paths: list[Path] = []

    def _add(path: Path, idx: int) -> None:
        path.write_bytes(b"%PDF-1.4\n% test " + str(idx).encode() + b"\n")
        st = path.stat()
        repo.upsert_document(
            DocumentRecord(
                folder_id=folder_id,
                file_path=str(path),
                folder_path=str(root),
                relative_path=path.name,
                file_name=path.name,
                file_size=st.st_size,
                mtime_ns=st.st_mtime_ns,
                sha256=f"{idx:064x}",
                page_count=1,
                pdf_type=PdfType.TEXT,
                file_sync_state=FileSyncState.READY,
                doc_number=f"{idx}/CV-BQLDA",
                issue_date="2026-05-18",
                doc_type="Công văn",
                summary=f"V/v kiem tra ho so thanh toan dot {idx}",
            ),
            pages=None,
            sync_fts=False,
        )

    for i in range(1, N_RAW + 1):
        p = root / f"scan raw {i:03d}.pdf"
        _add(p, i)
        raw_paths.append(p)
    for j in range(1, N_STD + 1):
        p = root / f"2026-12-{j:02d}_CV_{900 + j}-BQLDA_Da_dung_chuan.pdf"
        _add(p, 1000 + j)
        std_paths.append(p)
    return folder_id, raw_paths, std_paths


def _make_view(qtbot, db: DatabaseManager, cfg: AppConfig) -> RenameView:
    view = RenameView(DocumentService(db), SettingsService(db, cfg))
    qtbot.addWidget(view)
    view.reload()
    qtbot.waitUntil(lambda: not view.is_loading() and view.total_count() > 0, timeout=8000)
    return view


def test_rename_tab_paginates_full_list_and_protects_standardized_names(
    qtbot, tmp_path: Path, initialized_db: DatabaseManager
) -> None:
    cfg = AppConfig.create(base_dir=tmp_path / "cfg", portable=False)
    _, raw_paths, std_paths = _seed(initialized_db, tmp_path / "Docs")
    view = _make_view(qtbot, initialized_db, cfg)

    # 1. No more 100-file cap: all 135 docs loaded, shown 100 per page across 2 pages
    assert view.total_count() == N_RAW + N_STD
    assert view.page_count() == 2
    assert view.tbl_files.rowCount() == 100
    view.go_to_page(1)
    assert view.tbl_files.rowCount() == N_RAW + N_STD - 100
    assert "Trang 2/2" in view.lbl_page.text()
    assert f"/ {N_RAW + N_STD} tệp" in view.lbl_summary.text()

    # 2. Default selection: raw files checked, already-standardized files unchecked
    assert len(view.selected_documents_all_pages()) == N_RAW

    # 3. "Select all" covers every page, but standardized names stay protected in In-place mode
    view._set_all_checked(True)
    assert len(view.selected_documents_all_pages()) == N_RAW + N_STD
    plan = view.build_plan_items()
    assert len(plan) == N_RAW
    assert f"({N_RAW} tệp)" in view.btn_execute.text()

    # 4. Execute across ALL pages (silent → no dialogs), protected files untouched
    ok, skipped, errors = view.execute_selected(silent=True)
    qtbot.waitUntil(lambda: not view.is_loading(), timeout=8000)
    assert errors == []
    assert ok == N_RAW
    assert all(not p.exists() for p in raw_paths)
    assert all(p.exists() for p in std_paths)

    # 5. Batch history + Undo restores every original filename
    hist = RenameHistoryService(initialized_db)
    batches = hist.list_batches()
    assert batches and batches[0].total == N_RAW
    assert batches[0].undoable_count == N_RAW
    outcome = hist.undo_batch(batches[0])
    assert outcome.restored == N_RAW and outcome.errors == []
    assert all(p.exists() for p in raw_paths)
    doc = DocumentRepository(initialized_db).get_by_path(str(raw_paths[0]))
    assert doc is not None and doc.file_name == raw_paths[0].name
    # A second undo of the same batch is a safe no-op
    assert hist.list_batches()[0].undoable_count == 0
    view.shutdown_async()


def test_mode_switch_resets_selection_and_auto_mode_is_visible(
    qtbot, tmp_path: Path, initialized_db: DatabaseManager
) -> None:
    cfg = AppConfig.create(base_dir=tmp_path / "cfg2", portable=False)
    _seed(initialized_db, tmp_path / "Docs2")
    view = _make_view(qtbot, initialized_db, cfg)

    # Visible auto-rename policy (default OFF) with reassuring status text
    assert view.cmb_auto_mode.currentData() == RENAME_MODE_OFF
    assert "Không tự đổi tên" in view.lbl_auto_warning.text()
    view.set_auto_rename_mode(RENAME_MODE_AUTO)
    assert cfg.auto_rename.allows_auto() is True
    assert view.cmb_auto_mode.currentData() == RENAME_MODE_AUTO
    assert "ĐANG BẬT" in view.lbl_auto_warning.text()
    view.set_auto_rename_mode(RENAME_MODE_OFF)
    assert cfg.auto_rename.allows_auto() is False

    # Select all in Copy mode, then switch back to In-place → selections reset to safe defaults
    view.rad_copy_folder.setChecked(True)
    assert view.current_save_mode() == SAVE_MODE_COPY_TO_FOLDER
    view._set_all_checked(True)
    assert len(view.selected_documents_all_pages()) == N_RAW + N_STD
    view.rad_in_place.setChecked(True)
    assert len(view.selected_documents_all_pages()) == N_RAW
    qtbot.waitUntil(lambda: not view.is_loading(), timeout=8000)
    view.shutdown_async()


def test_legacy_rename_rows_are_grouped_into_undoable_batch(
    tmp_path: Path, initialized_db: DatabaseManager
) -> None:
    _, raw_paths, _ = _seed(initialized_db, tmp_path / "Legacy")
    repo = DocumentRepository(initialized_db)
    audit = AuditRepository(initialized_db)
    # Simulate a v1.4.5 untagged rename run on 3 files
    for i, p in enumerate(raw_paths[:3], start=1):
        doc = repo.get_by_path(str(p))
        assert doc is not None and doc.id is not None
        new_p = p.with_name(f"260518_CV_{i}-CV-BQLDA_Moi.pdf")
        p.rename(new_p)
        st = new_p.stat()
        repo.mark_moved(
            doc.id,
            new_folder_id=doc.folder_id,
            new_file_path=str(new_p),
            new_folder_path=doc.folder_path,
            new_relative_path=new_p.name,
            new_file_name=new_p.name,
            file_size=st.st_size,
            mtime_ns=st.st_mtime_ns,
        )
        audit.record(
            AuditLogEntry(
                document_id=doc.id,
                field_name="file_name",
                action_type=AuditActionType.EDIT,
                old_value=p.name,
                new_value=new_p.name,
                changed_by="USER",
                reason="Đổi tên & Lưu trữ (IN_PLACE/RENAMED)",
            )
        )
    hist = RenameHistoryService(initialized_db)
    batches = hist.list_batches()
    assert len(batches) == 1 and batches[0].total == 3 and batches[0].undoable_count == 3
    out = hist.undo_batch(batches[0].key)
    assert out.restored == 3
    assert all(p.exists() for p in raw_paths[:3])


def test_restandardize_fallback_strips_stale_prefix() -> None:
    name = build_standardized_filename(
        "2026-11-20_VB_KhongSo_BC_Nguon_tien_cap_vao_DA_thang_11_2026.pdf",
        issue_date="2026-11-20",
        doc_type="Báo cáo",
        doc_number=None,
        summary=None,
    )
    assert name.startswith("261120_BC_")
    assert "2026-11-20" not in name and "KhongSo" not in name and "-VB-" not in name
    assert is_standardized_filename(name)


def test_mark_missing_ignores_files_moved_outside_scan_root(
    tmp_path: Path, initialized_db: DatabaseManager
) -> None:
    folder_id, raw_paths, _ = _seed(initialized_db, tmp_path / "Root")
    repo = DocumentRepository(initialized_db)
    archive = tmp_path / "Kho" / "01_Phap_ly"
    archive.mkdir(parents=True)
    moved = archive / raw_paths[0].name
    os.replace(raw_paths[0], moved)
    doc = repo.get_by_path(str(raw_paths[0]))
    assert doc is not None and doc.id is not None
    repo.mark_moved(
        doc.id,
        new_folder_id=folder_id,
        new_file_path=str(moved),
        new_folder_path=str(archive),
        new_relative_path=moved.name,
        new_file_name=moved.name,
        file_size=moved.stat().st_size,
        mtime_ns=moved.stat().st_mtime_ns,
    )
    raw_paths[1].unlink()  # truly deleted file inside root
    active = {str(p) for p in raw_paths[2:]}
    missing = repo.mark_missing_not_in_paths(
        folder_id, active | {str(p) for p in (tmp_path / "Root").glob("2026-*.pdf")},
        scan_root=str(tmp_path / "Root"),
    )
    assert missing == 1
    assert repo.get_by_id(doc.id).file_sync_state == FileSyncState.READY  # type: ignore[union-attr]
