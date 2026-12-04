"""Integration tests for Phase 3 extraction pipeline and ExtractionService."""

from __future__ import annotations

import hashlib
from pathlib import Path

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.ocr_service import OcrService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import (
    OcrMode,
    ReviewStatus,
    TextSource,
    WarningCode,
)
from pdf_doc_manager.domain.models import (
    DocumentRecord,
    OcrPageResult,
    OcrRunRecord,
    OcrRuntimeStatus,
    PageContent,
    Project,
    ProjectAlias,
    WatchedFolder,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
    OcrRepository,
    ProjectRepository,
)
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)
from pdf_doc_manager.infrastructure.watcher.file_readiness import FileReadinessChecker
from pdf_doc_manager.infrastructure.watcher.scanner import FolderScanner
from tests.fixtures.pdf_factory import create_image_only_pdf, create_text_pdf


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _SampleAdminOcrEngine:
    """Offline deterministic stub OCR engine for integration testing."""

    @property
    def engine_name(self) -> str:
        return "tesseract"

    def check_status(self) -> OcrRuntimeStatus:
        return OcrRuntimeStatus(
            engine_name="tesseract",
            is_installed=True,
            is_ready=True,
            version="5.5.3",
            available_languages=["eng", "vie"],
            has_vie=True,
            has_eng=True,
        )

    def is_available(self, language: str = "vie+eng") -> bool:
        return True

    def ocr_image(
        self,
        image_bytes: bytes,
        page_number: int = 1,
        language: str = "vie+eng",
    ) -> OcrPageResult:
        return OcrPageResult(
            page_number=page_number,
            text=(
                "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Độc lập - Tự do - Hạnh phúc\n"
                "Số: 105/TTr-BQLDAĐS\n"
                "Hà Nội, ngày 12 tháng 05 năm 2026\n"
                "TỜ TRÌNH\n"
                "Về việc phê duyệt hồ sơ thiết kế kỹ thuật tuyến metro 2\n"
                "Kính gửi: Bộ Giao thông vận tải.\n"
                "Căn cứ Luật Đường sắt năm 2017.\n"
                "GIÁM ĐỐC\n"
                "Lê Hoàng Long\n"
                "Nơi nhận:\n"
                "- Lưu VT.\n"
            ),
            mean_confidence=92.0,
            engine_name="tesseract",
            engine_version="5.5.3",
            language=language,
        )


def test_end_to_end_scan_ocr_extract_preserve_locks_and_no_duplicates(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    pdf_root = tmp_path / "pdfs"
    pdf_root.mkdir()
    scanned_pdf = create_image_only_pdf(
        pdf_root / "to_trinh_metro2.pdf",
        page_count=1,
    )
    orig_hash = _sha256(scanned_pdf)
    orig_mtime = scanned_pdf.stat().st_mtime_ns

    # Seed project + alias
    proj_repo = ProjectRepository(initialized_db)
    proj_id = proj_repo.upsert_project(
        Project(code="METRO-2", name="Dự án Metro số 2")
    )
    proj_repo.add_alias(
        ProjectAlias(
            project_id=proj_id,
            alias_text="metro 2",
            alias_normalized="metro 2",
        )
    )

    # Phase 1 scan
    scan_svc = ScanService(
        initialized_db,
        scanner=FolderScanner(FileReadinessChecker()),
    )
    scan_svc.scan_folder_path(pdf_root)

    doc_repo = DocumentRepository(initialized_db)
    doc = doc_repo.get_by_path(str(scanned_pdf.resolve()))
    assert doc is not None and doc.id is not None
    doc_id = doc.id

    # Phase 2 OCR with deterministic offline engine
    ocr_svc = OcrService(
        initialized_db,
        ocr_config=tmp_config.ocr,
        ocr_engine=_SampleAdminOcrEngine(),
    )
    ocr_svc.process_document_by_id(doc_id, mode=OcrMode.FORCE_ALL)

    # Phase 3 extraction
    ext_svc = ExtractionService(initialized_db)
    result = ext_svc.extract_document(doc_id)

    assert result.doc_number == "105/TTr-BQLDAĐS"
    assert result.doc_number_normalized == "105/TTR-BQLDAĐS"
    assert result.issue_date == "2026-05-12"
    assert result.doc_type == "Tờ trình"
    assert result.signer_name == "Lê Hoàng Long"
    assert result.recipients_to == "Bộ Giao thông vận tải."
    assert result.project_id == proj_id
    assert result.document_group == "Thiết kế"

    # Simulate user locking & manually editing 'doc_number' via official API
    doc_repo.edit_field(doc_id, "doc_number", "105/TTr-CHINH-SUA", lock=True)

    # Re-run extraction -> locked field must NOT be overwritten, and ZERO duplicate rows
    ext_svc.extract_document(doc_id)
    after = doc_repo.get_by_id(doc_id)
    assert after is not None
    assert after.doc_number == "105/TTr-CHINH-SUA"
    assert after.field_traces["doc_number"].raw_extracted_value == "105/TTr-BQLDAĐS"
    assert after.field_traces["doc_number"].user_edited_value == "105/TTr-CHINH-SUA"
    assert after.field_traces["doc_number"].is_locked is True

    with initialized_db.read_connection() as conn:
        trace_count = conn.execute(
            "SELECT COUNT(*) FROM document_field_traces WHERE document_id = ? AND field_name = 'doc_number'",
            (doc_id,),
        ).fetchone()[0]
        fts_count = conn.execute(
            "SELECT COUNT(*) FROM documents_fts WHERE document_id = ?",
            (doc_id,),
        ).fetchone()[0]
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]

    assert trace_count == 1
    assert fts_count == 1
    assert integrity == "ok"

    # Source PDF integrity preserved
    assert _sha256(scanned_pdf) == orig_hash
    assert scanned_pdf.stat().st_mtime_ns == orig_mtime


def test_multi_document_pdf_warns_without_splitting() -> None:
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Độc lập - Tự do - Hạnh phúc\n"
                "Số: 10/QĐ-UBND\n"
                "Hà Nội, ngày 01 tháng 04 năm 2026\n"
                "QUYẾT ĐỊNH\n"
                "Về việc thành lập ban chỉ đạo.\n"
            ),
            text_source=TextSource.PDF_TEXT,
        ),
        PageContent(
            page_number=2,
            raw_text=(
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Độc lập - Tự do - Hạnh phúc\n"
                "Số: 11/CV-UBND\n"
                "V/v phân công nhiệm vụ.\n"
            ),
            text_source=TextSource.PDF_TEXT,
        ),
    ]
    pipeline = AdminDocumentExtractionPipeline()
    result = pipeline.extract(pages, Path("multi_doc.pdf"))

    assert result.is_multi_document is True
    assert WarningCode.MULTI_DOCUMENT_PDF.value in result.warning_codes


def test_text_source_conflict_ocr_vs_pdf_text_triggers_review(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    folder_repo = FolderRepository(initialized_db)
    folder = folder_repo.ensure_folder(WatchedFolder(path=str(tmp_path)))
    assert folder.id is not None

    pdf_file = create_text_pdf(tmp_path / "conflict_src.pdf", [["Van ban goc"]])
    doc_repo = DocumentRepository(initialized_db)
    doc = DocumentRecord(
        folder_id=folder.id,
        file_path=str(pdf_file),
        folder_path=str(tmp_path),
        relative_path="conflict_src.pdf",
        file_name="conflict_src.pdf",
        file_size=pdf_file.stat().st_size,
        mtime_ns=pdf_file.stat().st_mtime_ns,
        sha256=_sha256(pdf_file),
        page_count=1,
    )
    pages = [
        PageContent(
            page_number=1,
            text_source=TextSource.OCR,
            raw_text=(
                "BỘ GIAO THÔNG VẬN TẢI\n"
                "Số: 50/CV-BGTVT\n"
                "Hà Nội, ngày 20 tháng 05 năm 2026\n"
                "V/v kiểm tra hiện trường tuyến đường sắt\n"
            ),
        )
    ]
    saved_id = doc_repo.upsert_document(doc, pages=pages)

    ocr_repo = OcrRepository(initialized_db)
    run_id = ocr_repo.create_run(OcrRunRecord(document_id=saved_id))
    with initialized_db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO ocr_page_results (
                run_id, document_id, page_number, attempt_number, is_active,
                text_source, original_pdf_text, ocr_text, final_text, ocr_status
            ) VALUES (?, ?, 1, 1, 1, 'OCR', ?, ?, ?, 'SUCCESS')
            """,
            (
                run_id,
                saved_id,
                "HOAN TOAN KHAC BIET VE NOI DUNG BAN DAU TRONG PDF TEXT GOC",
                "BỘ GIAO THÔNG VẬN TẢI SỐ 50/CV-BGTVT KIỂM TRA HIỆN TRƯỜNG",
                "BỘ GIAO THÔNG VẬN TẢI\nSố: 50/CV-BGTVT\nHà Nội, ngày 20 tháng 05 năm 2026\nV/v kiểm tra hiện trường tuyến đường sắt\n",
            ),
        )
    assert ocr_repo.list_page_history(saved_id)

    ext_svc = ExtractionService(initialized_db)
    result = ext_svc.extract_document(saved_id)

    assert WarningCode.TEXT_SOURCE_CONFLICT.value in result.warning_codes
    assert result.review_status == ReviewStatus.REVIEW_REQUIRED
