"""Real-time folder monitoring (watchdog), Inbox routing, auto-rename, and resilient Excel append queue."""

from __future__ import annotations

import json
import os
import queue
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from watchdog.events import FileMovedEvent, FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.file_renamer import (
    is_standardized_filename,
    rename_or_move_document,
)
from pdf_doc_manager.application.notification_service import (
    CompletionAlertPayload,
    NotificationService,
    ProjectNotificationItem,
    build_project_notifications,
    get_default_notification_service,
)
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import DEFAULT_POLLING_FALLBACK_SECONDS, AiConfig, AppConfig
from pdf_doc_manager.constants import AI_STATUS_PENDING
from pdf_doc_manager.core.project_organizer import ProjectOrganizerService
from pdf_doc_manager.domain.enums import FileSyncState, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import ExtractionResult, PageContent
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import GeminiVisionClient
from pdf_doc_manager.infrastructure.ai.multi_provider_client import MultiProviderAiClient
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    ProjectRepository,
)
from pdf_doc_manager.infrastructure.export.cell_sanitizer import (
    append_safe_row,
    save_workbook_atomic,
)
from pdf_doc_manager.infrastructure.export.excel_exporter import REVIEW_STATUS_EXPORT_VI
from pdf_doc_manager.infrastructure.export.hyperlink_builder import (
    apply_excel_link,
    resolve_excel_link,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import to_matching_upper
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    is_cloud_online_only,
    is_network_or_cloud_stream_path,
    resolve_subst_target,
    to_windows_long_path,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("app.folder_watcher")

_IGNORED_SUFFIXES = (".tmp", ".part", ".crdownload", ".gdownload", ".xlsx", ".xls", ".db", ".wal", ".shm")

AUTO_EXCEL_HEADERS: tuple[str, ...] = (
    "STT",
    "Số văn bản",
    "Ngày văn bản",
    "Loại văn bản",
    "Cơ quan ban hành",
    "Người ký",
    "Trích yếu nội dung",
    "Kính gửi",
    "Dự án",
    "Nhóm hồ sơ",
    "Tên file",
    "Thư mục",
    "Số trang",
    "Trạng thái rà soát",
    "Link File",
)

ExcelRowWriterFn = Callable[[Path, dict[str, Any]], bool]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_ignorable_watch_path(path: Path, excel_filename: str = "") -> bool:
    """Skip temporary download partials, Office lock files (~$), and target Excel catalogs."""
    name = path.name
    if not name or name.startswith("~$") or name.startswith("."):
        return True
    low = name.lower()
    if excel_filename and low == excel_filename.lower():
        return True
    return low.endswith(_IGNORED_SUFFIXES)


def extract_docx_text_and_pages(file_path: Path) -> tuple[str, int]:
    """Read paragraphs and table cells from a Word `.docx` file without modifying it."""
    import docx  # lazy import after python-docx installation

    doc = docx.Document(str(file_path))
    lines: list[str] = []
    for para in doc.paragraphs:
        txt = (para.text or "").strip()
        if txt:
            lines.append(txt)
    for tbl in doc.tables[:4]:
        for row in tbl.rows[:20]:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells if c.text and c.text.strip()]
            if cells:
                # Deduplicate merged Word cells on the same row
                deduped = list(dict.fromkeys(cells))
                lines.append(" | ".join(deduped))
    joined = "\n".join(lines)
    est_pages = max(1, (len(joined) // 2200) + 1) if joined else 1
    return joined, est_pages


@dataclass(slots=True)
class AppendOutcome:
    """Result of attempting to append a document row to a project's Excel catalog."""

    excel_path: Path
    appended: bool
    queued: bool
    error_message: str | None = None


@dataclass(slots=True)
class WatchedFileEventResult:
    """Summary emitted whenever Inbox or Project watcher finishes handling a file."""

    source_path: Path
    final_path: Path
    mode: str  # "inbox" | "project"
    moved_to_project: str | None
    renamed: bool
    doc_number: str | None
    issue_date: str | None
    doc_type: str | None
    issuer_name: str | None
    summary: str | None
    excel_appended: bool
    excel_queued: bool
    excel_path: Path | None = None
    document_id: int | None = None
    deferred_pending_ai: bool = False
    smart_filed_subfolder: str | None = None


class WatcherBatchSignal:
    """Pure-Python thread-safe signal-compatible dispatcher (`connect` / `disconnect` / `emit`)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[list[int]], None]] = []

    def connect(self, callback: Callable[[list[int]], None]) -> None:
        with self._lock:
            if callback not in self._callbacks:
                self._callbacks.append(callback)

    def disconnect(self, callback: Callable[[list[int]], None]) -> None:
        with self._lock:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

    def emit(self, new_doc_ids: list[int]) -> None:
        with self._lock:
            targets = list(self._callbacks)
        for cb in targets:
            cb(list(new_doc_ids))


def default_excel_row_writer(excel_path: Path, payload: dict[str, Any]) -> bool:
    """Append one metadata row to `excel_path` (creates workbook with header if missing).

    Returns True if a new row was written, False if `document_path` was already listed.
    Raises `PermissionError` / `OSError` when the `.xlsx` file is locked by Excel.
    """
    excel_path.parent.mkdir(parents=True, exist_ok=True)
    doc_path_str = str(payload.get("document_path") or "")

    import openpyxl
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    if excel_path.is_file():
        wb = openpyxl.load_workbook(excel_path)
        ws = wb.active
    else:
        wb = Workbook()
        ws = wb.active
        ws.title = "Danh mục tài liệu"
        ws.append(list(AUTO_EXCEL_HEADERS))
        header_fill = PatternFill(start_color="1B3A5C", end_color="1B3A5C", fill_type="solid")
        header_font = Font(bold=True, color="FFFFFF")
        for col_idx in range(1, len(AUTO_EXCEL_HEADERS) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")

    try:
        # Check existing rows to avoid duplicate entries for the same file
        max_row = ws.max_row or 1
        for r_idx in range(2, max_row + 1):
            f_name = str(ws.cell(row=r_idx, column=11).value or "")
            f_dir = str(ws.cell(row=r_idx, column=12).value or "")
            if f_name and f_dir and Path(f_dir) / f_name == Path(doc_path_str):
                wb.close()
                return False

        next_stt = max(1, max_row)
        row_values = [
            next_stt,
            payload.get("doc_number") or "",
            payload.get("issue_date") or "",
            payload.get("doc_type") or "",
            payload.get("issuer_name") or "",
            payload.get("signer_name") or "",
            payload.get("summary") or "",
            payload.get("recipients_to") or "",
            payload.get("project_name") or "",
            payload.get("document_group") or "",
            payload.get("file_name") or Path(doc_path_str).name,
            payload.get("folder_path") or str(Path(doc_path_str).parent),
            int(payload.get("page_count") or 1),
            payload.get("review_status_vi") or "",
            "Mở tài liệu",
        ]
        new_row_idx = append_safe_row(ws, row_values)
        link_cell = ws.cell(row=new_row_idx, column=15)
        if doc_path_str:
            link = resolve_excel_link(
                doc_path_str,
                label="Mở tài liệu",
                output_path=excel_path,
            )
            apply_excel_link(
                link_cell,
                link,
                link_font=Font(color="0563C1", underline="single"),
            )
        save_workbook_atomic(wb, excel_path)
        return True
    finally:
        wb.close()


class ExcelAutoAppendQueue:
    """Appends document rows to Excel immediately or queues into SQLite `pending_excel_exports` when locked."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        retry_delay_seconds: float = 10.0,
        writer: ExcelRowWriterFn | None = None,
    ) -> None:
        self.db = db
        self.retry_delay_seconds = max(1.0, float(retry_delay_seconds))
        self._writer = writer or default_excel_row_writer
        self._lock = threading.Lock()
        self._ensure_table()

    def _ensure_table(self) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_excel_exports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    excel_path TEXT NOT NULL,
                    document_path TEXT NOT NULL,
                    row_payload_json TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    next_retry_at REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                """
            )

    def pending_count(self) -> int:
        with self.db.read_connection() as conn:
            row = conn.execute("SELECT COUNT(*) FROM pending_excel_exports").fetchone()
            return int(row[0]) if row else 0

    def append_or_queue(
        self,
        excel_path: Path,
        payload: dict[str, Any],
        *,
        now: float | None = None,
    ) -> AppendOutcome:
        current_ts = time.time() if now is None else float(now)
        resolved_excel = Path(excel_path)
        doc_path = str(payload.get("document_path") or "")

        with self._lock:
            try:
                self._writer(resolved_excel, payload)
                return AppendOutcome(excel_path=resolved_excel, appended=True, queued=False)
            except (PermissionError, OSError) as exc:
                err_msg = str(exc)
                next_at = current_ts + self.retry_delay_seconds
                with self.db.transaction() as conn:
                    conn.execute(
                        """
                        INSERT INTO pending_excel_exports (
                            excel_path, document_path, row_payload_json,
                            attempts, last_error, next_retry_at, created_at
                        ) VALUES (?, ?, ?, 1, ?, ?, ?)
                        """,
                        (
                            str(resolved_excel),
                            doc_path,
                            json.dumps(payload, ensure_ascii=False),
                            err_msg,
                            next_at,
                            _utc_now_iso(),
                        ),
                    )
                logger.warning(
                    "File Excel đang mở/khóa (%s) -> đã đưa vào hàng đợi pending_excel_exports (thử lại sau %.0fs).",
                    resolved_excel.name,
                    self.retry_delay_seconds,
                )
                return AppendOutcome(
                    excel_path=resolved_excel,
                    appended=False,
                    queued=True,
                    error_message=err_msg,
                )

    def flush_due(self, *, now: float | None = None) -> int:
        """Retry queued Excel rows whose `next_retry_at <= now`. Returns number of flushed rows."""
        current_ts = time.time() if now is None else float(now)
        with self._lock:
            with self.db.read_connection() as conn:
                rows = conn.execute(
                    """
                    SELECT id, excel_path, row_payload_json, attempts
                    FROM pending_excel_exports
                    WHERE next_retry_at <= ?
                    ORDER BY id ASC
                    """,
                    (current_ts,),
                ).fetchall()

            flushed = 0
            for r in rows:
                row_id = int(r["id"])
                target_xlsx = Path(str(r["excel_path"]))
                payload = json.loads(str(r["row_payload_json"]))
                attempts = int(r["attempts"] or 0)
                try:
                    self._writer(target_xlsx, payload)
                    with self.db.transaction() as conn:
                        conn.execute("DELETE FROM pending_excel_exports WHERE id = ?", (row_id,))
                    flushed += 1
                    logger.info("Đã ghi bù thành công dòng chờ #%d vào %s.", row_id, target_xlsx.name)
                except (PermissionError, OSError) as exc:
                    with self.db.transaction() as conn:
                        conn.execute(
                            """
                            UPDATE pending_excel_exports
                            SET attempts = ?, last_error = ?, next_retry_at = ?
                            WHERE id = ?
                            """,
                            (
                                attempts + 1,
                                str(exc),
                                current_ts + self.retry_delay_seconds,
                                row_id,
                            ),
                        )
            return flushed


class _WatchdogBridgeHandler(FileSystemEventHandler):
    """Bridges watchdog filesystem events into FolderWatcherService's worker queue."""

    def __init__(self, enqueue_fn: Callable[[Path, str, Path | None], None], mode: str, root_dir: Path) -> None:
        super().__init__()
        self._enqueue = enqueue_fn
        self._mode = mode
        self._root_dir = root_dir

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._enqueue(Path(os.fsdecode(event.src_path)), self._mode, self._root_dir)

    def on_moved(self, event: FileMovedEvent) -> None:
        if not event.is_directory:
            self._enqueue(Path(os.fsdecode(event.dest_path)), self._mode, self._root_dir)


class PollingFallbackTimer:
    """Periodic low-overhead fallback scanner (default 180s) for Google Drive Stream and `subst` virtual drives."""

    def __init__(
        self,
        poll_callback: Callable[[], int],
        *,
        interval_seconds: float = DEFAULT_POLLING_FALLBACK_SECONDS,
    ) -> None:
        self._poll_callback = poll_callback
        self.interval_seconds = max(0.05, float(interval_seconds or DEFAULT_POLLING_FALLBACK_SECONDS))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="PollingFallbackTimer",
            daemon=True,
        )
        self._thread.start()

    def _run_loop(self) -> None:
        while not self._stop_event.wait(self.interval_seconds):
            try:
                self._poll_callback()
            except Exception as exc:
                logger.debug("PollingFallbackTimer gặp lỗi tạm thời: %s", exc)

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None


class FolderWatcherService:
    """Monitors Inbox (`Downloads`) and Project folders with `watchdog` OS events + configurable 180s fallback poll."""

    def __init__(
        self,
        db: DatabaseManager,
        config: AppConfig,
        *,
        excel_writer: ExcelRowWriterFn | None = None,
        notification_service: NotificationService | None = None,
        network_watcher: Any | None = None,
        ai_client_factory: Callable[[AiConfig], GeminiVisionClient] | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.doc_repo = DocumentRepository(db)
        self.project_repo = ProjectRepository(db)
        self.project_organizer = ProjectOrganizerService(db)
        self.network_watcher = network_watcher
        self._ai_client_factory = ai_client_factory
        self.excel_queue = ExcelAutoAppendQueue(
            db,
            retry_delay_seconds=config.automation.pending_retry_seconds,
            writer=excel_writer,
        )
        self.notification_service = (
            notification_service
            if notification_service is not None
            else get_default_notification_service()
        )
        self._pipeline = AdminDocumentExtractionPipeline()
        self.watcher_batch_completed = WatcherBatchSignal()
        self.last_batch_summary: CompletionAlertPayload | None = None
        self._listeners: list[Callable[[WatchedFileEventResult], None]] = []
        self._batch_listeners: list[Callable[[list[int]], None]] = []
        self._tls = threading.local()
        self._suppressed: dict[str, float] = {}
        self._suppressed_lock = threading.Lock()
        self._known_files: dict[str, tuple[int, int]] = {}
        self._known_lock = threading.Lock()
        self._watch_targets: list[tuple[Path, str, bool]] = []
        self._event_queue: queue.Queue[tuple[Path, str, Path | None] | None] = queue.Queue()
        self._stop_event = threading.Event()
        self._observer: Observer | None = None
        self.polling_timer: PollingFallbackTimer | None = None
        self._worker_thread: threading.Thread | None = None
        self._retry_thread: threading.Thread | None = None

    def add_listener(self, callback: Callable[[WatchedFileEventResult], None]) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def add_batch_listener(self, callback: Callable[[list[int]], None]) -> None:
        if callback not in self._batch_listeners:
            self._batch_listeners.append(callback)

    def _emit_batch_completed(
        self,
        new_doc_ids: list[int],
        *,
        duration_ms: int = 0,
        excel_path: Path | None = None,
    ) -> None:
        unique_ids = [int(d) for d in dict.fromkeys(new_doc_ids) if d is not None]
        if not unique_ids:
            return
        needs_rev = 0
        rename_rec_cnt = 0
        for did in unique_ids:
            doc = self.doc_repo.get_by_id(did)
            if doc is None:
                continue
            if doc.review_status in (ReviewStatus.NEEDS_REVIEW, ReviewStatus.REVIEW_REQUIRED):
                needs_rev += 1
            if (
                self.config.watcher.suggest_rename_on_new
                and not self.config.auto_rename.allows_auto()
                and doc.review_status != ReviewStatus.SKIPPED_NON_TEXT
                and not is_standardized_filename(doc.file_name)
                and bool((doc.issue_date or "").strip())
                and (bool((doc.doc_number or "").strip()) or bool((doc.summary or "").strip()))
            ):
                rename_rec_cnt += 1

        summary = CompletionAlertPayload(
            source="watcher",
            title="Đã tự động cập nhật văn bản mới",
            succeeded_count=len(unique_ids),
            needs_review_count=needs_rev,
            failed_count=0,
            duration_ms=max(0, int(duration_ms)),
            excel_path=excel_path,
            document_ids=list(unique_ids),
            rename_recommendations_count=rename_rec_cnt,
        )
        self.last_batch_summary = summary
        project_alerts: list[ProjectNotificationItem] = []
        try:
            project_alerts = build_project_notifications(
                self.db, unique_ids, rename_config=self.config.auto_rename
            )
        except Exception as exc:
            logger.debug("Lỗi nhóm thông báo theo dự án: %s", exc)
        if project_alerts:
            try:
                self.notification_service.notify_project_alerts(project_alerts, db=self.db)
            except Exception as exc:
                logger.debug("Lỗi phát thông báo theo dự án: %s", exc)
        try:
            self.watcher_batch_completed.emit(list(unique_ids))
        except Exception as exc:
            logger.debug("Lỗi phát tín hiệu watcher_batch_completed: %s", exc)
        for cb in list(self._batch_listeners):
            try:
                cb(list(unique_ids))
            except Exception as exc:
                logger.debug("Batch listener gặp lỗi: %s", exc)
        try:
            self.notification_service.notify_completion(summary)
        except Exception as exc:
            logger.debug("Lỗi phát thông báo hoàn tất watcher: %s", exc)

    def _notify_listeners(
        self,
        event_result: WatchedFileEventResult,
        *,
        duration_ms: int = 0,
    ) -> None:
        for cb in list(self._listeners):
            try:
                cb(event_result)
            except Exception as exc:
                logger.debug("Listener thông báo gặp lỗi: %s", exc)
        if not getattr(self._tls, "in_batch", False) and event_result.document_id is not None:
            self._emit_batch_completed(
                [event_result.document_id],
                duration_ms=duration_ms,
                excel_path=event_result.excel_path,
            )

    @staticmethod
    def _norm_watch_key(path: Path) -> str:
        # Preserve virtual/subst drive prefix if used consistently, while normalizing case & separators
        subst_resolved = resolve_subst_target(path)
        target = subst_resolved if subst_resolved is not None else path
        return os.path.normcase(os.path.abspath(str(target)))

    def _remember_known_file(self, path: Path) -> None:
        try:
            st = path.stat()
        except OSError:
            return
        key = self._norm_watch_key(path)
        with self._known_lock:
            self._known_files[key] = (int(st.st_size), int(st.st_mtime_ns))

    def _suppress_path(self, path: Path, ttl_seconds: float = 8.0) -> None:
        key = self._norm_watch_key(path)
        with self._suppressed_lock:
            self._suppressed[key] = time.monotonic() + ttl_seconds
        self._remember_known_file(path)

    def _is_suppressed(self, path: Path) -> bool:
        key = self._norm_watch_key(path)
        now = time.monotonic()
        with self._suppressed_lock:
            exp = self._suppressed.get(key)
            if exp is None:
                return False
            if exp < now:
                self._suppressed.pop(key, None)
                return False
            return True

    def _is_supported_file(self, path: Path) -> bool:
        if is_ignorable_watch_path(path, self.config.automation.excel_filename):
            return False
        allowed = {e.lower() for e in (self.config.automation.watched_extensions or [".pdf", ".docx"])}
        return path.suffix.lower() in allowed

    def _wait_until_file_stable(self, path: Path) -> bool:
        wait_s = max(0.0, float(self.config.automation.stable_wait_seconds))
        deadline = time.monotonic() + max(1.0, wait_s * 3.0)
        prev_size = -1
        while time.monotonic() <= deadline:
            if not path.is_file():
                return False
            try:
                cur_size = path.stat().st_size
                with path.open("rb") as fh:
                    fh.read(1)
                if cur_size > 0 and (wait_s == 0.0 or cur_size == prev_size):
                    return True
                prev_size = cur_size
            except OSError:
                pass
            if wait_s <= 0.0:
                break
            time.sleep(min(0.25, wait_s))
        return path.is_file()

    def _extract_metadata_for_path(self, file_path: Path) -> tuple[ExtractionResult, str, int]:
        """Extract metadata + full text + page_count for `.pdf` or `.docx`."""
        projects = [
            p for p in self.project_repo.list_projects() if getattr(p, "is_active", True)
        ]
        aliases_map = {
            p.id: self.project_repo.list_aliases(p.id)
            for p in projects
            if p.id is not None
        }
        ext = file_path.suffix.lower()
        if ext == ".docx":
            raw_text, page_count = extract_docx_text_and_pages(file_path)
            p1 = PageContent(page_number=1, raw_text=raw_text, text_source=TextSource.PDF_TEXT)
            res = self._pipeline.extract(
                [p1],
                file_path,
                projects=projects,
                aliases_by_project=aliases_map,
            )
            return res, raw_text, page_count

        # PDF path: index ONLY this file into its existing owning WatchedFolder (never creating bogus subfolder rows)
        scan_svc = ScanService(self.db)
        doc = scan_svc.index_single_file(file_path) or self.doc_repo.get_by_path(
            str(file_path.resolve())
        ) or self.doc_repo.get_by_path(str(file_path))
        if doc is None or doc.id is None:
            p1 = PageContent(page_number=1, raw_text="", text_source=TextSource.UNKNOWN)
            res = self._pipeline.extract([p1], file_path, projects=projects, aliases_by_project=aliases_map)
            return res, "", 1

        ext_svc = ExtractionService(self.db)
        active_ai = (
            self.config.ai
            if self.config.ai.has_any_active_provider()
            else None
        )
        ai_client = None
        if active_ai is not None:
            ai_client = (
                self._ai_client_factory(active_ai)
                if self._ai_client_factory is not None
                else MultiProviderAiClient(active_ai)
            )
        res, _ = ext_svc.extract_document_with_main_doc_ocr(
            doc.id,
            ocr_config=self.config.ocr,
            ai_config=active_ai,
            ai_client=ai_client,
            auto_link_references=bool(
                getattr(self.config, "auto_link_references_on_scan", False)
            ),
        )
        pages = self.doc_repo.get_pages(doc.id)
        full_txt = "\n".join(p.raw_text or "" for p in pages)
        return res, full_txt, max(1, int(doc.page_count or 1))

    def match_project_destination(
        self,
        file_path: Path,
        result: ExtractionResult,
        full_text: str,
    ) -> tuple[str | None, Path | None]:
        """Match Inbox document against `config.automation.project_rules` and watched project folders."""
        haystack = to_matching_upper(
            " ".join(
                part
                for part in (
                    file_path.stem,
                    result.summary or "",
                    result.issuer_name or "",
                    result.doc_number or "",
                    result.project_name or "",
                    full_text[:4000],
                )
                if part
            )
        )

        # 1. Explicit project_rules in config.json
        for rule in self.config.automation.project_rules:
            target_raw = str(rule.get("target_dir") or "").strip()
            if not target_raw:
                continue
            proj_label = str(rule.get("project_name") or Path(target_raw).name).strip()
            kws = rule.get("keywords") or []
            if isinstance(kws, str):
                kws = [k.strip() for k in kws.split(",") if k.strip()]
            for kw in kws:
                kw_up = to_matching_upper(str(kw))
                if kw_up and kw_up in haystack:
                    return proj_label, Path(target_raw)

        # 2. Match against configured project_dirs folder names or DB project_name
        for pdir_str in self.config.automation.project_dirs:
            pdir = Path(pdir_str)
            pdir_up = to_matching_upper(pdir.name)
            if pdir_up and len(pdir_up) >= 4 and pdir_up in haystack:
                return pdir.name, pdir
            if result.project_name and to_matching_upper(result.project_name) in pdir_up:
                return result.project_name, pdir

        return None, None

    def _build_excel_payload(
        self,
        final_path: Path,
        result: ExtractionResult,
        *,
        project_name: str | None,
        page_count: int,
    ) -> dict[str, Any]:
        status_key = result.review_status.value if isinstance(result.review_status, ReviewStatus) else str(result.review_status)
        return {
            "document_path": str(final_path.resolve()),
            "doc_number": result.doc_number or "",
            "issue_date": result.issue_date or "",
            "doc_type": result.doc_type or "",
            "issuer_name": result.issuer_name or "",
            "signer_name": result.signer_name or "",
            "summary": result.summary or "",
            "recipients_to": result.recipients_to or "",
            "project_name": project_name or result.project_name or "",
            "document_group": result.document_group or "",
            "file_name": final_path.name,
            "folder_path": str(final_path.parent.resolve()),
            "page_count": page_count,
            "review_status_vi": REVIEW_STATUS_EXPORT_VI.get(status_key, status_key),
        }

    def _record_watcher_rename_audit(
        self, doc_id: int | None, old_name: str, new_name: str
    ) -> None:
        """Audit background (AUTO / watcher) renames so they appear in history and can be undone."""
        if doc_id is None or not old_name or old_name == new_name:
            return
        try:
            from pdf_doc_manager.domain.enums import AuditActionType
            from pdf_doc_manager.domain.models import AuditLogEntry
            from pdf_doc_manager.infrastructure.db.repositories import AuditRepository

            AuditRepository(self.db).record(
                AuditLogEntry(
                    document_id=int(doc_id),
                    field_name="file_name",
                    action_type=AuditActionType.EDIT,
                    old_value=old_name,
                    new_value=new_name,
                    changed_by="SYSTEM",
                    reason="Tự động đổi tên khi giám sát thư mục (chế độ AUTO)",
                )
            )
        except Exception as exc:
            logger.debug("Không ghi được nhật ký đổi tên tự động cho #%s: %s", doc_id, exc)

    def _resolve_indexed_doc_id(self, final_path: Path) -> int | None:
        """Return persisted SQLite document_id for `final_path` (running fast SHA-256 donor sync if moved)."""
        if final_path.suffix.lower() != ".pdf":
            return None
        doc = self.doc_repo.get_by_path(str(final_path.resolve())) or self.doc_repo.get_by_path(
            str(final_path)
        )
        if doc is None or doc.id is None:
            return None
        if doc.content_extracted_at is None:
            try:
                ExtractionService(self.db).extract_document(doc.id)
            except Exception as exc:
                logger.debug("Đồng bộ metadata sau di chuyển cho #%d: %s", doc.id, exc)
        return doc.id

    def process_inbox_file(self, file_path: Path) -> WatchedFileEventResult | None:
        """Process a newly arrived file in the Inbox (`Downloads`): classify, optional rename, move & log."""
        src = Path(file_path)
        if not src.is_file() or not self._is_supported_file(src) or self._is_suppressed(src):
            return None

        t_start = time.perf_counter()
        res, full_txt, page_count = self._extract_metadata_for_path(src)

        # Check if document was deferred to Offline AI Queue (PENDING_AI)
        indexed_doc = (
            self.doc_repo.get_by_path(str(src.resolve()))
            or self.doc_repo.get_by_path(str(src))
            if src.suffix.lower() == ".pdf"
            else None
        )
        if indexed_doc is not None and indexed_doc.ai_status == AI_STATUS_PENDING:
            self._remember_known_file(src)
            if self.network_watcher is not None:
                try:
                    self.network_watcher.notify_queue_updated(
                        is_offline=True,
                        detail=f"Đang chờ AI xử lý cho {src.name}",
                    )
                except Exception:
                    pass
            evt = WatchedFileEventResult(
                source_path=src,
                final_path=src,
                mode="inbox",
                moved_to_project=None,
                renamed=False,
                doc_number=None,
                issue_date=None,
                doc_type=None,
                issuer_name=None,
                summary=None,
                excel_appended=False,
                excel_queued=False,
                excel_path=None,
                document_id=indexed_doc.id,
                deferred_pending_ai=True,
            )
            self._notify_listeners(evt, duration_ms=int((time.perf_counter() - t_start) * 1000))
            return evt

        # Smart Project Auto-Filing (v1.3.0) when enabled
        orig_name = src.name
        if (
            indexed_doc is not None
            and indexed_doc.id is not None
            and self.config.smart_filing.auto_filing_enabled
        ):
            sf_outcome = self.project_organizer.auto_file_document(
                indexed_doc.id,
                auto_rename=True,
                rename_config=self.config.auto_rename,
                confidence_threshold=self.config.smart_filing.confidence_threshold,
                route_low_confidence_to_inbox=self.config.smart_filing.route_low_confidence_to_inbox,
                suppress_cb=self._suppress_path,
            )
            if sf_outcome.status == "FILED" and sf_outcome.dest_path is not None:
                final_path = sf_outcome.dest_path
                evt = WatchedFileEventResult(
                    source_path=src,
                    final_path=final_path,
                    mode="inbox",
                    moved_to_project=sf_outcome.project_name,
                    renamed=(final_path.name != orig_name),
                    doc_number=res.doc_number,
                    issue_date=res.issue_date,
                    doc_type=res.doc_type,
                    issuer_name=res.issuer_name,
                    summary=res.summary,
                    excel_appended=False,
                    excel_queued=False,
                    excel_path=None,
                    document_id=indexed_doc.id,
                    smart_filed_subfolder=sf_outcome.subfolder_name,
                )
                self._notify_listeners(evt, duration_ms=int((time.perf_counter() - t_start) * 1000))
                return evt

        proj_name, target_dir = self.match_project_destination(src, res, full_txt)

        self._suppress_path(src)
        final_path = rename_or_move_document(
            src,
            res,
            rename_config=self.config.auto_rename,
            target_dir=target_dir,
        )
        self._suppress_path(final_path)
        was_renamed = final_path.name != orig_name

        # Re-index final destination if PDF moved/renamed so SQLite reflects accurate path (without creating bogus folders)
        if final_path != src and final_path.suffix.lower() == ".pdf":
            ScanService(self.db).index_single_file(final_path)
        doc_id = self._resolve_indexed_doc_id(final_path)
        if was_renamed:
            self._record_watcher_rename_audit(doc_id, orig_name, final_path.name)

        excel_appended = False
        excel_queued = False
        excel_path: Path | None = None
        if target_dir is not None:
            excel_path = Path(target_dir) / self.config.automation.excel_filename
            payload = self._build_excel_payload(
                final_path, res, project_name=proj_name, page_count=page_count
            )
            outcome = self.excel_queue.append_or_queue(excel_path, payload)
            excel_appended = outcome.appended
            excel_queued = outcome.queued

        evt = WatchedFileEventResult(
            source_path=src,
            final_path=final_path,
            mode="inbox",
            moved_to_project=proj_name if target_dir is not None else None,
            renamed=was_renamed,
            doc_number=res.doc_number,
            issue_date=res.issue_date,
            doc_type=res.doc_type,
            issuer_name=res.issuer_name,
            summary=res.summary,
            excel_appended=excel_appended,
            excel_queued=excel_queued,
            excel_path=excel_path,
            document_id=doc_id,
        )
        self._notify_listeners(evt, duration_ms=int((time.perf_counter() - t_start) * 1000))
        return evt

    def process_project_file(
        self,
        file_path: Path,
        project_root: Path | None = None,
    ) -> WatchedFileEventResult | None:
        """Process a file added directly inside a watched Project folder and append to its Excel catalog."""
        src = Path(file_path)
        if not src.is_file() or not self._is_supported_file(src) or self._is_suppressed(src):
            return None

        root = Path(project_root) if project_root is not None else src.parent
        t_start = time.perf_counter()
        res, _, page_count = self._extract_metadata_for_path(src)

        indexed_doc = (
            self.doc_repo.get_by_path(str(src.resolve()))
            or self.doc_repo.get_by_path(str(src))
            if src.suffix.lower() == ".pdf"
            else None
        )
        if indexed_doc is not None and indexed_doc.ai_status == AI_STATUS_PENDING:
            self._remember_known_file(src)
            if self.network_watcher is not None:
                try:
                    self.network_watcher.notify_queue_updated(
                        is_offline=True,
                        detail=f"Đang chờ AI xử lý cho {src.name}",
                    )
                except Exception:
                    pass
            evt = WatchedFileEventResult(
                source_path=src,
                final_path=src,
                mode="project",
                moved_to_project=root.name,
                renamed=False,
                doc_number=None,
                issue_date=None,
                doc_type=None,
                issuer_name=None,
                summary=None,
                excel_appended=False,
                excel_queued=False,
                excel_path=None,
                document_id=indexed_doc.id,
                deferred_pending_ai=True,
            )
            self._notify_listeners(evt, duration_ms=int((time.perf_counter() - t_start) * 1000))
            return evt

        orig_name = src.name
        final_path = src
        smart_filed_sub: str | None = None
        if (
            indexed_doc is not None
            and indexed_doc.id is not None
            and self.config.smart_filing.auto_filing_enabled
        ):
            sf_outcome = self.project_organizer.auto_file_document(
                indexed_doc.id,
                auto_rename=True,
                rename_config=self.config.auto_rename,
                confidence_threshold=self.config.smart_filing.confidence_threshold,
                route_low_confidence_to_inbox=self.config.smart_filing.route_low_confidence_to_inbox,
                suppress_cb=self._suppress_path,
            )
            if sf_outcome.status == "FILED" and sf_outcome.dest_path is not None:
                final_path = sf_outcome.dest_path
                smart_filed_sub = sf_outcome.subfolder_name
        elif self.config.auto_rename.allows_auto():
            self._suppress_path(src)
            final_path = rename_or_move_document(
                src,
                res,
                rename_config=self.config.auto_rename,
                target_dir=src.parent,
            )
            self._suppress_path(final_path)
            if final_path != src and final_path.suffix.lower() == ".pdf":
                ScanService(self.db).index_single_file(final_path)
            if final_path.name != orig_name:
                self._record_watcher_rename_audit(
                    self._resolve_indexed_doc_id(final_path), orig_name, final_path.name
                )
        else:
            self._remember_known_file(src)
        doc_id = self._resolve_indexed_doc_id(final_path)

        excel_path = root / self.config.automation.excel_filename
        payload = self._build_excel_payload(
            final_path,
            res,
            project_name=res.project_name or root.name,
            page_count=page_count,
        )
        outcome = self.excel_queue.append_or_queue(excel_path, payload)
        evt = WatchedFileEventResult(
            source_path=src,
            final_path=final_path,
            mode="project",
            moved_to_project=root.name,
            renamed=(final_path.name != orig_name),
            doc_number=res.doc_number,
            issue_date=res.issue_date,
            doc_type=res.doc_type,
            issuer_name=res.issuer_name,
            summary=res.summary,
            excel_appended=outcome.appended,
            excel_queued=outcome.queued,
            excel_path=excel_path,
            document_id=doc_id,
            smart_filed_subfolder=smart_filed_sub,
        )
        self._notify_listeners(evt, duration_ms=int((time.perf_counter() - t_start) * 1000))
        return evt

    def flush_pending_excel_exports(self, *, now: float | None = None) -> int:
        return self.excel_queue.flush_due(now=now)

    def _enqueue_fs_event(self, path: Path, mode: str, root_dir: Path | None) -> None:
        if not self._is_supported_file(path) or self._is_suppressed(path):
            return
        self._remember_known_file(path)
        self._event_queue.put((path, mode, root_dir))

    def _iter_watched_files(self, folder: Path, *, recursive: bool) -> list[Path]:
        found: list[Path] = []
        if not folder.exists():
            return found
        try:
            if not recursive:
                with os.scandir(str(folder)) as it:
                    for entry in it:
                        try:
                            if entry.is_file(follow_symlinks=False):
                                p = Path(entry.path)
                                if self._is_supported_file(p):
                                    found.append(p)
                        except OSError:
                            continue
            else:
                for dirpath, dirnames, filenames in os.walk(str(folder)):
                    dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                    for fname in filenames:
                        p = Path(dirpath) / fname
                        if self._is_supported_file(p):
                            found.append(p)
        except OSError as exc:
            logger.debug("Không thể duyệt thư mục giám sát %s: %s", folder, exc)
        return found

    def _capture_polling_baseline(self, targets: list[tuple[Path, str, bool]]) -> None:
        baseline: dict[str, tuple[int, int]] = {}
        for folder, _mode, recursive in targets:
            for fpath in self._iter_watched_files(folder, recursive=recursive):
                try:
                    st = os.stat(to_windows_long_path(fpath))
                    baseline[self._norm_watch_key(fpath)] = (int(st.st_size), int(st.st_mtime_ns))
                except OSError:
                    continue
        with self._known_lock:
            self._known_files = baseline

    def poll_once(self) -> int:
        """Scan configured Inbox & Project folders (Google Drive Stream / subst safe) and enqueue missed files."""
        enqueued = 0
        skip_online = bool(self.config.watcher.skip_online_only_files)
        for folder, mode, recursive in list(self._watch_targets):
            for fpath in self._iter_watched_files(folder, recursive=recursive):
                if self._is_suppressed(fpath):
                    continue
                try:
                    if skip_online and is_cloud_online_only(fpath):
                        continue
                    st = os.stat(to_windows_long_path(fpath))
                except OSError:
                    continue
                if st.st_size <= 0:
                    continue
                fp_tuple = (int(st.st_size), int(st.st_mtime_ns))
                key = self._norm_watch_key(fpath)
                with self._known_lock:
                    prev = self._known_files.get(key)
                    if prev == fp_tuple:
                        continue
                    self._known_files[key] = fp_tuple
                self._event_queue.put((fpath, mode, folder))
                enqueued += 1
        return enqueued

    def _process_queued_item(
        self,
        item: tuple[Path, str, Path | None],
    ) -> WatchedFileEventResult | None:
        path, mode, root_dir = item
        try:
            if not self._wait_until_file_stable(path):
                return None
            if mode == "inbox":
                return self.process_inbox_file(path)
            return self.process_project_file(path, root_dir)
        except Exception as exc:
            logger.warning("Lỗi xử lý tự động tệp %s: %s", path, exc)
            return None

    def drain_pending_events(self) -> list[int]:
        """Process all currently queued watcher events as a single batch and emit `watcher_batch_completed`."""
        batch_doc_ids: list[int] = []
        last_excel: Path | None = None
        t0 = time.perf_counter()
        self._tls.in_batch = True
        try:
            while not self._stop_event.is_set():
                try:
                    item = self._event_queue.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    self._event_queue.put(None)
                    break
                evt = self._process_queued_item(item)
                if evt is not None:
                    if evt.excel_path is not None:
                        last_excel = evt.excel_path
                    if evt.document_id is not None:
                        batch_doc_ids.append(evt.document_id)
        finally:
            self._tls.in_batch = False

        unique_ids = [int(d) for d in dict.fromkeys(batch_doc_ids) if d is not None]
        if unique_ids:
            self._emit_batch_completed(
                unique_ids,
                duration_ms=int((time.perf_counter() - t0) * 1000),
                excel_path=last_excel,
            )
        return unique_ids

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                first_item = self._event_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if first_item is None:
                break

            batch_doc_ids: list[int] = []
            last_excel: Path | None = None
            t0 = time.perf_counter()
            self._tls.in_batch = True
            stop_sentinel = False
            try:
                evt = self._process_queued_item(first_item)
                if evt is not None:
                    if evt.excel_path is not None:
                        last_excel = evt.excel_path
                    if evt.document_id is not None:
                        batch_doc_ids.append(evt.document_id)

                # Coalesce any burst of additional files queued while processing
                while not self._stop_event.is_set():
                    try:
                        nxt = self._event_queue.get(timeout=0.15)
                    except queue.Empty:
                        break
                    if nxt is None:
                        stop_sentinel = True
                        break
                    evt_next = self._process_queued_item(nxt)
                    if evt_next is not None:
                        if evt_next.excel_path is not None:
                            last_excel = evt_next.excel_path
                        if evt_next.document_id is not None:
                            batch_doc_ids.append(evt_next.document_id)
            finally:
                self._tls.in_batch = False

            if batch_doc_ids:
                self._emit_batch_completed(
                    batch_doc_ids,
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    excel_path=last_excel,
                )
            if stop_sentinel:
                break

    def _retry_loop(self) -> None:
        interval = max(1.0, float(self.config.automation.pending_retry_seconds))
        while not self._stop_event.wait(interval):
            try:
                self.flush_pending_excel_exports()
            except Exception as exc:
                logger.debug("Lỗi ghi bù hàng đợi Excel: %s", exc)

    def is_running(self) -> bool:
        obs_alive = self._observer is not None and self._observer.is_alive()
        poll_alive = self.polling_timer is not None and self.polling_timer.is_running()
        return obs_alive or poll_alive

    def _resolve_watch_targets(self) -> list[tuple[Path, str, bool]]:
        inbox = (self.config.automation.inbox_dir or "").strip()
        proj_dirs = [p.strip() for p in self.config.automation.project_dirs if p.strip()]
        # v1.4.9: also watch active "Thư mục quét" folders (Theo dõi: Đang bật)
        if bool(getattr(self.config.watcher, "watch_scan_folders", True)):
            try:
                from pdf_doc_manager.infrastructure.db.repositories import FolderRepository

                for fld in FolderRepository(self.db).list_active_folders():
                    if fld.watch_realtime and fld.path:
                        proj_dirs.append(fld.path)
            except Exception as exc:
                logger.debug("Không đọc được danh sách Thư mục quét để giám sát: %s", exc)

        def _key(p: Path) -> str:
            return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")

        targets: list[tuple[Path, str, bool]] = []
        project_keys: list[str] = []
        for pd in proj_dirs:
            pp = Path(pd)
            if not (pp.is_dir() or (resolve_subst_target(pp) or pp).is_dir()):
                continue
            k = _key(pp)
            # Skip duplicates and sub-folders already covered by a recursive parent watch
            if any(k == pk or k.startswith(pk + os.sep) for pk in project_keys):
                continue
            # A newly added parent supersedes previously added child folders
            kept = [
                (t, pk) for t, pk in zip(targets, project_keys) if not pk.startswith(k + os.sep)
            ]
            targets = [t for t, _ in kept]
            project_keys = [pk for _, pk in kept]
            targets.append((pp, "project", True))
            project_keys.append(k)
        if inbox:
            ip = Path(inbox)
            if ip.is_dir() or (resolve_subst_target(ip) or ip).is_dir():
                ik = _key(ip)
                # Inbox identical to / inside a project folder → handled once in project mode (no double processing)
                if not any(ik == pk or ik.startswith(pk + os.sep) for pk in project_keys):
                    targets.insert(0, (ip, "inbox", False))
        return targets

    def start(self) -> bool:
        """Start `watchdog` Observer + 30s `PollingFallbackTimer` for Inbox & Project directories."""
        if self.is_running():
            return True
        watch_targets = self._resolve_watch_targets()
        if not watch_targets:
            return False

        self._watch_targets = watch_targets
        self._capture_polling_baseline(watch_targets)
        self._stop_event.clear()

        # Drain any leftover sentinel from prior stop()
        while not self._event_queue.empty():
            try:
                self._event_queue.get_nowait()
            except queue.Empty:
                break

        obs = Observer()
        scheduled_count = 0
        for folder, mode, recursive in watch_targets:
            handler = _WatchdogBridgeHandler(self._enqueue_fs_event, mode, folder)
            watch_dir = folder
            if not watch_dir.is_dir():
                subst_dir = resolve_subst_target(folder)
                if subst_dir is not None and subst_dir.is_dir():
                    watch_dir = subst_dir
            try:
                obs.schedule(handler, str(watch_dir), recursive=recursive)
                scheduled_count += 1
            except Exception as exc:
                logger.warning(
                    "Watchdog không đăng ký trực tiếp được %s (%s) -> sử dụng PollingFallbackTimer.",
                    folder,
                    exc,
                )
        if scheduled_count > 0:
            try:
                obs.daemon = True
                obs.start()
                self._observer = obs
            except Exception as exc:
                logger.warning("Không khởi động được Watchdog Observer (%s) -> chạy bằng PollingFallbackTimer.", exc)
                self._observer = None

        poll_interval = max(0.05, float(self.config.automation.polling_interval_seconds))
        self.polling_timer = PollingFallbackTimer(
            self.poll_once,
            interval_seconds=poll_interval,
        )
        self.polling_timer.start()

        self._worker_thread = threading.Thread(
            target=self._worker_loop, name="FolderWatcherWorker", daemon=True
        )
        self._worker_thread.start()

        self._retry_thread = threading.Thread(
            target=self._retry_loop, name="PendingExcelRetryWorker", daemon=True
        )
        self._retry_thread.start()

        cloud_count = sum(1 for f, _, _ in watch_targets if is_network_or_cloud_stream_path(f))
        logger.info(
            "Đã bật giám sát tự động (watchdog + PollingFallbackTimer %.1fs) trên %d thư mục (%d ổ Drive/mạng/subst).",
            poll_interval,
            len(watch_targets),
            cloud_count,
        )
        return True

    def reload(self) -> bool:
        """Stop any active watcher and immediately restart with updated settings if `watch_enabled` is True."""
        self.stop()
        self.excel_queue.retry_delay_seconds = max(
            1.0, float(self.config.automation.pending_retry_seconds)
        )
        if self.config.automation.watch_enabled:
            return self.start()
        return False

    def stop(self, timeout: float = 3.0) -> None:
        """Stop `watchdog` Observer, `PollingFallbackTimer`, and background threads cleanly."""
        self._stop_event.set()
        if self.polling_timer is not None:
            self.polling_timer.stop(timeout=timeout)
            self.polling_timer = None
        self._event_queue.put(None)
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=timeout)
            except Exception:
                pass
            self._observer = None
        if self._worker_thread is not None:
            self._worker_thread.join(timeout=timeout)
            self._worker_thread = None
        if self._retry_thread is not None:
            self._retry_thread.join(timeout=timeout)
            self._retry_thread = None
        self._watch_targets = []
