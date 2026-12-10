"""Background Qt JobManager running Scan, OCR, and Main-Document Extraction off the UI thread."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import threading
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from pdf_doc_manager.infrastructure.concurrency import get_default_pool_manager

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.ocr_service import OcrService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.summary_service import ExecutiveSummaryService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import OcrMode, PdfType
from pdf_doc_manager.domain.models import OcrProgressEvent
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import GeminiVisionClient
from pdf_doc_manager.infrastructure.ai.multi_provider_client import MultiProviderAiClient
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
)
from pdf_doc_manager.infrastructure.extraction.reference_linker import ReferenceLinker
from pdf_doc_manager.infrastructure.ocr.pipeline import CancellationToken
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine


class JobType(str, Enum):
    """Background tasks launched from the desktop UI."""

    SCAN_FOLDER = "SCAN_FOLDER"
    OCR_FILE = "OCR_FILE"
    OCR_BATCH = "OCR_BATCH"
    EXTRACT_DOCUMENT = "EXTRACT_DOCUMENT"
    EXTRACT_FOLDER = "EXTRACT_FOLDER"
    SCAN_AND_EXTRACT_FOLDER = "SCAN_AND_EXTRACT_FOLDER"
    RETRY_FAILED = "RETRY_FAILED"
    AI_EXTRACT_BATCH = "AI_EXTRACT_BATCH"
    EXECUTIVE_SUMMARY_BATCH = "EXECUTIVE_SUMMARY_BATCH"


@dataclass(slots=True)
class JobRequest:
    """Queued background job specification."""

    job_type: JobType
    title: str
    folder_id: int | None = None
    folder_path: Path | None = None
    document_ids: list[int] = field(default_factory=list)
    file_path: Path | None = None
    force_rescan: bool = False
    auto_ocr_main: bool = True
    ocr_mode: OcrMode | None = None
    high_dpi_full_page: bool = False


@dataclass(slots=True)
class JobProgressSnapshot:
    """Real-time progress payload emitted from BackgroundJobWorker to UI widgets."""

    title: str
    total: int
    completed: int
    succeeded: int
    failed: int
    current_file: str = ""
    status_text: str = ""
    ocr_page_current: int = 0
    ocr_page_total: int = 0
    finished: bool = False
    cancelled: bool = False
    paused: bool = False
    error_message: str | None = None

    @property
    def percent(self) -> int:
        if self.total <= 0:
            return 100 if self.finished else 0
        return max(0, min(100, int((self.completed / self.total) * 100)))


class BackgroundJobWorker(QThread):
    """QThread executing one JobRequest via existing Phase 1-3 Application Services."""

    progress_changed = Signal(object)
    log_message = Signal(str)
    completed = Signal(object)

    def __init__(
        self,
        db: DatabaseManager,
        config: AppConfig,
        request: JobRequest,
        *,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.config = config
        self.request = request
        self.cancellation_token = CancellationToken()
        self.active_doc_ids: set[int] = set(request.document_ids)
        self.is_folder_job: bool = request.job_type in (
            JobType.SCAN_FOLDER,
            JobType.EXTRACT_FOLDER,
            JobType.SCAN_AND_EXTRACT_FOLDER,
            JobType.RETRY_FAILED,
        )

    def request_pause(self) -> None:
        self.cancellation_token.pause()
        TesseractOcrEngine.kill_all_active_processes()
        self.log_message.emit("Đang tạm dừng tác vụ nền...")

    def request_resume(self) -> None:
        self.cancellation_token.resume()
        self.log_message.emit("Tiếp tục tác vụ nền...")

    def request_cancel(self) -> None:
        self.cancellation_token.cancel()
        TesseractOcrEngine.kill_all_active_processes()
        self.log_message.emit("Đang yêu cầu hủy tác vụ nền...")

    def _emit_snap(self, snap: JobProgressSnapshot) -> None:
        self.progress_changed.emit(snap)

    def run(self) -> None:
        req = self.request
        snap = JobProgressSnapshot(
            title=req.title,
            total=max(1, len(req.document_ids)),
            completed=0,
            succeeded=0,
            failed=0,
            status_text="Đang chuẩn bị...",
        )
        self._emit_snap(snap)
        self.log_message.emit(f"Bắt đầu: {req.title}")

        try:
            pdf_engine = create_pdf_engine(self.config.pdf_engine.preferred_engine)
            scan_svc = ScanService(self.db, pdf_engine=pdf_engine)
            ocr_svc = OcrService(
                self.db, ocr_config=self.config.ocr, pdf_engine=pdf_engine
            )
            ext_svc = ExtractionService(self.db)
            doc_repo = DocumentRepository(self.db)
            folder_repo = FolderRepository(self.db)

            def on_ocr_event(ev: OcrProgressEvent) -> None:
                snap.ocr_page_current = ev.current_page
                snap.ocr_page_total = ev.total_pages
                snap.current_file = ev.file_path.name
                snap.status_text = (
                    f"OCR trang {ev.current_page}/{ev.total_pages}: {ev.status.value}"
                )
                self._emit_snap(snap)

            if req.job_type in (JobType.SCAN_FOLDER, JobType.SCAN_AND_EXTRACT_FOLDER):
                target_path = req.folder_path
                if target_path is None and req.folder_id is not None:
                    fld = folder_repo.get_by_id(req.folder_id)
                    target_path = Path(fld.path) if fld else None
                if target_path is None:
                    raise ValueError("Không xác định được thư mục quét.")

                step_prefix = (
                    "[Bước 1/2 - Quét tệp] "
                    if req.job_type == JobType.SCAN_AND_EXTRACT_FOLDER
                    else ""
                )

                def on_scan_progress(ev: dict[str, Any]) -> None:
                    stage = str(ev.get("stage") or "")
                    cur = str(ev.get("current_file") or "")
                    if cur:
                        snap.current_file = cur
                    if stage == "discovering":
                        discovered = int(ev.get("discovered") or 0)
                        snap.status_text = (
                            f"{step_prefix}Đang dò tìm tệp PDF... ({discovered} tệp)"
                            if discovered > 0
                            else f"{step_prefix}Đang dò tìm: {target_path}"
                        )
                    elif stage == "hashing":
                        done = int(ev.get("completed") or 0)
                        tot = max(1, int(ev.get("total") or 1))
                        snap.total = tot
                        snap.completed = done
                        snap.status_text = (
                            f"{step_prefix}Kiểm tra thay đổi ({done}/{tot}): {cur}"
                            if cur
                            else f"{step_prefix}Kiểm tra thay đổi ({done}/{tot})..."
                        )
                    elif stage == "scanning":
                        done = int(ev.get("completed") or 0)
                        tot = max(1, int(ev.get("total") or 1))
                        snap.total = tot
                        snap.completed = done
                        snap.succeeded = int(ev.get("succeeded") or 0)
                        snap.failed = int(ev.get("failed") or 0)
                        snap.status_text = (
                            f"{step_prefix}Đang quét ({done}/{tot}): {cur}"
                            if cur
                            else f"{step_prefix}Đang quét ({done}/{tot})..."
                        )
                    self._emit_snap(snap)

                snap.status_text = f"{step_prefix}Đang quét: {target_path}"
                self._emit_snap(snap)
                job = scan_svc.scan_folder_path(
                    target_path,
                    force_rescan=req.force_rescan,
                    defer_fts_sync=(req.job_type == JobType.SCAN_AND_EXTRACT_FOLDER),
                    cancellation_token=self.cancellation_token,
                    progress_callback=on_scan_progress,
                )
                self.log_message.emit(
                    f"Quét xong #{job.id}: tổng={job.total_files}, mới={job.new_files}, "
                    f"cập nhật={job.updated_files}, bỏ qua={job.skipped_files}, "
                    f"online_only={job.online_only_files}, lỗi={job.error_files}"
                )

                if self.cancellation_token.is_cancelled():
                    snap.cancelled = True
                    snap.status_text = "Đã hủy tác vụ."
                elif req.job_type == JobType.SCAN_FOLDER:
                    snap.total = max(1, job.total_files)
                    snap.completed = job.total_files
                    snap.succeeded = max(0, job.processed_files - job.error_files)
                    snap.failed = job.error_files
                    snap.status_text = "Hoàn tất quét thư mục."
                else:
                    fld = folder_repo.get_by_path(str(target_path))
                    if fld and fld.id is not None:
                        self._run_extract_folder(
                            fld.id,
                            doc_repo=doc_repo,
                            ext_svc=ext_svc,
                            pdf_engine=pdf_engine,
                            ocr_engine=ocr_svc.ocr_engine,
                            snap=snap,
                            auto_ocr_main=req.auto_ocr_main,
                            ocr_mode=req.ocr_mode,
                            force_reextract=req.force_rescan,
                            on_ocr_event=on_ocr_event,
                        )

            elif req.job_type == JobType.EXTRACT_FOLDER:
                if req.folder_id is None:
                    raise ValueError("Thiếu folder_id để trích xuất thư mục.")
                self._run_extract_folder(
                    req.folder_id,
                    doc_repo=doc_repo,
                    ext_svc=ext_svc,
                    pdf_engine=pdf_engine,
                    ocr_engine=ocr_svc.ocr_engine,
                    snap=snap,
                    auto_ocr_main=req.auto_ocr_main,
                    ocr_mode=req.ocr_mode,
                    force_reextract=req.force_rescan,
                    on_ocr_event=on_ocr_event,
                )

            elif req.job_type == JobType.OCR_FILE:
                if req.file_path is None and not req.document_ids:
                    raise ValueError("Thiếu tệp hoặc document_id để chạy OCR.")
                if req.document_ids:
                    doc_id = req.document_ids[0]
                    snap.total = 1
                    run = ocr_svc.process_document_by_id(
                        doc_id,
                        mode=req.ocr_mode,
                        cancellation_token=self.cancellation_token,
                        progress_callback=on_ocr_event,
                    )
                    ext_svc.extract_document(
                        doc_id,
                        ocr_engine=ocr_svc.ocr_engine,
                        force_reextract=True,
                        cancellation_token=self.cancellation_token,
                        auto_link_references=bool(
                            getattr(self.config, "auto_link_references_on_scan", False)
                        ),
                    )
                else:
                    assert req.file_path is not None
                    snap.total = 1
                    run = ocr_svc.process_file_path(
                        req.file_path,
                        mode=req.ocr_mode,
                        cancellation_token=self.cancellation_token,
                        progress_callback=on_ocr_event,
                    )
                    doc = doc_repo.get_by_path(str(req.file_path.expanduser().resolve()))
                    if doc and doc.id is not None and not self.cancellation_token.should_stop():
                        ext_svc.extract_document(
                            doc.id,
                            ocr_engine=ocr_svc.ocr_engine,
                            force_reextract=True,
                            cancellation_token=self.cancellation_token,
                            auto_link_references=bool(
                                getattr(self.config, "auto_link_references_on_scan", False)
                            ),
                        )
                snap.completed = 1
                snap.succeeded = 1 if not self.cancellation_token.is_cancelled() else 0
                snap.status_text = f"OCR xong ({run.status.value})"

            elif req.job_type == JobType.EXECUTIVE_SUMMARY_BATCH:
                doc_ids = [int(d) for d in dict.fromkeys(req.document_ids) if d is not None]
                snap.total = max(1, len(doc_ids))
                summary_svc = ExecutiveSummaryService(self.db, self.config.ai)
                linker = ReferenceLinker(self.db)
                for idx_pos, doc_id in enumerate(doc_ids, start=1):
                    if self.cancellation_token.is_cancelled():
                        snap.cancelled = True
                        break
                    d = doc_repo.get_by_id(doc_id)
                    snap.current_file = d.file_name if d else f"#{doc_id}"
                    snap.status_text = f"Tổng hợp ý chính ({idx_pos}/{len(doc_ids)}): {snap.current_file}"
                    self._emit_snap(snap)
                    try:
                        res = summary_svc.summarize_document(
                            doc_id, cancellation_token=self.cancellation_token
                        )
                        if bool(getattr(self.config, "auto_link_references_on_scan", False)):
                            linker.index_document_references(doc_id)
                        snap.succeeded += 1
                        self.log_message.emit(
                            f"✨ {snap.current_file}: [{res.urgency_level} | {res.direction}] ({res.model_used})"
                        )
                    except Exception as exc:
                        snap.failed += 1
                        self.log_message.emit(f"✗ Tổng hợp #{doc_id} ({snap.current_file}): {exc}")
                    snap.completed = idx_pos
                    self._emit_snap(snap)

            elif req.job_type in (
                JobType.OCR_BATCH,
                JobType.EXTRACT_DOCUMENT,
                JobType.RETRY_FAILED,
                JobType.AI_EXTRACT_BATCH,
            ):
                doc_ids = list(req.document_ids)
                if req.job_type == JobType.RETRY_FAILED and req.folder_id is not None:
                    docs = doc_repo.list_by_folder(req.folder_id)
                    doc_ids = [
                        d.id
                        for d in docs
                        if d.id is not None
                        and (d.needs_ocr or d.review_status.value in ("ERROR", "REVIEW_REQUIRED"))
                        and d.pdf_type not in (PdfType.ENCRYPTED, PdfType.CORRUPTED)
                    ]
                snap.total = max(1, len(doc_ids))
                ai_workers = (
                    self.config.ai.recommended_workers()
                    if req.job_type == JobType.AI_EXTRACT_BATCH
                    else 1
                )
                if req.job_type == JobType.AI_EXTRACT_BATCH and ai_workers >= 2 and len(doc_ids) >= 2:
                    shared_ai_client = MultiProviderAiClient(self.config.ai)
                    snap_lock = threading.Lock()
                    idx_done = 0

                    def _run_ai_item(target_id: int) -> tuple[int, str, bool, str | None]:
                        if self.cancellation_token.should_stop():
                            return target_id, "", False, None
                        rec = doc_repo.get_by_id(target_id)
                        fname = rec.file_name if rec else f"#{target_id}"
                        try:
                            ext_svc.extract_document_with_ai(
                                target_id,
                                ai_config=self.config.ai,
                                ai_client=shared_ai_client,
                                pdf_engine=pdf_engine,
                                ocr_config=self.config.ocr,
                                ocr_engine=ocr_svc.ocr_engine,
                                cancellation_token=self.cancellation_token,
                                auto_link_references=bool(
                                    getattr(self.config, "auto_link_references_on_scan", False)
                                ),
                                high_dpi_full_page=bool(req.high_dpi_full_page),
                            )
                            return target_id, fname, True, None
                        except Exception as exc:
                            return target_id, fname, False, str(exc)

                    pool_mgr = get_default_pool_manager()

                    def _on_ai_batch_done(_target_id: int, fut: Any) -> None:
                        nonlocal idx_done
                        did, fname, ok, err_txt = fut.result()
                        with snap_lock:
                            idx_done += 1
                            snap.completed = idx_done
                            if fname:
                                snap.current_file = fname
                            if self.cancellation_token.is_cancelled():
                                snap.cancelled = True
                            elif ok:
                                snap.succeeded += 1
                            elif err_txt:
                                snap.failed += 1
                                self.log_message.emit(f"Lỗi #{did} ({fname}): {err_txt}")
                            snap.status_text = (
                                f"AI song song ({ai_workers} keys): {idx_done}/{len(doc_ids)}"
                            )
                            self._emit_snap(snap)

                    pool_mgr.run_bounded(
                        doc_ids,
                        _run_ai_item,
                        max_concurrency=ai_workers,
                        category="ai",
                        token=self.cancellation_token,
                        on_done=_on_ai_batch_done,
                    )
                    idx_pos = len(doc_ids)
                else:
                    shared_ai_batch_client = (
                        MultiProviderAiClient(self.config.ai)
                        if self.config.ai.has_any_active_provider()
                        else None
                    )
                    idx_pos = 0
                while idx_pos < len(doc_ids):
                    if self.cancellation_token.is_cancelled():
                        snap.cancelled = True
                        break
                    if self.cancellation_token.is_paused():
                        snap.paused = True
                        snap.status_text = "Đã tạm dừng..."
                        self._emit_snap(snap)
                        if self.cancellation_token.wait_if_paused():
                            snap.cancelled = True
                            snap.paused = False
                            break
                        snap.paused = False
                        snap.status_text = "Đang tiếp tục xử lý..."
                        self._emit_snap(snap)
                        continue

                    doc_id = doc_ids[idx_pos]
                    d = doc_repo.get_by_id(doc_id)
                    if d is None:
                        idx_pos += 1
                        snap.completed = idx_pos
                        self._emit_snap(snap)
                        continue

                    snap.current_file = d.file_name
                    snap.status_text = f"Đang xử lý ({idx_pos + 1}/{len(doc_ids)}): {snap.current_file}"
                    self._emit_snap(snap)
                    try:
                        if req.job_type == JobType.AI_EXTRACT_BATCH:
                            ext_svc.extract_document_with_ai(
                                doc_id,
                                ai_config=self.config.ai,
                                ai_client=shared_ai_batch_client,
                                pdf_engine=pdf_engine,
                                ocr_config=self.config.ocr,
                                ocr_engine=ocr_svc.ocr_engine,
                                cancellation_token=self.cancellation_token,
                                auto_link_references=bool(
                                    getattr(self.config, "auto_link_references_on_scan", False)
                                ),
                                high_dpi_full_page=bool(req.high_dpi_full_page),
                            )
                        elif req.job_type == JobType.OCR_BATCH:
                            ocr_svc.process_document_by_id(
                                doc_id,
                                mode=req.ocr_mode,
                                cancellation_token=self.cancellation_token,
                                progress_callback=on_ocr_event,
                            )
                            if not self.cancellation_token.should_stop():
                                ext_svc.extract_document(
                                    doc_id,
                                    enable_header_ocr=True,
                                    ocr_config=self.config.ocr,
                                    pdf_engine=pdf_engine,
                                    ocr_engine=ocr_svc.ocr_engine,
                                    force_reextract=True,
                                    cancellation_token=self.cancellation_token,
                                    auto_link_references=bool(
                                        getattr(self.config, "auto_link_references_on_scan", False)
                                    ),
                                )
                        elif req.auto_ocr_main:
                            ext_svc.extract_document_with_main_doc_ocr(
                                doc_id,
                                ocr_config=self.config.ocr,
                                ai_config=self.config.ai,
                                ai_client=shared_ai_batch_client,
                                pdf_engine=pdf_engine,
                                ocr_engine=ocr_svc.ocr_engine,
                                ocr_mode=req.ocr_mode,
                                cancellation_token=self.cancellation_token,
                                progress_callback=on_ocr_event,
                                force_reextract=True,
                                auto_link_references=bool(
                                    getattr(self.config, "auto_link_references_on_scan", False)
                                ),
                            )
                        else:
                            ext_svc.extract_document(
                                doc_id,
                                enable_header_ocr=True,
                                ocr_config=self.config.ocr,
                                pdf_engine=pdf_engine,
                                ocr_engine=ocr_svc.ocr_engine,
                                force_reextract=True,
                                cancellation_token=self.cancellation_token,
                                auto_link_references=bool(
                                    getattr(self.config, "auto_link_references_on_scan", False)
                                ),
                            )

                        if self.cancellation_token.is_cancelled():
                            snap.cancelled = True
                            break
                        if self.cancellation_token.is_paused():
                            snap.paused = True
                            snap.status_text = "Đã tạm dừng..."
                            self._emit_snap(snap)
                            if self.cancellation_token.wait_if_paused():
                                snap.cancelled = True
                                snap.paused = False
                                break
                            snap.paused = False
                            # Retry the paused document cleanly after resume
                            continue

                        snap.succeeded += 1
                    except Exception as exc:
                        if self.cancellation_token.is_cancelled():
                            snap.cancelled = True
                            break
                        snap.failed += 1
                        self.log_message.emit(f"Lỗi #{doc_id} ({snap.current_file}): {exc}")
                    idx_pos += 1
                    snap.completed = idx_pos
                    self._emit_snap(snap)

        except Exception as exc:
            snap.failed += 1
            snap.error_message = str(exc)
            snap.status_text = f"Lỗi: {exc}"
            self.log_message.emit(f"Lỗi tác vụ '{req.title}': {exc}")

        snap.paused = False
        if self.cancellation_token.is_cancelled():
            snap.cancelled = True
            snap.status_text = "Đã hủy tác vụ."
        snap.finished = True
        self.log_message.emit(
            f"Kết thúc '{req.title}': {snap.succeeded} thành công, {snap.failed} lỗi."
        )
        self._emit_snap(snap)
        self.completed.emit(snap)

    def _run_extract_folder(
        self,
        folder_id: int,
        *,
        doc_repo: DocumentRepository,
        ext_svc: ExtractionService,
        pdf_engine: Any,
        ocr_engine: Any,
        snap: JobProgressSnapshot,
        auto_ocr_main: bool,
        ocr_mode: OcrMode | None,
        force_reextract: bool,
        on_ocr_event: Any,
    ) -> None:
        docs = [
            d
            for d in doc_repo.list_by_folder(folder_id)
            if d.id is not None
            and d.file_sync_state.value == "READY"
            and d.pdf_type not in (PdfType.ENCRYPTED, PdfType.CORRUPTED)
        ]
        preloaded_ctx = ext_svc.load_folder_extraction_context(folder_id)
        snap.total = len(docs)
        snap.completed = 0
        snap.succeeded = 0
        snap.failed = 0
        self._emit_snap(snap)

        try:
            ai_enabled = bool(self.config.ai.has_any_active_provider())
            shared_ai_client = MultiProviderAiClient(self.config.ai) if ai_enabled else None
            parallel_ai_workers = (
                self.config.ai.recommended_workers()
                if auto_ocr_main and ai_enabled and len(docs) >= 2
                else 1
            )
            if parallel_ai_workers >= 2:
                snap_lock = threading.Lock()
                done_cnt = 0

                def _run_folder_ai_doc(target_doc: Any) -> tuple[str, str | None, str | None, str | None]:
                    assert target_doc.id is not None
                    if self.cancellation_token.should_stop():
                        return target_doc.file_name, None, None, "CANCELLED"
                    if doc_repo.get_by_id(target_doc.id) is None:
                        return target_doc.file_name, None, None, None
                    if (
                        not force_reextract
                        and ocr_mode != OcrMode.FORCE_ALL
                        and ext_svc.is_document_up_to_date(
                            target_doc, require_header_ocr_pass=True
                        )
                    ):
                        return target_doc.file_name, target_doc.doc_number, target_doc.review_status.value, "SKIPPED"
                    try:
                        res, _ = ext_svc.extract_document_with_main_doc_ocr(
                            target_doc.id,
                            ocr_config=self.config.ocr,
                            ai_config=self.config.ai,
                            ai_client=shared_ai_client,
                            pdf_engine=pdf_engine,
                            ocr_engine=ocr_engine,
                            ocr_mode=ocr_mode,
                            cancellation_token=self.cancellation_token,
                            progress_callback=on_ocr_event,
                            force_reextract=force_reextract,
                            auto_link_references=bool(
                                getattr(self.config, "auto_link_references_on_scan", False)
                            ),
                            _preloaded_context=preloaded_ctx,
                        )
                        return target_doc.file_name, res.doc_number, res.review_status.value, None
                    except Exception as exc:
                        return target_doc.file_name, None, None, f"ERROR:{exc}"

                pool_mgr = get_default_pool_manager()

                def _on_folder_ai_done(_doc_item: Any, fut: Any) -> None:
                    nonlocal done_cnt
                    fname, dnum, rstat, flag = fut.result()
                    with snap_lock:
                        done_cnt += 1
                        snap.completed = done_cnt
                        snap.current_file = fname
                        if flag == "CANCELLED" or self.cancellation_token.is_cancelled():
                            snap.cancelled = True
                        elif flag == "SKIPPED":
                            snap.succeeded += 1
                            self.log_message.emit(f"↷ {fname}: không thay đổi (bỏ qua)")
                        elif flag and flag.startswith("ERROR:"):
                            snap.failed += 1
                            self.log_message.emit(f"✗ {fname}: {flag[6:]}")
                        elif rstat is not None:
                            snap.succeeded += 1
                            self.log_message.emit(f"✓ {fname}: {dnum or '(chưa có số)'} [{rstat}]")
                        snap.status_text = (
                            f"AI song song ({parallel_ai_workers} keys): {done_cnt}/{len(docs)}"
                        )
                        self._emit_snap(snap)

                pool_mgr.run_bounded(
                    docs,
                    _run_folder_ai_doc,
                    max_concurrency=parallel_ai_workers,
                    category="ai",
                    token=self.cancellation_token,
                    on_done=_on_folder_ai_done,
                )
                return

            idx_pos = 0
            while idx_pos < len(docs):
                if self.cancellation_token.is_cancelled():
                    snap.cancelled = True
                    break
                if self.cancellation_token.is_paused():
                    snap.paused = True
                    snap.status_text = "Đã tạm dừng..."
                    self._emit_snap(snap)
                    if self.cancellation_token.wait_if_paused():
                        snap.cancelled = True
                        snap.paused = False
                        break
                    snap.paused = False
                    snap.status_text = "Đang tiếp tục..."
                    self._emit_snap(snap)
                    continue

                doc = docs[idx_pos]
                assert doc.id is not None
                if doc_repo.get_by_id(doc.id) is None:
                    idx_pos += 1
                    snap.completed = idx_pos
                    self._emit_snap(snap)
                    continue

                snap.current_file = doc.file_name
                snap.ocr_page_current = 0
                snap.ocr_page_total = doc.page_count
                snap.status_text = f"Trích xuất ({idx_pos + 1}/{len(docs)}): {doc.file_name}"
                self._emit_snap(snap)
                try:
                    if (
                        not force_reextract
                        and ocr_mode != OcrMode.FORCE_ALL
                        and ext_svc.is_document_up_to_date(
                            doc, require_header_ocr_pass=auto_ocr_main
                        )
                    ):
                        snap.succeeded += 1
                        idx_pos += 1
                        snap.completed = idx_pos
                        self.log_message.emit(
                            f"↷ {doc.file_name}: không thay đổi (bỏ qua)"
                        )
                        self._emit_snap(snap)
                        continue

                    if auto_ocr_main:
                        res, _ = ext_svc.extract_document_with_main_doc_ocr(
                            doc.id,
                            ocr_config=self.config.ocr,
                            ai_config=self.config.ai,
                            ai_client=shared_ai_client,
                            pdf_engine=pdf_engine,
                            ocr_engine=ocr_engine,
                            ocr_mode=ocr_mode,
                            cancellation_token=self.cancellation_token,
                            progress_callback=on_ocr_event,
                            force_reextract=force_reextract,
                            auto_link_references=bool(
                                getattr(self.config, "auto_link_references_on_scan", False)
                            ),
                            _preloaded_context=preloaded_ctx,
                        )
                    else:
                        if not doc_repo.get_pages(doc.id):
                            idx_pos += 1
                            snap.completed = idx_pos
                            continue
                        res = ext_svc.extract_document(
                            doc.id,
                            pdf_engine=pdf_engine,
                            ocr_engine=ocr_engine,
                            force_reextract=force_reextract,
                            cancellation_token=self.cancellation_token,
                            auto_link_references=bool(
                                getattr(self.config, "auto_link_references_on_scan", False)
                            ),
                            _preloaded_context=preloaded_ctx,
                        )

                    if self.cancellation_token.is_cancelled():
                        snap.cancelled = True
                        break
                    if self.cancellation_token.is_paused():
                        snap.paused = True
                        snap.status_text = "Đã tạm dừng..."
                        self._emit_snap(snap)
                        if self.cancellation_token.wait_if_paused():
                            snap.cancelled = True
                            snap.paused = False
                            break
                        snap.paused = False
                        continue

                    snap.succeeded += 1
                    self.log_message.emit(
                        f"✓ {doc.file_name}: {res.doc_number or '(chưa có số)'} [{res.review_status.value}]"
                    )
                except Exception as exc:
                    if self.cancellation_token.is_cancelled():
                        snap.cancelled = True
                        break
                    snap.failed += 1
                    self.log_message.emit(f"✗ {doc.file_name}: {exc}")
                idx_pos += 1
                snap.completed = idx_pos
                self._emit_snap(snap)
        finally:
            if (
                not self.cancellation_token.is_cancelled()
                and self.config.auto_rename.allows_auto()
            ):
                folder_doc_ids = [
                    d.id
                    for d in doc_repo.list_by_folder(folder_id)
                    if d.id is not None and d.file_sync_state.value == "READY"
                ]
                if folder_doc_ids:
                    renamed_cnt, _, _ = DocumentService(self.db).apply_standardized_renames(
                        folder_doc_ids,
                        self.config.auto_rename,
                        reason="Tự động đổi tên sau trích xuất (chế độ AUTO)",
                    )
                    if renamed_cnt > 0:
                        self.log_message.emit(
                            f"Đổi tên chuẩn tự động: đã chuẩn hóa {renamed_cnt} tệp."
                        )
            doc_repo.sync_fts_missing_for_folder(folder_id)


class UiJobManager(QObject):
    """FIFO Job Queue coordinating background workers cleanly with PySide6 signals."""

    job_started = Signal(str)
    job_progress = Signal(object)
    job_log = Signal(str)
    job_finished = Signal(object)
    queue_changed = Signal(int)

    def __init__(
        self,
        db: DatabaseManager,
        config: AppConfig,
        *,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.config = config
        self._queue: deque[JobRequest] = deque()
        self._active_worker: BackgroundJobWorker | None = None

    def is_busy(self) -> bool:
        return self._active_worker is not None and self._active_worker.isRunning()

    def pending_count(self) -> int:
        return len(self._queue) + (1 if self.is_busy() else 0)

    def enqueue(self, request: JobRequest) -> None:
        self._queue.append(request)
        self.queue_changed.emit(self.pending_count())
        if not self.is_busy():
            self._start_next()

    def is_paused(self) -> bool:
        return (
            self._active_worker is not None
            and self._active_worker.isRunning()
            and self._active_worker.cancellation_token.is_paused()
        )

    def pause_current(self) -> None:
        if self._active_worker is not None and self._active_worker.isRunning():
            self._active_worker.request_pause()

    def resume_current(self) -> None:
        if self._active_worker is not None and self._active_worker.isRunning():
            self._active_worker.request_resume()

    def cancel_current(self) -> None:
        self._queue.clear()
        if self._active_worker is not None and self._active_worker.isRunning():
            self._active_worker.request_cancel()
        TesseractOcrEngine.kill_all_active_processes()
        self.queue_changed.emit(self.pending_count())

    def cancel_jobs_for_documents(
        self,
        doc_ids: set[int],
        *,
        wait_ms: int = 3000,
    ) -> None:
        """Cancel queued or running jobs touching doc_ids before deleting from DB."""
        if not doc_ids:
            return
        remaining: deque[JobRequest] = deque()
        for q_req in self._queue:
            if q_req.document_ids:
                filtered_ids = [d for d in q_req.document_ids if d not in doc_ids]
                if not filtered_ids:
                    continue
                q_req.document_ids = filtered_ids
            remaining.append(q_req)
        self._queue = remaining

        if self._active_worker is not None and self._active_worker.isRunning():
            touches_active = (
                self._active_worker.is_folder_job
                or bool(self._active_worker.active_doc_ids & doc_ids)
                or self._active_worker.request.job_type == JobType.OCR_FILE
            )
            if touches_active:
                self._active_worker.request_cancel()
                TesseractOcrEngine.kill_all_active_processes()
                self._active_worker.wait(wait_ms)
        self.queue_changed.emit(self.pending_count())

    def shutdown(self, timeout_ms: int = 5000) -> None:
        self._queue.clear()
        if self._active_worker is not None and self._active_worker.isRunning():
            self._active_worker.request_cancel()
            TesseractOcrEngine.kill_all_active_processes()
            self._active_worker.wait(timeout_ms)

    def _start_next(self) -> None:
        if not self._queue or self.is_busy():
            return
        req = self._queue.popleft()
        worker = BackgroundJobWorker(self.db, self.config, req, parent=self)
        worker.progress_changed.connect(self.job_progress.emit)
        worker.log_message.connect(self.job_log.emit)
        worker.completed.connect(self._on_worker_completed)
        self._active_worker = worker
        self.job_started.emit(req.title)
        self.queue_changed.emit(self.pending_count())
        worker.start()

    def _on_worker_completed(self, snapshot: object) -> None:
        if self._active_worker is not None:
            self._active_worker.deleteLater()
            self._active_worker = None
        self.job_finished.emit(snapshot)
        self.queue_changed.emit(self.pending_count())
        if self._queue:
            self._start_next()
