"""Offline AI Deferred Queue manager and background Network Recovery Watcher (v1.3.0)."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.notification_service import (
    NotificationChannel,
    NotificationService,
    ProjectNotificationItem,
    build_project_notifications,
    get_default_notification_service,
)
from pdf_doc_manager.config import AiConfig, AppConfig
from pdf_doc_manager.constants import (
    AI_STATUS_COMPLETED,
    AI_STATUS_FAILED,
    AI_STATUS_PENDING,
    AI_STATUS_PROCESSING,
    DEFAULT_NETWORK_POLL_INTERVAL_SECONDS,
)
from pdf_doc_manager.core.project_organizer import ProjectOrganizerService
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    GeminiApiError,
    GeminiVisionClient,
    probe_gemini_tcp_connectivity,
)
from pdf_doc_manager.infrastructure.ai.multi_provider_client import MultiProviderAiClient
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.reference_linker import ReferenceLinker
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("app.network_watcher")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class AiPendingQueueItem:
    """Single document waiting in SQLite `ai_pending_queue` for Gemini AI processing."""

    id: int
    document_id: int
    folder_id: int | None
    file_path: str
    reason: str
    status: str
    attempts: int
    last_error: str | None
    defer_auto_rename: bool
    defer_auto_filing: bool
    priority: int
    enqueued_at: str
    updated_at: str
    processed_at: str | None = None


@dataclass(slots=True)
class NetworkHealthResult:
    """Result of probing internet reachability + Gemini API health."""

    online: bool
    gemini_ready: bool
    detail: str
    checked_at: str = field(default_factory=_utc_now_iso)


@dataclass(slots=True)
class NetworkQueueStatusSnapshot:
    """Live UI status snapshot for the Header/StatusBar pill."""

    is_offline: bool
    gemini_ready: bool
    pending_count: int
    is_draining: bool = False
    last_detail: str = ""

    def format_pill_text(self) -> str:
        if self.pending_count <= 0:
            return ""
        if self.is_draining:
            return f"Đang xử lý hàng đợi AI: {self.pending_count} văn bản..."
        if self.is_offline or not self.gemini_ready:
            return f"Mất mạng — Đang chờ AI: {self.pending_count} văn bản"
        return f"Chờ AI: {self.pending_count} văn bản"


@dataclass(slots=True)
class QueueDrainResult:
    """Summary returned when `ai_pending_queue` is drained automatically or manually."""

    processed_count: int = 0
    succeeded_ids: list[int] = field(default_factory=list)
    failed_ids: list[int] = field(default_factory=list)
    auto_filed_ids: list[int] = field(default_factory=list)
    remaining_count: int = 0
    project_notifications: list[ProjectNotificationItem] = field(default_factory=list)
    skipped_offline: bool = False
    message: str = ""


class AiPendingQueueManager:
    """SQLite persistence layer for `ai_pending_queue` and `documents.ai_status`."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_pending_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL UNIQUE REFERENCES documents(id) ON DELETE CASCADE,
                    folder_id INTEGER REFERENCES watched_folders(id) ON DELETE SET NULL,
                    file_path TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT 'OFFLINE',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    defer_auto_rename INTEGER NOT NULL DEFAULT 1,
                    defer_auto_filing INTEGER NOT NULL DEFAULT 1,
                    priority INTEGER NOT NULL DEFAULT 10,
                    enqueued_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                    processed_at TEXT
                )
                """
            )

    def enqueue_document(
        self,
        document_id: int,
        *,
        reason: str = "OFFLINE",
        last_error: str | None = None,
        defer_auto_rename: bool = True,
        defer_auto_filing: bool = True,
        priority: int = 10,
    ) -> int:
        """Insert or reset a document in `ai_pending_queue` and mark `documents.ai_status = 'PENDING_AI'`."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None or doc.id is None:
            raise KeyError(f"Không tìm thấy document #{document_id} để đưa vào hàng đợi AI.")
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_pending_queue (
                    document_id, folder_id, file_path, reason, status,
                    attempts, last_error, defer_auto_rename, defer_auto_filing,
                    priority, enqueued_at, updated_at, processed_at
                ) VALUES (?, ?, ?, ?, 'PENDING', 0, ?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT(document_id) DO UPDATE SET
                    folder_id = excluded.folder_id,
                    file_path = excluded.file_path,
                    reason = excluded.reason,
                    status = 'PENDING',
                    last_error = excluded.last_error,
                    defer_auto_rename = excluded.defer_auto_rename,
                    defer_auto_filing = excluded.defer_auto_filing,
                    priority = MIN(ai_pending_queue.priority, excluded.priority),
                    updated_at = excluded.updated_at,
                    processed_at = NULL
                """,
                (
                    int(doc.id),
                    doc.folder_id,
                    doc.file_path,
                    str(reason or "OFFLINE"),
                    last_error,
                    int(bool(defer_auto_rename)),
                    int(bool(defer_auto_filing)),
                    int(priority),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT id FROM ai_pending_queue WHERE document_id = ?",
                (int(doc.id),),
            ).fetchone()
            queue_id = int(row["id"]) if row else 0
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(documents)").fetchall()
            }
            if "ai_status" in cols:
                conn.execute(
                    "UPDATE documents SET ai_status = ?, updated_at = ? WHERE id = ?",
                    (AI_STATUS_PENDING, now, int(doc.id)),
                )
        return queue_id

    def enqueue_documents_for_ai_retry(
        self,
        document_ids: Sequence[int],
        *,
        defer_auto_rename: bool = False,
        defer_auto_filing: bool = False,
    ) -> int:
        """Push user-selected OCR-only / failed documents into `ai_pending_queue` for AI re-processing."""
        unique_ids = [int(d) for d in dict.fromkeys(document_ids) if d is not None]
        enqueued = 0
        for did in unique_ids:
            try:
                self.enqueue_document(
                    did,
                    reason="MANUAL_REQUEUE",
                    defer_auto_rename=defer_auto_rename,
                    defer_auto_filing=defer_auto_filing,
                    priority=5,
                )
                enqueued += 1
            except KeyError:
                continue
        return enqueued

    def pending_count(self) -> int:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM ai_pending_queue WHERE status IN ('PENDING', 'PROCESSING')"
            ).fetchone()
            return int(row[0]) if row else 0

    def list_pending(self, *, limit: int = 200) -> list[AiPendingQueueItem]:
        with self.db.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM ai_pending_queue
                WHERE status IN ('PENDING', 'PROCESSING')
                ORDER BY priority ASC, id ASC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [
            AiPendingQueueItem(
                id=int(r["id"]),
                document_id=int(r["document_id"]),
                folder_id=r["folder_id"],
                file_path=str(r["file_path"]),
                reason=str(r["reason"]),
                status=str(r["status"]),
                attempts=int(r["attempts"] or 0),
                last_error=r["last_error"],
                defer_auto_rename=bool(r["defer_auto_rename"]),
                defer_auto_filing=bool(r["defer_auto_filing"]),
                priority=int(r["priority"] or 10),
                enqueued_at=str(r["enqueued_at"]),
                updated_at=str(r["updated_at"]),
                processed_at=r["processed_at"],
            )
            for r in rows
        ]

    def mark_processing(self, queue_id: int, document_id: int) -> None:
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE ai_pending_queue
                SET status = 'PROCESSING', attempts = attempts + 1, updated_at = ?
                WHERE id = ?
                """,
                (now, int(queue_id)),
            )
            conn.execute(
                "UPDATE documents SET ai_status = ?, updated_at = ? WHERE id = ?",
                (AI_STATUS_PROCESSING, now, int(document_id)),
            )

    def mark_completed(self, queue_id: int, document_id: int) -> None:
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE ai_pending_queue
                SET status = 'COMPLETED', last_error = NULL, updated_at = ?, processed_at = ?
                WHERE id = ?
                """,
                (now, now, int(queue_id)),
            )
            conn.execute(
                "UPDATE documents SET ai_status = ?, updated_at = ? WHERE id = ?",
                (AI_STATUS_COMPLETED, now, int(document_id)),
            )

    def mark_failed(
        self,
        queue_id: int,
        document_id: int,
        error_message: str,
        *,
        keep_pending: bool = True,
    ) -> None:
        now = _utc_now_iso()
        q_status = "PENDING" if keep_pending else "FAILED"
        d_status = AI_STATUS_PENDING if keep_pending else AI_STATUS_FAILED
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE ai_pending_queue
                SET status = ?, last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (q_status, str(error_message)[:500], now, int(queue_id)),
            )
            conn.execute(
                "UPDATE documents SET ai_status = ?, updated_at = ? WHERE id = ?",
                (d_status, now, int(document_id)),
            )


def check_internet_and_gemini_health(
    ai_config: AiConfig,
    *,
    tcp_probe_fn: Callable[[str, int, float], bool] | None = None,
    gemini_probe_fn: Callable[[AiConfig], tuple[bool, str]] | None = None,
    timeout_seconds: float = 5.0,
) -> NetworkHealthResult:
    """Verify internet connectivity + Gemini API readiness."""
    probe_tcp = tcp_probe_fn or probe_gemini_tcp_connectivity
    online = bool(probe_tcp("generativelanguage.googleapis.com", 443, float(timeout_seconds)))
    if not online:
        return NetworkHealthResult(
            online=False,
            gemini_ready=False,
            detail="Không có kết nối Internet tới generativelanguage.googleapis.com:443.",
        )

    if not ai_config.has_any_active_provider():
        return NetworkHealthResult(
            online=True,
            gemini_ready=False,
            detail="Đã có mạng nhưng chưa cấu hình API Key / AI Provider nào.",
        )

    if gemini_probe_fn is not None:
        ok, msg = gemini_probe_fn(ai_config)
        return NetworkHealthResult(online=True, gemini_ready=bool(ok), detail=str(msg))

    try:
        client = MultiProviderAiClient(ai_config)
        st = client.test_connection(timeout_seconds=max(5, int(timeout_seconds)))
        return NetworkHealthResult(online=True, gemini_ready=bool(st.ok), detail=st.message)
    except Exception as exc:
        return NetworkHealthResult(
            online=True,
            gemini_ready=False,
            detail=f"AI Provider chưa sẵn sàng: {exc}",
        )


class NetworkRecoveryWatcher:
    """Polls Internet + Gemini API health every 30s when `ai_pending_queue` is non-empty and drains it upon recovery."""

    def __init__(
        self,
        db: DatabaseManager,
        config: AppConfig,
        *,
        poll_interval_seconds: float | None = None,
        tcp_probe_fn: Callable[[str, int, float], bool] | None = None,
        gemini_probe_fn: Callable[[AiConfig], tuple[bool, str]] | None = None,
        ai_client_factory: Callable[[AiConfig], GeminiVisionClient] | None = None,
        notification_service: NotificationService | None = None,
        suppress_cb: Callable[[Path], None] | None = None,
        enable_executive_summary: bool = True,
    ) -> None:
        self.db = db
        self.config = config
        self.queue_manager = AiPendingQueueManager(db)
        self.organizer = ProjectOrganizerService(db)
        self.notification_service = (
            notification_service
            if notification_service is not None
            else get_default_notification_service()
        )
        self.poll_interval_seconds = max(
            0.05,
            float(
                poll_interval_seconds
                if poll_interval_seconds is not None
                else getattr(
                    config.ai,
                    "network_poll_interval_seconds",
                    DEFAULT_NETWORK_POLL_INTERVAL_SECONDS,
                )
            ),
        )
        self._tcp_probe_fn = tcp_probe_fn
        self._gemini_probe_fn = gemini_probe_fn
        self._ai_client_factory = ai_client_factory
        self._suppress_cb = suppress_cb
        self._enable_executive_summary = bool(enable_executive_summary)

        self.status_changed: NotificationChannel[NetworkQueueStatusSnapshot] = NotificationChannel()
        self.queue_drained: NotificationChannel[QueueDrainResult] = NotificationChannel()

        self._stop_event = threading.Event()
        self._drain_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._is_offline: bool = False
        self._gemini_ready: bool = True
        self._is_draining: bool = False
        self._last_detail: str = ""

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def get_status_snapshot(self) -> NetworkQueueStatusSnapshot:
        return NetworkQueueStatusSnapshot(
            is_offline=self._is_offline,
            gemini_ready=self._gemini_ready,
            pending_count=self.queue_manager.pending_count(),
            is_draining=self._is_draining,
            last_detail=self._last_detail,
        )

    def notify_queue_updated(self, *, is_offline: bool | None = None, detail: str = "") -> NetworkQueueStatusSnapshot:
        if is_offline is not None:
            self._is_offline = bool(is_offline)
            if is_offline:
                self._gemini_ready = False
        if detail:
            self._last_detail = detail
        snap = self.get_status_snapshot()
        self.status_changed.emit(snap)
        return snap

    def start(self) -> None:
        if self.is_running():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="NetworkRecoveryWatcher",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _run_loop(self) -> None:
        while not self._stop_event.wait(self.poll_interval_seconds):
            try:
                self.poll_once()
            except Exception as exc:
                logger.debug("NetworkRecoveryWatcher gặp lỗi tạm thời: %s", exc)

    def poll_once(self) -> QueueDrainResult | None:
        """Check pending queue; only probe internet + Gemini health when `ai_pending_queue` is non-empty."""
        pending = self.queue_manager.pending_count()
        if pending <= 0:
            if self._is_offline:
                self._is_offline = False
                self._gemini_ready = True
                self.status_changed.emit(self.get_status_snapshot())
            return None

        health = check_internet_and_gemini_health(
            self.config.ai,
            tcp_probe_fn=self._tcp_probe_fn,
            gemini_probe_fn=self._gemini_probe_fn,
        )
        self._is_offline = not health.online
        self._gemini_ready = health.gemini_ready
        self._last_detail = health.detail
        self.status_changed.emit(self.get_status_snapshot())

        if health.online and health.gemini_ready:
            return self.drain_queue_now(skip_health_check=True)
        return QueueDrainResult(
            remaining_count=pending,
            skipped_offline=True,
            message=health.detail,
        )

    def drain_queue_now(
        self,
        *,
        skip_health_check: bool = False,
        force: bool = False,
    ) -> QueueDrainResult:
        """Process all pending items in `ai_pending_queue`, update SQLite/summary/links, run deferred filing & notify."""
        from pdf_doc_manager.application.extraction_service import ExtractionService
        from pdf_doc_manager.application.summary_service import ExecutiveSummaryService

        with self._drain_lock:
            items = self.queue_manager.list_pending()
            if not items:
                self._is_offline = False
                self._gemini_ready = True
                self.status_changed.emit(self.get_status_snapshot())
                return QueueDrainResult(
                    remaining_count=0,
                    message="Hàng đợi Chờ AI hiện đang trống.",
                )

            if not self.config.ai.has_any_active_provider() and self._ai_client_factory is None:
                self._gemini_ready = False
                self._last_detail = "Chưa cấu hình API Key / AI Provider nào."
                self.status_changed.emit(self.get_status_snapshot())
                return QueueDrainResult(
                    remaining_count=len(items),
                    skipped_offline=True,
                    message=self._last_detail,
                )

            if not skip_health_check and not force:
                health = check_internet_and_gemini_health(
                    self.config.ai,
                    tcp_probe_fn=self._tcp_probe_fn,
                    gemini_probe_fn=self._gemini_probe_fn,
                )
                self._is_offline = not health.online
                self._gemini_ready = health.gemini_ready
                self._last_detail = health.detail
                if not (health.online and health.gemini_ready):
                    self.status_changed.emit(self.get_status_snapshot())
                    return QueueDrainResult(
                        remaining_count=len(items),
                        skipped_offline=True,
                        message=health.detail,
                    )

            self._is_draining = True
            self._is_offline = False
            self._gemini_ready = True
            self.status_changed.emit(self.get_status_snapshot())

            ext_svc = ExtractionService(self.db)
            doc_svc = DocumentService(self.db)
            ref_linker = ReferenceLinker(self.db)
            ai_client = (
                self._ai_client_factory(self.config.ai)
                if self._ai_client_factory is not None
                else MultiProviderAiClient(self.config.ai)
            )
            summary_svc = ExecutiveSummaryService(self.db, ai_config=self.config.ai, ai_client=ai_client)

            succeeded_ids: list[int] = []
            failed_ids: list[int] = []
            auto_filed_ids: list[int] = []

            try:
                for item in items:
                    self.queue_manager.mark_processing(item.id, item.document_id)
                    try:
                        ext_svc.extract_document_with_ai(
                            item.document_id,
                            ai_config=self.config.ai,
                            ai_client=ai_client,
                            ocr_config=self.config.ocr,
                            auto_link_references=bool(
                                getattr(self.config, "auto_link_references_on_scan", False)
                            ),
                        )
                        if bool(getattr(self.config, "auto_link_references_on_scan", False)):
                            try:
                                ref_linker.index_document_references(item.document_id)
                            except Exception as exc:
                                logger.debug("Bỏ qua lỗi liên kết văn bản sau AI bù #%d: %s", item.document_id, exc)

                        if self._enable_executive_summary:
                            try:
                                doc_now = self.queue_manager.doc_repo.get_by_id(item.document_id)
                                if doc_now is not None and not (doc_now.executive_summary or "").strip():
                                    summary_svc.summarize_document(item.document_id)
                            except Exception as exc:
                                logger.debug("Bỏ qua lỗi tổng hợp ý chính sau AI bù #%d: %s", item.document_id, exc)

                        self.queue_manager.mark_completed(item.id, item.document_id)
                        succeeded_ids.append(item.document_id)

                        # Execute deferred Smart Project Auto-Filing / Auto-Rename now that AI metadata is ready
                        if item.defer_auto_filing and self.config.smart_filing.auto_filing_enabled:
                            filing_res = self.organizer.auto_file_document(
                                item.document_id,
                                auto_rename=True,
                                rename_config=self.config.auto_rename,
                                confidence_threshold=self.config.smart_filing.confidence_threshold,
                                route_low_confidence_to_inbox=self.config.smart_filing.route_low_confidence_to_inbox,
                                suppress_cb=self._suppress_cb,
                            )
                            if filing_res.status == "FILED":
                                auto_filed_ids.append(item.document_id)
                        elif item.defer_auto_rename and self.config.auto_rename.allows_auto():
                            doc_svc.apply_standardized_renames(
                                [item.document_id],
                                self.config.auto_rename,
                                suppress_cb=self._suppress_cb,
                            )
                    except GeminiApiError as exc:
                        self._is_offline = True
                        self._gemini_ready = False
                        self._last_detail = str(exc)
                        self.queue_manager.mark_failed(
                            item.id,
                            item.document_id,
                            str(exc),
                            keep_pending=True,
                        )
                        failed_ids.append(item.document_id)
                        # Stop remaining items if network/API went down again
                        break
                    except Exception as exc:
                        self.queue_manager.mark_failed(
                            item.id,
                            item.document_id,
                            str(exc),
                            keep_pending=False,
                        )
                        failed_ids.append(item.document_id)
            finally:
                self._is_draining = False

            remaining = self.queue_manager.pending_count()
            project_alerts: list[ProjectNotificationItem] = []
            if succeeded_ids:
                try:
                    project_alerts = build_project_notifications(self.db, succeeded_ids)
                except Exception as exc:
                    logger.debug("Lỗi nhóm thông báo dự án sau xả hàng đợi AI: %s", exc)
                if project_alerts:
                    try:
                        self.notification_service.notify_project_alerts(
                            project_alerts,
                            db=self.db,
                        )
                    except Exception as exc:
                        logger.debug("Lỗi phát thông báo dự án sau xả hàng đợi AI: %s", exc)

            result = QueueDrainResult(
                processed_count=len(succeeded_ids) + len(failed_ids),
                succeeded_ids=succeeded_ids,
                failed_ids=failed_ids,
                auto_filed_ids=auto_filed_ids,
                remaining_count=remaining,
                project_notifications=project_alerts,
                skipped_offline=False,
                message=(
                    f"Đã xử lý bù AI thành công {len(succeeded_ids)} văn bản"
                    + (f" (tự động xếp thư mục: {len(auto_filed_ids)})" if auto_filed_ids else "")
                    + (f", còn chờ: {remaining}" if remaining else "")
                ),
            )
            self._last_detail = result.message
            self.status_changed.emit(self.get_status_snapshot())
            if succeeded_ids or failed_ids:
                self.queue_drained.emit(result)
            return result
