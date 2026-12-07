"""Offline AI Deferred Queue manager and background Network Recovery Watcher (v1.3.0)."""

from __future__ import annotations

import enum
import random
import threading
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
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
    GeminiRateLimitError,
    GeminiUnavailableError,
    GeminiVisionClient,
    probe_gemini_tcp_connectivity,
)
from pdf_doc_manager.infrastructure.ai.multi_provider_client import MultiProviderAiClient
from pdf_doc_manager.infrastructure.ai.proxy_vision_client import (
    ProxyQuotaError,
    ProxyUnavailableError,
)
from pdf_doc_manager.infrastructure.ai.weighted_scheduler import (
    AllSlotsCoolingDown,
    PermanentAiError,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.reference_linker import ReferenceLinker
from pdf_doc_manager.infrastructure.security.secret_scrubber import scrub_secret_text
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("app.network_watcher")

MAX_QUEUE_ATTEMPTS = 8


class AiErrorClass(enum.Enum):
    """Queue retry classification preventing 30s RPD/400 infinite retry storms (A3)."""

    OFFLINE = "OFFLINE"
    QUOTA = "QUOTA"
    TRANSIENT = "TRANSIENT"
    PERMANENT = "PERMANENT"


def next_not_before_seconds(
    error_class: AiErrorClass,
    attempt: int,
    earliest_ready_in: float | None = None,
) -> float:
    """Compute cooldown delay in seconds before the next queued retry attempt."""
    if error_class is AiErrorClass.QUOTA:
        if earliest_ready_in is not None and earliest_ready_in > 0.0:
            return min(max(float(earliest_ready_in), 60.0), 6.0 * 3600.0)
        return min(300.0 * (2 ** min(4, max(0, attempt))), 6.0 * 3600.0)
    return min(60.0 * (2 ** min(6, max(0, attempt))), 3600.0) * random.uniform(0.85, 1.15)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utc_future_iso(delay_seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=max(1.0, float(delay_seconds)))).isoformat()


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
    reason_class: str = "OFFLINE"
    not_before_utc: str | None = None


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
                    processed_at TEXT,
                    reason_class TEXT NOT NULL DEFAULT 'OFFLINE',
                    not_before_utc TEXT
                )
                """
            )
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(ai_pending_queue)").fetchall()
            }
            if "reason_class" not in cols:
                conn.execute(
                    "ALTER TABLE ai_pending_queue ADD COLUMN reason_class TEXT NOT NULL DEFAULT 'OFFLINE'"
                )
            if "not_before_utc" not in cols:
                conn.execute(
                    "ALTER TABLE ai_pending_queue ADD COLUMN not_before_utc TEXT"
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
        reason_class: str = "OFFLINE",
        not_before_utc: str | None = None,
    ) -> int:
        """Insert or reset a document in `ai_pending_queue` and mark `documents.ai_status = 'PENDING_AI'`."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None or doc.id is None:
            raise KeyError(f"Không tìm thấy document #{document_id} để đưa vào hàng đợi AI.")
        now = _utc_now_iso()
        safe_err = scrub_secret_text(last_error)[:500] if last_error is not None else None
        norm_cls = str(reason_class or reason or "OFFLINE").strip().upper()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_pending_queue (
                    document_id, folder_id, file_path, reason, status,
                    attempts, last_error, defer_auto_rename, defer_auto_filing,
                    priority, enqueued_at, updated_at, processed_at,
                    reason_class, not_before_utc
                ) VALUES (?, ?, ?, ?, 'PENDING', 0, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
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
                    processed_at = NULL,
                    reason_class = excluded.reason_class,
                    not_before_utc = excluded.not_before_utc
                """,
                (
                    int(doc.id),
                    doc.folder_id,
                    doc.file_path,
                    str(reason or "OFFLINE"),
                    safe_err,
                    int(bool(defer_auto_rename)),
                    int(bool(defer_auto_filing)),
                    int(priority),
                    now,
                    now,
                    norm_cls,
                    not_before_utc,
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

    def list_pending(
        self,
        *,
        limit: int = 200,
        include_deferred: bool = False,
    ) -> list[AiPendingQueueItem]:
        now = _utc_now_iso()
        with self.db.read_connection() as conn:
            if include_deferred:
                rows = conn.execute(
                    """
                    SELECT * FROM ai_pending_queue
                    WHERE status IN ('PENDING', 'PROCESSING')
                    ORDER BY priority ASC, id ASC
                    LIMIT ?
                    """,
                    (max(1, int(limit)),),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM ai_pending_queue
                    WHERE status IN ('PENDING', 'PROCESSING')
                      AND (not_before_utc IS NULL OR not_before_utc <= ?)
                    ORDER BY priority ASC, id ASC
                    LIMIT ?
                    """,
                    (now, max(1, int(limit))),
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
                reason_class=str(r["reason_class"] if "reason_class" in r.keys() else "OFFLINE"),
                not_before_utc=(r["not_before_utc"] if "not_before_utc" in r.keys() else None),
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
                SET status = 'COMPLETED', last_error = NULL, not_before_utc = NULL, updated_at = ?, processed_at = ?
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
        error_class: AiErrorClass = AiErrorClass.TRANSIENT,
        earliest_ready_in: float | None = None,
    ) -> None:
        now = _utc_now_iso()
        safe_err = scrub_secret_text(str(error_message))[:500]
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT attempts FROM ai_pending_queue WHERE id = ?",
                (int(queue_id),),
            ).fetchone()
            attempts = int(row["attempts"] or 0) if row else 1
            should_keep = (
                bool(keep_pending)
                and error_class is not AiErrorClass.PERMANENT
                and attempts < MAX_QUEUE_ATTEMPTS
            )
            q_status = "PENDING" if should_keep else "FAILED"
            d_status = AI_STATUS_PENDING if should_keep else AI_STATUS_FAILED
            not_before = (
                _utc_future_iso(next_not_before_seconds(error_class, attempts, earliest_ready_in))
                if should_keep and error_class in (AiErrorClass.QUOTA, AiErrorClass.TRANSIENT)
                else None
            )
            conn.execute(
                """
                UPDATE ai_pending_queue
                SET status = ?, last_error = ?, reason_class = ?, not_before_utc = ?, updated_at = ?
                WHERE id = ?
                """,
                (q_status, safe_err, error_class.value, not_before, now, int(queue_id)),
            )
            conn.execute(
                "UPDATE documents SET ai_status = ?, updated_at = ? WHERE id = ?",
                (d_status, now, int(document_id)),
            )


def _resolve_probe_targets(ai_config: AiConfig) -> list[tuple[str, int]]:
    targets: list[tuple[str, int]] = []
    if ai_config.api_keys and not getattr(ai_config, "strict_local_only", False):
        targets.append(("generativelanguage.googleapis.com", 443))
    for ent in ai_config.get_provider_entries():
        if not ent.is_ready():
            continue
        parsed = urllib.parse.urlsplit(ent.base_url)
        if parsed.hostname:
            port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
            pair = (parsed.hostname, port)
            if pair not in targets:
                targets.append(pair)
    if hasattr(ai_config, "has_proxy_ready") and ai_config.has_proxy_ready():
        parsed = urllib.parse.urlsplit(ai_config.effective_proxy_url())
        if parsed.hostname:
            pair = (parsed.hostname, parsed.port or 443)
            if pair not in targets:
                targets.append(pair)
    return targets or [("generativelanguage.googleapis.com", 443)]


def check_internet_and_gemini_health(
    ai_config: AiConfig,
    *,
    tcp_probe_fn: Callable[[str, int, float], bool] | None = None,
    gemini_probe_fn: Callable[[AiConfig], tuple[bool, str]] | None = None,
    timeout_seconds: float = 5.0,
) -> NetworkHealthResult:
    """Verify TCP reachability & scheduler readiness without burning generative API quota (A3)."""
    if not ai_config.has_any_active_provider():
        return NetworkHealthResult(
            online=True,
            gemini_ready=False,
            detail="Chưa cấu hình API Key / AI Provider nào.",
        )

    probe_tcp = tcp_probe_fn or probe_gemini_tcp_connectivity
    probe_targets = _resolve_probe_targets(ai_config)
    online = any(
        bool(probe_tcp(host, port, float(timeout_seconds)))
        for host, port in probe_targets
    )
    if not online:
        first_h, first_p = probe_targets[0]
        return NetworkHealthResult(
            online=False,
            gemini_ready=False,
            detail=f"Không có kết nối Internet tới {first_h}:{first_p}.",
        )

    if gemini_probe_fn is not None:
        ok, msg = gemini_probe_fn(ai_config)
        return NetworkHealthResult(online=True, gemini_ready=bool(ok), detail=scrub_secret_text(str(msg)))

    # A3: verify configured scheduler has ready Vision slots without pinging generate_content
    try:
        client = MultiProviderAiClient(ai_config)
        has_slot = client.scheduler.has_ready_slot("vision")
        return NetworkHealthResult(
            online=True,
            gemini_ready=has_slot,
            detail="AI Mesh sẵn sàng." if has_slot else "Các cổng Vision đang hồi hạn mức.",
        )
    except Exception as exc:
        return NetworkHealthResult(
            online=True,
            gemini_ready=False,
            detail=f"AI Provider chưa sẵn sàng: {scrub_secret_text(str(exc))[:180]}",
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
        """Check eligible (non-deferred) pending queue; skip probing & draining when QUOTA items are waiting `not_before_utc`."""
        total_pending = self.queue_manager.pending_count()
        if total_pending <= 0:
            if self._is_offline:
                self._is_offline = False
                self._gemini_ready = True
                self.status_changed.emit(self.get_status_snapshot())
            return None

        due_items = self.queue_manager.list_pending(limit=1, include_deferred=False)
        if not due_items:
            return QueueDrainResult(
                remaining_count=total_pending,
                skipped_offline=True,
                message=f"Còn {total_pending} văn bản đang chờ hết thời gian hồi hạn mức (not_before_utc).",
            )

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
            remaining_count=total_pending,
            skipped_offline=True,
            message=health.detail,
        )

    def drain_queue_now(
        self,
        *,
        skip_health_check: bool = False,
        force: bool = False,
    ) -> QueueDrainResult:
        """Process eligible pending items in `ai_pending_queue`, respecting `not_before_utc` & error classes."""
        from pdf_doc_manager.application.extraction_service import ExtractionService
        from pdf_doc_manager.application.summary_service import ExecutiveSummaryService

        with self._drain_lock:
            items = self.queue_manager.list_pending(include_deferred=bool(force))
            if not items:
                total_left = self.queue_manager.pending_count()
                if total_left == 0:
                    self._is_offline = False
                    self._gemini_ready = True
                self.status_changed.emit(self.get_status_snapshot())
                return QueueDrainResult(
                    remaining_count=total_left,
                    message=(
                        "Hàng đợi Chờ AI hiện đang trống."
                        if total_left == 0
                        else f"Còn {total_left} văn bản đang tạm hoãn theo lịch hồi hạn mức."
                    ),
                )

            if not self.config.ai.has_any_active_provider() and self._ai_client_factory is None:
                self._gemini_ready = False
                self._last_detail = "Chưa cấu hình API Key / AI Provider nào."
                self.status_changed.emit(self.get_status_snapshot())
                return QueueDrainResult(
                    remaining_count=self.queue_manager.pending_count(),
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
                        remaining_count=self.queue_manager.pending_count(),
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
                                reason="Tự động đổi tên sau khi AI xử lý bù (chế độ AUTO)",
                            )
                    except PermanentAiError as exc:
                        self._last_detail = scrub_secret_text(str(exc))[:300]
                        self.queue_manager.mark_failed(
                            item.id,
                            item.document_id,
                            str(exc),
                            keep_pending=False,
                            error_class=AiErrorClass.PERMANENT,
                        )
                        failed_ids.append(item.document_id)
                        continue
                    except (AllSlotsCoolingDown, ProxyQuotaError, GeminiRateLimitError) as exc:
                        self._gemini_ready = False
                        self._last_detail = scrub_secret_text(str(exc))[:300]
                        ready_in = getattr(exc, "earliest_ready_in", None) or getattr(exc, "retry_after", None)
                        self.queue_manager.mark_failed(
                            item.id,
                            item.document_id,
                            str(exc),
                            keep_pending=True,
                            error_class=AiErrorClass.QUOTA,
                            earliest_ready_in=ready_in,
                        )
                        failed_ids.append(item.document_id)
                        break
                    except (ProxyUnavailableError, GeminiUnavailableError) as exc:
                        self._is_offline = True
                        self._gemini_ready = False
                        self._last_detail = scrub_secret_text(str(exc))[:300]
                        self.queue_manager.mark_failed(
                            item.id,
                            item.document_id,
                            str(exc),
                            keep_pending=True,
                            error_class=AiErrorClass.OFFLINE,
                        )
                        failed_ids.append(item.document_id)
                        break
                    except GeminiApiError as exc:
                        self._gemini_ready = False
                        self._last_detail = scrub_secret_text(str(exc))[:300]
                        self.queue_manager.mark_failed(
                            item.id,
                            item.document_id,
                            str(exc),
                            keep_pending=True,
                            error_class=AiErrorClass.TRANSIENT,
                        )
                        failed_ids.append(item.document_id)
                        break
                    except Exception as exc:
                        self.queue_manager.mark_failed(
                            item.id,
                            item.document_id,
                            str(exc),
                            keep_pending=False,
                            error_class=AiErrorClass.PERMANENT,
                        )
                        failed_ids.append(item.document_id)
            finally:
                self._is_draining = False

            remaining = self.queue_manager.pending_count()
            project_alerts: list[ProjectNotificationItem] = []
            if succeeded_ids:
                try:
                    project_alerts = build_project_notifications(
                        self.db, succeeded_ids, rename_config=self.config.auto_rename
                    )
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
