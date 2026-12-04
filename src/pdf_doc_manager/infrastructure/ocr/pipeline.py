"""Page-level PDF OCR pipeline combining pypdfium2, TextQualityChecker, preprocessing, retries, and cache."""

from __future__ import annotations

import inspect
import json
import re
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from pdf_doc_manager.config import OcrConfig
from pdf_doc_manager.domain.enums import (
    OcrMode,
    OcrQualityStatus,
    OcrStatus,
    PageOcrDecision,
    PdfType,
    TextQualityStatus,
    TextSource,
)
from pdf_doc_manager.domain.interfaces import IOcrEngine, IPdfEngine
from pdf_doc_manager.domain.models import (
    OcrPageExecutionResult,
    OcrProgressEvent,
    OcrQualityReport,
    PageContent,
    PreprocessingProfile,
    TextQualityReport,
)
from pdf_doc_manager.infrastructure.ocr.cache import OcrCacheManager, deserialize_blocks
from pdf_doc_manager.infrastructure.ocr.quality_checker import OcrQualityChecker
from pdf_doc_manager.infrastructure.ocr.winrt_engine import is_likely_english_text
from pdf_doc_manager.infrastructure.pdf.text_quality import TextQualityChecker
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("ocr.pipeline")

ProgressCallback = Callable[[OcrProgressEvent], None]

_TABLE_OR_DRAWING_PAGE_RE = re.compile(
    r"(?:\bBAN\s+VE\b|\bMAT\s+BANG\b|\bMAT\s+CAT\b|\bTRAC\s+DOC\b|\bTRAC\s+NGANG\b|"
    r"\bKHOI\s+LUONG\b|\bDON\s+VI\s+TINH\b|\bTY\s+LE\s*[:\s]*1\s*:\s*\d+|"
    r"\bBANG\s+(?:KE|TONG\s+HOP|THONG\s+KE)\b|\bKHUNG\s+TEN\b|\bBVTC\b|\bSTT\b|"
    r"\bSCALE\s*[:\s]*1\s*:\s*\d+|\bDRAWING\b|\bBẢN\s+VẼ\b|\bMẶT\s+BẰNG\b|"
    r"\bMẶT\s+CẮT\b|\bKHỐI\s+LƯỢNG\b|\bĐƠN\s+VỊ\s+TÍNH\b|\bBẢNG\s+TỔNG\s+HỢP\b|"
    r"\bTỶ\s+LỆ\s*[:\s]*1\s*:\s*\d+)",
    re.IGNORECASE,
)


def is_table_or_drawing_page(text: str | None, quality: OcrQualityReport | None = None) -> bool:
    """Return True when OCR output matches engineering tables, CAD sheets, or dense numeric plates."""
    raw = (text or "").strip()
    if quality is not None:
        if quality.word_count < 15 or quality.abnormal_char_ratio > 0.35:
            return True
    if not raw:
        return True
    if _TABLE_OR_DRAWING_PAGE_RE.search(raw):
        return True
    digits = sum(1 for ch in raw if ch.isdigit())
    alphas = sum(1 for ch in raw if ch.isalpha())
    return digits > 25 and (digits / (alphas + 1)) > 0.80


class CancellationToken:
    """Thread-safe cooperative pause/cancel token with active subprocess termination."""

    def __init__(self) -> None:
        self._cancel_event = threading.Event()
        self._event = self._cancel_event  # Backward-compatible attribute alias
        self._pause_lock = threading.RLock()
        self._paused = False
        self._resume_event = threading.Event()
        self._resume_event.set()
        self._proc_lock = threading.RLock()
        self._active_procs: set[Any] = set()

    def register_process(self, proc: Any) -> None:
        if proc is None:
            return
        with self._proc_lock:
            self._active_procs.add(proc)

    def unregister_process(self, proc: Any) -> None:
        if proc is None:
            return
        with self._proc_lock:
            self._active_procs.discard(proc)

    def kill_active_processes(self) -> int:
        """Immediately terminate/kill all registered child OCR processes (< 50ms)."""
        killed = 0
        with self._proc_lock:
            procs = list(self._active_procs)
        for proc in procs:
            try:
                if proc.poll() is None:
                    proc.kill()
                    killed += 1
            except OSError:
                try:
                    proc.terminate()
                except OSError:
                    pass
        return killed

    def cancel(self) -> None:
        with self._pause_lock:
            self._paused = False
            self._cancel_event.set()
            self._resume_event.set()
        self.kill_active_processes()

    def pause(self) -> None:
        with self._pause_lock:
            if self._cancel_event.is_set():
                return
            self._paused = True
            self._resume_event.clear()
        self.kill_active_processes()

    def resume(self) -> None:
        with self._pause_lock:
            self._paused = False
            self._resume_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def is_paused(self) -> bool:
        with self._pause_lock:
            return self._paused and not self._cancel_event.is_set()

    def should_stop(self) -> bool:
        return self.is_cancelled() or self.is_paused()

    def wait_if_paused(self, poll_interval: float = 0.05) -> bool:
        """Block while paused until resumed or cancelled. Returns True if cancelled."""
        while True:
            if self.is_cancelled():
                return True
            if not self.is_paused():
                return False
            self._resume_event.wait(timeout=poll_interval)


class PdfOcrPipeline:
    """Selective page-by-page OCR pipeline with adaptive preprocessing, retry, and caching."""

    def __init__(
        self,
        *,
        pdf_engine: IPdfEngine,
        ocr_engine: IOcrEngine,
        ocr_config: OcrConfig | None = None,
        text_quality_checker: TextQualityChecker | None = None,
        ocr_quality_checker: OcrQualityChecker | None = None,
        preprocessor: Any | None = None,
        cache_manager: OcrCacheManager | None = None,
    ) -> None:
        self.pdf_engine = pdf_engine
        self.ocr_engine = ocr_engine
        self.config = ocr_config or OcrConfig()
        self.text_quality = text_quality_checker or TextQualityChecker()
        self.ocr_quality = ocr_quality_checker or OcrQualityChecker()
        if preprocessor is None:
            from pdf_doc_manager.infrastructure.ocr.preprocessor import ImagePreprocessor

            preprocessor = ImagePreprocessor(
                max_image_pixels=self.config.max_image_pixels,
                enable_red_stamp_suppression=self.config.enable_red_stamp_suppression,
            )
        self.preprocessor = preprocessor
        self.cache_manager = cache_manager

    @staticmethod
    def decide_page_ocr(
        page_quality: TextQualityReport,
        mode: OcrMode,
    ) -> PageOcrDecision:
        """Decide whether a single page requires OCR according to the configured OcrMode."""
        if mode == OcrMode.FORCE_ALL:
            return PageOcrDecision.OCR_REQUIRED

        if mode == OcrMode.SCANNED_ONLY:
            if page_quality.status in (
                TextQualityStatus.EMPTY,
                TextQualityStatus.IMAGE_ONLY_SUSPECTED,
            ):
                return PageOcrDecision.OCR_REQUIRED
            return PageOcrDecision.OCR_NOT_REQUIRED

        if mode == OcrMode.LOW_QUALITY_ONLY:
            if page_quality.status in (
                TextQualityStatus.LOW_TEXT,
                TextQualityStatus.ENCODING_ERROR,
                TextQualityStatus.ABNORMAL_CHARACTERS,
            ):
                return PageOcrDecision.OCR_REQUIRED
            return PageOcrDecision.OCR_NOT_REQUIRED

        # Default OcrMode.AUTO
        if page_quality.status == TextQualityStatus.GOOD:
            return PageOcrDecision.OCR_NOT_REQUIRED
        return (
            PageOcrDecision.OCR_REQUIRED
            if page_quality.needs_ocr
            else PageOcrDecision.OCR_NOT_REQUIRED
        )

    def _ocr_config_signature(self) -> str:
        return (
            f"mode={self.config.mode}|timeout={self.config.timeout_seconds}|"
            f"red={int(self.config.enable_red_stamp_suppression)}|"
            f"prep={int(self.config.enable_preprocessing)}"
        )

    def _build_retry_plan(self) -> list[tuple[int, str | None, str]]:
        """Generate bounded list of (dpi, override_profile, language) attempts."""
        primary_lang = self.config.language
        fallback_lang = self.config.fallback_language or primary_lang
        first_profile = None if self.config.enable_preprocessing else "none"

        plan: list[tuple[int, str | None, str]] = [
            (self.config.default_dpi, first_profile, primary_lang)
        ]
        max_attempts = 1 + max(0, self.config.max_retries)
        candidates: list[tuple[int, str | None, str]] = [
            # Attempt 2: try unmodified original image if adaptive preprocessing hurt OCR, or adaptive if disabled
            (
                self.config.retry_dpi,
                "none" if self.config.enable_preprocessing else "adaptive",
                primary_lang,
            ),
            # Attempt 3: higher DPI + upscale/sharpen + fallback language
            (
                self.config.retry_dpi,
                "upscale_sharpen",
                fallback_lang,
            ),
            # Attempt 4: higher DPI + adaptive threshold
            (
                self.config.retry_dpi,
                "adaptive",
                primary_lang,
            ),
        ]
        for cand in candidates:
            if len(plan) >= max_attempts:
                break
            if cand not in plan:
                plan.append(cand)
        return plan

    def process_document(
        self,
        file_path: Path,
        *,
        file_sha256: str = "",
        document_id: int | None = None,
        mode: OcrMode | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> tuple[PdfType, list[OcrPageExecutionResult]]:
        """Inspect PDF, evaluate every page, and OCR only pages that require it.

        Returns (pdf_type, all_attempts_in_execution_order).
        The best attempt per page has `is_active=True` (history attempts have `is_active=False`).
        """
        active_mode = mode or OcrMode(self.config.mode)
        info = self.pdf_engine.inspect_document(file_path)

        if info.pdf_type in (PdfType.ENCRYPTED, PdfType.CORRUPTED):
            logger.warning(
                "Bỏ qua OCR vì PDF ở trạng thái %s: %s",
                info.pdf_type.value,
                file_path,
            )
            return info.pdf_type, []

        pages: list[PageContent] = self.pdf_engine.extract_all_pages(file_path)
        total_pages = len(pages)
        results: list[OcrPageExecutionResult] = []
        runtime_status = self.ocr_engine.check_status()
        engine_version = runtime_status.version or ""
        config_sig = self._ocr_config_signature()

        for page in pages:
            if cancellation_token is not None and cancellation_token.should_stop():
                results.append(
                    OcrPageExecutionResult(
                        page_number=page.page_number,
                        decision=PageOcrDecision.OCR_NOT_REQUIRED,
                        native_quality=self.text_quality.evaluate_text(
                            page.raw_text, page_count=1
                        ),
                        original_pdf_text=page.raw_text,
                        final_text=page.raw_text,
                        text_source=page.text_source,
                        ocr_status=OcrStatus.CANCELLED,
                        attempt_number=0,
                        is_active=True,
                        error_message="Tác vụ OCR đã bị hủy hoặc tạm dừng.",
                    )
                )
                break

            page_quality = self.text_quality.evaluate_text(page.raw_text, page_count=1)
            decision = self.decide_page_ocr(page_quality, active_mode)

            if decision == PageOcrDecision.OCR_NOT_REQUIRED:
                exec_res = OcrPageExecutionResult(
                    page_number=page.page_number,
                    decision=decision,
                    native_quality=page_quality,
                    original_pdf_text=page.raw_text,
                    final_text=page.raw_text,
                    text_source=TextSource.PDF_TEXT,
                    ocr_status=OcrStatus.SKIPPED,
                    attempt_number=0,
                    is_active=True,
                )
                results.append(exec_res)
                if progress_callback:
                    progress_callback(
                        OcrProgressEvent(
                            document_id=document_id,
                            file_path=file_path,
                            current_page=page.page_number,
                            total_pages=total_pages,
                            status=OcrStatus.SKIPPED,
                            message="Trang có text đạt chuẩn, không cần OCR.",
                        )
                    )
                continue

            # Page requires OCR: verify runtime availability before rendering/OCR
            if not self.ocr_engine.is_available(self.config.language):
                err_msg = (
                    runtime_status.error_message
                    or "OCR Engine hoặc traineddata chưa sẵn sàng."
                )
                fail_res = OcrPageExecutionResult(
                    page_number=page.page_number,
                    decision=decision,
                    native_quality=page_quality,
                    original_pdf_text=page.raw_text,
                    final_text=page.raw_text,
                    text_source=page.text_source,
                    ocr_status=OcrStatus.ENGINE_UNAVAILABLE,
                    ocr_engine=self.ocr_engine.engine_name,
                    ocr_engine_version=engine_version,
                    language=self.config.language,
                    dpi=self.config.default_dpi,
                    attempt_number=1,
                    is_active=True,
                    error_message=err_msg,
                )
                results.append(fail_res)
                if progress_callback:
                    progress_callback(
                        OcrProgressEvent(
                            document_id=document_id,
                            file_path=file_path,
                            current_page=page.page_number,
                            total_pages=total_pages,
                            status=OcrStatus.ENGINE_UNAVAILABLE,
                            message=err_msg,
                        )
                    )
                continue

            page_attempts = self._run_page_with_retries(
                file_path=file_path,
                file_sha256=file_sha256,
                page=page,
                page_quality=page_quality,
                decision=decision,
                engine_version=engine_version,
                config_sig=config_sig,
                cancellation_token=cancellation_token,
            )
            results.extend(page_attempts)
            active_attempt = next((a for a in page_attempts if a.is_active), page_attempts[-1])
            if progress_callback:
                progress_callback(
                    OcrProgressEvent(
                        document_id=document_id,
                        file_path=file_path,
                        current_page=page.page_number,
                        total_pages=total_pages,
                        status=active_attempt.ocr_status,
                        message=(
                            f"Trang {page.page_number}/{total_pages}: {active_attempt.ocr_status.value}"
                        ),
                    )
                )

        return info.pdf_type, results

    def process_single_page(
        self,
        file_path: Path,
        page: PageContent,
        *,
        total_pages: int,
        file_sha256: str = "",
        document_id: int | None = None,
        mode: OcrMode | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
        rendered_bgr_sink: dict[int, tuple[int, Any]] | None = None,
    ) -> list[OcrPageExecutionResult]:
        """Run selective OCR with Phase 2 cache/preprocessing/retries for one page only."""
        active_mode = mode or OcrMode(self.config.mode)
        page_quality = self.text_quality.evaluate_text(page.raw_text, page_count=1)

        if cancellation_token is not None and cancellation_token.should_stop():
            return [
                OcrPageExecutionResult(
                    page_number=page.page_number,
                    decision=PageOcrDecision.OCR_NOT_REQUIRED,
                    native_quality=page_quality,
                    original_pdf_text=page.raw_text,
                    final_text=page.raw_text,
                    text_source=page.text_source,
                    ocr_status=OcrStatus.CANCELLED,
                    attempt_number=0,
                    is_active=True,
                    error_message="Tác vụ OCR đã bị hủy hoặc tạm dừng.",
                )
            ]

        decision = self.decide_page_ocr(page_quality, active_mode)
        if decision == PageOcrDecision.OCR_NOT_REQUIRED:
            exec_res = OcrPageExecutionResult(
                page_number=page.page_number,
                decision=decision,
                native_quality=page_quality,
                original_pdf_text=page.raw_text,
                final_text=page.raw_text,
                text_source=TextSource.PDF_TEXT,
                ocr_status=OcrStatus.SKIPPED,
                attempt_number=0,
                is_active=True,
            )
            if progress_callback:
                progress_callback(
                    OcrProgressEvent(
                        document_id=document_id,
                        file_path=file_path,
                        current_page=page.page_number,
                        total_pages=total_pages,
                        status=OcrStatus.SKIPPED,
                        message="Trang có text đạt chuẩn, không cần OCR.",
                    )
                )
            return [exec_res]

        runtime_status = self.ocr_engine.check_status()
        engine_version = runtime_status.version or ""
        config_sig = self._ocr_config_signature()

        if not self.ocr_engine.is_available(self.config.language):
            err_msg = (
                runtime_status.error_message
                or "OCR Engine hoặc traineddata chưa sẵn sàng."
            )
            fail_res = OcrPageExecutionResult(
                page_number=page.page_number,
                decision=decision,
                native_quality=page_quality,
                original_pdf_text=page.raw_text,
                final_text=page.raw_text,
                text_source=page.text_source,
                ocr_status=OcrStatus.ENGINE_UNAVAILABLE,
                ocr_engine=self.ocr_engine.engine_name,
                ocr_engine_version=engine_version,
                language=self.config.language,
                dpi=self.config.default_dpi,
                attempt_number=1,
                is_active=True,
                error_message=err_msg,
            )
            if progress_callback:
                progress_callback(
                    OcrProgressEvent(
                        document_id=document_id,
                        file_path=file_path,
                        current_page=page.page_number,
                        total_pages=total_pages,
                        status=OcrStatus.ENGINE_UNAVAILABLE,
                        message=err_msg,
                    )
                )
            return [fail_res]

        page_attempts = self._run_page_with_retries(
            file_path=file_path,
            file_sha256=file_sha256,
            page=page,
            page_quality=page_quality,
            decision=decision,
            engine_version=engine_version,
            config_sig=config_sig,
            rendered_bgr_sink=rendered_bgr_sink,
            cancellation_token=cancellation_token,
        )
        active_attempt = next((a for a in page_attempts if a.is_active), page_attempts[-1])
        if progress_callback:
            progress_callback(
                OcrProgressEvent(
                    document_id=document_id,
                    file_path=file_path,
                    current_page=page.page_number,
                    total_pages=total_pages,
                    status=active_attempt.ocr_status,
                    message=(
                        f"Trang {page.page_number}/{total_pages}: {active_attempt.ocr_status.value}"
                    ),
                )
            )
        return page_attempts

    def _expected_profile_prefixes(self, override_profile: str | None) -> tuple[str, ...]:
        if override_profile == "none" or not self.config.enable_preprocessing:
            return ("name=none|",)
        if override_profile is None:
            return ("name=light|", "name=auto_adaptive|")
        return (f"name={override_profile}|",)

    @staticmethod
    def _profile_name_from_signature(prep_sig: str, fallback: str) -> str:
        if prep_sig.startswith("name="):
            rest = prep_sig[5:]
            return rest.split("|", 1)[0] or fallback
        return fallback

    def _run_page_with_retries(
        self,
        *,
        file_path: Path,
        file_sha256: str,
        page: PageContent,
        page_quality: TextQualityReport,
        decision: PageOcrDecision,
        engine_version: str,
        config_sig: str,
        rendered_bgr_sink: dict[int, tuple[int, Any]] | None = None,
        cancellation_token: CancellationToken | None = None,
    ) -> list[OcrPageExecutionResult]:
        attempts: list[OcrPageExecutionResult] = []
        plan = self._build_retry_plan()
        rendered_cache: dict[int, bytes] = {}
        rendered_bgr_cache: dict[int, Any] = {}
        render_bgr_fn = getattr(self.pdf_engine, "render_page_bgr", None)
        use_direct_bgr = callable(render_bgr_fn) and hasattr(
            self.preprocessor, "preprocess_bgr"
        )
        accepts_cancel_token = False
        accepts_prefer_english = False
        try:
            ocr_params = inspect.signature(self.ocr_engine.ocr_image).parameters
            accepts_cancel_token = "cancellation_token" in ocr_params
            accepts_prefer_english = "prefer_english" in ocr_params
        except (TypeError, ValueError):
            accepts_cancel_token = False
            accepts_prefer_english = False

        def _make_cancelled(attempt_idx: int, elapsed_ms: int = 0) -> OcrPageExecutionResult:
            return OcrPageExecutionResult(
                page_number=page.page_number,
                decision=decision,
                native_quality=page_quality,
                original_pdf_text=page.raw_text,
                final_text=page.raw_text,
                text_source=page.text_source,
                ocr_status=OcrStatus.CANCELLED,
                attempt_number=attempt_idx,
                is_active=False,
                processing_ms=elapsed_ms,
                error_message="Tác vụ OCR đã bị hủy hoặc tạm dừng.",
            )

        effective_max_attempts = len(plan)
        try:
            for attempt_idx, (dpi, override_profile, language) in enumerate(plan, start=1):
                if attempt_idx > effective_max_attempts:
                    break
                if cancellation_token is not None and cancellation_token.should_stop():
                    attempts.append(_make_cancelled(attempt_idx))
                    break
                started = time.perf_counter()

                # Check valid OCR cache BEFORE rendering PDF or running OpenCV preprocessing
                if self.config.enable_cache and self.cache_manager is not None and file_sha256:
                    pre_cached = self.cache_manager.find_before_render(
                        file_sha256=file_sha256,
                        page_number=page.page_number,
                        engine=self.ocr_engine.engine_name,
                        engine_version=engine_version,
                        language=language,
                        dpi=dpi,
                        ocr_config_signature=config_sig,
                        profile_prefixes=self._expected_profile_prefixes(override_profile),
                    )
                    if pre_cached is not None:
                        cached_profile_name = self._profile_name_from_signature(
                            pre_cached.preprocessing_signature,
                            override_profile or "cached",
                        )
                        q_report = self.ocr_quality.evaluate(
                            pre_cached.ocr_text,
                            mean_confidence=pre_cached.mean_confidence,
                            language=language,
                        )
                        res = OcrPageExecutionResult(
                            page_number=page.page_number,
                            decision=decision,
                            native_quality=page_quality,
                            original_pdf_text=page.raw_text,
                            final_text=pre_cached.ocr_text,
                            text_source=TextSource.OCR,
                            ocr_status=OcrStatus.CACHE_HIT,
                            ocr_text=pre_cached.ocr_text,
                            ocr_engine=pre_cached.engine,
                            ocr_engine_version=pre_cached.engine_version,
                            language=pre_cached.language,
                            dpi=pre_cached.dpi,
                            preprocessing_profile=cached_profile_name,
                            preprocessing_config_json=json.dumps(
                                {
                                    "name": cached_profile_name,
                                    "preprocessing_signature": pre_cached.preprocessing_signature,
                                    "from_pre_render_cache": True,
                                },
                                ensure_ascii=False,
                            ),
                            mean_confidence=pre_cached.mean_confidence,
                            ocr_quality=q_report,
                            blocks=deserialize_blocks(pre_cached.blocks_json),
                            attempt_number=attempt_idx,
                            is_active=False,
                            from_cache=True,
                            processing_ms=int((time.perf_counter() - started) * 1000),
                        )
                        attempts.append(res)
                        if attempt_idx == 1 and q_report.needs_retry and is_table_or_drawing_page(
                            pre_cached.ocr_text, q_report
                        ):
                            effective_max_attempts = min(effective_max_attempts, 2)
                        if not q_report.needs_retry:
                            break
                        continue

                if use_direct_bgr:
                    if dpi not in rendered_bgr_cache:
                        bgr_img = render_bgr_fn(file_path, page.page_number, dpi=dpi)
                        rendered_bgr_cache[dpi] = bgr_img
                        if rendered_bgr_sink is not None and page.page_number == 1:
                            rendered_bgr_sink[1] = (dpi, bgr_img)
                    raw_bgr = rendered_bgr_cache[dpi]
                    if override_profile == "none" or not self.config.enable_preprocessing:
                        proc_png = self.preprocessor._encode_png(raw_bgr)
                        profile = PreprocessingProfile(
                            name="none",
                            notes=["Dùng ảnh gốc không tiền xử lý."],
                        )
                    else:
                        proc_png, profile = self.preprocessor.preprocess_bgr(
                            raw_bgr,
                            override_profile=override_profile,
                        )
                else:
                    if dpi not in rendered_cache:
                        rendered_cache[dpi] = self.pdf_engine.render_page_image(
                            file_path,
                            page.page_number,
                            dpi=dpi,
                        )
                    raw_png = rendered_cache[dpi]

                    if override_profile == "none" or not self.config.enable_preprocessing:
                        proc_png = raw_png
                        profile = PreprocessingProfile(
                            name="none",
                            notes=["Dùng ảnh gốc không tiền xử lý."],
                        )
                    else:
                        proc_png, profile = self.preprocessor.preprocess(
                            raw_png,
                            override_profile=override_profile,
                        )
                prep_sig = profile.signature()
                prep_json = json.dumps(asdict(profile), ensure_ascii=False)

                # Check OCR Cache first
                cached = None
                if self.config.enable_cache and self.cache_manager is not None and file_sha256:
                    cached = self.cache_manager.get(
                        file_sha256=file_sha256,
                        page_number=page.page_number,
                        engine=self.ocr_engine.engine_name,
                        engine_version=engine_version,
                        language=language,
                        dpi=dpi,
                        preprocessing_signature=prep_sig,
                        ocr_config_signature=config_sig,
                    )

                if cached is not None:
                    q_report = self.ocr_quality.evaluate(
                        cached.ocr_text,
                        mean_confidence=cached.mean_confidence,
                        language=language,
                    )
                    res = OcrPageExecutionResult(
                        page_number=page.page_number,
                        decision=decision,
                        native_quality=page_quality,
                        original_pdf_text=page.raw_text,
                        final_text=cached.ocr_text,
                        text_source=TextSource.OCR,
                        ocr_status=OcrStatus.CACHE_HIT,
                        ocr_text=cached.ocr_text,
                        ocr_engine=cached.engine,
                        ocr_engine_version=cached.engine_version,
                        language=cached.language,
                        dpi=cached.dpi,
                        preprocessing_profile=profile.name,
                        preprocessing_config_json=prep_json,
                        mean_confidence=cached.mean_confidence,
                        ocr_quality=q_report,
                        blocks=deserialize_blocks(cached.blocks_json),
                        attempt_number=attempt_idx,
                        is_active=False,
                        from_cache=True,
                        processing_ms=int((time.perf_counter() - started) * 1000),
                    )
                    attempts.append(res)
                    if not q_report.needs_retry:
                        break
                    continue

                if cancellation_token is not None and cancellation_token.should_stop():
                    attempts.append(
                        _make_cancelled(attempt_idx, int((time.perf_counter() - started) * 1000))
                    )
                    break

                ocr_kwargs: dict[str, Any] = {
                    "page_number": page.page_number,
                    "language": language,
                }
                if accepts_cancel_token and cancellation_token is not None:
                    ocr_kwargs["cancellation_token"] = cancellation_token
                if accepts_prefer_english and is_likely_english_text(page.raw_text, file_path.name):
                    ocr_kwargs["prefer_english"] = True

                ocr_res = self.ocr_engine.ocr_image(
                    proc_png,
                    **ocr_kwargs,
                )
                elapsed_ms = int((time.perf_counter() - started) * 1000)

                if (
                    ocr_res.status == OcrStatus.CANCELLED
                    or (cancellation_token is not None and cancellation_token.should_stop())
                ):
                    attempts.append(_make_cancelled(attempt_idx, elapsed_ms))
                    break

                if ocr_res.status != OcrStatus.SUCCESS:
                    fail_quality = OcrQualityReport(
                        status=OcrQualityStatus.FAILED,
                        char_count=0,
                        non_whitespace_char_count=0,
                        word_count=0,
                        vietnamese_char_ratio=0.0,
                        alphanumeric_ratio=0.0,
                        abnormal_char_ratio=0.0,
                        invalid_char_ratio=0.0,
                        mean_confidence=0.0,
                        score=0.0,
                        needs_retry=True,
                        reasons=[ocr_res.error_message or "OCR thất bại."],
                    )
                    attempts.append(
                        OcrPageExecutionResult(
                            page_number=page.page_number,
                            decision=decision,
                            native_quality=page_quality,
                            original_pdf_text=page.raw_text,
                            final_text=page.raw_text,
                            text_source=page.text_source,
                            ocr_status=ocr_res.status,
                            ocr_text="",
                            ocr_engine=ocr_res.engine_name or self.ocr_engine.engine_name,
                            ocr_engine_version=ocr_res.engine_version or engine_version,
                            language=language,
                            dpi=dpi,
                            preprocessing_profile=profile.name,
                            preprocessing_config_json=prep_json,
                            mean_confidence=0.0,
                            ocr_quality=fail_quality,
                            attempt_number=attempt_idx,
                            is_active=False,
                            processing_ms=elapsed_ms,
                            error_message=ocr_res.error_message,
                        )
                    )
                    if ocr_res.status == OcrStatus.ENGINE_UNAVAILABLE:
                        break
                    continue

                q_report = self.ocr_quality.evaluate(
                    ocr_res.text,
                    mean_confidence=ocr_res.mean_confidence,
                    language=language,
                )
                if (
                    self.config.enable_cache
                    and self.cache_manager is not None
                    and file_sha256
                ):
                    self.cache_manager.put(
                        file_sha256=file_sha256,
                        page_number=page.page_number,
                        ocr_result=ocr_res,
                        dpi=dpi,
                        preprocessing_signature=prep_sig,
                        ocr_config_signature=config_sig,
                        quality=q_report,
                    )

                attempts.append(
                    OcrPageExecutionResult(
                        page_number=page.page_number,
                        decision=decision,
                        native_quality=page_quality,
                        original_pdf_text=page.raw_text,
                        final_text=ocr_res.text,
                        text_source=TextSource.OCR,
                        ocr_status=OcrStatus.SUCCESS,
                        ocr_text=ocr_res.text,
                        ocr_engine=ocr_res.engine_name or self.ocr_engine.engine_name,
                        ocr_engine_version=ocr_res.engine_version or engine_version,
                        language=language,
                        dpi=dpi,
                        preprocessing_profile=profile.name,
                        preprocessing_config_json=prep_json,
                        mean_confidence=ocr_res.mean_confidence,
                        ocr_quality=q_report,
                        blocks=ocr_res.blocks,
                        attempt_number=attempt_idx,
                        is_active=False,
                        processing_ms=elapsed_ms,
                    )
                )
                if attempt_idx == 1 and q_report.needs_retry and is_table_or_drawing_page(
                    ocr_res.text, q_report
                ):
                    # Cap retries to max_retries=1 (<=2 total attempts) on table/drawing sheets
                    effective_max_attempts = min(effective_max_attempts, 2)
                if not q_report.needs_retry:
                    break
        finally:
            # Release page image buffers immediately after finishing this page
            rendered_cache.clear()
            rendered_bgr_cache.clear()

        if not attempts:
            attempts.append(_make_cancelled(0))

        # Select the highest-scoring attempt as active while keeping all earlier attempts in history
        best = max(
            attempts,
            key=lambda a: (
                1 if a.ocr_status in (OcrStatus.SUCCESS, OcrStatus.CACHE_HIT) else 0,
                a.ocr_quality.score if a.ocr_quality else 0.0,
            ),
        )
        best.is_active = True
        return attempts
