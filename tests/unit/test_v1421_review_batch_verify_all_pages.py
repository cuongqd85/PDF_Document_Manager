"""Unit & UI tests for v1.4.21: ReviewView cross-page selection ('Chọn toàn bộ tất cả trang')
and atomic batch '✓ Duyệt đạt (N)' from left-queue checkboxes."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.ui.views.review_view import ReviewView


def _wait_idle(view: ReviewView, app: QApplication, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while view.is_loading() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()


def test_review_view_select_all_pages_and_batch_verify(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    """Selecting across multiple pages persists checkboxes and batch '✓ Duyệt đạt (N)' approves all checked docs."""
    app = QApplication.instance() or QApplication([])
    folder_repo = FolderRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)

    fdir = tmp_path / "BatchReview"
    fdir.mkdir()
    folder = folder_repo.ensure_folder(WatchedFolder(path=str(fdir), display_name="BatchReview"))
    assert folder.id is not None

    doc_ids: list[int] = []
    for idx in range(7):
        pdf = fdir / f"doc_{idx + 1}.pdf"
        pdf.write_bytes(f"%PDF-1.4 doc {idx + 1}".encode("utf-8"))
        status = ReviewStatus.REVIEW_REQUIRED if idx % 2 == 0 else ReviewStatus.NEEDS_REVIEW
        did = doc_repo.upsert_document(
            DocumentRecord(
                folder_id=folder.id,
                folder_path=str(fdir),
                relative_path=pdf.name,
                file_path=str(pdf),
                file_name=pdf.name,
                file_size=pdf.stat().st_size,
                mtime_ns=idx + 1,
                sha256=f"{idx:064x}",
                page_count=1,
                pdf_type=PdfType.TEXT,
                file_sync_state=FileSyncState.READY,
                doc_number=f"{100 + idx}/CV-BQLDA",
                issue_date="2026-06-10",
                doc_type="Công văn",
                summary=f"V/v hồ sơ kiểm duyệt số {idx + 1}",
                overall_confidence=0.50 + idx * 0.04,
                review_status=status,
            )
        )
        doc_ids.append(did)

    doc_svc = DocumentService(initialized_db)
    rev_svc = ReviewService(initialized_db)
    view = ReviewView(doc_svc, rev_svc, lambda: [])
    view._page_size = 3  # Force 3 pages (3 + 3 + 1 = 7 docs)

    view.reload()
    _wait_idle(view, app)
    assert view.list_queue.count() == 3
    assert view._total == 7
    assert "7 hồ sơ" in view.act_qsel_all_pages.text()
    assert view.btn_verify.text() == "✓ Duyệt đạt"

    # 1. "ALL" selects only current page (3 docs)
    n_page = view._check_queue_items("ALL")
    assert n_page == 3
    assert view.btn_verify.text() == "✓ Duyệt đạt (3)"
    assert view.btn_queue_quick_select.text() == "Chọn [✓] (3)"

    # 2. "REVIEW_REQUIRED" selects across ALL pages (idx 0, 2, 4, 6 -> 4 docs)
    n_req = view._check_queue_items("REVIEW_REQUIRED")
    assert n_req == 4
    assert view.btn_verify.text() == "✓ Duyệt đạt (4)"

    # 3. "ALL_PAGES" selects ALL 7 docs across all 3 pages!
    n_all = view._check_queue_items("ALL_PAGES")
    assert n_all == 7
    assert set(view.checked_document_ids()) == set(doc_ids)
    assert view.btn_verify.text() == "✓ Duyệt đạt (7)"
    assert view.btn_queue_quick_select.text() == "Chọn [✓] (7)"

    # 4. Navigating to Page 2 preserves checked state on Page 2 items
    view._next_page()
    _wait_idle(view, app)
    assert view._page == 2
    assert view.list_queue.count() == 3
    for i in range(view.list_queue.count()):
        it = view.list_queue.item(i)
        assert it is not None and it.checkState() == Qt.CheckState.Checked

    # Untick 1 item on Page 2 -> 6 remain checked across all 3 pages
    unchecked_item = view.list_queue.item(0)
    assert unchecked_item is not None
    unchecked_id = int(unchecked_item.data(Qt.ItemDataRole.UserRole))
    unchecked_item.setCheckState(Qt.CheckState.Unchecked)
    app.processEvents()
    assert len(view.checked_document_ids()) == 6
    assert unchecked_id not in view.checked_document_ids()
    assert view.btn_verify.text() == "✓ Duyệt đạt (6)"

    # 5. Batch "✓ Duyệt đạt (6)" verifies all 6 checked docs atomically & leaves the 1 unchecked doc
    approved = view._mark_verified(silent=True)
    _wait_idle(view, app)
    assert approved == 6
    assert len(view.checked_document_ids()) == 0
    assert view.btn_verify.text() == "✓ Duyệt đạt"

    for did in doc_ids:
        rec = doc_repo.get_by_id(did)
        assert rec is not None
        if did == unchecked_id:
            assert rec.review_status != ReviewStatus.HUMAN_VERIFIED
        else:
            assert rec.review_status == ReviewStatus.HUMAN_VERIFIED
            assert "doc_number" in rec.locked_fields
            assert "summary" in rec.locked_fields

    # Only the 1 remaining unverified doc stays in the queue
    assert view._total == 1
    assert view.list_queue.count() == 1
    assert view._current_doc is not None and view._current_doc.id == unchecked_id

    # 6. With nothing checked, single-doc "✓ Duyệt đạt" approves the 1 remaining doc
    approved_last = view._mark_verified(silent=True)
    _wait_idle(view, app)
    assert approved_last == 1
    assert view._total == 0
    last_rec = doc_repo.get_by_id(unchecked_id)
    assert last_rec is not None and last_rec.review_status == ReviewStatus.HUMAN_VERIFIED

    view.shutdown_async()
    view.close()
    app.processEvents()
