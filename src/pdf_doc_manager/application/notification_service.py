"""Application-level proactive notification hub for per-project alerts, scan completion, watcher batches, and API quota alerts."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Generic, TypeVar

from pdf_doc_manager.constants import (
    REPLY_STATUS_NO_ACTION,
    REPLY_STATUS_OVERDUE,
    REPLY_STATUS_REPLIED,
)
from pdf_doc_manager.domain.models import DocumentRecord, format_scan_duration

if TYPE_CHECKING:
    from pdf_doc_manager.infrastructure.db.connection import DatabaseManager

T = TypeVar("T")

URGENT_LEVEL_SET: frozenset[str] = frozenset({"Hỏa tốc", "Thượng khẩn", "Khẩn"})
DEFAULT_SLA_DUE_SOON_DAYS = 3


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_date_safe(raw: str | None) -> date | None:
    txt = (raw or "").strip()
    if len(txt) < 10:
        return None
    try:
        return date.fromisoformat(txt[:10])
    except ValueError:
        return None


@dataclass(slots=True)
class ProjectNotificationItem:
    """Dedicated notification payload strictly scoped to a single Project / Monitored Folder."""

    folder_id: int | None
    project_name: str
    project_code: str | None = None
    new_docs_count: int = 0
    urgent_count: int = 0
    hoa_toc_count: int = 0
    overdue_count: int = 0
    due_soon_count: int = 0
    document_ids: list[int] = field(default_factory=list)
    urgent_doc_ids: list[int] = field(default_factory=list)
    overdue_doc_ids: list[int] = field(default_factory=list)
    due_soon_doc_ids: list[int] = field(default_factory=list)
    category: str = "NEW_DOCS"  # NEW_DOCS | URGENT | OVERDUE_SLA | MIXED
    is_read: bool = False
    created_at: str = field(default_factory=_utc_now_iso)
    notification_id: int | None = None

    @property
    def project_tag(self) -> str:
        code = (self.project_code or "").strip()
        if code and code.lower() not in self.project_name.lower():
            return f"{self.project_name} ({code})"
        return self.project_name

    def format_toast_title(self) -> str:
        return f"[{self.project_name}] Thông báo dự án"

    def format_detail_parts(self) -> list[str]:
        parts: list[str] = []
        if self.hoa_toc_count > 0:
            parts.append(f"{self.hoa_toc_count} Hỏa tốc")
            other_urg = max(0, self.urgent_count - self.hoa_toc_count)
            if other_urg > 0:
                parts.append(f"{other_urg} Khẩn")
        elif self.urgent_count > 0:
            parts.append(f"{self.urgent_count} Khẩn")
        if self.overdue_count > 0:
            parts.append(f"{self.overdue_count} quá hạn")
        if self.due_soon_count > 0:
            parts.append(f"{self.due_soon_count} sắp đến hạn")
        return parts

    def format_toast_message(self) -> str:
        details = self.format_detail_parts()
        if self.new_docs_count > 0:
            if details:
                return f"[{self.project_name}] +{self.new_docs_count} văn bản mới ({', '.join(details)})"
            return f"[{self.project_name}] +{self.new_docs_count} văn bản mới"
        if details:
            return f"[{self.project_name}] Cần chú ý: {', '.join(details)}"
        return f"[{self.project_name}] Có cập nhật hồ sơ mới"


def _classify_doc_sla_and_urgency(
    doc: DocumentRecord,
    *,
    today: date,
    due_soon_days: int = DEFAULT_SLA_DUE_SOON_DAYS,
) -> tuple[bool, bool, bool, bool]:
    """Return `(is_urgent, is_hoa_toc, is_overdue, is_due_soon)` for a document."""
    urg = (doc.urgency_level or "").strip()
    is_urgent = urg in URGENT_LEVEL_SET
    is_hoa_toc = urg == "Hỏa tốc"

    rstat = (doc.reply_status or "").strip()
    resolved_done = rstat in (REPLY_STATUS_REPLIED, REPLY_STATUS_NO_ACTION)
    is_overdue = False
    is_due_soon = False
    if not resolved_done:
        if rstat == REPLY_STATUS_OVERDUE:
            is_overdue = True
        else:
            dl = _parse_iso_date_safe(doc.response_deadline)
            if dl is not None:
                delta = (dl - today).days
                if delta < 0:
                    is_overdue = True
                elif 0 <= delta <= max(0, int(due_soon_days)):
                    is_due_soon = True
    return is_urgent, is_hoa_toc, is_overdue, is_due_soon


def build_project_notifications(
    db: DatabaseManager,
    new_doc_ids: list[int],
    *,
    today: date | None = None,
    due_soon_days: int = DEFAULT_SLA_DUE_SOON_DAYS,
) -> list[ProjectNotificationItem]:
    """Group newly detected/updated documents strictly by Project / WatchedFolder and respect per-folder toggles."""
    from pdf_doc_manager.infrastructure.db.repositories import (
        DocumentRepository,
        FolderRepository,
    )

    unique_ids = [int(d) for d in dict.fromkeys(new_doc_ids) if d is not None]
    if not unique_ids:
        return []

    ref_today = today or date.today()
    doc_repo = DocumentRepository(db)
    folder_repo = FolderRepository(db)

    docs = doc_repo.list_by_ids(unique_ids)
    grouped: dict[int, list[DocumentRecord]] = {}
    for d in docs:
        grouped.setdefault(int(d.folder_id), []).append(d)

    notifications: list[ProjectNotificationItem] = []
    for folder_id, folder_docs in grouped.items():
        folder = folder_repo.get_by_id(folder_id)
        if folder is not None:
            proj_name = folder.effective_project_name
            proj_code = folder.project_code
            allow_new = bool(folder.notify_new_docs)
            allow_urg = bool(folder.notify_urgent)
            allow_sla = bool(folder.notify_overdue_sla)
        else:
            sample_path = folder_docs[0].folder_path
            proj_name = Path(sample_path).name or f"Thư mục #{folder_id}"
            proj_code = None
            allow_new = True
            allow_urg = True
            allow_sla = True

        urgent_ids: list[int] = []
        hoa_toc_cnt = 0
        overdue_ids: list[int] = []
        due_soon_ids: list[int] = []
        all_ids: list[int] = []

        for d in folder_docs:
            if d.id is None:
                continue
            all_ids.append(d.id)
            is_urg, is_ht, is_ov, is_ds = _classify_doc_sla_and_urgency(
                d, today=ref_today, due_soon_days=due_soon_days
            )
            if is_urg:
                urgent_ids.append(d.id)
                if is_ht:
                    hoa_toc_cnt += 1
            if is_ov:
                overdue_ids.append(d.id)
            elif is_ds:
                due_soon_ids.append(d.id)

        eff_new = len(all_ids) if allow_new else 0
        eff_urg = len(urgent_ids) if allow_urg else 0
        eff_ht = hoa_toc_cnt if allow_urg else 0
        eff_ov = len(overdue_ids) if allow_sla else 0
        eff_ds = len(due_soon_ids) if allow_sla else 0

        # Skip folder completely if all triggered categories are disabled for this folder
        if eff_new == 0 and eff_urg == 0 and eff_ov == 0 and eff_ds == 0:
            continue

        if eff_new > 0 and (eff_urg > 0 or eff_ov > 0 or eff_ds > 0):
            category = "MIXED"
        elif eff_urg > 0 and eff_new == 0:
            category = "URGENT"
        elif (eff_ov > 0 or eff_ds > 0) and eff_new == 0:
            category = "OVERDUE_SLA"
        else:
            category = "NEW_DOCS"

        target_ids = all_ids if eff_new > 0 else list(dict.fromkeys([*urgent_ids, *overdue_ids, *due_soon_ids]))
        notifications.append(
            ProjectNotificationItem(
                folder_id=folder_id,
                project_name=proj_name,
                project_code=proj_code,
                new_docs_count=eff_new,
                urgent_count=eff_urg,
                hoa_toc_count=eff_ht,
                overdue_count=eff_ov,
                due_soon_count=eff_ds,
                document_ids=target_ids,
                urgent_doc_ids=urgent_ids if allow_urg else [],
                overdue_doc_ids=overdue_ids if allow_sla else [],
                due_soon_doc_ids=due_soon_ids if allow_sla else [],
                category=category,
            )
        )
    return notifications


def scan_overdue_sla_notifications(
    db: DatabaseManager,
    *,
    today: date | None = None,
    due_soon_days: int = DEFAULT_SLA_DUE_SOON_DAYS,
) -> list[ProjectNotificationItem]:
    """Scan all active folders with `notify_overdue_sla=True` for overdue / due-soon documents."""
    from pdf_doc_manager.infrastructure.db.repositories import (
        DocumentRepository,
        FolderRepository,
    )

    ref_today = today or date.today()
    folder_repo = FolderRepository(db)
    doc_repo = DocumentRepository(db)

    alerts: list[ProjectNotificationItem] = []
    for fld in folder_repo.list_active_folders():
        if fld.id is None or not fld.notify_overdue_sla:
            continue
        docs = doc_repo.list_by_folder(fld.id)
        overdue_ids: list[int] = []
        due_soon_ids: list[int] = []
        urgent_ids: list[int] = []
        hoa_toc_cnt = 0
        for d in docs:
            if d.id is None:
                continue
            is_urg, is_ht, is_ov, is_ds = _classify_doc_sla_and_urgency(
                d, today=ref_today, due_soon_days=due_soon_days
            )
            if is_ov:
                overdue_ids.append(d.id)
                if is_urg and fld.notify_urgent:
                    urgent_ids.append(d.id)
                    if is_ht:
                        hoa_toc_cnt += 1
            elif is_ds:
                due_soon_ids.append(d.id)
                if is_urg and fld.notify_urgent:
                    urgent_ids.append(d.id)
                    if is_ht:
                        hoa_toc_cnt += 1
        if not overdue_ids and not due_soon_ids:
            continue
        alerts.append(
            ProjectNotificationItem(
                folder_id=fld.id,
                project_name=fld.effective_project_name,
                project_code=fld.project_code,
                new_docs_count=0,
                urgent_count=len(urgent_ids),
                hoa_toc_count=hoa_toc_cnt,
                overdue_count=len(overdue_ids),
                due_soon_count=len(due_soon_ids),
                document_ids=list(dict.fromkeys([*overdue_ids, *due_soon_ids])),
                urgent_doc_ids=urgent_ids,
                overdue_doc_ids=overdue_ids,
                due_soon_doc_ids=due_soon_ids,
                category="OVERDUE_SLA",
            )
        )
    return alerts


class NotificationChannel(Generic[T]):
    """Pure-Python thread-safe pub/sub channel (`connect` / `disconnect` / `emit`)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[T], None]] = []

    def connect(self, callback: Callable[[T], None]) -> None:
        with self._lock:
            if callback not in self._callbacks:
                self._callbacks.append(callback)

    def disconnect(self, callback: Callable[[T], None]) -> None:
        with self._lock:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

    def emit(self, payload: T) -> None:
        with self._lock:
            listeners = list(self._callbacks)
        for cb in listeners:
            cb(payload)


@dataclass(slots=True)
class CompletionAlertPayload:
    """Summary emitted when a manual folder scan/extraction or Watcher batch finishes."""

    source: str  # "manual_scan" | "watcher"
    title: str
    succeeded_count: int
    needs_review_count: int
    failed_count: int = 0
    duration_ms: int = 0
    excel_path: Path | None = None
    folder_id: int | None = None
    document_ids: list[int] = field(default_factory=list)
    rename_recommendations_count: int = 0

    def format_duration_short(self) -> str:
        return format_scan_duration(max(0, int(self.duration_ms)))

    def format_message(self) -> str:
        dur_txt = self.format_duration_short()
        parts = [
            f"Thành công: {self.succeeded_count} tệp",
            f"Cần rà soát: {self.needs_review_count} tệp",
        ]
        if self.failed_count > 0:
            parts.append(f"Lỗi: {self.failed_count} tệp")
        parts.append(f"Thời gian: {dur_txt}")
        if self.rename_recommendations_count > 0:
            parts.append(f"Kiến nghị đổi tên: {self.rename_recommendations_count} tệp")
        return " | ".join(parts)


@dataclass(slots=True)
class QuotaKeySwitchPayload:
    """Lightweight status update when one API key hits HTTP 429 and rotates to the next key."""

    exhausted_key_index: int
    next_key_index: int
    total_keys: int
    model: str

    def format_status_text(self) -> str:
        return (
            f"Key #{self.exhausted_key_index} hết quota -> "
            f"đang dùng Key #{self.next_key_index}"
        )


@dataclass(slots=True)
class QuotaExhaustedPayload:
    """High-priority alert emitted when ALL configured API keys hit HTTP 429 quota limits."""

    total_keys: int
    model: str
    detail: str = ""

    def format_tray_message(self) -> str:
        return (
            f"Toàn bộ {self.total_keys} Gemini API Key đã chạm trần hạn mức (HTTP 429) trên {self.model}. "
            "Bấm để mở Cài đặt và nạp thêm API Key từ Project mới."
        )

    def format_banner_text(self) -> str:
        return (
            f"⚠️ Cảnh báo hết hạn mức API: Toàn bộ {self.total_keys} Gemini API Key đã chạm trần "
            f"ngày/phút ({self.model}). Hãy tạo thêm API Key ở Project mới để tiếp tục xử lý AI tốc độ cao."
        )


def play_completion_sound(
    *,
    enabled: bool = True,
    beep_fn: Callable[[], None] | None = None,
) -> bool:
    """Play a gentle non-blocking system notification chime when `enabled` is True."""
    if not enabled:
        return False
    if beep_fn is not None:
        beep_fn()
        return True
    if os.name == "nt":
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_ICONASTERISK)
            return True
        except Exception:
            return False
    return False


class NotificationService:
    """Centralized dispatcher for completion alerts, key rotation status, and quota exhaustion warnings."""

    def __init__(
        self,
        *,
        beep_fn: Callable[[], None] | None = None,
    ) -> None:
        self.completion_notified: NotificationChannel[CompletionAlertPayload] = (
            NotificationChannel()
        )
        self.api_key_rotated: NotificationChannel[QuotaKeySwitchPayload] = (
            NotificationChannel()
        )
        self.all_api_keys_exhausted: NotificationChannel[QuotaExhaustedPayload] = (
            NotificationChannel()
        )
        self.project_notifications_emitted: NotificationChannel[list[ProjectNotificationItem]] = (
            NotificationChannel()
        )
        self._beep_fn = beep_fn
        self.last_completion: CompletionAlertPayload | None = None
        self.last_key_switch: QuotaKeySwitchPayload | None = None
        self.last_quota_exhausted: QuotaExhaustedPayload | None = None
        self.project_notification_history: list[ProjectNotificationItem] = []

    def notify_project_alerts(
        self,
        items: list[ProjectNotificationItem],
        *,
        db: DatabaseManager | None = None,
    ) -> list[ProjectNotificationItem]:
        """Record & dispatch strictly per-project notifications (persisting to SQLite if `db` is provided)."""
        if not items:
            return []
        if db is not None:
            self._persist_project_notifications(db, items)
        self.project_notification_history = list(items) + self.project_notification_history[:99]
        self.project_notifications_emitted.emit(list(items))
        return list(items)

    @staticmethod
    def _persist_project_notifications(
        db: DatabaseManager,
        items: list[ProjectNotificationItem],
    ) -> None:
        try:
            with db.transaction() as conn:
                for it in items:
                    cur = conn.execute(
                        """
                        INSERT INTO project_notifications (
                            folder_id, project_name, project_code, category,
                            title, message, new_docs_count, urgent_count,
                            overdue_count, due_soon_count, document_ids_json,
                            is_read, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            it.folder_id,
                            it.project_name,
                            it.project_code,
                            it.category,
                            it.format_toast_title(),
                            it.format_toast_message(),
                            int(it.new_docs_count),
                            int(it.urgent_count),
                            int(it.overdue_count),
                            int(it.due_soon_count),
                            json.dumps(it.document_ids, ensure_ascii=False),
                            int(it.is_read),
                            it.created_at,
                        ),
                    )
                    it.notification_id = int(cur.lastrowid)
        except Exception:
            pass

    @staticmethod
    def load_persisted_project_notifications(
        db: DatabaseManager,
        *,
        limit: int = 50,
    ) -> list[ProjectNotificationItem]:
        try:
            with db.read_connection() as conn:
                rows = conn.execute(
                    """
                    SELECT * FROM project_notifications
                    ORDER BY is_read ASC, id DESC
                    LIMIT ?
                    """,
                    (max(1, int(limit)),),
                ).fetchall()
        except Exception:
            return []
        items: list[ProjectNotificationItem] = []
        for r in rows:
            try:
                doc_ids = [int(x) for x in json.loads(r["document_ids_json"] or "[]")]
            except Exception:
                doc_ids = []
            items.append(
                ProjectNotificationItem(
                    notification_id=int(r["id"]),
                    folder_id=int(r["folder_id"]) if r["folder_id"] is not None else None,
                    project_name=str(r["project_name"]),
                    project_code=r["project_code"],
                    new_docs_count=int(r["new_docs_count"] or 0),
                    urgent_count=int(r["urgent_count"] or 0),
                    overdue_count=int(r["overdue_count"] or 0),
                    due_soon_count=int(r["due_soon_count"] or 0),
                    document_ids=doc_ids,
                    category=str(r["category"] or "NEW_DOCS"),
                    is_read=bool(r["is_read"]),
                    created_at=str(r["created_at"]),
                )
            )
        return items

    @staticmethod
    def mark_notification_read(db: DatabaseManager, notification_id: int) -> None:
        try:
            with db.transaction() as conn:
                conn.execute(
                    "UPDATE project_notifications SET is_read = 1 WHERE id = ?",
                    (int(notification_id),),
                )
        except Exception:
            pass

    @staticmethod
    def mark_all_notifications_read(db: DatabaseManager) -> None:
        try:
            with db.transaction() as conn:
                conn.execute("UPDATE project_notifications SET is_read = 1 WHERE is_read = 0")
        except Exception:
            pass

    def notify_completion(self, payload: CompletionAlertPayload) -> CompletionAlertPayload:
        self.last_completion = payload
        self.completion_notified.emit(payload)
        return payload

    def notify_key_rotated(
        self,
        *,
        exhausted_key_index: int,
        next_key_index: int,
        total_keys: int,
        model: str,
    ) -> QuotaKeySwitchPayload:
        payload = QuotaKeySwitchPayload(
            exhausted_key_index=exhausted_key_index,
            next_key_index=next_key_index,
            total_keys=total_keys,
            model=model,
        )
        self.last_key_switch = payload
        self.api_key_rotated.emit(payload)
        return payload

    def notify_all_keys_exhausted(
        self,
        *,
        total_keys: int,
        model: str,
        detail: str = "",
    ) -> QuotaExhaustedPayload:
        payload = QuotaExhaustedPayload(
            total_keys=total_keys,
            model=model,
            detail=detail,
        )
        self.last_quota_exhausted = payload
        self.all_api_keys_exhausted.emit(payload)
        return payload

    def ring_completion_chime(self, *, enabled: bool = True) -> bool:
        return play_completion_sound(enabled=enabled, beep_fn=self._beep_fn)


_DEFAULT_NOTIFICATION_SERVICE = NotificationService()


def get_default_notification_service() -> NotificationService:
    """Return the shared process-wide NotificationService instance."""
    return _DEFAULT_NOTIFICATION_SERVICE
