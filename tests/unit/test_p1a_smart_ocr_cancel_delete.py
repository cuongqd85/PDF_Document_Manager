"""Unit & integration tests for P1-A: Smart Early-Stop OCR, Instant Pause/Cancel, & Atomic Delete."""

from __future__ import annotations

import hashlib
import sys
import threading
import time
from pathlib import Path

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.ocr_service import OcrService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import OcrMode, OcrStatus, TextSource
from pdf_doc_manager.domain.models import (
    ExtractionResult,
    FieldTrace,
    OcrPageResult,
    OcrRuntimeStatus,
    PageContent,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.ocr.header_ocr_analyzer import HeaderOcrAnalyzer
from pdf_doc_manager.infrastructure.ocr.pipeline import CancellationToken
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine
from tests.fixtures.pdf_factory import create_image_only_pdf, create_text_pdf


class _SmartMultipageOcrStub:
    """Simulates an 8-page scanned admin PDF with signature on a configurable page."""

    def __init__(self, *, total_pages: int = 8, signer_page: int = 8) -> None:
        self.total_pages = total_pages
        self.signer_page = signer_page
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
                "V/v trình duyệt hồ sơ thiết kế bản vẽ thi công tuyến đường sắt.\n"
                "Kính gửi: Bộ Giao thông vận tải.\n"
                "Nội dung phần I tại trang 1.\n"
            )
        elif page_number == self.signer_page:
            txt = (
                "Đề nghị Quý cơ quan xem xét, giải quyết theo quy định.\n"
                "Nơi nhận:\n"
                "- Như trên;\n"
                "- Lưu: VT.\n"
                "GIÁM ĐỐC\n"
                "Nguyễn Hữu Tín\n"
            )
        elif page_number == self.total_pages and self.signer_page < self.total_pages:
            txt = "PHỤ LỤC I\nDANH MỤC HỒ SƠ ĐÍNH KÈM\n"
        else:
            txt = f"Nội dung diễn giải chi tiết kỹ thuật tại trang {page_number}.\n"
        return OcrPageResult(
            page_number=page_number,
            text=txt,
            mean_confidence=0.92,
            engine_name="tesseract",
            engine_version="5.5.3",
            language=language,
            status=OcrStatus.SUCCESS,
        )


class _SlowCancellableOcrStub:
    """Stub OCR engine simulating a slow Tesseract process that cooperates/gets killed."""

    def __init__(self) -> None:
        self.calls = 0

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
        *,
        cancellation_token: CancellationToken | None = None,
    ) -> OcrPageResult:
        self.calls += 1
        deadline = time.perf_counter() + 5.0
        while time.perf_counter() < deadline:
            if cancellation_token is not None and cancellation_token.should_stop():
                return OcrPageResult(
                    page_number=page_number,
                    text="",
                    mean_confidence=0.0,
                    engine_name="tesseract",
                    language=language,
                    status=OcrStatus.CANCELLED,
                    error_message="Cancelled",
                )
            time.sleep(0.02)
        return OcrPageResult(
            page_number=page_number,
            text="Timeout",
            mean_confidence=0.5,
            engine_name="tesseract",
            language=language,
            status=OcrStatus.SUCCESS,
        )


def test_p1a_smart_early_stop_ocr_first_and_last_page_skips_middle_pages(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    # Default must be enabled for automated flow
    assert tmp_config.ocr.smart_early_stop_ocr is True

    # Case A: 8-page scan with signer on page 8 -> OCR ONLY [1, 8]
    dir_a = tmp_path / "case_a"
    dir_a.mkdir()
    pdf_a = create_image_only_pdf(dir_a / "scan_8p_sig_last.pdf", page_count=8)
    ScanService(initialized_db).scan_folder_path(dir_a)
    doc_a = DocumentRepository(initialized_db).get_by_path(str(pdf_a.resolve()))
    assert doc_a is not None and doc_a.id is not None

    stub_a = _SmartMultipageOcrStub(total_pages=8, signer_page=8)
    ext_svc = ExtractionService(initialized_db)
    res_a, run_a = ext_svc.extract_document_with_main_doc_ocr(
        doc_a.id,
        ocr_config=tmp_config.ocr,
        ocr_engine=stub_a,
        ocr_mode=OcrMode.AUTO,
    )
    assert stub_a.called_pages == [1, 8]
    assert res_a.boundary is not None
    assert res_a.boundary.stopped_early_ocr is True
    assert res_a.boundary.main_pages == [1, 8]
    assert res_a.boundary.skipped_pages == [2, 3, 4, 5, 6, 7]
    assert res_a.doc_number_normalized == "405/CV-BQLDA"
    assert res_a.issue_date == "2026-05-10"
    assert res_a.signer_name == "Nguyễn Hữu Tín"
    assert run_a is not None and run_a.ocr_pages_count == 2

    # Case B: Penultimate fallback (8 pages, page 8 is appendix, page 7 has signer) -> OCR [1, 8, 7]
    dir_b = tmp_path / "case_b"
    dir_b.mkdir()
    pdf_b = create_image_only_pdf(dir_b / "scan_8p_sig_penult.pdf", page_count=8)
    ScanService(initialized_db).scan_folder_path(dir_b)
    doc_b = DocumentRepository(initialized_db).get_by_path(str(pdf_b.resolve()))
    assert doc_b is not None and doc_b.id is not None

    stub_b = _SmartMultipageOcrStub(total_pages=8, signer_page=7)
    res_b, run_b = ext_svc.extract_document_with_main_doc_ocr(
        doc_b.id,
        ocr_config=tmp_config.ocr,
        ocr_engine=stub_b,
        ocr_mode=OcrMode.AUTO,
    )
    assert stub_b.called_pages == [1, 8, 7]
    assert res_b.boundary is not None
    assert res_b.boundary.stopped_early_ocr is True
    assert res_b.boundary.main_pages == [1, 7]
    assert res_b.signer_name == "Nguyễn Hữu Tín"
    assert run_b is not None and run_b.ocr_pages_count == 3

    # Case C: Explicit "OCR toàn bộ trang" (FORCE_ALL via OcrService) processes ALL 8 pages
    # (pages 1 and 8 hit P0-C pre-render ocr_cache; middle pages 2..7 are OCR'd cleanly)
    stub_full = _SmartMultipageOcrStub(total_pages=8, signer_page=8)
    run_full = OcrService(
        initialized_db, ocr_config=tmp_config.ocr, ocr_engine=stub_full
    ).process_document_by_id(doc_a.id, mode=OcrMode.FORCE_ALL)
    assert run_full.total_pages == 8
    assert run_full.ocr_pages_count == 8
    assert run_full.cache_hits_count == 2
    assert stub_full.called_pages == [2, 3, 4, 5, 6, 7]
    all_pages = DocumentRepository(initialized_db).get_pages(doc_a.id)
    assert len(all_pages) == 8
    assert all(p.raw_text.strip() for p in all_pages)


def test_p1a_cancel_and_pause_interrupts_tesseract_and_threadpool_under_500ms(
    tmp_path: Path,
    tmp_config: AppConfig,
) -> None:
    # 1. Instant kill of a long-running child subprocess via TesseractOcrEngine._run_ocr_subprocess
    token_proc = CancellationToken()
    eng = TesseractOcrEngine()
    timer = threading.Timer(0.08, token_proc.cancel)
    timer.start()
    t0 = time.perf_counter()
    try:
        completed = eng._run_ocr_subprocess(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            input_bytes=b"",
            timeout=10,
            cancellation_token=token_proc,
        )
    finally:
        timer.cancel()
    elapsed_proc_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_proc_ms < 500.0, f"Subprocess cancel took {elapsed_proc_ms:.1f} ms"
    assert completed.returncode != 0
    assert TesseractOcrEngine.kill_all_active_processes() == 0

    # 2. Cancellable HeaderOcrAnalyzer (ThreadPoolExecutor cancel_futures + kill_active_processes)
    pdf_scan = create_image_only_pdf(tmp_path / "slow_header.pdf", page_count=1)
    token_hdr = CancellationToken()
    slow_ocr = _SlowCancellableOcrStub()
    analyzer = HeaderOcrAnalyzer(
        pdf_engine=Pypdfium2Engine(),
        ocr_engine=slow_ocr,
        ocr_config=tmp_config.ocr,
    )
    init_res = ExtractionResult(
        doc_number=None,
        field_traces={"doc_number": FieldTrace(field_name="doc_number", confidence_score=0.2)},
    )
    p1 = PageContent(1, "", text_source=TextSource.OCR, ocr_confidence=0.5)
    t_hdr_cancel = threading.Timer(0.08, token_hdr.cancel)
    t_hdr_cancel.start()
    t1 = time.perf_counter()
    try:
        out_res = analyzer.analyze_and_reconcile(
            pdf_scan,
            p1,
            init_res,
            has_signatures_or_annots=True,
            cancellation_token=token_hdr,
        )
    finally:
        t_hdr_cancel.cancel()
    elapsed_hdr_ms = (time.perf_counter() - t1) * 1000.0
    assert elapsed_hdr_ms < 500.0, f"HeaderOcrAnalyzer cancel took {elapsed_hdr_ms:.1f} ms"
    assert out_res is init_res

    # 3. Pause -> Resume cycle
    token_pause = CancellationToken()
    token_pause.pause()
    assert token_pause.is_paused() is True
    assert token_pause.should_stop() is True
    t_res = threading.Timer(0.06, token_pause.resume)
    t_res.start()
    try:
        was_cancelled = token_pause.wait_if_paused(poll_interval=0.02)
    finally:
        t_res.cancel()
    assert was_cancelled is False
    assert token_pause.is_paused() is False
    assert token_pause.should_stop() is False


def test_p1a_delete_document_cleans_all_tables_and_fts_preserves_source_pdf(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    pdf_dir = tmp_path / "delete_scope"
    pdf_dir.mkdir()
    pdf_file = create_text_pdf(
        pdf_dir / "van_ban_can_xoa.pdf",
        [
            [
                "UY BAN NHAN DAN TINH BAC NINH",
                "So: 999/UBND-KTN",
                "Bac Ninh, ngay 25 thang 09 nam 2026",
                "CONG VAN V/v xoa ho so khoi CSDL nhung giu nguyen file PDF goc.",
                "Kinh gui: Ban Quan ly du an Duong sat.",
            ]
        ],
    )
    orig_sha = hashlib.sha256(pdf_file.read_bytes()).hexdigest()

    ScanService(initialized_db).scan_folder_path(pdf_dir)
    repo = DocumentRepository(initialized_db)
    doc = repo.get_by_path(str(pdf_file.resolve()))
    assert doc is not None and doc.id is not None
    doc_id = doc.id

    ext_svc = ExtractionService(initialized_db)
    stub = _SmartMultipageOcrStub(total_pages=1, signer_page=1)
    ext_svc.extract_document(doc_id, force_reextract=True)
    # Also attach OCR history & user edit/audit rows so all tables are populated before delete
    OcrService(initialized_db, ocr_config=tmp_config.ocr, ocr_engine=stub).process_document_by_id(
        doc_id, mode=OcrMode.FORCE_ALL
    )
    ReviewService(initialized_db).edit_field(doc_id, "summary", "Giá trị đã sửa", lock=True)

    assert repo.search_fts_with_snippets("999/UBND-KTN") != []

    cancelled_sets: list[set[int]] = []
    doc_svc = DocumentService(initialized_db)
    deleted_cnt = doc_svc.delete_documents(
        [doc_id],
        cancel_jobs_cb=lambda ids: cancelled_sets.append(ids),
    )
    assert deleted_cnt == 1
    assert cancelled_sets == [{doc_id}]

    assert repo.get_by_id(doc_id) is None
    assert repo.search_fts_with_snippets("999/UBND-KTN") == []
    recs, tot = repo.query_documents({"quick_search": "999/UBND-KTN"})
    assert tot == 0 and recs == []

    with initialized_db.read_connection() as conn:
        for table, col in (
            ("documents", "id"),
            ("documents_fts", "document_id"),
            ("document_pages", "document_id"),
            ("document_field_traces", "document_id"),
            ("document_audit_logs", "document_id"),
            ("ocr_runs", "document_id"),
            ("ocr_page_results", "document_id"),
        ):
            cnt = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE {col} = ?", (doc_id,)
                ).fetchone()[0]
            )
            assert cnt == 0, f"Table {table} still has {cnt} rows for deleted doc #{doc_id}"

    assert initialized_db.check_integrity() == (True, ["ok"])
    # Source PDF file on disk MUST remain completely untouched
    assert pdf_file.is_file()
    assert hashlib.sha256(pdf_file.read_bytes()).hexdigest() == orig_sha
