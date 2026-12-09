"""Application-level proactive notification hub for per-project alerts, scan completion, watcher batches, and API quota alerts."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Generic, TypeVar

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
    """Dedicated notification payload consolidated strictly per Unified Project (spanning 1 or more folders)."""

    folder_id: int | None
    project_name: str
    project_code: str | None = None
    folder_ids: list[int] = field(default_factory=list)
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
    # v1.4.8: human-readable per-document lines (what the document is + proposed standard filename)
    doc_previews: list[str] = field(default_factory=list)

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
                base = f"[{self.project_name}] +{self.new_docs_count} văn bản mới ({', '.join(details)})"
            else:
                base = f"[{self.project_name}] +{self.new_docs_count} văn bản mới"
        elif details:
            base = f"[{self.project_name}] Cần chú ý: {', '.join(details)}"
        else:
            base = f"[{self.project_name}] Có cập nhật hồ sơ mới"
        return base

    def format_toast_body(self) -> str:
        """Tray toast body: summary line + the first document (what it is + rename proposal)."""
        base = self.format_toast_message()
        if self.doc_previews:
            first = self.doc_previews[0]
            extra = len(self.document_ids) - 1 if self.document_ids else len(self.doc_previews) - 1
            more = f"\n(+{extra} văn bản khác)" if extra > 0 else ""
            return f"{base}\n{first}{more}"
        return base


_PREVIEW_SUMMARY_MAX = 80


def _fmt_vn_date(iso: str | None) -> str:
    d = _parse_iso_date_safe(iso)
    return d.strftime("%d/%m/%Y") if d is not None else ""


def describe_document_for_notification(
    doc: DocumentRecord,
    rename_config: Any | None = None,
) -> tuple[str, str | None]:
    """Return `(headline, proposed_filename_or_None)` for a newly arrived document.

    Headline example: `Công văn 128/BQLDA-KT (18/05/2026): Thẩm định hồ sơ thiết kế...`.
    A rename proposal is only offered when the current filename is not standardized yet and
    enough metadata (date + number or summary) has been extracted.
    """
    from pdf_doc_manager.application.file_renamer import (
        build_standardized_filename,
        is_design_or_survey_dossier_doc,
        is_standardized_filename,
    )

    parts: list[str] = []
    if (doc.doc_type or "").strip():
        parts.append(doc.doc_type.strip())
    if (doc.doc_number or "").strip():
        parts.append(doc.doc_number.strip())
    head = " ".join(parts)
    date_txt = _fmt_vn_date(doc.issue_date)
    if date_txt:
        head = f"{head} ({date_txt})" if head else f"Ngày {date_txt}"
    summary = " ".join((doc.summary or "").split())
    if len(summary) > _PREVIEW_SUMMARY_MAX:
        summary = summary[: _PREVIEW_SUMMARY_MAX - 1].rstrip(" ,.;:-") + "…"
    if head and summary:
        headline = f"{head}: {summary}"
    else:
        headline = head or summary or doc.file_name

    proposal: str | None = None
    iso = (doc.issue_date or "").strip()
    has_date = len(iso) >= 10 and not iso.startswith("0000")
    has_num_or_sum = bool((doc.doc_number or "").strip()) or bool(summary)
    is_design = is_design_or_survey_dossier_doc(doc.doc_type, doc.summary, doc.file_name)
    if (
        doc.file_name
        and not is_standardized_filename(doc.file_name)
        and ((has_date and has_num_or_sum) or (is_design and bool(summary)))
    ):
        try:
            cand = build_standardized_filename(
                doc.file_name,
                issue_date=doc.issue_date,
                doc_type=doc.doc_type,
                doc_number=doc.doc_number,
                issuer_name=doc.issuer_name,
                summary=doc.summary,
                rename_config=rename_config,
            )
            if cand and cand != doc.file_name:
                proposal = cand
        except Exception:
            proposal = None
    return headline, proposal


def build_document_preview_lines(
    docs: list[DocumentRecord],
    rename_config: Any | None = None,
    *,
    limit: int = 5,
) -> list[str]:
    """Build compact lines `📄 <what it is>` + `✏ Đề xuất tên: <new name>` for notifications."""
    lines: list[str] = []
    for d in docs[: max(1, int(limit))]:
        headline, proposal = describe_document_for_notification(d, rename_config)
        line = f"📄 {headline}"
        if proposal:
            line += f"\n   ✏ Đề xuất tên: {proposal}"
        lines.append(line)
    return lines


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
    rename_config: Any | None = None,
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
    # Consolidate documents across multiple distinct folders sharing the same Unified Project Name / Code
    folder_cache: dict[int, Any] = {}
    code_to_key: dict[str, str] = {}
    project_buckets: dict[str, dict[str, Any]] = {}
    ordered_keys: list[str] = []

    for d in docs:
        fid = int(d.folder_id)
        if fid not in folder_cache:
            folder_cache[fid] = folder_repo.get_by_id(fid)
        folder = folder_cache[fid]
        if folder is not None:
            proj_name = folder.effective_project_name
            proj_code = folder.project_code
            p_key = folder.unified_project_key
            allow_new = bool(folder.notify_new_docs)
            allow_urg = bool(folder.notify_urgent)
            allow_sla = bool(folder.notify_overdue_sla)
        else:
            sample_path = d.folder_path
            proj_name = Path(sample_path).name or f"Thư mục #{fid}"
            proj_code = None
            p_key = proj_name.casefold()
            allow_new = True
            allow_urg = True
            allow_sla = True

        code_norm = (proj_code or "").strip().upper()
        if p_key not in project_buckets and code_norm and code_norm in code_to_key:
            p_key = code_to_key[code_norm]

        bucket = project_buckets.get(p_key)
        if bucket is None:
            bucket = {
                "project_name": proj_name,
                "project_code": proj_code,
                "folder_ids": [],
                "docs_with_flags": [],
            }
            project_buckets[p_key] = bucket
            ordered_keys.append(p_key)
            if code_norm:
                code_to_key[code_norm] = p_key
        elif not bucket["project_code"] and proj_code:
            bucket["project_code"] = proj_code
            if code_norm:
                code_to_key[code_norm] = p_key

        if fid not in bucket["folder_ids"]:
            bucket["folder_ids"].append(fid)
        bucket["docs_with_flags"].append((d, allow_new, allow_urg, allow_sla))

    notifications: list[ProjectNotificationItem] = []
    for p_key in ordered_keys:
        bucket = project_buckets[p_key]
        proj_name = str(bucket["project_name"])
        proj_code = bucket["project_code"]
        bucket_fids: list[int] = list(bucket["folder_ids"])
        primary_fid = bucket_fids[0] if bucket_fids else None

        urgent_ids: list[int] = []
        hoa_toc_cnt = 0
        overdue_ids: list[int] = []
        due_soon_ids: list[int] = []
        all_new_ids: list[int] = []

        for d, allow_new, allow_urg, allow_sla in bucket["docs_with_flags"]:
            if d.id is None:
                continue
            if allow_new:
                all_new_ids.append(d.id)
            is_urg, is_ht, is_ov, is_ds = _classify_doc_sla_and_urgency(
                d, today=ref_today, due_soon_days=due_soon_days
            )
            if is_urg and allow_urg:
                urgent_ids.append(d.id)
                if is_ht:
                    hoa_toc_cnt += 1
            if is_ov and allow_sla:
                overdue_ids.append(d.id)
            elif is_ds and allow_sla:
                due_soon_ids.append(d.id)

        eff_new = len(all_new_ids)
        eff_urg = len(urgent_ids)
        eff_ht = hoa_toc_cnt
        eff_ov = len(overdue_ids)
        eff_ds = len(due_soon_ids)

        # Skip project completely if all triggered categories are disabled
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

        target_ids = all_new_ids if eff_new > 0 else list(dict.fromkeys([*urgent_ids, *overdue_ids, *due_soon_ids]))
        doc_by_id = {d.id: d for d, *_ in bucket["docs_with_flags"] if d.id is not None}
        preview_docs = [doc_by_id[i] for i in target_ids if i in doc_by_id]
        notifications.append(
            ProjectNotificationItem(
                folder_id=primary_fid,
                project_name=proj_name,
                project_code=proj_code,
                folder_ids=bucket_fids,
                new_docs_count=eff_new,
                urgent_count=eff_urg,
                hoa_toc_count=eff_ht,
                overdue_count=eff_ov,
                due_soon_count=eff_ds,
                document_ids=target_ids,
                urgent_doc_ids=urgent_ids,
                overdue_doc_ids=overdue_ids,
                due_soon_doc_ids=due_soon_ids,
                category=category,
                doc_previews=build_document_preview_lines(preview_docs, rename_config),
            )
        )
    return notifications


def scan_overdue_sla_notifications(
    db: DatabaseManager,
    *,
    today: date | None = None,
    due_soon_days: int = DEFAULT_SLA_DUE_SOON_DAYS,
    rename_config: Any | None = None,
) -> list[ProjectNotificationItem]:
    """Scan all active folders with `notify_overdue_sla=True`, consolidated by Unified Project."""
    from pdf_doc_manager.infrastructure.db.repositories import (
        DocumentRepository,
        FolderRepository,
    )

    ref_today = today or date.today()
    folder_repo = FolderRepository(db)
    doc_repo = DocumentRepository(db)

    buckets: dict[str, dict[str, Any]] = {}
    code_to_key: dict[str, str] = {}
    ordered_keys: list[str] = []

    for fld in folder_repo.list_active_folders():
        if fld.id is None or not fld.notify_overdue_sla:
            continue
        p_key = fld.unified_project_key
        code_norm = (fld.project_code or "").strip().upper()
        if p_key not in buckets and code_norm and code_norm in code_to_key:
            p_key = code_to_key[code_norm]
        bucket = buckets.get(p_key)
        if bucket is None:
            bucket = {
                "project_name": fld.effective_project_name,
                "project_code": fld.project_code,
                "folder_ids": [],
                "overdue_ids": [],
                "due_soon_ids": [],
                "urgent_ids": [],
                "hoa_toc_cnt": 0,
            }
            buckets[p_key] = bucket
            ordered_keys.append(p_key)
            if code_norm:
                code_to_key[code_norm] = p_key

        if fld.id not in bucket["folder_ids"]:
            bucket["folder_ids"].append(fld.id)

        for d in doc_repo.list_by_folder(fld.id):
            if d.id is None:
                continue
            is_urg, is_ht, is_ov, is_ds = _classify_doc_sla_and_urgency(
                d, today=ref_today, due_soon_days=due_soon_days
            )
            if is_ov:
                bucket["overdue_ids"].append(d.id)
                if is_urg and fld.notify_urgent:
                    bucket["urgent_ids"].append(d.id)
                    if is_ht:
                        bucket["hoa_toc_cnt"] += 1
            elif is_ds:
                bucket["due_soon_ids"].append(d.id)
                if is_urg and fld.notify_urgent:
                    bucket["urgent_ids"].append(d.id)
                    if is_ht:
                        bucket["hoa_toc_cnt"] += 1

    alerts: list[ProjectNotificationItem] = []
    for p_key in ordered_keys:
        b = buckets[p_key]
        if not b["overdue_ids"] and not b["due_soon_ids"]:
            continue
        fids: list[int] = list(b["folder_ids"])
        alerts.append(
            ProjectNotificationItem(
                folder_id=fids[0] if fids else None,
                project_name=str(b["project_name"]),
                project_code=b["project_code"],
                folder_ids=fids,
                new_docs_count=0,
                urgent_count=len(b["urgent_ids"]),
                hoa_toc_count=int(b["hoa_toc_cnt"]),
                overdue_count=len(b["overdue_ids"]),
                due_soon_count=len(b["due_soon_ids"]),
                document_ids=list(dict.fromkeys([*b["overdue_ids"], *b["due_soon_ids"]])),
                urgent_doc_ids=list(b["urgent_ids"]),
                overdue_doc_ids=list(b["overdue_ids"]),
                due_soon_doc_ids=list(b["due_soon_ids"]),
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
        rename_config: Any | None = None,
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
        # Rebuild per-document previews (what the document is + rename proposal) from current metadata
        try:
            from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository

            repo = DocumentRepository(db)
            for it in items:
                if it.document_ids:
                    by_id = {d.id: d for d in repo.list_by_ids(it.document_ids[:5])}
                    docs = [by_id[i] for i in it.document_ids[:5] if i in by_id]
                    it.doc_previews = build_document_preview_lines(docs, rename_config)
        except Exception:
            pass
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
