"""Task-Aware Dynamic Model Router with live Gemini model discovery and deprecation filtering."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Iterable

from pdf_doc_manager.constants import (
    AUTO_MODEL_ROUTING_MODE,
    CONNECTION_TEST_FALLBACK_MODELS,
    DEFAULT_GEMINI_MODEL,
    DEPRECATED_GEMINI_MODEL_PREFIXES,
    FAST_SCAN_GEMINI_MODELS,
    MANUAL_MODEL_ROUTING_MODE,
    REASONING_GEMINI_MODELS,
    SUPPORTED_GEMINI_MODELS,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("infrastructure.ai.model_router")


class TaskType(str, Enum):
    """Workload classes routed to optimal Gemini models."""

    FAST_SCAN = "fast_scan"
    NON_STANDARD_CLASSIFICATION = "non_standard_classification"
    EXECUTIVE_SUMMARY = "executive_summary"
    REFERENCE_CHAIN_ANALYSIS = "reference_chain_analysis"


FAST_TASK_TYPES: frozenset[TaskType] = frozenset(
    {TaskType.FAST_SCAN, TaskType.NON_STANDARD_CLASSIFICATION}
)
REASONING_TASK_TYPES: frozenset[TaskType] = frozenset(
    {TaskType.EXECUTIVE_SUMMARY, TaskType.REFERENCE_CHAIN_ANALYSIS}
)


@dataclass(frozen=True, slots=True)
class DiscoveredModel:
    """Normalized Gemini model metadata returned by live discovery (`client.models.list()`)."""

    model_id: str
    display_name: str = ""
    supported_methods: tuple[str, ...] = ()


def normalize_model_id(raw_name: str | None) -> str:
    """Strip leading `models/` prefix and whitespace from a Gemini model identifier."""
    cleaned = (raw_name or "").strip()
    if cleaned.lower().startswith("models/"):
        cleaned = cleaned[7:]
    return cleaned.strip()


def is_deprecated_gemini_model(model_id: str | None) -> bool:
    """Return True for deprecated `gemini-2.0-*` and earlier legacy Gemini model IDs."""
    norm = normalize_model_id(model_id).lower()
    if not norm:
        return True
    return any(norm.startswith(prefix) for prefix in DEPRECATED_GEMINI_MODEL_PREFIXES)


def _coerce_task_type(task_type: str | TaskType | None) -> TaskType:
    if isinstance(task_type, TaskType):
        return task_type
    raw = (task_type or TaskType.FAST_SCAN.value).strip().lower()
    try:
        return TaskType(raw)
    except ValueError:
        return TaskType.FAST_SCAN


def _extract_model_record(item: Any) -> DiscoveredModel | None:
    if isinstance(item, DiscoveredModel):
        return item
    if isinstance(item, str):
        mid = normalize_model_id(item)
        return DiscoveredModel(model_id=mid, display_name=mid) if mid else None
    if isinstance(item, dict):
        mid = normalize_model_id(str(item.get("name") or item.get("model_id") or ""))
        if not mid:
            return None
        methods = tuple(
            str(m)
            for m in (
                item.get("supportedGenerationMethods")
                or item.get("supported_actions")
                or item.get("supported_methods")
                or ()
            )
        )
        return DiscoveredModel(
            model_id=mid,
            display_name=str(item.get("displayName") or item.get("display_name") or mid),
            supported_methods=methods,
        )
    # SDK-like object (`google.genai.types.Model` or custom namespace object)
    raw_name = getattr(item, "name", None) or getattr(item, "model_id", None)
    mid = normalize_model_id(str(raw_name or ""))
    if not mid:
        return None
    raw_methods = (
        getattr(item, "supported_generation_methods", None)
        or getattr(item, "supported_actions", None)
        or getattr(item, "supported_methods", None)
        or ()
    )
    methods = tuple(str(m) for m in raw_methods) if isinstance(raw_methods, Iterable) else ()
    disp = str(getattr(item, "display_name", None) or mid)
    return DiscoveredModel(model_id=mid, display_name=disp, supported_methods=methods)


def filter_usable_gemini_models(raw_models: Iterable[Any]) -> list[str]:
    """Filter discovered models to active, non-deprecated Gemini generateContent models."""
    usable: list[str] = []
    seen: set[str] = set()
    for item in raw_models:
        rec = _extract_model_record(item)
        if rec is None:
            continue
        mid = rec.model_id
        low = mid.lower()
        if not low.startswith("gemini-"):
            continue
        if is_deprecated_gemini_model(mid):
            continue
        if any(
            bad in low
            for bad in ("embedding", "aqa", "imagen", "veo", "tts", "audio", "robotics", "bisociative")
        ):
            continue
        if rec.supported_methods and not any(
            m.lower() in ("generatecontent", "generate_content") for m in rec.supported_methods
        ):
            continue
        if mid not in seen:
            seen.add(mid)
            usable.append(mid)
    return usable


class DynamicModelRouter:
    """Routes AI requests to optimal live-discovered Gemini models by task complexity."""

    def __init__(
        self,
        *,
        list_models_fn: Callable[[], Iterable[Any]] | None = None,
        routing_mode: str = AUTO_MODEL_ROUTING_MODE,
        manual_model: str = DEFAULT_GEMINI_MODEL,
        cache_ttl_seconds: float = 900.0,
    ) -> None:
        self._list_models_fn = list_models_fn
        rm = (routing_mode or AUTO_MODEL_ROUTING_MODE).strip().lower()
        self.routing_mode = (
            rm
            if rm in (AUTO_MODEL_ROUTING_MODE, MANUAL_MODEL_ROUTING_MODE)
            else AUTO_MODEL_ROUTING_MODE
        )
        self.manual_model = normalize_model_id(manual_model) or DEFAULT_GEMINI_MODEL
        self._cache_ttl = max(5.0, float(cache_ttl_seconds))
        self._lock = threading.Lock()
        self._cached_models: list[str] = []
        self._cache_timestamp: float = 0.0
        self._restricted_models: set[str] = set()

    def set_list_models_fn(self, fn: Callable[[], Iterable[Any]] | None) -> None:
        with self._lock:
            self._list_models_fn = fn
            self._cache_timestamp = 0.0

    def mark_model_restricted(self, model_id: str) -> None:
        """Remember a model that returned free-tier restriction / 403 / 404 so later calls skip it."""
        mid = normalize_model_id(model_id)
        if mid:
            with self._lock:
                self._restricted_models.add(mid)

    def clear_restricted_models(self) -> None:
        with self._lock:
            self._restricted_models.clear()

    def discover_models(self, *, force_refresh: bool = False) -> list[str]:
        """Discover active non-deprecated models via live `client.models.list()` with TTL cache."""
        now = time.monotonic()
        with self._lock:
            if (
                not force_refresh
                and self._cached_models
                and (now - self._cache_timestamp) < self._cache_ttl
            ):
                return list(self._cached_models)
            fn = self._list_models_fn

        if fn is None:
            return list(SUPPORTED_GEMINI_MODELS)

        try:
            raw = fn()
            filtered = filter_usable_gemini_models(raw)
        except Exception as exc:
            logger.warning("Không thể truy vấn danh sách model Gemini live: %s", exc)
            filtered = []

        if not filtered:
            filtered = list(SUPPORTED_GEMINI_MODELS)

        with self._lock:
            self._cached_models = list(filtered)
            self._cache_timestamp = time.monotonic()
        return list(filtered)

    def _preferred_for_task(self, task: TaskType) -> tuple[str, ...]:
        if task in REASONING_TASK_TYPES:
            return REASONING_GEMINI_MODELS
        return FAST_SCAN_GEMINI_MODELS

    def get_fallback_chain(
        self,
        task_type: str | TaskType = TaskType.FAST_SCAN,
        *,
        primary_override: str | None = None,
        use_live_discovery: bool = False,
    ) -> list[str]:
        """Return ordered non-deprecated model chain tailored to workload complexity."""
        task = _coerce_task_type(task_type)
        with self._lock:
            restricted = set(self._restricted_models)

        discovered: list[str] = (
            self.discover_models(force_refresh=False)
            if use_live_discovery and self._list_models_fn is not None
            else list(self._cached_models)
        )
        discovered_set = set(discovered)

        # Manual mode honors user's explicit model first (unless deprecated)
        if primary_override:
            chosen = normalize_model_id(primary_override)
            if chosen and not is_deprecated_gemini_model(chosen):
                chain = [chosen]
                for fb in self._preferred_for_task(task):
                    if fb not in chain and fb not in restricted:
                        chain.append(fb)
                return chain

        if self.routing_mode == MANUAL_MODEL_ROUTING_MODE:
            # Honor user's explicitly selected or typed custom model (e.g. gemini-2.5-flash-lite / flash-lite)
            chosen = normalize_model_id(self.manual_model) or DEFAULT_GEMINI_MODEL
            chain = [chosen]
            for fb in self._preferred_for_task(task):
                if fb not in chain and not is_deprecated_gemini_model(fb):
                    chain.append(fb)
            return chain

        preferred = self._preferred_for_task(task)
        chain = []
        if discovered_set:
            # 1. Prioritize known top models that are actually present in live discovery
            for cand in preferred:
                if cand in discovered_set and cand not in restricted and cand not in chain:
                    chain.append(cand)
            # 2. If live discovery returned newer matching family models (e.g., future gemini-4-* / flash)
            for mid in discovered:
                if mid in chain or mid in restricted:
                    continue
                low = mid.lower()
                if task in FAST_TASK_TYPES and "flash" in low:
                    chain.append(mid)
                elif task in REASONING_TASK_TYPES and (
                    "gemini-4" in low or "pro" in low or "flash" in low
                ):
                    chain.append(mid)
        # 3. Append remaining static preferred fallbacks (guaranteed non-deprecated)
        for cand in preferred:
            if cand not in chain and cand not in restricted:
                chain.append(cand)
        if not chain:
            # If every preferred model was marked restricted, fall back to safe fast defaults
            chain = list(FAST_SCAN_GEMINI_MODELS)
        return chain

    def select_model(
        self,
        task_type: str | TaskType = TaskType.FAST_SCAN,
        *,
        use_live_discovery: bool = False,
    ) -> str:
        """Select the best single primary model for `task_type`."""
        chain = self.get_fallback_chain(task_type, use_live_discovery=use_live_discovery)
        return chain[0] if chain else DEFAULT_GEMINI_MODEL


def build_connection_test_model_chain(
    selected_model: str | None = None,
    *,
    discovered_models: Iterable[str] | None = None,
) -> list[str]:
    """Build ordered connection-test model chain: selected model first, then active fallback models."""
    chain: list[str] = []
    chosen = normalize_model_id(selected_model)
    if chosen:
        chain.append(chosen)
    for fb in CONNECTION_TEST_FALLBACK_MODELS:
        if fb not in chain:
            chain.append(fb)
    if discovered_models:
        for mid in discovered_models:
            norm = normalize_model_id(mid)
            if norm and norm not in chain:
                chain.append(norm)
    return chain


def build_vertex_express_ping_chain(
    selected_model: str | None = None,
    *,
    routing_mode: str = AUTO_MODEL_ROUTING_MODE,
) -> list[str]:
    """Backward-compatible alias building ordered direct-ping model chain."""
    del routing_mode
    return build_connection_test_model_chain(selected_model)


def build_task_model_chain(
    primary_model: str | None = None,
    *,
    task_type: str | TaskType = TaskType.FAST_SCAN,
    routing_mode: str = AUTO_MODEL_ROUTING_MODE,
    discovered_models: Iterable[str] | None = None,
) -> list[str]:
    """Convenience helper building a non-deprecated task-aware fallback chain."""
    router = DynamicModelRouter(
        routing_mode=routing_mode,
        manual_model=primary_model or DEFAULT_GEMINI_MODEL,
    )
    if discovered_models is not None:
        usable = filter_usable_gemini_models(discovered_models)
        if usable:
            router._cached_models = usable
            router._cache_timestamp = time.monotonic()
    return router.get_fallback_chain(task_type)
