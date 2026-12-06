"""Thread-safe Per-Key API Quota & Health Tracker for Universal Multi-Provider AI Hub (v1.3.1)."""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from pdf_doc_manager.config import AiConfig, parse_api_keys
from pdf_doc_manager.infrastructure.security.secret_scrubber import scrub_secret_text

STATUS_READY = "Sẵn sàng"
STATUS_READY_VISION = "Sẵn sàng (Vision)"
STATUS_READY_TEXT_ONLY = "Chỉ văn bản (Text-only)"
STATUS_PROXY_READY = "Proxy miễn phí"
STATUS_BILLING_REQUIRED = "Cần nạp tiền (402)"
STATUS_RATE_LIMITED = "Hết quota (429)"
STATUS_ERROR = "Lỗi"
STATUS_CHECKING = "Đang kiểm tra..."
STATUS_UNCHECKED = "Chưa kiểm tra"

DEFAULT_DAILY_LIMITS: dict[str, int] = {
    "gemini": 1500,
    "groq": 1000,
    "openrouter": 50,
    "mistral": 1000,
    "deepseek": 1000,
    "qwen": 1000,
    "ollama": 0,  # Unlimited local
    "community_proxy": 50,
    "custom": 1000,
}


def mask_key_short(api_key: str) -> str:
    cleaned = (api_key or "").strip()
    if not cleaned:
        return "(Local / Không cần Key)"
    if len(cleaned) <= 12:
        return f"{cleaned[:4]}...{cleaned[-2:]}"
    return f"{cleaned[:8]}...{cleaned[-4:]}"


def _key_fingerprint(provider_id: str, api_key: str) -> str:
    pid = (provider_id or "gemini").strip().lower()
    raw = f"{pid}:{(api_key or '').strip()}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def _default_limit_for_provider(provider_id: str) -> int:
    pid = (provider_id or "custom").strip().lower()
    base = pid.split("_", 1)[0]
    return DEFAULT_DAILY_LIMITS.get(pid, DEFAULT_DAILY_LIMITS.get(base, 1000))


@dataclass(slots=True)
class KeyQuotaEntry:
    """Snapshot of one API key's health, daily usage, remaining quota, and last error."""

    provider_id: str
    provider_name: str
    masked_key: str
    fingerprint: str
    status: str = STATUS_UNCHECKED
    calls_today: int = 0
    daily_limit: int = 1500
    last_error: str = "—"
    last_checked_at: str = ""
    usage_date: str = ""

    @property
    def remaining(self) -> int | None:
        if self.daily_limit <= 0:
            return None
        return max(0, self.daily_limit - self.calls_today)

    def format_quota_remaining(self) -> str:
        if self.daily_limit <= 0:
            return "Không giới hạn (Local)"
        rem = max(0, self.daily_limit - self.calls_today)
        return f"{rem:,} / {self.daily_limit:,}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "provider_name": self.provider_name,
            "masked_key": self.masked_key,
            "fingerprint": self.fingerprint,
            "status": self.status,
            "calls_today": self.calls_today,
            "daily_limit": self.daily_limit,
            "last_error": self.last_error,
            "last_checked_at": self.last_checked_at,
            "usage_date": self.usage_date,
        }


class ApiKeyQuotaTracker:
    """Thread-safe tracker for per-key daily call counts, HTTP 429 cooldowns, and last errors."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, KeyQuotaEntry] = {}

    @staticmethod
    def _today_str() -> str:
        return date.today().isoformat()

    @staticmethod
    def _now_hhmmss() -> str:
        return datetime.now().strftime("%H:%M:%S")

    def _get_or_create_locked(
        self,
        provider_id: str,
        provider_name: str,
        api_key: str,
    ) -> KeyQuotaEntry:
        pid = (provider_id or "gemini").strip().lower()
        fp = _key_fingerprint(pid, api_key)
        today = self._today_str()
        entry = self._entries.get(fp)
        if entry is None:
            entry = KeyQuotaEntry(
                provider_id=pid,
                provider_name=provider_name or pid,
                masked_key=mask_key_short(api_key),
                fingerprint=fp,
                status=STATUS_UNCHECKED,
                calls_today=0,
                daily_limit=_default_limit_for_provider(pid),
                last_error="—",
                last_checked_at="",
                usage_date=today,
            )
            self._entries[fp] = entry
        else:
            if entry.usage_date != today:
                entry.calls_today = 0
                entry.usage_date = today
                if entry.status == STATUS_RATE_LIMITED:
                    entry.status = STATUS_READY
            if provider_name:
                entry.provider_name = provider_name
        return entry

    def record_success(
        self,
        provider_id: str,
        provider_name: str,
        api_key: str,
        *,
        count_call: bool = True,
        status_label: str = STATUS_READY,
    ) -> KeyQuotaEntry:
        with self._lock:
            ent = self._get_or_create_locked(provider_id, provider_name, api_key)
            if count_call:
                ent.calls_today += 1
            ent.status = status_label
            ent.last_checked_at = self._now_hhmmss()
            return KeyQuotaEntry(**ent.to_dict())

    def record_rate_limit(
        self,
        provider_id: str,
        provider_name: str,
        api_key: str,
        error_msg: str = "HTTP 429 Quota exceeded",
    ) -> KeyQuotaEntry:
        with self._lock:
            ent = self._get_or_create_locked(provider_id, provider_name, api_key)
            ent.status = STATUS_RATE_LIMITED
            short_err = scrub_secret_text(error_msg or "HTTP 429").strip().replace("\n", " ")[:120]
            ent.last_error = f"[{self._now_hhmmss()}] {short_err}"
            ent.last_checked_at = self._now_hhmmss()
            return KeyQuotaEntry(**ent.to_dict())

    def record_error(
        self,
        provider_id: str,
        provider_name: str,
        api_key: str,
        error_msg: str = "Lỗi kết nối",
        *,
        status_label: str = STATUS_ERROR,
    ) -> KeyQuotaEntry:
        with self._lock:
            ent = self._get_or_create_locked(provider_id, provider_name, api_key)
            ent.status = status_label
            short_err = scrub_secret_text(error_msg or "Lỗi API").strip().replace("\n", " ")[:120]
            ent.last_error = f"[{self._now_hhmmss()}] {short_err}"
            ent.last_checked_at = self._now_hhmmss()
            return KeyQuotaEntry(**ent.to_dict())

    def get_snapshot(
        self,
        provider_id: str,
        provider_name: str,
        api_key: str,
    ) -> KeyQuotaEntry:
        with self._lock:
            ent = self._get_or_create_locked(provider_id, provider_name, api_key)
            return KeyQuotaEntry(**ent.to_dict())

    def reset_daily_counters(self) -> None:
        """Reset all per-key daily call counts, 429 flags, and last error messages."""
        today = self._today_str()
        with self._lock:
            for ent in self._entries.values():
                ent.calls_today = 0
                ent.usage_date = today
                ent.last_error = "—"
                if ent.status in (STATUS_RATE_LIMITED, STATUS_ERROR):
                    ent.status = STATUS_UNCHECKED

    def list_entries_for_keys(
        self,
        gemini_keys: list[str],
        ai_config: AiConfig | None = None,
    ) -> list[KeyQuotaEntry]:
        """Return ordered snapshots for every configured Gemini key + external provider key."""
        out: list[KeyQuotaEntry] = []
        for k in parse_api_keys(gemini_keys):
            out.append(self.get_snapshot("gemini", "Google Gemini", k))
        if ai_config is not None:
            for p_ent in ai_config.get_provider_entries():
                if not p_ent.requires_api_key and not p_ent.api_keys:
                    out.append(self.get_snapshot(p_ent.id, p_ent.name, ""))
                else:
                    for k in parse_api_keys(p_ent.api_keys):
                        out.append(self.get_snapshot(p_ent.id, p_ent.name, k))
        return out

    def export_state(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {fp: ent.to_dict() for fp, ent in self._entries.items()}

    def import_state(self, raw: dict[str, Any] | None) -> None:
        if not isinstance(raw, dict):
            return
        today = self._today_str()
        with self._lock:
            for fp, data in raw.items():
                if not isinstance(data, dict):
                    continue
                usage_date = str(data.get("usage_date") or today)
                calls = int(data.get("calls_today", 0) or 0) if usage_date == today else 0
                status = str(data.get("status") or STATUS_UNCHECKED)
                if usage_date != today and status == STATUS_RATE_LIMITED:
                    status = STATUS_READY
                self._entries[str(fp)] = KeyQuotaEntry(
                    provider_id=str(data.get("provider_id") or "gemini"),
                    provider_name=str(data.get("provider_name") or "Google Gemini"),
                    masked_key=str(data.get("masked_key") or "..."),
                    fingerprint=str(data.get("fingerprint") or fp),
                    status=status,
                    calls_today=calls,
                    daily_limit=int(data.get("daily_limit", 1500) or 0),
                    last_error=str(data.get("last_error") or "—"),
                    last_checked_at=str(data.get("last_checked_at") or ""),
                    usage_date=today,
                )


_DEFAULT_QUOTA_TRACKER = ApiKeyQuotaTracker()


def get_quota_tracker() -> ApiKeyQuotaTracker:
    """Return the process-wide thread-safe ApiKeyQuotaTracker singleton."""
    return _DEFAULT_QUOTA_TRACKER
