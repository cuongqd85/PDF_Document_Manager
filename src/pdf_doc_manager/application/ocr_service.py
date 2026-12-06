"""Phase 2 OCR Application Service orchestrating selective OCR and Single-Writer DB persistence."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pdf_doc_manager.infrastructure.concurrency import get_default_pool_manager

from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import OcrConfig
from pdf_doc_manager.domain.enums import (
    FileSyncState,
    OcrMode,
    OcrQualityStatus,
    OcrStatus,
    PageOcrDecision,
    PdfType,
    TextSource,
)
from pdf_doc_manager.domain.interfaces import IOcrEngine, IPdfEngine
from pdf_doc_manager.domain.models import (
    DocumentRecord,
    OcrPageExecutionResult,
    OcrRunRecord,
    OcrRuntimeStatus,
    PageContent,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    OcrRepository,
)
from pdf_doc_manager.infrastructure.ocr.cache import OcrCacheManager
from pdf_doc_manager.infrastructure.ocr.factory import OcrEngineFactory
from pdf_doc_manager.infrastructure.ocr.pipeline import (
    CancellationToken,
    PdfOcrPipeline,
    ProgressCallback,
)
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine
from pdf_doc_manager.infrastructure.watcher.file_readiness import FileReadinessChecker
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("app.ocr_service")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class OcrService:
    """Application-layer orchestrator for offline OCR without UI dependencies."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        ocr_config: OcrConfig | None = None,
        pdf_engine: IPdfEngine | None = None,
        ocr_engine: IOcrEngine | None = None,
        readiness_checker: FileReadinessChecker | None = None,
    ) -> None:
        self.db = db
        self.config = ocr_config or OcrConfig()
        self.pdf_engine = pdf_engine or create_pdf_engine()
        self.ocr_engine = ocr_engine or OcrEngineFactory.create(self.config)
        self.readiness_checker = readiness_checker or FileReadinessChecker()
        self.doc_repo = DocumentRepository(db)
        self.ocr_repo = OcrRepository(db)
        self.cache_manager = OcrCacheManager(self.ocr_repo)
        self.pipeline = PdfOcrPipeline(
            pdf_engine=self.pdf_engine,
            ocr_engine=self.ocr_engine,
            ocr_config=self.config,
            cache_manager=self.cache_manager,
        )

    def check_engine_status(self) -> OcrRuntimeStatus:
        """Inspect availability of the configured offline OCR engine and languages."""
        return self.ocr_engine.check_status()

    def process_document_by_id(
        self,
        document_id: int,
        *,
        mode: OcrMode | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> OcrRunRecord:
        """Run selective offline OCR on a cataloged document by its database ID."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None:
            raise KeyError(f"Không tìm thấy document #{document_id} trong cơ sở dữ liệu.")
        return self._execute_for_document(
            doc,
            mode=mode,
            cancellation_token=cancellation_token,
            progress_callback=progress_callback,
        )

    def process_file_path(
        self,
        file_path: Path,
        *,
        mode: OcrMode | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> OcrRunRecord:
        """Ensure a file is indexed via Phase 1 ScanService (if READY) and run OCR."""
        resolved = file_path.expanduser().resolve()
        existing = self.doc_repo.get_by_path(str(resolved))
        if existing is None:
            # Verify readiness before scanning/indexing
            state, _, _, detail = self.readiness_checker.classify(resolved)
            if state != FileSyncState.READY:
                raise RuntimeError(
                    f"Tệp chưa sẵn sàng để OCR ({state.value}): {detail or resolved}"
                )
            scan_svc = ScanService(
                self.db,
                pdf_engine=self.pdf_engine,
            )
            scan_svc.scan_folder_path(resolved.parent)
            existing = self.doc_repo.get_by_path(str(resolved))
            if existing is None:
                raise RuntimeError(f"Không thể lập chỉ mục tệp PDF: {resolved}")

        return self._execute_for_document(
            existing,
            mode=mode,
            cancellation_token=cancellation_token,
            progress_callback=progress_callback,
        )

    def process_documents_batch(
        self,
        document_ids: list[int],
        *,
        mode: OcrMode | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> list[OcrRunRecord]:
        """Process multiple documents with bounded workers while keeping SQLite Single-Writer safe."""
        max_workers = max(1, min(self.config.max_workers, len(document_ids) or 1))
        if max_workers == 1 or len(document_ids) <= 1:
            results: list[OcrRunRecord] = []
            for doc_id in document_ids:
                if cancellation_token and cancellation_token.is_cancelled():
                    break
                results.append(
                    self.process_document_by_id(
                        doc_id,
                        mode=mode,
                        cancellation_token=cancellation_token,
                        progress_callback=progress_callback,
                    )
                )
            return results

        # Run PDF/OCR subprocesses on shared Tier-A pool with bounded sliding window
        results_by_id: dict[int, OcrRunRecord] = {}
        pool_mgr = get_default_pool_manager()

        def _run_one(doc_id: int) -> OcrRunRecord:
            return self.process_document_by_id(
                doc_id,
                mode=mode,
                cancellation_token=cancellation_token,
                progress_callback=progress_callback,
            )

        def _on_ocr_done(doc_id: int, fut: Any) -> None:
            results_by_id[doc_id] = fut.result()

        pool_mgr.run_bounded(
            document_ids,
            _run_one,
            max_concurrency=max_workers,
            category="general",
            token=cancellation_token,
            on_done=_on_ocr_done,
        )
        return [results_by_id[d] for d in document_ids if d in results_by_id]

    def _execute_for_document(
        self,
        doc: DocumentRecord,
        *,
        mode: OcrMode | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> OcrRunRecord:
        assert doc.id is not None
        active_mode = mode or OcrMode(self.config.mode)
        file_path = Path(doc.file_path)
        started_perf = time.perf_counter()

        # Check live filesystem/Google Drive state before touching the file
        live_state, _, _, detail = self.readiness_checker.classify(file_path)
        runtime_status = self.ocr_engine.check_status()

        run = OcrRunRecord(
            document_id=doc.id,
            mode=active_mode,
            language=self.config.language,
            engine=self.ocr_engine.engine_name,
            engine_version=runtime_status.version or "",
            dpi=self.config.default_dpi,
            status=OcrStatus.FAILED,
        )
        self.ocr_repo.create_run(run)
        assert run.id is not None

        if live_state != FileSyncState.READY:
            self.doc_repo.update_sync_state(doc.id, live_state, note=detail)
            run.status = OcrStatus.SKIPPED
            run.error_message = (
                f"Bỏ qua OCR vì trạng thái tệp là {live_state.value}: {detail or ''}"
            )
            run.processing_ms = int((time.perf_counter() - started_perf) * 1000)
            run.finished_at = _utc_now_iso()
            self.ocr_repo.update_run(run)
            logger.info(
                "Bỏ qua OCR cho document #%d (trạng thái=%s)",
                doc.id,
                live_state.value,
            )
            return run

        pdf_type, attempts = self.pipeline.process_document(
            file_path,
            file_sha256=doc.sha256,
            document_id=doc.id,
            mode=active_mode,
            cancellation_token=cancellation_token,
            progress_callback=progress_callback,
        )

        if pdf_type in (PdfType.ENCRYPTED, PdfType.CORRUPTED):
            run.status = OcrStatus.FAILED
            run.error_message = f"Không thể OCR vì PDF ở trạng thái {pdf_type.value}."
            run.processing_ms = int((time.perf_counter() - started_perf) * 1000)
            run.finished_at = _utc_now_iso()
            self.ocr_repo.update_run(run)
            return run

        # Persist all page attempts (preserving retry history)
        active_by_page: dict[int, OcrPageExecutionResult] = {}
        ocr_pages_count = 0
        cache_hits_count = 0
        failed_pages_count = 0
        retry_count = 0
        cancelled = False
        engine_unavailable = False

        for att in attempts:
            self.ocr_repo.save_page_attempt(
                doc.id,
                run.id,
                att,
                mark_active=att.is_active,
            )
            if att.attempt_number > 1:
                retry_count += 1
            if not att.is_active:
                continue

            active_by_page[att.page_number] = att
            if att.ocr_status == OcrStatus.CANCELLED:
                cancelled = True
            elif att.ocr_status == OcrStatus.ENGINE_UNAVAILABLE:
                engine_unavailable = True
                failed_pages_count += 1
            elif att.ocr_status == OcrStatus.FAILED:
                failed_pages_count += 1
            elif att.ocr_status == OcrStatus.CACHE_HIT:
                ocr_pages_count += 1
                cache_hits_count += 1
            elif att.ocr_status == OcrStatus.SUCCESS:
                ocr_pages_count += 1

        # Build selective page updates for document_pages + FTS5 (only OCR'd successful pages)
        page_updates: list[PageContent] = []
        still_needs_ocr = False
        for page_num in sorted(active_by_page):
            res = active_by_page[page_num]
            if res.decision == PageOcrDecision.OCR_REQUIRED:
                if res.ocr_status in (OcrStatus.SUCCESS, OcrStatus.CACHE_HIT):
                    page_updates.append(
                        PageContent(
                            page_number=res.page_number,
                            raw_text=res.final_text,
                            text_source=TextSource.OCR,
                            ocr_confidence=res.mean_confidence,
                        )
                    )
                    if (
                        res.ocr_quality is not None
                        and res.ocr_quality.status
                        in (
                            OcrQualityStatus.FAILED,
                            OcrQualityStatus.LOW_QUALITY,
                            OcrQualityStatus.REVIEW_REQUIRED,
                        )
                    ):
                        still_needs_ocr = True
                else:
                    still_needs_ocr = True

        if page_updates:
            self.doc_repo.apply_ocr_page_updates(
                doc.id,
                ocr_engine=self.ocr_engine.engine_name,
                ocr_pages=page_updates,
                needs_ocr=still_needs_ocr,
            )

        run.total_pages = len(active_by_page)
        run.ocr_pages_count = ocr_pages_count
        run.cache_hits_count = cache_hits_count
        run.failed_pages_count = failed_pages_count
        run.retry_count = retry_count
        run.processing_ms = int((time.perf_counter() - started_perf) * 1000)
        run.finished_at = _utc_now_iso()

        if cancelled:
            run.status = OcrStatus.CANCELLED
            run.error_message = "Tác vụ OCR đã bị hủy giữa chừng."
        elif engine_unavailable:
            run.status = OcrStatus.ENGINE_UNAVAILABLE
            run.error_message = runtime_status.error_message or "OCR Engine chưa sẵn sàng."
        elif failed_pages_count > 0 and ocr_pages_count == 0:
            run.status = OcrStatus.FAILED
            run.error_message = "Tất cả các trang cần OCR đều thất bại."
        else:
            run.status = OcrStatus.SUCCESS

        self.ocr_repo.update_run(run)
        logger.info(
            "OCR run #%d (doc #%d): status=%s, pages=%d, ocr=%d, cache=%d, failed=%d, retries=%d, %dms",
            run.id,
            doc.id,
            run.status.value,
            run.total_pages,
            run.ocr_pages_count,
            run.cache_hits_count,
            run.failed_pages_count,
            run.retry_count,
            run.processing_ms,
        )
        return run
