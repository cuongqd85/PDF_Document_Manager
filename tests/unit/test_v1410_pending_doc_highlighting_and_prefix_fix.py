"""Tests for v1.4.10: bold/color visual distinction for pending vs renamed docs & no-date prefix fix."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.document_service import DocumentFilter, DocumentService
from pdf_doc_manager.application.file_renamer import (
    _strip_standard_prefix,
    build_standardized_filename,
    is_document_renamed,
)
from pdf_doc_manager.application.rename_history_service import (
    RenameHistoryService,
    new_rename_batch_id,
    tag_reason_with_batch,
)
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AppConfig, AutoRenameConfig
from pdf_doc_manager.domain.enums import AuditActionType, FileSyncState, ReviewStatus
from pdf_doc_manager.domain.models import AuditLogEntry, DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    AuditRepository,
    DocumentRepository,
    FolderRepository,
)
from pdf_doc_manager.ui.models.document_table_model import (
    ROW_PENDING_BG,
    ROW_PENDING_FG_STRONG,
    ROW_RENAMED_FG_MUTED,
    ROW_UNEXTRACTED_BG,
    ROW_UNEXTRACTED_FG,
    DocumentTableModel,
)
from pdf_doc_manager.ui.views.documents_view import DocumentsView
from pdf_doc_manager.ui.views.rename_view import RenameView
from pdf_doc_manager.ui.widgets.new_document_dialog import NewDocumentArrivalDialog
from pdf_doc_manager.ui.workers.async_runner import wait_ui_thread_pool_done
from tests.fixtures.pdf_factory import create_text_pdf


def _pump(app: QApplication, rounds: int = 8) -> None:
    wait_ui_thread_pool_done(5000)
    for _ in range(rounds):
        app.processEvents()


def _setup_env(tmp_path: Path):
    cfg = AppConfig.create(base_dir=tmp_path / "appdata", portable=False)
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    root = tmp_path / "Docs"
    root.mkdir()
    frepo = FolderRepository(db)
    fid = frepo.add_folder(WatchedFolder(path=str(root), display_name="Du An Mau"))
    folder = frepo.get_by_id(fid)
    assert folder is not None and folder.id is not None
    return cfg, db, root, folder


def _add_doc(
    db: DatabaseManager,
    folder: WatchedFolder,
    pdf_path: Path,
    *,
    doc_type: str | None = "Công văn",
    doc_number: str | None = "120/CV-BQL",
    issue_date: str | None = "2026-06-15",
    summary: str | None = "V/v trien khai ho so",
    content_extracted_at: str | None = "2026-06-15T10:00:00Z",
    ai_status: str = "COMPLETED",
) -> DocumentRecord:
    drepo = DocumentRepository(db)
    rec = DocumentRecord(
        folder_id=int(folder.id),  # type: ignore[arg-type]
        file_path=str(pdf_path.resolve()),
        folder_path=folder.path,
        relative_path=pdf_path.name,
        file_name=pdf_path.name,
        file_size=pdf_path.stat().st_size,
        mtime_ns=pdf_path.stat().st_mtime_ns,
        sha256=f"sha-{pdf_path.name}",
        file_sync_state=FileSyncState.READY,
        doc_type=doc_type,
        doc_number=doc_number,
        issue_date=issue_date,
        summary=summary,
        review_status=ReviewStatus.AUTO_VERIFIED,
        content_extracted_at=content_extracted_at,
        ai_status=ai_status,
    )
    doc_id = drepo.upsert_document(rec)
    saved = drepo.get_by_id(doc_id)
    assert saved is not None
    return saved


def test_strip_standard_prefix_prevents_no_date_prefix_duplication() -> None:
    """Re-standardizing no-date files must never accumulate `BC_BC-` or `VB_VB-VB-` prefixes."""
    cfg = AutoRenameConfig(omit_empty_placeholders=True)

    # 1. No-date file with known doc_type code is idempotent
    once = build_standardized_filename(
        "PL10.pdf", issue_date=None, doc_type="Báo cáo", doc_number=None, summary=None, rename_config=cfg
    )
    assert once == "BC_PL10.pdf"
    twice = build_standardized_filename(
        once, issue_date=None, doc_type="Báo cáo", doc_number=None, summary=None, rename_config=cfg
    )
    assert twice == "BC_PL10.pdf"

    # 2. Legacy duplicated prefixes are cleaned up automatically
    cleaned_vb = build_standardized_filename(
        "VB_VB-VB-VB-885-GN-dot-3.pdf",
        issue_date=None,
        doc_type=None,
        doc_number=None,
        summary=None,
        rename_config=cfg,
    )
    assert cleaned_vb == "VB_885-GN-dot-3.pdf"

    cleaned_custom = build_standardized_filename(
        "PVB_PVB-PVB-10-PTKTTC.pdf",
        issue_date=None,
        doc_type="Phiếu văn bản",
        doc_number=None,
        summary=None,
        rename_config=cfg,
    )
    assert cleaned_custom == "PVB_10-PTKTTC.pdf"

    # 3. Date-prefixed stem keeps different code that belongs to summary (e.g. `BC` inside a `CV`)
    assert _strip_standard_prefix("2026-11-20_CV_BC_thang_5", doc_type_code="CV") == "BC_thang_5"
    assert (
        _strip_standard_prefix("2026-11-20_VB_KhongSo_BC_Nguon_tien", doc_type_code="VB")
        == "BC_Nguon_tien"
    )


def test_renamed_id_tracking_and_rename_status_filter_with_undo(tmp_path: Path) -> None:
    """Repo accurately tracks standardized + audit-renamed docs and reverts status on undo."""
    _, db, root, folder = _setup_env(tmp_path)
    try:
        p_raw = create_text_pdf(root / "raw_scan_01.pdf", [["Cong van moi"]])
        p_std = create_text_pdf(root / "260615_CV_120-CV-BQL_Trien-khai.pdf", [["Da chuan"]])
        p_nodate = create_text_pdf(root / "BC_PL10.pdf", [["Bao cao khong ngay"]])

        d_raw = _add_doc(db, folder, p_raw)
        d_std = _add_doc(db, folder, p_std)
        d_nodate = _add_doc(db, folder, p_nodate, doc_type="Báo cáo", doc_number=None, issue_date=None, summary=None)

        # Simulate that `BC_PL10.pdf` was renamed from `PL10.pdf` via the app
        batch_id = new_rename_batch_id()
        AuditRepository(db).record(
            AuditLogEntry(
                document_id=int(d_nodate.id),  # type: ignore[arg-type]
                field_name="file_name",
                action_type=AuditActionType.EDIT,
                old_value="PL10.pdf",
                new_value="BC_PL10.pdf",
                changed_by="USER",
                reason=tag_reason_with_batch("Đổi tên & Lưu trữ (IN_PLACE/RENAMED)", batch_id),
            )
        )

        svc = DocumentService(db)
        renamed_ids = svc.list_renamed_document_ids()
        assert int(d_nodate.id) in renamed_ids  # type: ignore[arg-type]
        assert int(d_raw.id) not in renamed_ids  # type: ignore[arg-type]
        assert is_document_renamed(d_nodate.file_name, doc_id=d_nodate.id, renamed_doc_ids=renamed_ids) is True
        assert is_document_renamed(d_std.file_name, doc_id=d_std.id, renamed_doc_ids=renamed_ids) is True
        assert is_document_renamed(d_raw.file_name, doc_id=d_raw.id, renamed_doc_ids=renamed_ids) is False

        # Filter RENAMED vs UNRENAMED via DocumentFilter
        renamed_rows, renamed_tot, _ = svc.list_documents(DocumentFilter(rename_status="RENAMED"))
        assert renamed_tot == 2
        assert {int(r.id) for r in renamed_rows if r.id} == {int(d_std.id), int(d_nodate.id)}  # type: ignore[arg-type]

        unrenamed_rows, unrenamed_tot, _ = svc.list_documents(DocumentFilter(rename_status="UNRENAMED"))
        assert unrenamed_tot == 1
        assert [int(r.id) for r in unrenamed_rows if r.id] == [int(d_raw.id)]  # type: ignore[arg-type]

        # After undoing the batch, `PL10.pdf` is no longer considered renamed
        hist = RenameHistoryService(db)
        batches = hist.list_batches()
        assert batches
        outcome = hist.undo_batch(batches[0])
        assert outcome.restored == 1
        assert int(d_nodate.id) not in svc.list_renamed_document_ids()  # type: ignore[arg-type]
        unrenamed_after, tot_after, _ = svc.list_documents(DocumentFilter(rename_status="UNRENAMED"))
        assert tot_after == 2
        assert {int(r.id) for r in unrenamed_after if r.id} == {int(d_raw.id), int(d_nodate.id)}  # type: ignore[arg-type]
    finally:
        db.close(final=True)


def test_document_table_model_highlights_pending_and_unextracted_rows(tmp_path: Path) -> None:
    """Pending-rename rows are bold blue, unextracted rows are bold amber, renamed rows are regular."""
    _ = QApplication.instance() or QApplication([])
    _, db, root, folder = _setup_env(tmp_path)
    try:
        p_pending = create_text_pdf(root / "cong_van_moi.pdf", [["Moi"]])
        p_unext = create_text_pdf(root / "chua_trich_xuat.pdf", [["Chua trich xuat"]])
        p_renamed = create_text_pdf(root / "260615_CV_120_Da-doi-ten.pdf", [["Da doi ten"]])
        p_nodate_ren = create_text_pdf(root / "BC_PL10.pdf", [["Da doi ten khong ngay"]])

        d_pending = _add_doc(db, folder, p_pending)
        d_unext = _add_doc(db, folder, p_unext, content_extracted_at=None)
        d_renamed = _add_doc(db, folder, p_renamed)
        d_nodate_ren = _add_doc(db, folder, p_nodate_ren, issue_date=None)

        model = DocumentTableModel()
        model.update_data(
            [d_pending, d_unext, d_renamed, d_nodate_ren],
            {},
            renamed_doc_ids={int(d_nodate_ren.id)},  # type: ignore[arg-type]
        )

        # Row 0: PENDING_RENAME -> bold + royal blue fg + soft blue bg
        idx_p = model.index(0, DocumentTableModel.COL_FILE_NAME)
        f_p = model.data(idx_p, Qt.ItemDataRole.FontRole)
        assert isinstance(f_p, QFont) and f_p.bold() is True
        fg_p = model.data(idx_p, Qt.ItemDataRole.ForegroundRole)
        bg_p = model.data(idx_p, Qt.ItemDataRole.BackgroundRole)
        assert isinstance(fg_p, QBrush) and fg_p.color() == QColor(ROW_PENDING_FG_STRONG)
        assert isinstance(bg_p, QBrush) and bg_p.color() == QColor(ROW_PENDING_BG)

        # Row 1: UNEXTRACTED -> bold + amber fg + warm amber bg
        idx_u = model.index(1, DocumentTableModel.COL_FILE_NAME)
        f_u = model.data(idx_u, Qt.ItemDataRole.FontRole)
        assert isinstance(f_u, QFont) and f_u.bold() is True
        fg_u = model.data(idx_u, Qt.ItemDataRole.ForegroundRole)
        bg_u = model.data(idx_u, Qt.ItemDataRole.BackgroundRole)
        assert isinstance(fg_u, QBrush) and fg_u.color() == QColor(ROW_UNEXTRACTED_FG)
        assert isinstance(bg_u, QBrush) and bg_u.color() == QColor(ROW_UNEXTRACTED_BG)

        # Row 2 & Row 3: RENAMED -> regular font (None), muted slate filename, no highlight bg
        for r in (2, 3):
            idx_r = model.index(r, DocumentTableModel.COL_FILE_NAME)
            assert model.data(idx_r, Qt.ItemDataRole.FontRole) is None
            fg_r = model.data(idx_r, Qt.ItemDataRole.ForegroundRole)
            assert isinstance(fg_r, QBrush) and fg_r.color() == QColor(ROW_RENAMED_FG_MUTED)
            assert model.data(idx_r, Qt.ItemDataRole.BackgroundRole) is None
    finally:
        db.close(final=True)


def test_documents_view_and_rename_view_visual_styling_and_filters(tmp_path: Path) -> None:
    """DocumentsView filter & RenameView pending-first sorting + bold/color styling work end-to-end."""
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    cfg, db, root, folder = _setup_env(tmp_path)
    try:
        p_done = create_text_pdf(root / "260620_CV_999_Da-chuan-hoa.pdf", [["Da chuan"]])
        p_new = create_text_pdf(root / "van_ban_moi_chua_doi_ten.pdf", [["Chua doi ten"]])
        _add_doc(db, folder, p_done, issue_date="2026-06-20")
        _add_doc(db, folder, p_new, issue_date="2026-06-10")

        svc = DocumentService(db)
        settings_svc = SettingsService(db, cfg)

        # 1. DocumentsView quick rename-state filter
        dv = DocumentsView(svc)
        dv.reload()
        _pump(app)
        assert dv.model.rowCount() == 2

        idx_un = dv.cmb_rename_state.findData("UNRENAMED")
        dv.cmb_rename_state.setCurrentIndex(idx_un)
        _pump(app)
        assert dv.model.rowCount() == 1
        assert dv.model.document_at(0).file_name == p_new.name  # type: ignore[union-attr]

        idx_ren = dv.cmb_rename_state.findData("RENAMED")
        dv.cmb_rename_state.setCurrentIndex(idx_ren)
        _pump(app)
        assert dv.model.rowCount() == 1
        assert dv.model.document_at(0).file_name == p_done.name  # type: ignore[union-attr]
        dv.shutdown_async()
        dv.close()

        # 2. RenameView sorts pending first, styles pending bold blue and renamed regular muted
        rv = RenameView(svc, settings_svc)
        rv.reload()
        _pump(app)
        assert rv.tbl_files.rowCount() == 2
        # Row 0 must be the unrenamed file even though its issue_date is older than p_done
        orig0 = rv.tbl_files.item(0, RenameView.COL_ORIGINAL)
        orig1 = rv.tbl_files.item(1, RenameView.COL_ORIGINAL)
        st0 = rv.tbl_files.item(0, RenameView.COL_STATUS)
        st1 = rv.tbl_files.item(1, RenameView.COL_STATUS)
        assert orig0 is not None and orig1 is not None and st0 is not None and st1 is not None
        assert orig0.text() == p_new.name
        assert orig1.text() == p_done.name
        assert orig0.font().bold() is True
        assert orig1.font().bold() is False
        assert orig0.foreground().color() == QColor("#1D4ED8")
        assert orig1.foreground().color() == QColor("#64748B")
        assert "chưa đổi tên" in st0.text().lower()
        assert "đã đổi tên" in st1.text().lower()

        # Fullscreen dialog preserves bold & colors
        fs = rv.build_fullscreen_dialog()
        assert fs.tbl_full.item(0, 1).font().bold() is True  # type: ignore[union-attr]
        assert fs.tbl_full.item(1, 1).font().bold() is False  # type: ignore[union-attr]
        fs.close()

        # Filter to ONLY unrenamed
        rv.cmb_rename_filter.setCurrentIndex(rv.cmb_rename_filter.findData("UNRENAMED"))
        _pump(app)
        assert rv.tbl_files.rowCount() == 1
        assert rv.tbl_files.item(0, RenameView.COL_ORIGINAL).text() == p_new.name  # type: ignore[union-attr]

        rv.shutdown_async()
        rv.close()
    finally:
        db.close(final=True)


def test_new_document_dialog_bold_color_transitions_after_rename(tmp_path: Path) -> None:
    """NewDocumentArrivalDialog highlights pending items bold blue and dims them once handled."""
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    cfg, db, root, folder = _setup_env(tmp_path)
    try:
        p_new = create_text_pdf(root / "scan_moi_ve.pdf", [["Cong van moi"]])
        p_std = create_text_pdf(root / "260615_CV_120-CV-BQL_Da-chuan.pdf", [["Da chuan"]])
        d_new = _add_doc(db, folder, p_new)
        d_std = _add_doc(db, folder, p_std)

        svc = DocumentService(db)
        dlg = NewDocumentArrivalDialog(svc, rename_config=cfg.auto_rename)
        dlg.add_documents([int(d_new.id), int(d_std.id)])  # type: ignore[arg-type]
        _pump(app, 3)

        it_new = dlg.list_docs.item(0)
        it_std = dlg.list_docs.item(1)
        assert it_new is not None and it_std is not None
        assert it_new.font().bold() is True
        assert it_new.foreground().color() == QColor("#1D4ED8")
        assert it_std.font().bold() is False
        assert it_std.foreground().color() == QColor("#15803D")

        # Select row 0 and execute one-click rename -> item transitions to regular green
        dlg.list_docs.setCurrentRow(0)
        _pump(app, 3)
        assert dlg.rename_current(confirm=False) is True
        _pump(app, 3)
        assert it_new.font().bold() is False
        assert it_new.foreground().color() == QColor("#15803D")
        dlg.close()
    finally:
        db.close(final=True)
