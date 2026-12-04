"""End-to-end integration tests for Phase 2 selective OCR pipeline and OcrService."""

from __future__ import annotations

import hashlib
from pathlib import Path

from pdf_doc_manager.application.ocr_service import OcrService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig, OcrConfig
from pdf_doc_manager.domain.enums import (
    FileSyncState,
    OcrMode,
    OcrStatus,
    PageOcrDecision,
    TextSource,
)
from pdf_doc_manager.domain.models import (
    BoundingBox,
    OcrPageResult,
    OcrProgressEvent,
    OcrRuntimeStatus,
    PageTextBlock,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    OcrRepository,
)
from pdf_doc_manager.infrastructure.ocr.pipeline import CancellationToken
from pdf_doc_manager.infrastructure.watcher.file_readiness import FileReadinessChecker
from pdf_doc_manager.infrastructure.watcher.scanner import FolderScanner
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
)
from tests.fixtures.ocr_fixtures import create_hybrid_pdf
from tests.fixtures.pdf_factory import (
    create_corrupted_pdf,
    create_encrypted_stub_pdf,
    create_image_only_pdf,
    create_text_pdf,
)


class _StubOcrEngine:
    """Deterministic offline stub simulating Tesseract OCR for pipeline & retry tests."""

    def __init__(self, *, fail_first_attempt: bool = False, available: bool = True) -> None:
        self.fail_first_attempt = fail_first_attempt
        self.available = available
        self.calls: list[tuple[int, str]] = []

    @property
    def engine_name(self) -> str:
        return "tesseract"

    def check_status(self) -> OcrRuntimeStatus:
        return OcrRuntimeStatus(
            engine_name="tesseract",
            is_installed=self.available,
            is_ready=self.available,
            version="5.4.0" if self.available else None,
            available_languages=["eng", "vie"] if self.available else [],
            has_vie=self.available,
            has_eng=self.available,
            error_message=None if self.available else "Tesseract chưa được cài đặt.",
        )

    def is_available(self, language: str = "vie+eng") -> bool:
        return self.available

    def ocr_image(
        self,
        image_bytes: bytes,
        page_number: int = 1,
        language: str = "vie+eng",
    ) -> OcrPageResult:
        self.calls.append((page_number, language))
        if not self.available:
            return OcrPageResult(
                page_number=page_number,
                text="",
                mean_confidence=0.0,
                engine_name=self.engine_name,
                language=language,
                status=OcrStatus.ENGINE_UNAVAILABLE,
                error_message="Engine unavailable",
            )
        if self.fail_first_attempt and len(self.calls) == 1:
            return OcrPageResult(
                page_number=page_number,
                text="x",
                mean_confidence=0.25,
                engine_name=self.engine_name,
                engine_version="5.4.0",
                language=language,
                status=OcrStatus.SUCCESS,
            )
        text = f"Nội dung OCR trang {page_number}: Quyết định phê duyệt dự án gửi Bộ Xây dựng."
        return OcrPageResult(
            page_number=page_number,
            text=text,
            mean_confidence=0.92,
            blocks=[
                PageTextBlock(
                    text="Quyết",
                    bbox=BoundingBox(x0=50.0, y0=50.0, x1=120.0, y1=80.0),
                    confidence=0.92,
                )
            ],
            engine_name=self.engine_name,
            engine_version="5.4.0",
            language=language,
            status=OcrStatus.SUCCESS,
        )


def test_selective_hybrid_ocr_cache_retry_and_source_unmodified(
    tmp_path: Path,
    tmp_config: AppConfig,
) -> None:
    docs_dir = tmp_path / "Docs"
    docs_dir.mkdir()

    text_pdf = create_text_pdf(
        docs_dir / "good_text.pdf",
        pages_text=[
            [
                "UY BAN NHAN DAN THANH PHO HA NOI",
                "So: 100/QD-UBND Ha Noi ngay 15 thang 05 nam 2026.",
                "Quyet dinh phe duyet du an dau tu xay dung he thong giao thong do thi.",
                "Kinh gui: Bo Xay dung; So Giao thong Van tai; Cac don vi lien quan.",
            ]
        ],
    )
    hybrid_pdf = create_hybrid_pdf(docs_dir / "hybrid_2pages.pdf")
    scan_pdf = create_image_only_pdf(docs_dir / "scanned_2pages.pdf", page_count=2)
    bad_pdf = create_corrupted_pdf(docs_dir / "broken.pdf")
    enc_pdf = create_encrypted_stub_pdf(docs_dir / "encrypted.pdf")

    before_hashes = {
        p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in (text_pdf, hybrid_pdf, scan_pdf, bad_pdf, enc_pdf)
    }

    stub_ocr = _StubOcrEngine(fail_first_attempt=True)
    ocr_cfg = OcrConfig(max_retries=2, max_workers=1)

    with DatabaseManager(db_path=tmp_config.paths.db_path) as db:
        ScanService(db).scan_folder_path(docs_dir)
        doc_repo = DocumentRepository(db)
        ocr_repo = OcrRepository(db)
        svc = OcrService(db, ocr_config=ocr_cfg, ocr_engine=stub_ocr)

        # 1. Good native text PDF -> OCR NOT called
        text_doc = doc_repo.get_by_path(str(text_pdf.resolve()))
        assert text_doc is not None and text_doc.id is not None
        run_text = svc.process_document_by_id(text_doc.id)
        assert run_text.status == OcrStatus.SUCCESS
        assert run_text.ocr_pages_count == 0
        assert len(stub_ocr.calls) == 0

        # 2. Hybrid 2-page PDF -> ONLY page 2 is OCR'd; attempt 1 low quality triggers retry attempt 2
        events: list[OcrProgressEvent] = []
        hybrid_doc = doc_repo.get_by_path(str(hybrid_pdf.resolve()))
        assert hybrid_doc is not None and hybrid_doc.id is not None
        run_hybrid = svc.process_document_by_id(
            hybrid_doc.id,
            progress_callback=events.append,
        )
        assert run_hybrid.status == OcrStatus.SUCCESS
        assert run_hybrid.total_pages == 2
        assert run_hybrid.ocr_pages_count == 1
        assert run_hybrid.retry_count == 1
        assert all(page_num == 2 for page_num, _ in stub_ocr.calls)
        assert len(events) == 2

        # History preserves both attempt 1 and attempt 2 on page 2
        p2_hist = ocr_repo.list_page_history(hybrid_doc.id, page_number=2)
        assert len(p2_hist) == 2
        assert p2_hist[0]["is_active"] == 0
        assert p2_hist[1]["is_active"] == 1

        # Hybrid pages in document_pages keep page 1 as PDF_TEXT and page 2 as OCR, indexed in FTS5
        pages = doc_repo.get_pages(hybrid_doc.id)
        assert pages[0].text_source == TextSource.PDF_TEXT
        assert pages[1].text_source == TextSource.OCR
        assert doc_repo.search_fts("bo xay dung") != []

        # 3. Second run on hybrid_pdf hits OCR cache without invoking OCR engine again
        calls_before_cache = len(stub_ocr.calls)
        run_cached = svc.process_document_by_id(hybrid_doc.id)
        assert run_cached.cache_hits_count == 1
        assert len(stub_ocr.calls) == calls_before_cache

        # 4. Encrypted & corrupted PDFs fail gracefully without crashing
        bad_doc = doc_repo.get_by_path(str(bad_pdf.resolve()))
        enc_doc = doc_repo.get_by_path(str(enc_pdf.resolve()))
        assert bad_doc is not None and bad_doc.id is not None
        assert enc_doc is not None and enc_doc.id is not None
        assert svc.process_document_by_id(bad_doc.id).status == OcrStatus.FAILED
        assert svc.process_document_by_id(enc_doc.id).status == OcrStatus.FAILED

        # 5. Cancellation mid-document stops cleanly
        scan_doc = doc_repo.get_by_path(str(scan_pdf.resolve()))
        assert scan_doc is not None and scan_doc.id is not None
        token = CancellationToken()
        token.cancel()
        run_cancelled = svc.process_document_by_id(
            scan_doc.id,
            mode=OcrMode.FORCE_ALL,
            cancellation_token=token,
        )
        assert run_cancelled.status == OcrStatus.CANCELLED

    # Source PDFs remain strictly unmodified
    for p, (old_sha, old_mtime) in before_hashes.items():
        assert hashlib.sha256(p.read_bytes()).hexdigest() == old_sha
        assert p.stat().st_mtime_ns == old_mtime


def test_ocr_service_skips_online_only_files(
    tmp_path: Path,
    tmp_config: AppConfig,
) -> None:
    docs_dir = tmp_path / "Drive"
    docs_dir.mkdir()
    online_pdf = docs_dir / "cloud.pdf"
    online_pdf.write_bytes(b"placeholder")

    readiness = FileReadinessChecker(
        retries=1,
        stability_probe_delay_seconds=0.0,
        attr_getter=lambda _: FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
        sleep_fn=lambda _: None,
    )
    scanner = FolderScanner(readiness_checker=readiness)

    with DatabaseManager(db_path=tmp_config.paths.db_path) as db:
        ScanService(db, scanner=scanner).scan_folder_path(docs_dir)
        doc = DocumentRepository(db).get_by_path(str(online_pdf.resolve()))
        assert doc is not None and doc.id is not None

        svc = OcrService(
            db,
            ocr_engine=_StubOcrEngine(),
            readiness_checker=readiness,
        )
        run = svc.process_document_by_id(doc.id)
        assert run.status == OcrStatus.SKIPPED
        assert "ONLINE_ONLY" in (run.error_message or "")
        reloaded = DocumentRepository(db).get_by_id(doc.id)
        assert reloaded is not None
        assert reloaded.file_sync_state == FileSyncState.ONLINE_ONLY
