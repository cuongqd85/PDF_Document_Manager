"""Background QThread + ThreadPoolExecutor(max_workers=4) API Key Validation Worker (zero UI freeze)."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from PySide6.QtCore import QThread, Signal

from pdf_doc_manager.infrastructure.concurrency import get_default_pool_manager

from pdf_doc_manager.config import AiConfig, AiProviderEntry, parse_api_keys
from pdf_doc_manager.constants import AUTO_MODEL_ROUTING_MODE, DEFAULT_GEMINI_MODEL
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    API_TEST_TIMEOUT_SECONDS,
    GeminiVisionClient,
)
from pdf_doc_manager.infrastructure.ai.multi_provider_client import (
    OpenAICompatibleClient,
)
from pdf_doc_manager.infrastructure.ai.quota_tracker import (
    STATUS_BILLING_REQUIRED,
    STATUS_ERROR,
    STATUS_PROXY_READY,
    STATUS_RATE_LIMITED,
    STATUS_READY,
    STATUS_READY_TEXT_ONLY,
    STATUS_READY_VISION,
    ApiKeyQuotaTracker,
    get_quota_tracker,
    mask_key_short,
)
from pdf_doc_manager.infrastructure.security.secret_scrubber import scrub_secret_text


@dataclass(slots=True)
class KeyCheckTarget:
    """One API key scheduled for live non-blocking validation (secrets omitted from repr, C6)."""

    row_index: int
    provider_id: str
    provider_name: str
    api_key: str = field(repr=False)
    provider_entry: AiProviderEntry | None = field(default=None, repr=False)


@dataclass(slots=True)
class KeyCheckOutcome:
    """Incremental per-key check result emitted by `ApiKeyCheckWorker.key_checked` (secrets omitted from repr, C6)."""

    row_index: int
    provider_id: str
    provider_name: str
    api_key: str = field(repr=False)
    masked_key: str
    ok: bool
    status_label: str
    model: str
    message: str


KeyCheckFn = Callable[[KeyCheckTarget], KeyCheckOutcome]


def build_key_check_targets(
    gemini_keys: list[str] | str,
    provider_entries: list[AiProviderEntry] | None = None,
) -> list[KeyCheckTarget]:
    """Parse and deduplicate 100% of pasted Gemini & external provider keys (NO slice cap)."""
    targets: list[KeyCheckTarget] = []
    idx = 0
    for key in parse_api_keys(gemini_keys):
        targets.append(
            KeyCheckTarget(
                row_index=idx,
                provider_id="gemini",
                provider_name="Google Gemini",
                api_key=key,
                provider_entry=None,
            )
        )
        idx += 1

    for entry in provider_entries or []:
        if not entry.requires_api_key and not entry.api_keys:
            targets.append(
                KeyCheckTarget(
                    row_index=idx,
                    provider_id=entry.id,
                    provider_name=entry.name,
                    api_key="",
                    provider_entry=entry,
                )
            )
            idx += 1
        else:
            for key in parse_api_keys(entry.api_keys):
                targets.append(
                    KeyCheckTarget(
                        row_index=idx,
                        provider_id=entry.id,
                        provider_name=entry.name,
                        api_key=key,
                        provider_entry=entry,
                    )
                )
                idx += 1
    return targets


class ApiKeyCheckWorker(QThread):
    """Non-blocking background QThread validating 100% of API keys with ThreadPoolExecutor(max_workers=4).

    Signals:
        key_checked(KeyCheckOutcome): Emitted incrementally as each individual key finishes checking.
        summary_ready(list[KeyCheckOutcome]): Emitted with all results ordered by row_index right before `finished`.
    """

    key_checked = Signal(object)
    summary_ready = Signal(list)

    def __init__(
        self,
        targets: list[KeyCheckTarget],
        *,
        gemini_model: str = DEFAULT_GEMINI_MODEL,
        model_routing_mode: str = AUTO_MODEL_ROUTING_MODE,
        timeout_seconds: int = API_TEST_TIMEOUT_SECONDS,
        max_workers: int = 4,
        verify_vision_canary: bool = True,
        check_fn: KeyCheckFn | None = None,
        quota_tracker: ApiKeyQuotaTracker | None = None,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self.targets = list(targets)
        self.gemini_model = (gemini_model or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
        self.model_routing_mode = model_routing_mode or AUTO_MODEL_ROUTING_MODE
        self.timeout_seconds = max(3, int(timeout_seconds or API_TEST_TIMEOUT_SECONDS))
        self.max_workers = max(1, min(4, int(max_workers or 4)))
        self.verify_vision_canary = bool(verify_vision_canary)
        self._check_fn = check_fn
        self._tracker = quota_tracker or get_quota_tracker()
        self._cancel_event = threading.Event()
        self.outcomes: list[KeyCheckOutcome] = []

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def _check_one(self, target: KeyCheckTarget) -> KeyCheckOutcome:
        if self._cancel_event.is_set():
            return KeyCheckOutcome(
                row_index=target.row_index,
                provider_id=target.provider_id,
                provider_name=target.provider_name,
                api_key=target.api_key,
                masked_key=mask_key_short(target.api_key),
                ok=False,
                status_label=STATUS_ERROR,
                model="",
                message="Đã hủy kiểm tra.",
            )

        if self._check_fn is not None:
            out = self._check_fn(target)
        elif target.provider_id == "gemini":
            cfg = AiConfig(
                enabled=True,
                api_keys=[target.api_key],
                model=self.gemini_model,
                model_routing_mode=self.model_routing_mode,
                timeout_seconds=max(5, self.timeout_seconds),
            )
            st = GeminiVisionClient(cfg, max_429_retries=0).test_connection(
                timeout_seconds=self.timeout_seconds
            )
            if st.ok:
                status_lbl = STATUS_READY_VISION
            elif "429" in st.message or "quota" in st.message.lower():
                status_lbl = STATUS_RATE_LIMITED
            else:
                status_lbl = STATUS_ERROR
            out = KeyCheckOutcome(
                row_index=target.row_index,
                provider_id="gemini",
                provider_name="Google Gemini",
                api_key=target.api_key,
                masked_key=mask_key_short(target.api_key),
                ok=st.ok,
                status_label=status_lbl,
                model=st.model,
                message=scrub_secret_text(st.message),
            )
        else:
            entry = target.provider_entry
            if entry is None:
                out = KeyCheckOutcome(
                    row_index=target.row_index,
                    provider_id=target.provider_id,
                    provider_name=target.provider_name,
                    api_key=target.api_key,
                    masked_key=mask_key_short(target.api_key),
                    ok=False,
                    status_label=STATUS_ERROR,
                    model="",
                    message="Thiếu cấu hình Provider.",
                )
            else:
                single_entry = AiProviderEntry(
                    id=entry.id,
                    name=entry.name,
                    provider_type=entry.provider_type,
                    enabled=True,
                    priority=entry.priority,
                    base_url=entry.base_url,
                    model=entry.model,
                    api_keys=[target.api_key] if target.api_key else [],
                    supports_vision=entry.supports_vision,
                    requires_api_key=entry.requires_api_key,
                )
                client = OpenAICompatibleClient(
                    single_entry,
                    timeout_seconds=self.timeout_seconds,
                )
                pst = client.test_connection(timeout_seconds=self.timeout_seconds)
                msg = scrub_secret_text(pst.message)
                ok_flag = pst.ok
                if pst.ok:
                    if not entry.supports_vision:
                        status_lbl = STATUS_READY_TEXT_ONLY
                    elif self.verify_vision_canary:
                        try:
                            canary_ok = client.verify_vision_canary(
                                timeout_seconds=self.timeout_seconds
                            )
                        except Exception:
                            canary_ok = True  # transient/timeout doesn't permanently brand text-only
                        if canary_ok:
                            status_lbl = STATUS_READY_VISION
                        else:
                            status_lbl = STATUS_READY_TEXT_ONLY
                            msg = f"{pst.model} không đọc được ảnh Canary -> tách sang Text-only."
                    else:
                        status_lbl = STATUS_READY_VISION
                elif "402" in msg or "credit" in msg.lower():
                    status_lbl = STATUS_BILLING_REQUIRED
                elif "429" in msg or "quota" in msg.lower():
                    status_lbl = STATUS_RATE_LIMITED
                else:
                    status_lbl = STATUS_ERROR
                out = KeyCheckOutcome(
                    row_index=target.row_index,
                    provider_id=entry.id,
                    provider_name=entry.name,
                    api_key=target.api_key,
                    masked_key=mask_key_short(target.api_key),
                    ok=ok_flag,
                    status_label=status_lbl,
                    model=pst.model,
                    message=msg,
                )

        # Synchronize live check result into the thread-safe per-key quota tracker
        if out.ok:
            self._tracker.record_success(
                out.provider_id,
                out.provider_name,
                out.api_key,
                count_call=False,
                status_label=out.status_label,
            )
        elif out.status_label == STATUS_RATE_LIMITED or "429" in out.message:
            self._tracker.record_rate_limit(
                out.provider_id, out.provider_name, out.api_key, out.message
            )
        elif out.status_label == STATUS_BILLING_REQUIRED:
            self._tracker.record_error(
                out.provider_id,
                out.provider_name,
                out.api_key,
                out.message,
                status_label=STATUS_BILLING_REQUIRED,
            )
        else:
            self._tracker.record_error(
                out.provider_id, out.provider_name, out.api_key, out.message
            )
        return out

    def run(self) -> None:
        if not self.targets:
            self.outcomes = []
            self.summary_ready.emit([])
            return

        results_by_idx: dict[int, KeyCheckOutcome] = {}
        pool_mgr = get_default_pool_manager()

        class _EventToken:
            def __init__(self, ev: threading.Event) -> None:
                self._ev = ev

            def should_stop(self) -> bool:
                return self._ev.is_set()

        def _on_key_done(target: KeyCheckTarget, fut: Any) -> None:
            try:
                outcome = fut.result()
            except Exception as exc:
                outcome = KeyCheckOutcome(
                    row_index=target.row_index,
                    provider_id=target.provider_id,
                    provider_name=target.provider_name,
                    api_key=target.api_key,
                    masked_key=mask_key_short(target.api_key),
                    ok=False,
                    status_label=STATUS_ERROR,
                    model="",
                    message=str(exc),
                )
                self._tracker.record_error(
                    outcome.provider_id,
                    outcome.provider_name,
                    outcome.api_key,
                    outcome.message,
                )
            results_by_idx[outcome.row_index] = outcome
            if not self._cancel_event.is_set():
                self.key_checked.emit(outcome)

        pool_mgr.run_bounded(
            self.targets,
            self._check_one,
            max_concurrency=self.max_workers,
            category="general",
            token=_EventToken(self._cancel_event),
            on_done=_on_key_done,
        )

        ordered = [results_by_idx[i] for i in sorted(results_by_idx)]
        self.outcomes = ordered
        if not self._cancel_event.is_set():
            self.summary_ready.emit(ordered)
