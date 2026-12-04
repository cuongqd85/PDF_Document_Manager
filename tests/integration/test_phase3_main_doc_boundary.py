"""Integration tests for main-document boundary detection & sequential early-stop OCR."""

from __future__ import annotations

import hashlib
from pathlib import Path

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.ocr_service import OcrService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import OcrMode, OcrStatus
from pdf_doc_manager.domain.models import OcrPageResult, OcrRuntimeStatus
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    AuditRepository,
    DocumentRepository,
)
from pdf_doc_manager.infrastructure.watcher.file_readiness import FileReadinessChecker
from pdf_doc_manager.infrastructure.watcher.scanner import FolderScanner
from tests.fixtures.pdf_factory import create_image_only_pdf, create_text_pdf


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _CountingDrawingBoundaryOcrEngine:
    """Stub OCR engine simulating a 30-page scanned PDF: pages 1-4 main doc, pages 5-30 drawings."""

    def __init__(self) -> None:
        self.called_pages: list[int] = []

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
        self.called_pages.append(page_number)
        if page_number == 1:
            txt = (
                "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
                "Số: 405/CV-BQLDA\n"
                "Hà Nội, ngày 10 tháng 05 năm 2026\n"
                "V/v trình duyệt hồ sơ thiết kế bản vẽ thi công\n"
                "Kính gửi: Bộ Giao thông vận tải.\n"
                "Nội dung trang 1 của văn bản chính.\n"
            )
        elif page_number in (2, 3):
            txt = (
                f"{page_number}. Thuyết minh phạm vi và các thông số kỹ thuật trang {page_number}.\n"
                "Các hạng mục đảm bảo tiêu chuẩn hiện hành của ngành đường sắt.\n"
            )
        elif page_number == 4:
            txt = (
                "Đề nghị Bộ Giao thông vận tải xem xét, chấp thuận.\n"
                "GIÁM ĐỐC\n"
                "Nguyễn Hữu Tín\n"
                "Nơi nhận:\n"
                "- Như trên;\n"
                "- Lưu: VT.\n"
            )
        else:
            txt = (
                f"BẢN VẼ THI CÔNG\n"
                f"MẶT BẰNG TỔNG THỂ TRANG {page_number}\n"
                f"TỶ LỆ 1:1000\n"
                f"SỐ HIỆU BẢN VẼ: BV-{page_number}\n"
            )
        return OcrPageResult(
            page_number=page_number,
            text=txt,
            mean_confidence=0.92,
            engine_name="tesseract",
            engine_version="5.5.3",
            language=language,
            status=OcrStatus.SUCCESS,
        )


def test_sequential_ocr_stops_early_after_main_doc_and_preserves_locks_and_phase2(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    pdf_root = tmp_path / "scanned_drawings"
    pdf_root.mkdir()
    pdf_30 = create_image_only_pdf(pdf_root / "cv_plus_drawings_30p.pdf", page_count=30)
    orig_hash = _sha256(pdf_30)
    orig_mtime = pdf_30.stat().st_mtime_ns

    ScanService(
        initialized_db,
        scanner=FolderScanner(FileReadinessChecker()),
    ).scan_folder_path(pdf_root)

    doc_repo = DocumentRepository(initialized_db)
    doc = doc_repo.get_by_path(str(pdf_30.resolve()))
    assert doc is not None and doc.id is not None
    doc_id = doc.id

    counting_ocr = _CountingDrawingBoundaryOcrEngine()
    ext_svc = ExtractionService(initialized_db)
    # Test specifically validates sequential 1..5 drawing boundary stop rather than First+Last Smart Early-Stop
    tmp_config.ocr.smart_early_stop_ocr = False
    result, ocr_run = ext_svc.extract_document_with_main_doc_ocr(
        doc_id,
        ocr_config=tmp_config.ocr,
        ocr_engine=counting_ocr,
        ocr_mode=OcrMode.AUTO,
    )

    # Sequential OCR processed pages 1..5, detected DRAWING at page 5, and STOPPED before pages 6..30
    assert counting_ocr.called_pages == [1, 2, 3, 4, 5]
    assert result.boundary is not None
    assert result.boundary.stopped_early_ocr is True
    assert result.boundary.main_pages == [1, 2, 3, 4]
    assert result.boundary.attachment_start_page == 5
    assert result.boundary.attachment_kind == "DRAWING"
    assert result.boundary.skipped_pages == list(range(5, 31))
    assert ocr_run is not None
    assert ocr_run.ocr_pages_count == 5

    assert result.doc_number == "405/CV-BQLDA"
    assert result.signer_name == "Nguyễn Hữu Tín"
    assert result.recipients_to == "Bộ Giao thông vận tải."

    # Lock doc_number with user edit -> re-run extraction -> locked value preserved, zero duplicates
    doc_repo.edit_field(doc_id, "doc_number", "405/CV-LOCKED", lock=True)
    ext_svc.extract_document(doc_id)
    after = doc_repo.get_by_id(doc_id)
    assert after is not None
    assert after.doc_number == "405/CV-LOCKED"
    assert after.field_traces["doc_number"].raw_extracted_value == "405/CV-BQLDA"
    assert after.field_traces["doc_number"].user_edited_value == "405/CV-LOCKED"

    with initialized_db.read_connection() as conn:
        doc_count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        trace_count = conn.execute(
            "SELECT COUNT(*) FROM document_field_traces WHERE document_id = ? AND field_name = 'doc_number'",
            (doc_id,),
        ).fetchone()[0]
        fts_count = conn.execute(
            "SELECT COUNT(*) FROM documents_fts WHERE document_id = ?",
            (doc_id,),
        ).fetchone()[0]
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]

    assert doc_count == 1
    assert trace_count == 1
    assert fts_count == 1
    assert integrity == "ok"

    # Phase 2 OcrService called directly on a small 2-page PDF still processes ALL pages untouched
    pdf_2p = create_image_only_pdf(pdf_root / "phase2_full_2p.pdf", page_count=2)
    ScanService(initialized_db).scan_folder_path(pdf_root)
    doc2 = doc_repo.get_by_path(str(pdf_2p.resolve()))
    assert doc2 is not None and doc2.id is not None
    full_engine = _CountingDrawingBoundaryOcrEngine()
    full_run = OcrService(
        initialized_db,
        ocr_config=tmp_config.ocr,
        ocr_engine=full_engine,
    ).process_document_by_id(doc2.id, mode=OcrMode.FORCE_ALL)
    assert full_engine.called_pages == [1, 2]
    assert full_run.total_pages == 2

    # Source PDF 100% unmodified
    assert _sha256(pdf_30) == orig_hash
    assert pdf_30.stat().st_mtime_ns == orig_mtime


def test_text_pdf_main_plus_attachment_plus_second_doc_creates_single_doc_and_audit(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    pdf_root = tmp_path / "text_docs"
    pdf_root.mkdir()
    combo_pdf = create_text_pdf(
        pdf_root / "cv_and_appendix.pdf",
        pages_text=[
            [
                "BO GIAO THONG VAN TAI",
                "So: 111/CV-BGTVT",
                "Ha Noi, ngay 05 thang 05 nam 2026",
                "V/v trien khai du an tuyen duong sat",
                "Kinh gui: Ban Quan ly du an Duong sat.",
            ],
            [
                "De nghi don vi bao cao dung thoi han.",
                "THU TRUONG",
                "Tran Anh Tuan",
                "Noi nhan:",
                "- Nhu tren;",
                "- Luu: VT.",
            ],
            [
                "PHU LUC I",
                "(Kem theo Cong van so 111/CV-BGTVT)",
                "DANH MUC HANG MUC",
            ],
            [
                "CONG HOA XA HOI CHU NGHIA VIET NAM",
                "Doc lap - Tu do - Hanh phuc",
                "So: 888/QD-UBND",
                "QUYET DINH",
                "Van ban thu hai phia sau.",
            ],
        ],
    )

    ScanService(initialized_db).scan_folder_path(pdf_root)
    doc_repo = DocumentRepository(initialized_db)
    doc = doc_repo.get_by_path(str(combo_pdf.resolve()))
    assert doc is not None and doc.id is not None

    ext_svc = ExtractionService(initialized_db)
    result = ext_svc.extract_document(doc.id)

    assert result.doc_number == "111/CV-BGTVT"
    assert result.doc_type == "Công văn"
    assert result.signer_name == "Tran Anh Tuan"
    assert result.boundary is not None
    assert result.boundary.main_pages == [1, 2]
    assert result.boundary.skipped_pages == [3, 4]

    audits = AuditRepository(initialized_db).list_for_document(doc.id)
    assert any("main_pages=[1, 2]" in (a.reason or "") for a in audits)
