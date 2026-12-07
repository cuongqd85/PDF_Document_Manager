"""Unit & UI tests for v1.4.4 Duplicate File Detection, Best-Copy Scoring & Safe Cleanup."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.duplicate_service import (
    ACTION_DB_ONLY,
    ACTION_QUARANTINE,
    ACTION_RECYCLE_BIN,
    QUARANTINE_DIR_NAME,
    DuplicateService,
)
from pdf_doc_manager.domain.enums import (
    FileSyncState,
    PdfType,
    ReviewStatus,
    WarningCode,
)
from pdf_doc_manager.domain.models import DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories.document_repo import DocumentRepository
from pdf_doc_manager.infrastructure.db.repositories.folder_repo import FolderRepository
from pdf_doc_manager.ui.views.documents_view import DocumentsView
from pdf_doc_manager.ui.widgets.duplicate_manager_dialog import DuplicateManagerDialog


def _seed_doc(
    doc_repo: DocumentRepository,
    *,
    folder_id: int,
    folder_root: Path,
    rel_path: str,
    sha256: str,
    content_bytes: bytes = b"%PDF-1.4\n%%EOF\n",
    doc_number: str | None = None,
    doc_number_normalized: str | None = None,
    issue_date: str | None = None,
    review_status: ReviewStatus = ReviewStatus.NEEDS_REVIEW,
    pdf_type: PdfType = PdfType.TEXT,
    overall_confidence: float = 0.85,
    is_duplicate_content: bool = False,
    duplicate_of_doc_id: int | None = None,
    review_reasons: list[str] | None = None,
    write_disk: bool = True,
) -> DocumentRecord:
    full_path = folder_root / rel_path
    if write_disk:
        full_path.parent.mkdir(parents=True, exist_ok=True)
        full_path.write_bytes(content_bytes)
    rec = DocumentRecord(
        folder_id=folder_id,
        folder_path=str(folder_root),
        file_name=full_path.name,
        file_path=str(full_path),
        relative_path=rel_path,
        file_size=len(content_bytes),
        mtime_ns=123456789,
        sha256=sha256,
        page_count=1,
        file_sync_state=FileSyncState.READY,
        pdf_type=pdf_type,
        doc_number=doc_number,
        doc_number_normalized=doc_number_normalized,
        issue_date=issue_date,
        doc_type="Công văn",
        issuer_name="Cơ quan A",
        summary="Văn bản mẫu kiểm thử trùng lặp",
        review_status=review_status,
        overall_confidence=overall_confidence,
        is_duplicate_content=is_duplicate_content,
        duplicate_of_doc_id=duplicate_of_doc_id,
        review_reasons=list(review_reasons or []),
    )
    saved_id = doc_repo.upsert_document(rec)
    saved = doc_repo.get_by_id(saved_id) if isinstance(saved_id, int) else saved_id
    assert saved is not None and saved.id is not None
    return saved


def _make_db_and_folder(tmp_path: Path) -> tuple[DatabaseManager, FolderRepository, DocumentRepository, WatchedFolder, Path]:
    db = DatabaseManager(tmp_path / "dup_test.db")
    db.initialize()
    folder_repo = FolderRepository(db)
    doc_repo = DocumentRepository(db)
    root_dir = tmp_path / "ProjectAlpha"
    root_dir.mkdir(parents=True, exist_ok=True)
    wf_id = folder_repo.add_folder(WatchedFolder(path=str(root_dir), display_name="Dự án Mẫu A"))
    wf = folder_repo.get_by_id(wf_id) if isinstance(wf_id, int) else wf_id
    assert wf is not None and wf.id is not None
    return db, folder_repo, doc_repo, wf, root_dir


def test_exact_sha256_and_similar_metadata_scoring(tmp_path: Path) -> None:
    db, _, doc_repo, wf, root_dir = _make_db_and_folder(tmp_path)
    try:
        payload = b"%PDF-1.4\n" + b"A" * 4096
        # Tier 1: 3 exact copies
        d_inbox = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="00_Inbox_Cho_phan_loai/scan_01 (1).pdf",
            sha256="sha_exact_1",
            content_bytes=payload,
            doc_number="100/CQA",
            doc_number_normalized="100/CQA",
            issue_date="2026-07-22",
            review_status=ReviewStatus.NEEDS_REVIEW,
            is_duplicate_content=True,
            review_reasons=[WarningCode.DUPLICATE_CONTENT.value],
        )
        d_best = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="01_Phap_ly/260722_CV_100-CQA_Van-ban-mau.pdf",
            sha256="sha_exact_1",
            content_bytes=payload,
            doc_number="100/CQA",
            doc_number_normalized="100/CQA",
            issue_date="2026-07-22",
            review_status=ReviewStatus.HUMAN_VERIFIED,
            is_duplicate_content=True,
            review_reasons=[WarningCode.DUPLICATE_CONTENT.value],
        )
        d_raw = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="raw/scan_01.pdf",
            sha256="sha_exact_1",
            content_bytes=payload,
            doc_number="100/CQA",
            doc_number_normalized="100/CQA",
            issue_date="2026-07-22",
            review_status=ReviewStatus.AUTO_VERIFIED,
            is_duplicate_content=True,
            review_reasons=[WarningCode.DUPLICATE_CONTENT.value],
        )

        # Tier 2: Same Doc Number + Issue Date, different SHA-256 (Scan vs Text PDF)
        d_sim_scan = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="scans/200_scan.pdf",
            sha256="sha_sim_scan",
            content_bytes=b"%PDF-1.4\n" + b"B" * 2048,
            doc_number="200/CQA",
            doc_number_normalized="200/CQA",
            issue_date="2026-06-15",
            pdf_type=PdfType.SCANNED,
            overall_confidence=0.70,
        )
        d_sim_text = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="signed/260615_CV_200-CQA_Ky-so.pdf",
            sha256="sha_sim_text",
            content_bytes=b"%PDF-1.4\n" + b"C" * 3072,
            doc_number="200/CQA",
            doc_number_normalized="200/CQA",
            issue_date="2026-06-15",
            pdf_type=PdfType.TEXT,
            overall_confidence=0.95,
        )

        svc = DuplicateService(db)
        exact_cnt, sim_cnt = svc.count_redundant_duplicates()
        assert exact_cnt == 2
        assert sim_cnt == 1

        summary = svc.find_duplicates()
        assert len(summary.exact_groups) == 1
        assert summary.exact_redundant_count == 2
        assert summary.exact_reclaimable_bytes == len(payload) * 2

        eg = summary.exact_groups[0]
        assert eg.recommended_keep_doc_id == d_best.id
        assert eg.items[0].doc_id == d_best.id
        assert eg.items[0].recommended_keep is True
        assert "Đã duyệt tay" in eg.items[0].recommend_reason
        assert "Tên file chuẩn" in eg.items[0].recommend_reason

        # Default selected IDs only include Tier 1 redundant copies (never Keep, never Tier 2)
        default_ids = set(summary.default_selected_doc_ids())
        assert default_ids == {d_inbox.id, d_raw.id}
        assert d_best.id not in default_ids
        assert d_sim_scan.id not in default_ids
        assert d_sim_text.id not in default_ids

        # Tier 2 prefers native TEXT PDF over SCANNED
        assert len(summary.similar_groups) == 1
        sg = summary.similar_groups[0]
        assert sg.recommended_keep_doc_id == d_sim_text.id
        assert "PDF chữ gốc nét" in sg.items[0].recommend_reason
    finally:
        db.close()


def test_hard_safety_guard_protects_last_copy_and_repairs_survivor(tmp_path: Path) -> None:
    db, _, doc_repo, wf, root_dir = _make_db_and_folder(tmp_path)
    try:
        d1 = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="01_Phap_ly/260722_CV_10-CQA_Chuan.pdf",
            sha256="sha_guard_1",
            review_status=ReviewStatus.HUMAN_VERIFIED,
            is_duplicate_content=True,
            review_reasons=[WarningCode.DUPLICATE_CONTENT.value, WarningCode.MISSING_SUMMARY.value],
        )
        d2 = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="inbox/copy1.pdf",
            sha256="sha_guard_1",
            is_duplicate_content=True,
            duplicate_of_doc_id=d1.id,
            review_reasons=[WarningCode.DUPLICATE_CONTENT.value],
        )
        d3 = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="inbox/copy2.pdf",
            sha256="sha_guard_1",
            is_duplicate_content=True,
            duplicate_of_doc_id=d1.id,
            review_reasons=[WarningCode.DUPLICATE_CONTENT.value],
        )

        svc = DuplicateService(db)
        # Attempt to delete ALL 3 copies at once -> d1 MUST be protected!
        res = svc.cleanup_duplicates([d1.id, d2.id, d3.id], action=ACTION_DB_ONLY)  # type: ignore[list-item]
        assert res.skipped_last_copy_ids == [d1.id]
        assert set(res.removed_doc_ids) == {d2.id, d3.id}

        # Survivor d1 still exists and has stale duplicate warning repaired
        survivor = doc_repo.get_by_id(d1.id)  # type: ignore[arg-type]
        assert survivor is not None
        assert survivor.is_duplicate_content is False
        assert survivor.duplicate_of_doc_id is None
        assert WarningCode.DUPLICATE_CONTENT.value not in survivor.review_reasons
        assert WarningCode.MISSING_SUMMARY.value in survivor.review_reasons

        # DB-only mode keeps files on disk
        assert Path(d2.file_path).exists()
        assert Path(d3.file_path).exists()
    finally:
        db.close()


def test_recycle_bin_and_quarantine_cleanup_actions(tmp_path: Path) -> None:
    db, _, doc_repo, wf, root_dir = _make_db_and_folder(tmp_path)
    try:
        # Group A -> Recycle Bin mode (injectable recycle_fn)
        a_keep = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="01_Phap_ly/260722_CV_11-CQA_Goc.pdf",
            sha256="sha_recycle_a",
            content_bytes=b"%PDF-1.4\n" + b"X" * 1024,
            review_status=ReviewStatus.HUMAN_VERIFIED,
        )
        a_dup = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="tmp/dup_a.pdf",
            sha256="sha_recycle_a",
            content_bytes=b"%PDF-1.4\n" + b"X" * 1024,
        )
        # Group B -> Quarantine mode (real disk move + collision check)
        b_keep = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="02_Thiet_ke/260722_HSTK_12-CQA_Goc.pdf",
            sha256="sha_quarantine_b",
            content_bytes=b"%PDF-1.4\n" + b"Y" * 2048,
            review_status=ReviewStatus.HUMAN_VERIFIED,
        )
        b_dup1 = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="sub1/same_name.pdf",
            sha256="sha_quarantine_b",
            content_bytes=b"%PDF-1.4\n" + b"Y" * 2048,
        )
        b_dup2 = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="sub2/same_name.pdf",
            sha256="sha_quarantine_b",
            content_bytes=b"%PDF-1.4\n" + b"Y" * 2048,
        )

        svc = DuplicateService(db)
        suppressed: list[Path] = []
        recycled: list[Path] = []

        # 1) Simulate recycle failure -> DB row must NOT be deleted
        res_fail = svc.cleanup_duplicates(
            [a_dup.id],  # type: ignore[list-item]
            action=ACTION_RECYCLE_BIN,
            suppress_cb=suppressed.append,
            recycle_fn=lambda _p: False,
        )
        assert res_fail.removed_count == 0
        assert len(res_fail.failed_items) == 1
        assert doc_repo.get_by_id(a_dup.id) is not None  # type: ignore[arg-type]

        # 2) Simulate recycle success
        def _fake_recycle(p: Path) -> bool:
            recycled.append(p)
            p.unlink(missing_ok=True)
            return True

        res_rec = svc.cleanup_duplicates(
            [a_dup.id],  # type: ignore[list-item]
            action=ACTION_RECYCLE_BIN,
            suppress_cb=suppressed.append,
            recycle_fn=_fake_recycle,
        )
        assert res_rec.removed_doc_ids == [a_dup.id]
        assert res_rec.reclaimed_bytes == a_dup.file_size
        assert len(recycled) == 1
        assert not Path(a_dup.file_path).exists()
        assert Path(a_keep.file_path).exists()
        assert doc_repo.get_by_id(a_dup.id) is None  # type: ignore[arg-type]

        # 3) Quarantine mode moves both colliding filenames cleanly to `_TrungLap_ChoXoa/`
        res_q = svc.cleanup_duplicates(
            [b_dup1.id, b_dup2.id],  # type: ignore[list-item]
            action=ACTION_QUARANTINE,
            suppress_cb=suppressed.append,
        )
        assert set(res_q.removed_doc_ids) == {b_dup1.id, b_dup2.id}
        assert len(res_q.quarantine_paths) == 2
        q_dir = root_dir / QUARANTINE_DIR_NAME
        assert q_dir.is_dir()
        for qp in res_q.quarantine_paths:
            assert Path(qp).exists()
            assert Path(qp).parent == q_dir
        assert Path(b_keep.file_path).exists()
        assert svc.count_redundant_duplicates() == (0, 0)
    finally:
        db.close()


def test_duplicate_manager_dialog_and_documents_view_badge(qapp, tmp_path: Path) -> None:
    db, _, doc_repo, wf, root_dir = _make_db_and_folder(tmp_path)
    try:
        keep_doc = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="01_Phap_ly/260722_CV_50-CQA_Goc.pdf",
            sha256="sha_ui_1",
            content_bytes=b"%PDF-1.4\n" + b"Z" * 1500,
            doc_number="50/CQA",
            doc_number_normalized="50/CQA",
            issue_date="2026-07-22",
            review_status=ReviewStatus.HUMAN_VERIFIED,
        )
        dup_doc = _seed_doc(
            doc_repo,
            folder_id=wf.id,  # type: ignore[arg-type]
            folder_root=root_dir,
            rel_path="inbox/50_copy.pdf",
            sha256="sha_ui_1",
            content_bytes=b"%PDF-1.4\n" + b"Z" * 1500,
            doc_number="50/CQA",
            doc_number_normalized="50/CQA",
            issue_date="2026-07-22",
        )

        doc_svc = DocumentService(db)
        dup_svc = DuplicateService(db)

        # DocumentsView badge updates cleanly
        dv = DocumentsView(doc_svc, duplicate_service=dup_svc)
        dv.set_duplicate_badge_count(3, 1)
        assert dv.btn_duplicates.text() == "🧹 Trùng lặp (3)"
        dv.set_duplicate_badge_count(0, 2)
        assert dv.btn_duplicates.text() == "🧹 Trùng lặp (2 nghi trùng)"
        dv.set_duplicate_badge_count(0, 0)
        assert dv.btn_duplicates.text() == "🧹 Trùng lặp"
        dv.shutdown_async()

        # DuplicateManagerDialog pre-checks redundant copy only
        dlg = DuplicateManagerDialog(doc_svc, dup_svc)
        assert dlg.checked_doc_ids() == [dup_doc.id]
        assert dlg.btn_execute.isEnabled() is True
        assert dlg.guard_banner.isHidden() is True

        # Checking the kept copy too triggers live warning banner
        grp_node = dlg.tree_exact.topLevelItem(0)
        assert grp_node is not None
        keep_child = grp_node.child(0)
        assert keep_child is not None
        keep_child.setCheckState(0, Qt.CheckState.Checked)
        assert dlg.guard_banner.isHidden() is False

        # Reset back to recommended selection
        dlg.apply_recommended_selection()
        assert dlg.checked_doc_ids() == [dup_doc.id]
        assert dlg.guard_banner.isHidden() is True

        # Switch to Quarantine mode and execute without modal prompt
        idx_q = dlg.cmb_action_mode.findData(ACTION_QUARANTINE)
        assert idx_q >= 0
        dlg.cmb_action_mode.setCurrentIndex(idx_q)
        res = dlg.execute_selected_cleanup(confirm=False)
        assert res is not None
        assert res.removed_doc_ids == [dup_doc.id]
        assert dlg.checked_doc_ids() == []
        assert dlg.btn_execute.isEnabled() is False
        assert Path(keep_doc.file_path).exists()
        assert not Path(dup_doc.file_path).exists()
        dlg.close()
    finally:
        db.close()
