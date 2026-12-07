"""Regression tests for scanning a parent folder after a child folder was already scanned/extracted."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.constants import (
    EXTRACTION_PIPELINE_VERSION,
    META_EXTRACTED_SHA256_KEY,
    META_EXTRACTED_WITH_HEADER_OCR_KEY,
    META_NEEDS_REEXTRACT_KEY,
    META_PIPELINE_VERSION_KEY,
)
from pdf_doc_manager.domain.enums import (
    FileSyncState,
    ReviewStatus,
    ScanItemAction,
    ScanJobStatus,
    WarningCode,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
    JobRepository,
)
from tests.fixtures.pdf_factory import create_text_pdf


def test_parent_scan_skips_already_scanned_and_extracted_child_folder(
    tmp_path: Path,
    tmp_config: AppConfig,
) -> None:
    parent_dir = tmp_path / "DuAnMe"
    child_dir = parent_dir / "01_ThuMucCon"
    child_dir.mkdir(parents=True)

    child_pdf_1 = create_text_pdf(
        child_dir / "cv_con_01.pdf",
        pages_text=[
            [
                "UY BAN NHAN DAN TINH DEMO",
                "So: 123/UBND-XD",
                "Ngay 10 thang 06 nam 2026",
                "V/v phe duyet ho so thiet ke ban ve thi cong cong trinh demo.",
            ]
        ],
    )
    child_pdf_2 = create_text_pdf(
        child_dir / "qd_con_02.pdf",
        pages_text=[
            [
                "SO XAY DUNG TINH DEMO",
                "So: 456/QD-SXD",
                "Ngay 12 thang 06 nam 2026",
                "Quyet dinh phe duyet du toan goi thau xay lap.",
            ]
        ],
    )

    with DatabaseManager(db_path=tmp_config.paths.db_path) as db:
        scan_svc = ScanService(db)
        ext_svc = ExtractionService(db)
        doc_repo = DocumentRepository(db)
        folder_repo = FolderRepository(db)
        job_repo = JobRepository(db)

        # 1. Scan & extract child folder first
        child_job = scan_svc.scan_folder_path(child_dir)
        assert child_job.status == ScanJobStatus.COMPLETED
        assert child_job.new_files == 2

        rec1 = doc_repo.get_by_path(str(child_pdf_1.resolve()))
        rec2 = doc_repo.get_by_path(str(child_pdf_2.resolve()))
        assert rec1 is not None and rec1.id is not None
        assert rec2 is not None and rec2.id is not None

        # Simulate completed extraction: rec1 via AI Vision (ocr_pages_count=0), rec2 via OCR (ocr_pages_count=2)
        rec1.doc_number = "123/UBND-XD"
        rec1.issue_date = "2026-06-10"
        rec1.issuer_name = "UBND Tỉnh Demo"
        rec1.summary = "Phê duyệt hồ sơ thiết kế bản vẽ thi công"
        rec1.ocr_engine = "gemini:gemini-flash-lite-latest"
        rec1.ocr_pages_count = 0
        rec1.review_status = ReviewStatus.AUTO_VERIFIED
        rec1.pdf_metadata[META_EXTRACTED_SHA256_KEY] = rec1.sha256
        rec1.pdf_metadata[META_PIPELINE_VERSION_KEY] = EXTRACTION_PIPELINE_VERSION
        rec1.pdf_metadata["_extracted_ocr_pages_count"] = "0"
        rec1.pdf_metadata[META_EXTRACTED_WITH_HEADER_OCR_KEY] = "1"
        doc_repo.upsert_document(rec1, pages=None)

        rec2.doc_number = "456/QD-SXD"
        rec2.issue_date = "2026-06-12"
        rec2.issuer_name = "Sở Xây dựng Tỉnh Demo"
        rec2.summary = "Phê duyệt dự toán gói thầu xây lắp"
        rec2.ocr_engine = "tesseract"
        rec2.ocr_pages_count = 2
        rec2.review_status = ReviewStatus.AUTO_VERIFIED
        rec2.pdf_metadata[META_EXTRACTED_SHA256_KEY] = rec2.sha256
        rec2.pdf_metadata[META_PIPELINE_VERSION_KEY] = EXTRACTION_PIPELINE_VERSION
        rec2.pdf_metadata["_extracted_ocr_pages_count"] = "2"
        rec2.pdf_metadata[META_EXTRACTED_WITH_HEADER_OCR_KEY] = "1"
        doc_repo.upsert_document(rec2, pages=None)

        assert ext_svc.is_document_up_to_date(rec1, require_header_ocr_pass=True) is True
        assert ext_svc.is_document_up_to_date(rec2, require_header_ocr_pass=True) is True

        # 2. Add a brand new file + a true duplicate copy inside parent folder (outside child folder)
        parent_new_pdf = create_text_pdf(
            parent_dir / "tb_me_moi.pdf",
            pages_text=[["Thong bao so 789/TB-BQLDA ve lich hop giao ban."]],
        )
        parent_dup_pdf = parent_dir / "02_Khac" / "cv_con_01_copy.pdf"
        parent_dup_pdf.parent.mkdir(parents=True)
        parent_dup_pdf.write_bytes(child_pdf_1.read_bytes())

        # 3. Scan parent folder (incremental): child files must NOT be hashed or parsed again!
        hashed_paths: list[str] = []
        from pdf_doc_manager.application import scan_service as scan_mod

        orig_compute_sha256 = scan_mod.compute_sha256

        def _spy_sha256(file_path: Path, *args, **kwargs) -> str:
            hashed_paths.append(str(file_path.resolve()))
            return orig_compute_sha256(file_path, *args, **kwargs)

        with patch.object(scan_mod, "compute_sha256", side_effect=_spy_sha256):
            parent_job = scan_svc.scan_folder_path(parent_dir)

        assert parent_job.status == ScanJobStatus.COMPLETED
        assert parent_job.total_files == 4
        assert parent_job.skipped_files == 2  # both child files skipped!
        assert parent_job.new_files == 1  # tb_me_moi.pdf
        assert parent_job.duplicate_files == 1  # cv_con_01_copy.pdf
        assert parent_job.missing_files == 0

        # Child files were NOT even re-hashed
        assert str(child_pdf_1.resolve()) not in hashed_paths
        assert str(child_pdf_2.resolve()) not in hashed_paths

        items = job_repo.list_items(parent_job.id)  # type: ignore[arg-type]
        actions = {Path(it.file_path).name: it.action for it in items}
        assert actions["cv_con_01.pdf"] == ScanItemAction.SKIPPED
        assert actions["qd_con_02.pdf"] == ScanItemAction.SKIPPED
        assert actions["tb_me_moi.pdf"] == ScanItemAction.INSERTED
        assert actions["cv_con_01_copy.pdf"] == ScanItemAction.DUPLICATED

        parent_folder = folder_repo.get_by_path(str(parent_dir.resolve()))
        assert parent_folder is not None and parent_folder.id is not None

        # Verify child records preserved 100% of extracted metadata, NOT marked self-duplicate,
        # adopted under parent_folder, and remain up-to-date for extraction (0 re-OCR / 0 AI)
        after1 = doc_repo.get_by_path(str(child_pdf_1.resolve()))
        after2 = doc_repo.get_by_path(str(child_pdf_2.resolve()))
        assert after1 is not None and after2 is not None

        assert after1.id == rec1.id
        assert after1.folder_id == parent_folder.id
        assert after1.folder_path == parent_folder.path
        assert after1.relative_path.replace("\\", "/") == "01_ThuMucCon/cv_con_01.pdf"
        assert after1.is_duplicate_content is False
        assert after1.duplicate_of_doc_id is None
        assert after1.doc_number == "123/UBND-XD"
        assert after1.summary == "Phê duyệt hồ sơ thiết kế bản vẽ thi công"
        assert after1.ocr_engine == "gemini:gemini-flash-lite-latest"
        assert after1.review_status == ReviewStatus.AUTO_VERIFIED
        assert ext_svc.is_document_up_to_date(after1, require_header_ocr_pass=True) is True

        assert after2.id == rec2.id
        assert after2.folder_id == parent_folder.id
        assert after2.is_duplicate_content is False
        assert after2.duplicate_of_doc_id is None
        assert after2.doc_number == "456/QD-SXD"
        assert after2.ocr_pages_count == 2
        assert after2.review_status == ReviewStatus.AUTO_VERIFIED
        assert ext_svc.is_document_up_to_date(after2, require_header_ocr_pass=True) is True

        # True duplicate points cleanly to original child_pdf_1
        dup_rec = doc_repo.get_by_path(str(parent_dup_pdf.resolve()))
        assert dup_rec is not None
        assert dup_rec.is_duplicate_content is True
        assert dup_rec.duplicate_of_doc_id == after1.id

        # 4. Re-scanning child folder afterward and then parent folder again causes zero loss / zero MISSING
        child_job_2 = scan_svc.scan_folder_path(child_dir)
        assert child_job_2.skipped_files == 2
        assert child_job_2.new_files == 0
        assert child_job_2.duplicate_files == 0
        assert child_job_2.missing_files == 0

        parent_job_2 = scan_svc.scan_folder_path(parent_dir)
        assert parent_job_2.skipped_files == 4
        assert parent_job_2.new_files == 0
        assert parent_job_2.duplicate_files == 0
        assert parent_job_2.missing_files == 0
        assert doc_repo.get_by_path(str(parent_new_pdf.resolve())) is not None


def test_parent_scan_mtime_bump_same_sha256_preserves_child_metadata(
    tmp_path: Path,
    tmp_config: AppConfig,
) -> None:
    parent_dir = tmp_path / "DuAnMtime"
    child_dir = parent_dir / "Sub"
    child_dir.mkdir(parents=True)

    child_pdf = create_text_pdf(
        child_dir / "doc_mtime.pdf",
        pages_text=[["So 99/CV-DEMO Noi dung van ban goc."]],
    )

    with DatabaseManager(db_path=tmp_config.paths.db_path) as db:
        scan_svc = ScanService(db)
        doc_repo = DocumentRepository(db)
        folder_repo = FolderRepository(db)

        scan_svc.scan_folder_path(child_dir)
        rec = doc_repo.get_by_path(str(child_pdf.resolve()))
        assert rec is not None and rec.id is not None
        rec.doc_number = "99/CV-DEMO"
        rec.summary = "Nội dung trích xuất đã hoàn tất"
        rec.review_status = ReviewStatus.AUTO_VERIFIED
        doc_repo.upsert_document(rec, pages=None)

        # Bump mtime_ns without changing content (e.g. Google Drive sync touch)
        st = child_pdf.stat()
        os.utime(child_pdf, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

        parent_job = scan_svc.scan_folder_path(parent_dir)
        assert parent_job.skipped_files == 1
        assert parent_job.duplicate_files == 0
        assert parent_job.new_files == 0

        parent_folder = folder_repo.get_by_path(str(parent_dir.resolve()))
        assert parent_folder is not None
        reloaded = doc_repo.get_by_path(str(child_pdf.resolve()))
        assert reloaded is not None
        assert reloaded.folder_id == parent_folder.id
        assert reloaded.is_duplicate_content is False
        assert reloaded.duplicate_of_doc_id is None
        assert reloaded.doc_number == "99/CV-DEMO"
        assert reloaded.summary == "Nội dung trích xuất đã hoàn tất"
        assert reloaded.review_status == ReviewStatus.AUTO_VERIFIED
        assert reloaded.file_sync_state == FileSyncState.READY


def test_repair_legacy_self_duplicate_row_on_parent_scan(
    tmp_path: Path,
    tmp_config: AppConfig,
) -> None:
    parent_dir = tmp_path / "DuAnSelfHeal"
    child_dir = parent_dir / "Sub"
    child_dir.mkdir(parents=True)
    pdf_path = create_text_pdf(
        child_dir / "broken_v144.pdf",
        pages_text=[["So 77/TB-DEMO Van ban bi loi tu trung o v1.4.4."]],
    )

    with DatabaseManager(db_path=tmp_config.paths.db_path) as db:
        scan_svc = ScanService(db)
        ext_svc = ExtractionService(db)
        doc_repo = DocumentRepository(db)

        scan_svc.scan_folder_path(parent_dir)
        rec = doc_repo.get_by_path(str(pdf_path.resolve()))
        assert rec is not None and rec.id is not None

        # Simulate legacy v1.4.4 corruption: self-duplicate + wiped metadata + stale _extracted_sha256
        rec.is_duplicate_content = True
        rec.duplicate_of_doc_id = rec.id
        rec.doc_number = None
        rec.summary = None
        rec.issuer_name = None
        rec.review_reasons = [WarningCode.DUPLICATE_CONTENT.value]
        rec.pdf_metadata[META_EXTRACTED_SHA256_KEY] = rec.sha256
        rec.pdf_metadata[META_PIPELINE_VERSION_KEY] = EXTRACTION_PIPELINE_VERSION
        rec.pdf_metadata["_extracted_ocr_pages_count"] = "0"
        rec.pdf_metadata[META_EXTRACTED_WITH_HEADER_OCR_KEY] = "1"
        doc_repo.upsert_document(rec, pages=None)

        # Scanning parent folder automatically self-heals the self-duplicate row
        job = scan_svc.scan_folder_path(parent_dir)
        assert job.status == ScanJobStatus.COMPLETED

        healed = doc_repo.get_by_id(rec.id)
        assert healed is not None
        assert healed.is_duplicate_content is False
        assert healed.duplicate_of_doc_id is None
        assert WarningCode.DUPLICATE_CONTENT.value not in healed.review_reasons
        assert healed.pdf_metadata.get(META_NEEDS_REEXTRACT_KEY) == "1"
        # Next extraction pass will automatically recover its wiped metadata
        assert ext_svc.is_document_up_to_date(healed, require_header_ocr_pass=True) is False
