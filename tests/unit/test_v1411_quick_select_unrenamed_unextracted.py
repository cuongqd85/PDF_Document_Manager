"""Tests for v1.4.11: Quick-select & filter for unrenamed / unextracted documents across Catalog & Rename views."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.document_service import DocumentFilter, DocumentService
from pdf_doc_manager.application.file_renamer import is_document_unextracted
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.constants import META_PIPELINE_VERSION_KEY
from pdf_doc_manager.domain.enums import FileSyncState, ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.ui.views.documents_view import DocumentsView
from pdf_doc_manager.ui.views.rename_view import RenameView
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
    summary: str | None = "V/v trien khai",
    content_extracted_at: str | None = "2026-06-15T10:00:00Z",
    ai_status: str = "COMPLETED",
    review_status: ReviewStatus = ReviewStatus.AUTO_VERIFIED,
    pdf_metadata: dict[str, str] | None = None,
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
        review_status=review_status,
        content_extracted_at=content_extracted_at,
        ai_status=ai_status,
        pdf_metadata=dict(pdf_metadata or {}),
    )
    doc_id = drepo.upsert_document(rec)
    saved = drepo.get_by_id(doc_id)
    assert saved is not None
    return saved


def test_is_document_unextracted_detects_scanned_only_and_pending_ai(tmp_path: Path) -> None:
    """Scanned-only docs (no metadata & no pipeline stamp) and PENDING_AI/FAILED_AI are unextracted."""
    _, db, root, folder = _setup_env(tmp_path)
    try:
        # 1. Freshly scanned (ScanService sets content_extracted_at, no metadata, no pipeline version)
        d_scanned = _add_doc(
            db,
            folder,
            create_text_pdf(root / "just_scanned.pdf", [["Hello"]]),
            doc_type=None,
            doc_number=None,
            issue_date=None,
            summary=None,
            review_status=ReviewStatus.NEEDS_REVIEW,
        )
        assert is_document_unextracted(d_scanned) is True

        # 2. PENDING_AI / FAILED_AI even if fields exist
        d_pending = _add_doc(
            db,
            folder,
            create_text_pdf(root / "pending_ai.pdf", [["Offline"]]),
            ai_status="PENDING_AI",
        )
        d_failed = _add_doc(
            db,
            folder,
            create_text_pdf(root / "failed_ai.pdf", [["Failed"]]),
            ai_status="FAILED_AI",
        )
        assert is_document_unextracted(d_pending) is True
        assert is_document_unextracted(d_failed) is True

        # 3. Extracted doc with pipeline stamp (even if blank fields) -> False
        d_blank_done = _add_doc(
            db,
            folder,
            create_text_pdf(root / "extracted_blank.pdf", [["Done"]]),
            doc_type=None,
            doc_number=None,
            issue_date=None,
            summary=None,
            review_status=ReviewStatus.NEEDS_REVIEW,
            pdf_metadata={META_PIPELINE_VERSION_KEY: "3.10.0"},
        )
        assert is_document_unextracted(d_blank_done) is False

        # 4. Extracted doc with fields -> False
        d_done = _add_doc(
            db,
            folder,
            create_text_pdf(root / "260615_CV_120_Done.pdf", [["Done"]]),
        )
        assert is_document_unextracted(d_done) is False

        # 5. SQL filter UNEXTRACTED returns the exact 3 unextracted docs
        svc = DocumentService(db)
        rows, total, _ = svc.list_documents(DocumentFilter(rename_status="UNEXTRACTED"))
        assert total == 3
        assert {int(r.id) for r in rows if r.id} == {
            int(d_scanned.id),  # type: ignore[arg-type]
            int(d_pending.id),  # type: ignore[arg-type]
            int(d_failed.id),  # type: ignore[arg-type]
        }
    finally:
        db.close(final=True)


def test_documents_view_quick_select_unrenamed_and_unextracted_and_extract_button(tmp_path: Path) -> None:
    """DocumentsView quick-select actions check the exact target subsets and wire to extract button."""
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    _, db, root, folder = _setup_env(tmp_path)
    try:
        d_done = _add_doc(
            db, folder, create_text_pdf(root / "260615_CV_101_Da-chuan.pdf", [["Done"]])
        )
        d_unren = _add_doc(
            db, folder, create_text_pdf(root / "chua_doi_ten.pdf", [["Unrenamed"]])
        )
        d_unext = _add_doc(
            db,
            folder,
            create_text_pdf(root / "chua_trich_xuat.pdf", [["Unextracted"]]),
            doc_type=None,
            doc_number=None,
            issue_date=None,
            summary=None,
            review_status=ReviewStatus.NEEDS_REVIEW,
        )

        svc = DocumentService(db)
        dv = DocumentsView(svc)
        emitted_extract: list[list[int]] = []
        dv.extract_requested.connect(lambda ids: emitted_extract.append(list(ids)))

        dv.reload()
        _pump(app)
        assert dv.model.rowCount() == 3

        # 1. Quick-select unrenamed -> checks d_unren and d_unext (both unrenamed), skips d_done
        dv.act_check_unrenamed.trigger()
        assert set(dv.model.checked_document_ids()) == {int(d_unren.id), int(d_unext.id)}  # type: ignore[arg-type]
        assert "(2)" in dv.btn_rename_std.text()

        # 2. Quick-select unextracted -> checks ONLY d_unext
        dv.act_check_unextracted.trigger()
        assert dv.model.checked_document_ids() == [int(d_unext.id)]  # type: ignore[arg-type]
        assert "(1)" in dv.btn_extract_selected.text()

        # 3. Clicking `🔍 Trích xuất` emits extract_requested for [d_unext.id]
        dv.btn_extract_selected.click()
        assert emitted_extract == [[int(d_unext.id)]]  # type: ignore[arg-type]

        # 4. Dropdown filter UNEXTRACTED shows only d_unext
        dv.cmb_rename_state.setCurrentIndex(dv.cmb_rename_state.findData("UNEXTRACTED"))
        _pump(app)
        assert dv.model.rowCount() == 1
        assert dv.model.document_at(0).id == d_unext.id  # type: ignore[union-attr]

        dv.shutdown_async()
        dv.close()
    finally:
        db.close(final=True)


def test_rename_view_quick_select_across_multiple_pages(tmp_path: Path) -> None:
    """RenameView quick-select for unrenamed and unextracted works across ALL pages (>100 docs)."""
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    cfg, db, root, folder = _setup_env(tmp_path)
    try:
        # Create 105 docs: 100 renamed, 3 unrenamed-extracted, 2 unextracted
        unren_ids: set[int] = set()
        unext_ids: set[int] = set()
        for i in range(100):
            _add_doc(
                db,
                folder,
                create_text_pdf(root / f"260615_CV_{i:03d}_Da-chuan.pdf", [[f"Done {i}"]]),
            )
        for i in range(3):
            d = _add_doc(
                db,
                folder,
                create_text_pdf(root / f"moi_chua_doi_ten_{i}.pdf", [[f"Raw {i}"]]),
            )
            unren_ids.add(int(d.id))  # type: ignore[arg-type]
        for i in range(2):
            d = _add_doc(
                db,
                folder,
                create_text_pdf(root / f"moi_chua_trich_xuat_{i}.pdf", [[f"Scan {i}"]]),
                doc_type=None,
                doc_number=None,
                issue_date=None,
                summary=None,
                review_status=ReviewStatus.NEEDS_REVIEW,
            )
            unren_ids.add(int(d.id))  # type: ignore[arg-type]
            unext_ids.add(int(d.id))  # type: ignore[arg-type]

        svc = DocumentService(db)
        rv = RenameView(svc, SettingsService(db, cfg))
        rv.reload()
        _pump(app)
        assert rv.total_count() == 105
        assert rv.page_count() == 2

        # Clear all, then trigger select_unextracted across all pages
        rv.btn_select_none.click()
        assert len(rv.selected_documents_all_pages()) == 0

        rv.act_select_unextracted.trigger()
        sel_unext = {int(d.id) for d in rv.selected_documents_all_pages() if d.id}
        assert sel_unext == unext_ids

        # Trigger select_unrenamed across all pages -> selects all 5 unrenamed, skips all 100 standardized
        rv.act_select_unrenamed.trigger()
        sel_unren = {int(d.id) for d in rv.selected_documents_all_pages() if d.id}
        assert sel_unren == unren_ids

        # Filter dropdown to UNEXTRACTED -> shows only the 2 unextracted docs
        rv.cmb_rename_filter.setCurrentIndex(rv.cmb_rename_filter.findData("UNEXTRACTED"))
        _pump(app)
        assert rv.total_count() == 2

        rv.shutdown_async()
        rv.close()
    finally:
        db.close(final=True)
