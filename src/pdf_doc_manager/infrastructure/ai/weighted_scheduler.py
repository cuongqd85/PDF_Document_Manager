"""Weighted Striping AI Scheduler, AttemptBudget, 429 Classifier, and Pool Isolation (v1.4.0)."""

from __future__ import annotations

import email.utils
import random
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    GeminiApiError,
    GeminiRateLimitError,
    GeminiUnavailableError,
)

MAX_INLINE_WAIT_S = 5.0
CIRCUIT_CLOSED = "CLOSED"
CIRCUIT_OPEN = "OPEN"
CIRCUIT_HALF_OPEN = "HALF_OPEN"

CAPABILITY_VISION = "vision"
CAPABILITY_TEXT_ONLY = "text_only"

_DUR_RE = re.compile(
    r"^(?:(?P<h>\d+(?:\.\d+)?)h)?(?:(?P<m>\d+(?:\.\d+)?)m(?!s))?"
    r"(?:(?P<s>\d+(?:\.\d+)?)s)?(?:(?P<ms>\d+(?:\.\d+)?)ms)?$",
    re.IGNORECASE,
)


class AllSlotsCoolingDown(GeminiRateLimitError):
    """Raised when every slot in a capability pool is cooling down beyond MAX_INLINE_WAIT_S."""

    def __init__(
        self,
        earliest_ready_in: float | None = None,
        *,
        all_daily_exhausted: bool = False,
        message: str | None = None,
    ) -> None:
        self.earliest_ready_in = earliest_ready_in
        self.all_daily_exhausted = bool(all_daily_exhausted)
        if message is None:
            if earliest_ready_in is None:
                message = "Tất cả cổng Vision AI hiện đã hết lượt hoặc đang tạm nghỉ."
            else:
                message = f"Mọi cổng Vision AI đang hồi hạn mức (sớm nhất sau {earliest_ready_in:.0f}s)."
        super().__init__(message)


class CapabilityMismatch(GeminiApiError):
    """Raised at client boundary if an image is routed to a Text-only provider/model."""


class NonVisionModelServed(GeminiUnavailableError):
    """Raised when a router (e.g. openrouter/free) returned a non-vision model for an image call."""


class PermanentAiError(GeminiApiError):
    """Non-retryable payload/document error (HTTP 400/413/415/422 or poison document)."""


class PoisonDocumentError(PermanentAiError):
    """Raised when the same document times out across 2+ distinct AI providers."""


class OperationCancelled(GeminiApiError):
    """Raised when an operation is stopped via CancellationToken."""


@dataclass(slots=True)
class AttemptBudget:
    """Strict per-document, per-stage retry budget preventing infinite failover loops (A1)."""

    max_attempts: int = 6
    deadline: float = field(default_factory=lambda: time.monotonic() + 90.0)
    tried: set[tuple[str, str, str]] = field(default_factory=set)
    attempts: int = 0

    def exhausted(self) -> bool:
        return self.attempts >= self.max_attempts or time.monotonic() >= self.deadline

    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline - time.monotonic())


def parse_duration(value: str | None) -> float | None:
    """Parse seconds, Go duration strings (e.g. '2m59.56s', '500ms'), or HTTP-date headers."""
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    m = _DUR_RE.match(raw)
    if m and any(m.groupdict().values()):
        parts = {k: float(v or 0.0) for k, v in m.groupdict().items()}
        return max(
            0.0,
            parts["h"] * 3600.0 + parts["m"] * 60.0 + parts["s"] + parts["ms"] / 1000.0,
        )
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def seconds_until_midnight_pacific(now_utc: datetime | None = None) -> float:
    """Return seconds until next 00:00 America/Los_Angeles (Google AI Studio RPD reset)."""
    cur_utc = now_utc or datetime.now(timezone.utc)
    try:
        pt_tz = ZoneInfo("America/Los_Angeles")
        cur_pt = cur_utc.astimezone(pt_tz)
        next_mid = (cur_pt + timedelta(days=1)).replace(
            hour=0, minute=1, second=0, microsecond=0
        )
        return max(60.0, (next_mid - cur_pt).total_seconds())
    except Exception:
        return seconds_until_midnight_utc(cur_utc)


def seconds_until_midnight_utc(now_utc: datetime | None = None) -> float:
    """Return seconds until next 00:00 UTC (OpenRouter / Cloudflare Proxy reset)."""
    cur = now_utc or datetime.now(timezone.utc)
    next_mid = (cur + timedelta(days=1)).replace(
        hour=0, minute=1, second=0, microsecond=0
    )
    return max(60.0, (next_mid - cur).total_seconds())


def classify_429(
    provider: str,
    headers: Mapping[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> tuple[str, float, str | None]:
    """Classify HTTP 429 into ``('RPM'|'RPD', cooldown_seconds, quota_id)`` (A6)."""
    pid = (provider or "").strip().lower()
    h = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    quota_id: str | None = None

    if pid == "groq" and h.get("x-ratelimit-remaining-requests") == "0":
        reset_s = parse_duration(h.get("x-ratelimit-reset-requests"))
        return "RPD", max(60.0, reset_s or seconds_until_midnight_utc()), "groq_rpd"

    if pid in ("proxy", "community_proxy") and h.get("x-pdm-daily-remaining") == "0":
        ra = parse_duration(h.get("retry-after")) or seconds_until_midnight_utc()
        return "RPD", max(60.0, ra), "proxy_rpd"

    if pid == "gemini" and isinstance(body, dict):
        err = body.get("error") if isinstance(body.get("error"), dict) else body
        details = err.get("details") if isinstance(err, dict) else None
        is_rpd = False
        retry_delay_s: float | None = None
        if isinstance(details, list):
            for item in details:
                if not isinstance(item, dict):
                    continue
                for viol in item.get("violations") or ():
                    if isinstance(viol, dict) and viol.get("quotaId"):
                        quota_id = str(viol["quotaId"])
                        if "PerDay" in quota_id or "Daily" in quota_id:
                            is_rpd = True
                if item.get("retryDelay"):
                    retry_delay_s = parse_duration(str(item["retryDelay"]))
        if is_rpd:
            return "RPD", seconds_until_midnight_pacific(), quota_id
        if retry_delay_s is not None:
            return "RPM", min(max(retry_delay_s, 5.0), 900.0), quota_id

    if pid == "openrouter" and h.get("x-ratelimit-remaining") == "0":
        reset_val = parse_duration(h.get("x-ratelimit-reset"))
        if reset_val and reset_val > 900.0:
            return "RPD", reset_val, "openrouter_rpd"

    if isinstance(body, dict):
        err_msg = str(body.get("message") or body.get("error") or "").lower()
        if "per day" in err_msg or "daily" in err_msg or "rpd" in err_msg:
            return "RPD", seconds_until_midnight_utc(), quota_id

    ra = (
        parse_duration(h.get("retry-after"))
        or parse_duration(h.get("x-ratelimit-reset-tokens"))
        or parse_duration(h.get("x-ratelimit-reset-requests"))
    )
    if ra is not None and ra > 1800.0:
        return "RPD", ra, quota_id
    return "RPM", min(max(ra or 30.0, 5.0), 900.0), quota_id


@dataclass(slots=True)
class EndpointSlot:
    """One dispatchable `(provider_id, key_fingerprint, model_bucket)` endpoint in a pool."""

    provider_id: str
    provider_name: str
    key_fingerprint: str
    model_bucket: str
    capability: str = CAPABILITY_VISION
    base_weight: int = 3
    current_weight: int = 0
    max_in_flight: int = 2
    in_flight: int = 0
    circuit_state: str = CIRCUIT_CLOSED
    cooldown_until: float = 0.0
    cooldown_reason: str = ""
    consecutive_failures: int = 0
    success_count: int = 0
    is_proxy: bool = False
    is_local: bool = False
    ewma_latency_s: float = 4.0
    client_ref: Any = field(default=None, repr=False)
    meta: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def slot_key(self) -> tuple[str, str, str]:
        return (self.provider_id, self.key_fingerprint, self.model_bucket)

    def effective_max_in_flight(self, now: float) -> int:
        if self.circuit_state == CIRCUIT_OPEN and now >= self.cooldown_until:
            self.circuit_state = CIRCUIT_HALF_OPEN
        if self.circuit_state == CIRCUIT_HALF_OPEN:
            return 1
        return max(1, self.max_in_flight)

    def effective_weight(self, now: float) -> int:
        if self.base_weight <= 0:
            return 0
        if self.cooldown_until > now:
            return 0
        if self.circuit_state == CIRCUIT_HALF_OPEN and self.in_flight >= 1:
            return 0
        return self.base_weight


class WeightedProviderScheduler:
    """Thread-safe Smooth Weighted Round-Robin scheduler with strict pool isolation and 0-weight cooldown."""

    def __init__(self, slots: list[EndpointSlot] | None = None) -> None:
        self._cond = threading.Condition()
        self._slots: list[EndpointSlot] = list(slots or [])
        # A5: track per-doc timeouts across distinct providers and per-provider timeouts in 60s window
        self._doc_timeout_providers: dict[int, set[str]] = {}
        self._provider_timeout_docs: dict[str, list[tuple[float, int | None]]] = {}
        # A10: shared-project 429 cluster detection
        self._recent_gemini_429s: list[tuple[float, str, str, str | None]] = []  # (ts, bucket, key_fp, quota_id)
        self._shared_project_clusters: list[tuple[set[str], float]] = []  # (key_fps, expires_at)

    def set_slots(self, slots: list[EndpointSlot]) -> None:
        with self._cond:
            self._slots = list(slots)
            self._cond.notify_all()

    def slots_for(self, capability: str) -> list[EndpointSlot]:
        with self._cond:
            return [s for s in self._slots if s.capability == capability]

    def _byok_or_local_status_locked(self, capability: str, now: float) -> tuple[bool, bool]:
        """Return ``(has_non_proxy_slots, all_non_proxy_hard_exhausted)`` for A8 proxy fallback rule."""
        non_proxy = [
            s for s in self._slots
            if s.capability == capability and not s.is_proxy and s.base_weight > 0
        ]
        if not non_proxy:
            return False, True
        hard_exhausted = all(
            s.cooldown_until > now and s.cooldown_reason in ("RPD", "AUTH")
            for s in non_proxy
        )
        return True, hard_exhausted

    def _eligible_pool_locked(
        self,
        capability: str,
        budget: AttemptBudget | None,
        now: float,
    ) -> list[EndpointSlot]:
        tried = budget.tried if budget is not None else set()
        has_personal, personal_hard_exhausted = self._byok_or_local_status_locked(
            capability, now
        )
        pool: list[EndpointSlot] = []
        for s in self._slots:
            if s.capability != capability or s.base_weight <= 0:
                continue
            if s.slot_key in tried:
                continue
            if s.is_proxy and has_personal and not personal_hard_exhausted:
                continue
            pool.append(s)
        return pool

    def has_ready_slot(self, capability: str = CAPABILITY_VISION) -> bool:
        now = time.monotonic()
        with self._cond:
            pool = self._eligible_pool_locked(capability, None, now)
            return any(
                s.cooldown_until <= now and s.in_flight < s.effective_max_in_flight(now)
                for s in pool
            )

    def earliest_ready_in(self, capability: str = CAPABILITY_VISION) -> tuple[float | None, bool]:
        """Return ``(seconds_until_ready, all_daily_exhausted)`` across eligible capability slots."""
        now = time.monotonic()
        with self._cond:
            pool = [s for s in self._slots if s.capability == capability and s.base_weight > 0]
            if not pool:
                return None, False
            if any(s.cooldown_until <= now for s in pool):
                return 0.0, False
            waits = [max(0.0, s.cooldown_until - now) for s in pool]
            all_rpd = all(s.cooldown_reason in ("RPD", "AUTH") for s in pool)
            return (min(waits) if waits else None), all_rpd

    def acquire(
        self,
        capability: str,
        budget: AttemptBudget,
        cancellation_token: Any | None = None,
        *,
        max_inline_wait_s: float = MAX_INLINE_WAIT_S,
    ) -> EndpointSlot:
        """Acquire highest-priority ready slot via Smooth WRR, never mixing pools or blocking indefinitely."""
        with self._cond:
            while True:
                if cancellation_token is not None and (
                    getattr(cancellation_token, "should_stop", lambda: False)()
                    or cancellation_token.is_cancelled()
                ):
                    raise OperationCancelled("Đã hủy tác vụ AI theo yêu cầu.")
                if budget.exhausted():
                    earliest, all_rpd = self.earliest_ready_in(capability)
                    raise AllSlotsCoolingDown(
                        earliest,
                        all_daily_exhausted=all_rpd,
                        message="Đã đạt giới hạn số lần thử tối đa cho tài liệu này.",
                    )

                now = time.monotonic()
                pool = self._eligible_pool_locked(capability, budget, now)
                if not pool:
                    earliest, all_rpd = self.earliest_ready_in(capability)
                    raise AllSlotsCoolingDown(earliest, all_daily_exhausted=all_rpd)

                ready = [
                    s
                    for s in pool
                    if s.cooldown_until <= now and s.in_flight < s.effective_max_in_flight(now)
                ]
                if ready:
                    total = sum(s.base_weight for s in ready)
                    for s in ready:
                        s.current_weight += s.base_weight
                    best = max(ready, key=lambda s: s.current_weight)
                    best.current_weight -= total
                    best.in_flight += 1
                    budget.tried.add(best.slot_key)
                    budget.attempts += 1
                    return best

                busy = any(s.cooldown_until <= now for s in pool)
                waits = [max(0.0, s.cooldown_until - now) for s in pool if s.cooldown_until > now]
                earliest = 0.0 if busy else (min(waits) if waits else None)
                remaining = budget.remaining_seconds()
                if earliest is None or earliest > min(remaining, max_inline_wait_s):
                    all_rpd = all(
                        s.cooldown_until > now and s.cooldown_reason in ("RPD", "AUTH")
                        for s in pool
                    )
                    raise AllSlotsCoolingDown(earliest, all_daily_exhausted=all_rpd)

                wait_slice = min(max(earliest, 0.05), 0.35, remaining)
                self._cond.wait(timeout=wait_slice)

    def release(self, slot: EndpointSlot) -> None:
        with self._cond:
            slot.in_flight = max(0, slot.in_flight - 1)
            self._cond.notify_all()

    def record_success(self, slot: EndpointSlot, *, latency_s: float | None = None) -> None:
        with self._cond:
            slot.circuit_state = CIRCUIT_CLOSED
            slot.cooldown_until = 0.0
            slot.cooldown_reason = ""
            slot.consecutive_failures = 0
            slot.success_count += 1
            if latency_s is not None and latency_s > 0.0:
                slot.ewma_latency_s = 0.3 * latency_s + 0.7 * slot.ewma_latency_s
                if slot.is_local:
                    # D7: Adaptive Ollama weight from measured EWMA latency
                    adaptive = int(round(5.0 * 8.0 / max(1.0, slot.ewma_latency_s)))
                    slot.base_weight = max(1, min(5, adaptive))
            self._cond.notify_all()

    def _cluster_for_key_locked(self, key_fp: str, now: float) -> set[str]:
        self._shared_project_clusters = [
            (fps, exp) for fps, exp in self._shared_project_clusters if exp > now
        ]
        merged: set[str] = {key_fp}
        for fps, _ in self._shared_project_clusters:
            if key_fp in fps:
                merged |= fps
        return merged

    def record_failure(
        self,
        slot: EndpointSlot,
        *,
        kind: str,
        cooldown_s: float | None = None,
        doc_id: int | None = None,
        quota_id: str | None = None,
    ) -> None:
        """Apply 0-weight cooldown, half-open doubling, poison-doc guard (A5), and A10 clustering."""
        now = time.monotonic()
        with self._cond:
            if kind == "TIMEOUT" and doc_id is not None:
                doc_providers = self._doc_timeout_providers.setdefault(doc_id, set())
                doc_providers.add(slot.provider_id)
                if len(doc_providers) >= 2:
                    raise PoisonDocumentError(
                        f"Tài liệu #{doc_id} quá thời gian chờ trên nhiều AI Provider độc lập."
                    )
                recent = self._provider_timeout_docs.setdefault(slot.provider_id, [])
                recent.append((now, doc_id))
                recent[:] = [(t, d) for t, d in recent if now - t <= 60.0]
                distinct_docs = {d for _, d in recent if d is not None}
                if len(distinct_docs) < 2:
                    # Do not penalize whole provider for a single slow/complex document
                    return

            if slot.circuit_state == CIRCUIT_HALF_OPEN and cooldown_s is None:
                base_cd = max(30.0, (slot.cooldown_until - now) * 2.0 if slot.cooldown_until > now else 30.0)
            else:
                base_cd = cooldown_s

            if base_cd is None:
                step = min(4, slot.consecutive_failures)
                base_cd = min(120.0, 15.0 * (2 ** step))

            if kind in ("RPM", "TIMEOUT", "TRANSIENT"):
                base_cd = float(base_cd) * random.uniform(0.85, 1.15)
            else:
                base_cd = float(base_cd)

            slot.consecutive_failures += 1
            slot.circuit_state = CIRCUIT_OPEN
            slot.cooldown_until = now + max(1.0, base_cd)
            slot.cooldown_reason = kind
            slot.current_weight = 0

            # A10: Require >= 2 matching zero-success 429 hits within 10m + matching quotaId before grouping Gemini keys
            if slot.provider_id == "gemini" and kind in ("RPM", "RPD"):
                self._recent_gemini_429s.append(
                    (now, slot.model_bucket, slot.key_fingerprint, quota_id)
                )
                self._recent_gemini_429s = [
                    x for x in self._recent_gemini_429s if now - x[0] <= 600.0
                ]
                same_bucket_zero = [
                    x for x in self._recent_gemini_429s
                    if x[1] == slot.model_bucket
                    and x[3] == quota_id
                ]
                distinct_keys = {x[2] for x in same_bucket_zero}
                if len(distinct_keys) >= 2 and quota_id:
                    self._shared_project_clusters.append(
                        (set(distinct_keys), now + 24.0 * 3600.0)
                    )
                cluster = self._cluster_for_key_locked(slot.key_fingerprint, now)
                if len(cluster) > 1:
                    for other in self._slots:
                        if (
                            other.provider_id == "gemini"
                            and other.model_bucket == slot.model_bucket
                            and other.key_fingerprint in cluster
                        ):
                            other.circuit_state = CIRCUIT_OPEN
                            other.cooldown_until = max(other.cooldown_until, slot.cooldown_until)
                            other.cooldown_reason = kind
            self._cond.notify_all()
