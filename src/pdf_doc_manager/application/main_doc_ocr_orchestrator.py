"""Sequential page-by-page OCR orchestrator that stops early once main document ends."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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
    MainDocumentBoundary,
    OcrPageExecutionResult,
    OcrRunRecord,
    PageContent,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    OcrRepository,
)
from pdf_doc_manager.infrastructure.extraction.date_parser import extract_issue_date
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import extract_doc_number
from pdf_doc_manager.infrastructure.extraction.issuer_parser import extract_issuer
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.main_document_boundary_detector import (
    MainDocumentBoundaryDetector,
)
from pdf_doc_manager.infrastructure.extraction.non_admin_filter import (
    assess_page1_administrative,
)
from pdf_doc_manager.infrastructure.extraction.signer_parser import extract_signer
from pdf_doc_manager.infrastructure.extraction.summary_parser import extract_summary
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

logger = get_logger("app.main_doc_ocr_orchestrator")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MainDocumentOcrOrchestrator:
    """Orchestrates sequential OCR per page and halts OCR once trailing appendix/drawings begin.

    Leaves Phase 2 `OcrService` / `PdfOcrPipeline.process_document` behavior completely untouched.
    """

    def __init__(
        self,
        db: DatabaseManager,
        *,
        ocr_config: OcrConfig | None = None,
        pdf_engine: IPdfEngine | None = None,
        ocr_engine: IOcrEngine | None = None,
        readiness_checker: FileReadinessChecker | None = None,
        boundary_detector: MainDocumentBoundaryDetector | None = None,
    ) -> None:
        self.db = db
        self.config = ocr_config or OcrConfig()
        self.pdf_engine = pdf_engine or create_pdf_engine()
        self.ocr_engine = ocr_engine or OcrEngineFactory.create(self.config)
        self.readiness_checker = readiness_checker or FileReadinessChecker()
        self.boundary_detector = boundary_detector or MainDocumentBoundaryDetector()
        self.doc_repo = DocumentRepository(db)
        self.ocr_repo = OcrRepository(db)
        self.cache_manager = OcrCacheManager(self.ocr_repo)
        self.pipeline = PdfOcrPipeline(
            pdf_engine=self.pdf_engine,
            ocr_engine=self.ocr_engine,
            ocr_config=self.config,
            cache_manager=self.cache_manager,
        )

    @staticmethod
    def _token_should_stop(cancellation_token: CancellationToken | None) -> bool:
        if cancellation_token is None:
            return False
        fn = getattr(cancellation_token, "should_stop", None)
        if callable(fn):
            return bool(fn())
        return bool(cancellation_token.is_cancelled())

    @staticmethod
    def _check_core_metadata(pages: list[PageContent]) -> tuple[bool, bool]:
        """Return (all_5_core_fields_present, has_signer_name) across inspected pages."""
        if not pages:
            return False, False
        ordered = sorted(pages, key=lambda p: p.page_number)
        layout = analyze_document_layout(ordered)
        dn_tr = extract_doc_number(layout)
        dt_tr = extract_issue_date(layout)
        iss_tr = extract_issuer(layout)
        sum_tr = extract_summary(layout)
        sig_tr, _ = extract_signer(layout)

        has_dn = bool(
            dn_tr.normalized_value
            and dn_tr.extraction_rule != "blank_doc_number_placeholder"
        )
        has_dt = bool(dt_tr.normalized_value)
        has_iss = bool(iss_tr.current_value and len(iss_tr.current_value.strip()) >= 3)
        has_sum = bool(sum_tr.current_value and len(sum_tr.current_value.strip()) >= 5)
        has_sig = bool(sig_tr.current_value and len(sig_tr.current_value.strip()) >= 3)
        return (has_dn and has_dt and has_iss and has_sum and has_sig), has_sig

    def prepare_main_document_pages(
        self,
        doc: DocumentRecord,
        *,
        mode: OcrMode | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
        rendered_bgr_sink: dict[int, tuple[int, Any]] | None = None,
        sync_fts: bool = True,
        smart_early_stop: bool | None = None,
        allow_non_admin_fast_skip: bool = True,
    ) -> tuple[list[PageContent], MainDocumentBoundary, OcrRunRecord | None]:
        """Extract/OCR pages (Smart First+Last Early-Stop or sequential) and stop early."""
        assert doc.id is not None
        active_mode = mode or OcrMode(self.config.mode)
        file_path = Path(doc.file_path)
        started_perf = time.perf_counter()

        live_state, _, _, detail = self.readiness_checker.classify(file_path)
        if live_state != FileSyncState.READY:
            raise RuntimeError(
                f"Tệp chưa sẵn sàng để xử lý ({live_state.value}): {detail or file_path}"
            )

        existing_db_pages = {
            p.page_number: p for p in self.doc_repo.get_pages(doc.id)
        }

        # Fast path for clean PDF_TEXT documents already indexed by ScanService: avoid re-opening PDF or probing Tesseract
        if (
            active_mode != OcrMode.FORCE_ALL
            and doc.pdf_type == PdfType.TEXT
            and not doc.needs_ocr
            and len(existing_db_pages) >= max(1, doc.page_count)
        ):
            ordered_db_pages = [
                existing_db_pages[k] for k in sorted(existing_db_pages)
            ]
            if ordered_db_pages and all(
                p.text_source == TextSource.PDF_TEXT
                and self.pipeline.decide_page_ocr(
                    self.pipeline.text_quality.evaluate_text(p.raw_text, page_count=1),
                    active_mode,
                )
                == PageOcrDecision.OCR_NOT_REQUIRED
                for p in ordered_db_pages
            ):
                if allow_non_admin_fast_skip:
                    is_non_admin, non_admin_reason = assess_page1_administrative(
                        ordered_db_pages[0]
                    )
                    if is_non_admin:
                        total_db_p = len(ordered_db_pages)
                        skipped_p = list(range(2, total_db_p + 1))
                        non_admin_boundary = MainDocumentBoundary(
                            start_page=1,
                            end_page=1,
                            main_pages=[1],
                            skipped_pages=skipped_p,
                            attachment_start_page=2 if total_db_p > 1 else None,
                            attachment_kind="NON_ADMIN_SKIP",
                            confidence=0.95,
                            reasons=["non_administrative_page1_fast_skip", non_admin_reason],
                            stopped_early_ocr=bool(skipped_p),
                        )
                        logger.info(
                            "Non-admin Page 1 fast-skip (PDF_TEXT) cho doc #%d (%s): %s",
                            doc.id,
                            doc.file_name,
                            non_admin_reason,
                        )
                        return [ordered_db_pages[0]], non_admin_boundary, None

                fast_boundary = self.boundary_detector.detect(
                    ordered_db_pages, total_pages=len(ordered_db_pages)
                )
                fast_boundary.stopped_early_ocr = False
                logger.info(
                    "Fast path PDF_TEXT cho doc #%d: main=%s, skipped=%s, ocr_pages=0",
                    doc.id,
                    fast_boundary.main_pages,
                    fast_boundary.skipped_pages,
                )
                return ordered_db_pages, fast_boundary, None

        info = self.pdf_engine.inspect_document(file_path)
        if info.pdf_type in (PdfType.ENCRYPTED, PdfType.CORRUPTED):
            raise RuntimeError(
                f"Không thể đọc/OCR vì PDF ở trạng thái {info.pdf_type.value}: {file_path}"
            )

        native_pages = sorted(
            self.pdf_engine.extract_all_pages(file_path),
            key=lambda p: p.page_number,
        )
        total_pages = len(native_pages)
        if total_pages == 0:
            boundary = self.boundary_detector.detect([])
            return [], boundary, None

        # Pre-OCR CAD / non-administrative fast-skip BEFORE fallback OCR runs
        if allow_non_admin_fast_skip and active_mode != OcrMode.FORCE_ALL:
            is_non_admin_pre, pre_na_reason = assess_page1_administrative(
                native_pages[0], pre_ocr=True
            )
            if is_non_admin_pre:
                skipped_pre = list(range(2, total_pages + 1))
                pre_boundary = MainDocumentBoundary(
                    start_page=1,
                    end_page=1,
                    main_pages=[1],
                    skipped_pages=skipped_pre,
                    attachment_start_page=(2 if total_pages > 1 else None),
                    attachment_kind="NON_ADMIN_SKIP",
                    confidence=0.95,
                    reasons=["non_administrative_page1_fast_skip", pre_na_reason],
                    stopped_early_ocr=bool(skipped_pre),
                )
                logger.info(
                    "Pre-OCR Non-admin/CAD fast-skip cho doc #%d (%s): %s (0 trang OCR)",
                    doc.id,
                    doc.file_name,
                    pre_na_reason,
                )
                return [native_pages[0]], pre_boundary, None

        run: OcrRunRecord | None = None
        processed_by_page: dict[int, PageContent] = {}
        ocr_page_updates: list[PageContent] = []
        ocr_pages_count = 0
        cache_hits_count = 0
        failed_pages_count = 0
        retry_count = 0
        still_needs_ocr = False
        stopped_early = False
        final_boundary: MainDocumentBoundary | None = None

        def ensure_run() -> OcrRunRecord:
            nonlocal run
            if run is None:
                runtime_status = self.ocr_engine.check_status()
                run = OcrRunRecord(
                    document_id=doc.id,  # type: ignore[arg-type]
                    mode=active_mode,
                    language=self.config.language,
                    engine=self.ocr_engine.engine_name,
                    engine_version=runtime_status.version or "",
                    dpi=self.config.default_dpi,
                    status=OcrStatus.FAILED,
                )
                self.ocr_repo.create_run(run)
            return run

        def _obtain_page(native_page: PageContent) -> tuple[PageContent, bool]:
            nonlocal ocr_pages_count, cache_hits_count, failed_pages_count, retry_count, still_needs_ocr
            if native_page.page_number in processed_by_page:
                return processed_by_page[native_page.page_number], False

            db_page = existing_db_pages.get(native_page.page_number)
            if (
                active_mode != OcrMode.FORCE_ALL
                and db_page is not None
                and db_page.text_source == TextSource.OCR
                and db_page.raw_text.strip()
            ):
                processed_by_page[native_page.page_number] = db_page
                return db_page, False

            page_quality = self.pipeline.text_quality.evaluate_text(
                native_page.raw_text, page_count=1
            )
            decision = self.pipeline.decide_page_ocr(page_quality, active_mode)
            if decision == PageOcrDecision.OCR_NOT_REQUIRED:
                cp = PageContent(
                    page_number=native_page.page_number,
                    raw_text=native_page.raw_text,
                    normalized_text=native_page.normalized_text,
                    text_source=TextSource.PDF_TEXT,
                    blocks=native_page.blocks,
                    page_width=native_page.page_width,
                    page_height=native_page.page_height,
                )
                processed_by_page[native_page.page_number] = cp
                return cp, False

            active_run = ensure_run()
            assert active_run.id is not None
            attempts: list[OcrPageExecutionResult] = (
                self.pipeline.process_single_page(
                    file_path,
                    native_page,
                    total_pages=total_pages,
                    file_sha256=doc.sha256,
                    document_id=doc.id,
                    mode=active_mode,
                    cancellation_token=cancellation_token,
                    progress_callback=progress_callback,
                    rendered_bgr_sink=(
                        rendered_bgr_sink if native_page.page_number == 1 else None
                    ),
                )
            )
            best = next((a for a in attempts if a.is_active), attempts[-1])
            if (
                best.ocr_status == OcrStatus.CANCELLED
                or self._token_should_stop(cancellation_token)
            ):
                return native_page, True

            for att in attempts:
                self.ocr_repo.save_page_attempt(
                    doc.id,  # type: ignore[arg-type]
                    active_run.id,
                    att,
                    mark_active=att.is_active,
                )
                if att.attempt_number > 1:
                    retry_count += 1

            if best.ocr_status == OcrStatus.CACHE_HIT:
                ocr_pages_count += 1
                cache_hits_count += 1
            elif best.ocr_status == OcrStatus.SUCCESS:
                ocr_pages_count += 1
            elif best.ocr_status in (OcrStatus.FAILED, OcrStatus.ENGINE_UNAVAILABLE):
                failed_pages_count += 1
                still_needs_ocr = True

            if best.ocr_status in (OcrStatus.SUCCESS, OcrStatus.CACHE_HIT):
                ocr_page_content = PageContent(
                    page_number=best.page_number,
                    raw_text=best.final_text,
                    text_source=TextSource.OCR,
                    ocr_confidence=best.mean_confidence,
                    blocks=best.blocks,
                    page_width=native_page.page_width,
                    page_height=native_page.page_height,
                )
                ocr_page_updates.append(ocr_page_content)
                current_page = ocr_page_content
                if (
                    best.ocr_quality is not None
                    and best.ocr_quality.status
                    in (
                        OcrQualityStatus.FAILED,
                        OcrQualityStatus.LOW_QUALITY,
                        OcrQualityStatus.REVIEW_REQUIRED,
                    )
                ):
                    still_needs_ocr = True
            else:
                current_page = native_page

            processed_by_page[native_page.page_number] = current_page
            return current_page, False

        def _make_smart_boundary(kept_pages: list[int]) -> MainDocumentBoundary:
            ordered_kept = sorted(set(kept_pages))
            skipped = [p for p in range(1, total_pages + 1) if p not in ordered_kept]
            return MainDocumentBoundary(
                start_page=ordered_kept[0],
                end_page=ordered_kept[-1],
                main_pages=ordered_kept,
                skipped_pages=skipped,
                attachment_start_page=skipped[0] if skipped else None,
                attachment_kind="SMART_EARLY_STOP" if skipped else "NONE",
                confidence=0.90,
                reasons=["smart_first_last_early_stop"] if skipped else [],
                stopped_early_ocr=bool(skipped),
            )

        min_smart_pages = max(4, int(getattr(self.config, "smart_early_stop_min_pages", 4)))
        max_ocr_pages = max(2, int(getattr(self.config, "max_ocr_pages_per_doc", 8) or 8))
        max_prefix_pages = max(
            5, int(getattr(self.config, "max_boundary_prefix_pages", 25) or 25)
        )
        smart_enabled = (
            bool(getattr(self.config, "smart_early_stop_ocr", True))
            if smart_early_stop is None
            else bool(smart_early_stop)
        )
        use_smart_early_stop = (
            smart_enabled
            and active_mode != OcrMode.FORCE_ALL
            and total_pages >= min_smart_pages
        )

        interrupted = False
        smart_done = False

        def _make_non_admin_boundary(reason: str) -> MainDocumentBoundary:
            skipped = list(range(2, total_pages + 1))
            return MainDocumentBoundary(
                start_page=1,
                end_page=1,
                main_pages=[1],
                skipped_pages=skipped,
                attachment_start_page=2 if total_pages > 1 else None,
                attachment_kind="NON_ADMIN_SKIP",
                confidence=0.95,
                reasons=["non_administrative_page1_fast_skip", reason],
                stopped_early_ocr=bool(skipped),
            )

        if use_smart_early_stop:
            # 1. Process Page 1
            if self._token_should_stop(cancellation_token):
                interrupted = True
            else:
                p1_page, was_stopped = _obtain_page(native_pages[0])
                if was_stopped or self._token_should_stop(cancellation_token):
                    interrupted = True
                else:
                    if allow_non_admin_fast_skip:
                        is_non_admin, na_reason = assess_page1_administrative(p1_page)
                        if is_non_admin:
                            final_boundary = _make_non_admin_boundary(na_reason)
                            stopped_early = total_pages > 1
                            smart_done = True
                            still_needs_ocr = False
                            logger.info(
                                "Non-admin Page 1 fast-skip (Smart OCR) cho doc #%d (%s): %s",
                                doc.id,
                                doc.file_name,
                                na_reason,
                            )
                    if not smart_done:
                        all_core, has_sig = self._check_core_metadata([p1_page])
                        if all_core:
                            final_boundary = _make_smart_boundary([p1_page.page_number])
                            stopped_early = True
                            smart_done = True

            # 2. Check likely interior closing/signature page (before trailing appendices) or Last Page
            if not interrupted and not smart_done:
                last_native = native_pages[-1]
                from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
                    select_footer_page_number,
                )

                hinted_footer = select_footer_page_number(
                    self.pdf_engine,
                    file_path,
                    total_pages,
                    pages=native_pages,
                )
                target_native = (
                    next(
                        (p for p in native_pages if p.page_number == hinted_footer),
                        last_native,
                    )
                    if 2 <= hinted_footer < total_pages
                    else last_native
                )
                p_last, was_stopped = _obtain_page(target_native)
                if was_stopped or self._token_should_stop(cancellation_token):
                    interrupted = True
                else:
                    inspected = [processed_by_page[k] for k in sorted(processed_by_page)]
                    all_core, has_sig = self._check_core_metadata(inspected)
                    if all_core:
                        final_boundary = _make_smart_boundary(
                            [p.page_number for p in inspected]
                        )
                        stopped_early = True
                        smart_done = True
                    elif target_native.page_number < total_pages and has_sig:
                        # Interior signature page confirmed signer + header cues -> stop before appendices
                        final_boundary = _make_smart_boundary(
                            [p.page_number for p in inspected]
                        )
                        stopped_early = True
                        smart_done = True
                    elif target_native.page_number < total_pages:
                        # Hinted page didn't resolve signer -> inspect true last page as fallback
                        p_true_last, was_stopped_last = _obtain_page(last_native)
                        if was_stopped_last or self._token_should_stop(cancellation_token):
                            interrupted = True
                        else:
                            inspected_last = [
                                processed_by_page[k] for k in sorted(processed_by_page)
                            ]
                            all_core_last, has_sig_last = self._check_core_metadata(
                                inspected_last
                            )
                            if all_core_last:
                                final_boundary = _make_smart_boundary(
                                    [p.page_number for p in inspected_last]
                                )
                                stopped_early = True
                                smart_done = True
                    elif not has_sig and total_pages >= 3:
                        # 3. Last page lacked signer (e.g., appendix/blank back page) -> try penultimate page
                        penult_native = native_pages[-2]
                        p_penult, was_stopped2 = _obtain_page(penult_native)
                        if was_stopped2 or self._token_should_stop(cancellation_token):
                            interrupted = True
                        else:
                            inspected2 = [
                                processed_by_page[k] for k in sorted(processed_by_page)
                            ]
                            all_core2, has_sig2 = self._check_core_metadata(inspected2)
                            if all_core2:
                                last_sig = self.boundary_detector.analyze_page(p_last)
                                last_is_attach = bool(
                                    last_sig.appendix_heading
                                    or last_sig.drawing_signals >= 2
                                    or last_sig.is_sparse_non_prose
                                )
                                kept = (
                                    [native_pages[0].page_number, p_penult.page_number]
                                    if (has_sig2 and last_is_attach)
                                    else [p.page_number for p in inspected2]
                                )
                                final_boundary = _make_smart_boundary(kept)
                                stopped_early = True
                                smart_done = True

        if not interrupted and not smart_done:
            # Sequential scan (bounded to max_ocr_pages / max_prefix_pages for O(1) runtime on thick files)
            seq_prefix: list[PageContent] = []
            for native_page in native_pages:
                if self._token_should_stop(cancellation_token):
                    interrupted = True
                    break

                already_done = native_page.page_number in processed_by_page
                if (
                    not already_done
                    and active_mode != OcrMode.FORCE_ALL
                    and ocr_pages_count >= max_ocr_pages
                ):
                    final_boundary = _make_smart_boundary(sorted(processed_by_page))
                    stopped_early = True
                    logger.info(
                        "Đạt ngưỡng tối đa %d trang OCR cho doc #%d (%s) -> dừng sớm giữ cửa sổ đầu+cuối.",
                        max_ocr_pages,
                        doc.id,
                        doc.file_name,
                    )
                    break

                if not already_done:
                    # If native text on page > 1 already proves trailing appendix/drawing/2nd-doc, stop before OCR
                    if (
                        native_page.page_number > 1
                        and len(native_page.raw_text.strip()) >= 20
                    ):
                        pre_step = self.boundary_detector.evaluate_prefix(
                            seq_prefix + [native_page],
                            total_pages=total_pages,
                            max_scan_pages=max_prefix_pages,
                        )
                        if pre_step.should_stop:
                            final_boundary = pre_step.boundary
                            stopped_early = True
                            break

                current_page, was_stopped = _obtain_page(native_page)
                if was_stopped or self._token_should_stop(cancellation_token):
                    interrupted = True
                    break

                seq_prefix.append(current_page)

                if (
                    native_page.page_number == 1
                    and allow_non_admin_fast_skip
                    and active_mode != OcrMode.FORCE_ALL
                ):
                    is_non_admin_seq, na_reason_seq = assess_page1_administrative(
                        current_page
                    )
                    if is_non_admin_seq:
                        final_boundary = _make_non_admin_boundary(na_reason_seq)
                        stopped_early = total_pages > 1
                        still_needs_ocr = False
                        logger.info(
                            "Non-admin Page 1 fast-skip (Sequential) cho doc #%d (%s): %s",
                            doc.id,
                            doc.file_name,
                            na_reason_seq,
                        )
                        break

                if use_smart_early_stop:
                    compact_window = [seq_prefix[0]] + [
                        p for p in seq_prefix[-2:] if p.page_number != seq_prefix[0].page_number
                    ]
                    all_core_seq, _ = self._check_core_metadata(compact_window)
                    if all_core_seq and native_page.page_number < total_pages:
                        final_boundary = _make_smart_boundary(
                            [p.page_number for p in seq_prefix]
                        )
                        stopped_early = True
                        break

                step = self.boundary_detector.evaluate_prefix(
                    seq_prefix,
                    total_pages=total_pages,
                    max_scan_pages=max_prefix_pages,
                )
                if step.should_stop:
                    final_boundary = step.boundary
                    stopped_early = True
                    break

                if (
                    active_mode != OcrMode.FORCE_ALL
                    and native_page.page_number < total_pages
                    and (ocr_pages_count >= max_ocr_pages or len(seq_prefix) >= max_prefix_pages)
                ):
                    final_boundary = _make_smart_boundary(sorted(processed_by_page))
                    stopped_early = True
                    break

        processed_pages = [
            processed_by_page[k] for k in sorted(processed_by_page)
        ]

        if not interrupted and ocr_page_updates:
            self.doc_repo.apply_ocr_page_updates(
                doc.id,
                ocr_engine=self.ocr_engine.engine_name,
                ocr_pages=ocr_page_updates,
                needs_ocr=still_needs_ocr,
                sync_fts=sync_fts,
            )

        if final_boundary is None:
            final_boundary = self.boundary_detector.detect(
                processed_pages,
                total_pages=total_pages,
            )
        final_boundary.stopped_early_ocr = stopped_early

        if run is not None:
            run.total_pages = len(processed_pages)
            run.ocr_pages_count = ocr_pages_count
            run.cache_hits_count = cache_hits_count
            run.failed_pages_count = failed_pages_count
            run.retry_count = retry_count
            run.processing_ms = int((time.perf_counter() - started_perf) * 1000)
            run.finished_at = _utc_now_iso()
            if interrupted or self._token_should_stop(cancellation_token):
                run.status = OcrStatus.CANCELLED
                run.error_message = "Tác vụ OCR đã bị hủy hoặc tạm dừng."
            elif failed_pages_count > 0 and ocr_pages_count == 0:
                run.status = OcrStatus.FAILED
            else:
                run.status = OcrStatus.SUCCESS
            self.ocr_repo.update_run(run)

        logger.info(
            "Main-doc OCR cho doc #%d: smart=%s, main=%s, skipped=%s, stopped_early=%s, ocr_pages=%d, interrupted=%s",
            doc.id,
            use_smart_early_stop,
            final_boundary.main_pages,
            final_boundary.skipped_pages,
            final_boundary.stopped_early_ocr,
            ocr_pages_count,
            interrupted,
        )
        return processed_pages, final_boundary, run
