"""Application-level proactive notification hub for scan completion, watcher batches, and API quota alerts."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Generic, TypeVar

from pdf_doc_manager.domain.models import format_scan_duration

T = TypeVar("T")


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
        self._beep_fn = beep_fn
        self.last_completion: CompletionAlertPayload | None = None
        self.last_key_switch: QuotaKeySwitchPayload | None = None
        self.last_quota_exhausted: QuotaExhaustedPayload | None = None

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
