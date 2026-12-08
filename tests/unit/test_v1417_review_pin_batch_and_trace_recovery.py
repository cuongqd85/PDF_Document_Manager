"""Unit & UI tests for v1.4.17:
1. ReviewView keeps freshly scanned doc pinned + shows green post-scan verification card even when upgraded to AUTO_VERIFIED.
2. ReviewView left-queue batch checkbox `[✓]` selection + quick-select menu for AI & High-DPI full-page scan.
3. ScanService force_rescan preserves existing AI metadata (same SHA-256) AND DocumentRepository self-heals orphaned traces.
"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.domain.enums import (
    ExtractionMethod,
    FileSyncState,
    PdfType,
    ReviewStatus,
    TextSource,
)
from pdf_doc_manager.domain.models import DocumentRecord, FieldTrace, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.ui.views.review_view import ReviewView


def _wait_idle(view: ReviewView, app: QApplication, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while view.is_loading() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()


def test_review_view_pins_scanned_doc_and_shows_result_card_and_batch_checkboxes(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    """After single-doc Scan nét Tr.1 upgrades doc to AUTO_VERIFIED, ReviewView stays on that doc & shows result card;
    left-queue checkboxes [✓] control batch AI & high-DPI full-page buttons."""
    app = QApplication.instance() or QApplication([])
    folder_repo = FolderRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)

    fdir = tmp_path / "DuAnMau"
    fdir.mkdir()
    folder = folder_repo.ensure_folder(WatchedFolder(path=str(fdir), display_name="Dự án mẫu"))
    assert folder.id is not None

    p1 = fdir / "doc1.pdf"
    p2 = fdir / "doc2.pdf"
    p1.write_bytes(b"%PDF-1.4 one")
    p2.write_bytes(b"%PDF-1.4 two")

    id1 = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(fdir),
            relative_path=p1.name,
            file_path=str(p1),
            file_name=p1.name,
            file_size=12,
            mtime_ns=1,
            sha256="1" * 64,
            page_count=1,
            pdf_type=PdfType.SCANNED,
            file_sync_state=FileSyncState.READY,
            review_status=ReviewStatus.NEEDS_REVIEW,
            overall_confidence=0.0,
        )
    )
    id2 = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(fdir),
            relative_path=p2.name,
            file_path=str(p2),
            file_name=p2.name,
            file_size=12,
            mtime_ns=2,
            sha256="2" * 64,
            page_count=1,
            pdf_type=PdfType.SCANNED,
            file_sync_state=FileSyncState.READY,
            review_status=ReviewStatus.NEEDS_REVIEW,
            overall_confidence=0.0,
        )
    )

    doc_svc = DocumentService(initialized_db)
    rev_svc = ReviewService(initialized_db)
    view = ReviewView(doc_svc, rev_svc, lambda: [])
    emitted_std: list[list[int]] = []
    emitted_hd: list[list[int]] = []
    view.ai_extract_requested.connect(lambda ids: emitted_std.append(list(ids)))
    view.high_dpi_ai_extract_requested.connect(lambda ids: emitted_hd.append(list(ids)))

    view.reload()
    _wait_idle(view, app)
    assert view.list_queue.count() == 2

    # 1. Batch checkbox selection on left queue controls BOTH bottom-left buttons
    checked_n = view._check_queue_items("ALL")
    assert checked_n == 2
    assert "đã chọn (2)" in view.btn_ai_reextract_batch.text()
    assert "Scan nét Tr.1 đã chọn (2)" in view.btn_ai_rescan_contracts_minutes.text()

    ids_std = view._reextract_review_required_ai(silent=True)
    assert set(ids_std) == {id1, id2}
    assert emitted_std and set(emitted_std[-1]) == {id1, id2}

    ids_hd = view._rescan_contracts_and_minutes_ai(silent=True)
    assert set(ids_hd) == {id1, id2}
    assert emitted_hd and set(emitted_hd[-1]) == {id1, id2}

    # Uncheck all
    view._check_queue_items("NONE")
    assert len(view.checked_document_ids()) == 0

    # 2. Click single-doc Scan nét Tr.1 on doc1 -> simulates AI upgrading doc1 to AUTO_VERIFIED
    d1_before = doc_repo.get_by_id(id1)
    assert d1_before is not None
    view._load_document(d1_before, refresh_projects=False)
    view._reextract_current_ai_fullpage()
    assert view._pinned_review_doc_id == id1

    d1_before.doc_number = "959/QĐ-BGTVT"
    d1_before.issue_date = "2017-04-11"
    d1_before.doc_type = "Quyết định"
    d1_before.issuer_name = "Bộ Giao thông vận tải"
    d1_before.summary = "Xử lý tài sản thu hồi từ dự án kết thúc"
    d1_before.overall_confidence = 0.95
    d1_before.review_status = ReviewStatus.AUTO_VERIFIED
    doc_repo.upsert_document(d1_before, pages=None, sync_fts=True)

    # Reload queue ("Tất cả cần rà soát" no longer contains doc1!) -> MUST stay pinned on doc1 with green card!
    view.reload()
    _wait_idle(view, app)
    assert view._current_doc is not None and view._current_doc.id == id1
    assert view.scan_result_card.isHidden() is False
    assert "959/QĐ-BGTVT" in view.lbl_scan_result.text()
    assert "11/04/2017" in view.lbl_scan_result.text()

    # Clicking "Sang hồ sơ tiếp theo" unpins & advances to doc2
    view._advance_to_next_queue_doc()
    _wait_idle(view, app)
    assert view._pinned_review_doc_id is None
    assert view.scan_result_card.isHidden() is True
    assert view._current_doc is not None and view._current_doc.id == id2

    view.shutdown_async()
    view.close()
    app.processEvents()


def test_repair_orphaned_metadata_from_traces_and_force_rescan_preserves_ai_metadata(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    """Self-heal restores wiped scalar columns from AI field_traces, and force_rescan preserves AI metadata on unchanged SHA-256."""
    from PIL import Image

    folder_repo = FolderRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)

    fdir = tmp_path / "DuAnRepair"
    fdir.mkdir()
    folder = folder_repo.ensure_folder(WatchedFolder(path=str(fdir), display_name="Dự án Repair"))
    assert folder.id is not None

    pdf_path = fdir / "sample_qd.pdf"
    Image.new("RGB", (300, 400), "white").save(pdf_path, "PDF")

    # 1. Insert doc with 95% AI traces, then simulate legacy force_rescan wipe of scalar columns
    doc_id = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(fdir),
            relative_path=pdf_path.name,
            file_path=str(pdf_path),
            file_name=pdf_path.name,
            file_size=pdf_path.stat().st_size,
            mtime_ns=pdf_path.stat().st_mtime_ns,
            sha256="a" * 64,
            page_count=1,
            pdf_type=PdfType.TEXT,
            file_sync_state=FileSyncState.READY,
            doc_number="959/QĐ-BGTVT",
            doc_number_normalized="959/QD-BGTVT",
            issue_date="2017-04-11",
            issue_date_raw="ngày 11 tháng 4 năm 2017",
            doc_type="Quyết định",
            issuer_name="Bộ Giao thông vận tải",
            summary="Về việc xử lý tài sản thu hồi",
            overall_confidence=0.95,
            review_status=ReviewStatus.AUTO_VERIFIED,
            field_traces={
                "doc_number": FieldTrace(
                    field_name="doc_number",
                    raw_extracted_value="959/QĐ-BGTVT",
                    normalized_value="959/QD-BGTVT",
                    current_value="959/QĐ-BGTVT",
                    confidence_score=0.95,
                    extraction_method=ExtractionMethod.AI_VISION,
                    text_source=TextSource.AI_VISION,
                    review_status=ReviewStatus.AUTO_VERIFIED,
                ),
                "issue_date": FieldTrace(
                    field_name="issue_date",
                    raw_extracted_value="ngày 11 tháng 4 năm 2017",
                    normalized_value="2017-04-11",
                    current_value="2017-04-11",
                    confidence_score=0.95,
                    extraction_method=ExtractionMethod.AI_VISION,
                    text_source=TextSource.AI_VISION,
                    review_status=ReviewStatus.AUTO_VERIFIED,
                ),
                "doc_type": FieldTrace(
                    field_name="doc_type",
                    raw_extracted_value="Quyết định",
                    normalized_value="Quyết định",
                    current_value="Quyết định",
                    confidence_score=0.95,
                    extraction_method=ExtractionMethod.AI_VISION,
                    text_source=TextSource.AI_VISION,
                    review_status=ReviewStatus.AUTO_VERIFIED,
                ),
                "summary": FieldTrace(
                    field_name="summary",
                    raw_extracted_value="Về việc xử lý tài sản thu hồi",
                    normalized_value="Về việc xử lý tài sản thu hồi",
                    current_value="Về việc xử lý tài sản thu hồi",
                    confidence_score=0.95,
                    extraction_method=ExtractionMethod.AI_VISION,
                    text_source=TextSource.AI_VISION,
                    review_status=ReviewStatus.AUTO_VERIFIED,
                ),
            },
        )
    )

    # Simulate legacy wipe: scalar columns NULL / 0.0 while document_field_traces remains
    with initialized_db.transaction() as conn:
        conn.execute(
            """
            UPDATE documents
            SET doc_number = NULL, doc_number_normalized = NULL,
                issue_date = NULL, issue_date_raw = NULL,
                doc_type = NULL, issuer_name = NULL, summary = NULL,
                overall_confidence = 0.0, review_status = 'NEEDS_REVIEW'
            WHERE id = ?
            """,
            (doc_id,),
        )

    repaired = doc_repo.repair_orphaned_metadata_from_traces()
    assert repaired == 1
    fixed = doc_repo.get_by_id(doc_id)
    assert fixed is not None
    assert fixed.doc_number == "959/QĐ-BGTVT"
    assert fixed.issue_date == "2017-04-11"
    assert fixed.doc_type == "Quyết định"
    assert fixed.overall_confidence >= 0.90
    assert fixed.review_status == ReviewStatus.AUTO_VERIFIED
    # Idempotent on second run
    assert doc_repo.repair_orphaned_metadata_from_traces() == 0

    # 2. ScanService force_rescan=True on same unchanged PDF MUST preserve extracted metadata!
    scan_svc = ScanService(initialized_db)
    scan_svc.scan_folder(folder, force_rescan=True)
    # First rescan updated sha256 to actual disk sha256; set metadata again and run force_rescan=True!
    after1 = doc_repo.get_by_id(doc_id)
    assert after1 is not None
    after1.doc_number = "959/QĐ-BGTVT"
    after1.issue_date = "2017-04-11"
    after1.doc_type = "Quyết định"
    after1.overall_confidence = 0.95
    after1.review_status = ReviewStatus.AUTO_VERIFIED
    doc_repo.upsert_document(after1, pages=None, sync_fts=True)

    scan_svc.scan_folder(folder, force_rescan=True)
    after2 = doc_repo.get_by_id(doc_id)
    assert after2 is not None
    assert after2.doc_number == "959/QĐ-BGTVT"
    assert after2.issue_date == "2017-04-11"
    assert after2.overall_confidence >= 0.90
    assert after2.review_status == ReviewStatus.AUTO_VERIFIED
