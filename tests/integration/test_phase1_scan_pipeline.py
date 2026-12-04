"""End-to-end integration tests for Phase 1 ScanService pipeline."""

from __future__ import annotations

import hashlib
from pathlib import Path

from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import (
    FileSyncState,
    PdfType,
    ReviewStatus,
    ScanItemAction,
    ScanJobStatus,
    TextQualityStatus,
)
from pdf_doc_manager.domain.models import ScanJobItemRecord, ScanJobRecord
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    JobRepository,
)
from pdf_doc_manager.infrastructure.watcher.file_readiness import FileReadinessChecker
from pdf_doc_manager.infrastructure.watcher.scanner import FolderScanner
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
)
from tests.fixtures.pdf_factory import (
    create_corrupted_pdf,
    create_encrypted_stub_pdf,
    create_image_only_pdf,
    create_text_pdf,
)


def _snapshot_tree(root: Path) -> dict[Path, tuple[str, int]]:
    snap: dict[Path, tuple[str, int]] = {}
    for p in sorted(root.rglob("*.pdf")):
        snap[p] = (
            hashlib.sha256(p.read_bytes()).hexdigest(),
            p.stat().st_mtime_ns,
        )
    return snap


def test_incremental_scan_dedup_move_missing_and_drive_states(
    tmp_path: Path,
    tmp_config: AppConfig,
) -> None:
    docs_dir = tmp_path / "My Drive" / "DuAnTest"
    docs_dir.mkdir(parents=True)

    valid_pdf = create_text_pdf(
        docs_dir / "qd_01.pdf",
        pages_text=[
            [
                "UY BAN NHAN DAN THANH PHO HA NOI",
                "So 100/QD-UBND Ha Noi ngay 15 thang 05 nam 2026",
                "Quyet dinh phe duyet ke hoach lua chon nha thau du an giao thong trong diem.",
                "Kinh gui: Bo Xay dung; So Giao thong Van tai; Cac don vi lien quan.",
            ]
        ],
    )
    dup_pdf = docs_dir / "Sub" / "qd_01_copy.pdf"
    dup_pdf.parent.mkdir(parents=True)
    dup_pdf.write_bytes(valid_pdf.read_bytes())

    move_src = create_text_pdf(
        docs_dir / "to_move.pdf",
        pages_text=[["Cong van so 22/CV-BQLDA gui Ban Quan ly du an Duong sat ve tien do."]],
    )
    img_pdf = create_image_only_pdf(docs_dir / "scan_only.pdf", page_count=1)
    bad_pdf = create_corrupted_pdf(docs_dir / "corrupted.pdf")
    enc_pdf = create_encrypted_stub_pdf(docs_dir / "encrypted.pdf")

    # Mocked Google Drive ONLINE_ONLY placeholder + non-PDF file
    online_pdf = docs_dir / "cloud_only.pdf"
    online_pdf.write_bytes(b"NOT_A_LOCAL_PDF_PLACEHOLDER")
    (docs_dir / "readme.txt").write_text("not a pdf", encoding="utf-8")

    # Also test excluded folder
    excl = docs_dir / "TempExclude"
    excl.mkdir()
    create_text_pdf(excl / "ignored.pdf", pages_text=[["Should be excluded"]])

    before_snap = _snapshot_tree(docs_dir)

    def mock_attrs(p: Path) -> int | None:
        if p == online_pdf:
            return FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
        return 0

    scanner = FolderScanner(
        readiness_checker=FileReadinessChecker(
            retries=1,
            stability_probe_delay_seconds=0.0,
            attr_getter=mock_attrs,
            sleep_fn=lambda _: None,
        )
    )

    with DatabaseManager(db_path=tmp_config.paths.db_path) as db:
        svc = ScanService(db, scanner=scanner)
        doc_repo = DocumentRepository(db)
        job_repo = JobRepository(db)

        # --- Pass 1: Initial full scan ---
        job1 = svc.scan_folder_path(docs_dir, exclude_patterns=["TempExclude"])
        assert job1.status == ScanJobStatus.COMPLETED
        assert job1.total_files == 7
        assert job1.new_files == 3  # qd_01, to_move, scan_only
        assert job1.duplicate_files == 1  # qd_01_copy
        assert job1.online_only_files == 1  # cloud_only
        assert job1.error_files == 2  # corrupted, encrypted

        # ONLINE_ONLY must NOT be marked as ERROR or encrypted/corrupted
        online_rec = doc_repo.get_by_path(str(online_pdf.resolve()))
        assert online_rec is not None
        assert online_rec.file_sync_state == FileSyncState.ONLINE_ONLY
        assert online_rec.review_status != ReviewStatus.ERROR

        # Image-only PDF flagged as needs_ocr=True
        scan_rec = doc_repo.get_by_path(str(img_pdf.resolve()))
        assert scan_rec is not None
        assert scan_rec.pdf_type == PdfType.SCANNED
        assert scan_rec.needs_ocr is True
        assert scan_rec.text_quality_status == TextQualityStatus.EMPTY

        # Duplicate content points to original
        dup_rec = doc_repo.get_by_path(str(dup_pdf.resolve()))
        orig_rec = doc_repo.get_by_path(str(valid_pdf.resolve()))
        assert dup_rec is not None and orig_rec is not None
        assert dup_rec.is_duplicate_content is True
        assert dup_rec.duplicate_of_doc_id == orig_rec.id

        # Source PDFs strictly unmodified
        assert _snapshot_tree(docs_dir) == before_snap

        # --- Pass 2: Incremental scan with no changes -> all 6 READY files skipped ---
        job2 = svc.scan_folder_path(docs_dir, exclude_patterns=["TempExclude"])
        assert job2.skipped_files == 6
        assert job2.online_only_files == 1
        assert job2.new_files == 0

        # --- Pass 3: Lock a field on to_move.pdf, move it, modify qd_01.pdf, delete scan_only.pdf ---
        move_rec = doc_repo.get_by_path(str(move_src.resolve()))
        assert move_rec is not None and move_rec.id is not None
        doc_repo.edit_field(move_rec.id, "summary", "Trích yếu đã khóa tay", lock=True)

        moved_dst = docs_dir / "Moved" / "to_move_renamed.pdf"
        moved_dst.parent.mkdir(parents=True)
        move_src.replace(moved_dst)

        # Modify qd_01.pdf content -> should re-extract and update
        create_text_pdf(
            valid_pdf,
            pages_text=[["So 100/QD-UBND Noi dung da cap nhat moi hoan toan."]],
        )
        # Remove scan_only.pdf -> should be marked MISSING (never deleted from DB)
        img_pdf.unlink()

        job3 = svc.scan_folder_path(docs_dir, exclude_patterns=["TempExclude"])
        items3 = job_repo.list_items(job3.id)  # type: ignore[arg-type]
        actions_by_name = {Path(it.file_path).name: it.action for it in items3}

        assert actions_by_name["to_move_renamed.pdf"] == ScanItemAction.MOVED
        assert actions_by_name["qd_01.pdf"] == ScanItemAction.UPDATED
        assert job3.missing_files == 1

        # Moved record retained ID, locked field, and manual summary
        moved_loaded = doc_repo.get_by_path(str(moved_dst.resolve()))
        assert moved_loaded is not None
        assert moved_loaded.id == move_rec.id
        assert moved_loaded.summary == "Trích yếu đã khóa tay"
        assert "summary" in moved_loaded.locked_fields

        # Missing record preserved in DB with MISSING state
        missing_loaded = doc_repo.get_by_path(str(img_pdf.resolve()))
        assert missing_loaded is not None
        assert missing_loaded.file_sync_state == FileSyncState.MISSING

        # Resume job capability check: pre-seeded processed path is skipped on resume
        resumed_job = ScanJobRecord(
            folder_id=orig_rec.folder_id,
            status=ScanJobStatus.PAUSED,
            total_files=1,
            processed_files=1,
            skipped_files=1,
        )
        resumed_id = job_repo.create_job(resumed_job)
        job_repo.add_item(
            ScanJobItemRecord(
                job_id=resumed_id,
                file_path=str(valid_pdf.resolve()),
                file_sync_state=FileSyncState.READY,
                action=ScanItemAction.SKIPPED,
            )
        )
        finished_resumed = svc.scan_folder_path(
            docs_dir,
            exclude_patterns=["TempExclude"],
            resume_job_id=resumed_id,
        )
        assert finished_resumed.status == ScanJobStatus.COMPLETED
        resumed_items = job_repo.list_items(resumed_id)
        # qd_01.pdf was already in job_items so it appears only once (skipped on resume)
        assert [Path(i.file_path).name for i in resumed_items].count("qd_01.pdf") == 1
