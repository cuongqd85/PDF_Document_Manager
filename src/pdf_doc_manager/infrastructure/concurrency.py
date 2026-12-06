"""Shared 3-tier DAG worker pool manager preventing thread churn and nested pool deadlocks."""

from __future__ import annotations

import contextlib
import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any, Callable, Iterable, TypeVar

from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("infra.concurrency")

T = TypeVar("T")
R = TypeVar("R")

_tier_tls = threading.local()


def current_pool_tier() -> int:
    """Return the DAG tier of the current thread (0 = external, 1 = doc, 2 = crop, 3 = winrt)."""
    return int(getattr(_tier_tls, "tier", 0) or 0)


def _init_tier_thread(tier: int) -> None:
    _tier_tls.tier = tier


def _run_inline(fn: Callable[..., R], *args: Any, **kwargs: Any) -> Future[R]:
    fut: Future[R] = Future()
    fut.set_running_or_notify_cancel()
    try:
        fut.set_result(fn(*args, **kwargs))
    except Exception as exc:
        fut.set_exception(exc)
    return fut


class SharedWorkerPoolManager:
    """Strict 3-tier DAG worker pool manager (Tier-A doc -> Tier-B crop -> Tier-C winrt).

    Guarantees:
    - Zero nested starvation deadlocks: lower tiers never submit back to equal or higher tiers.
    - Structured concurrency in ``run_bounded``: never returns leaving orphan workers behind.
    - Anti head-of-line blocking: optional AI semaphore reserves Tier-A slots for short tasks.
    - Reverse-topological shutdown with bounded deadline (doc -> crop -> winrt -> WinRT loops).
    """

    def __init__(
        self,
        *,
        doc_workers: int | None = None,
        crop_workers: int = 3,
    ) -> None:
        cpu = os.cpu_count() or 4
        self._doc_workers = max(2, int(doc_workers or min(8, max(4, cpu))))
        self._crop_workers = max(1, int(crop_workers))
        self._lock = threading.Lock()
        self._idle_cond = threading.Condition(self._lock)
        self._stopping = threading.Event()
        self._executors: dict[str, ThreadPoolExecutor] = {}
        self._inflight: dict[str, set[Future[Any]]] = {
            "doc": set(),
            "crop": set(),
            "winrt": set(),
        }
        # Reserve at least 2 Tier-A threads for interactive / short tasks (Scan hash, API key check)
        ai_cap = max(1, self._doc_workers - 2) if self._doc_workers >= 4 else max(1, self._doc_workers)
        self._ai_semaphore = threading.BoundedSemaphore(ai_cap)
        self._ai_max_concurrency = ai_cap

    @property
    def doc_workers(self) -> int:
        return self._doc_workers

    @property
    def crop_workers(self) -> int:
        return self._crop_workers

    @property
    def ai_max_concurrency(self) -> int:
        return self._ai_max_concurrency

    @property
    def stopping(self) -> bool:
        return self._stopping.is_set()

    def request_stop(self) -> None:
        """Signal all loops and bounded runners to stop accepting new items immediately."""
        self._stopping.set()

    def _get_executor(self, tier_name: str) -> ThreadPoolExecutor:
        with self._lock:
            if self._stopping.is_set():
                raise RuntimeError(f"SharedWorkerPoolManager đang dừng, không nhận tác vụ '{tier_name}'.")
            ex = self._executors.get(tier_name)
            if ex is None:
                if tier_name == "doc":
                    ex = ThreadPoolExecutor(
                        max_workers=self._doc_workers,
                        thread_name_prefix="pdm-doc",
                        initializer=_init_tier_thread,
                        initargs=(1,),
                    )
                elif tier_name == "crop":
                    ex = ThreadPoolExecutor(
                        max_workers=self._crop_workers,
                        thread_name_prefix="pdm-crop",
                        initializer=_init_tier_thread,
                        initargs=(2,),
                    )
                elif tier_name == "winrt":
                    ex = ThreadPoolExecutor(
                        max_workers=1,
                        thread_name_prefix="pdm-winrt",
                        initializer=_init_tier_thread,
                        initargs=(3,),
                    )
                else:
                    raise ValueError(f"Unknown pool tier: {tier_name}")
                self._executors[tier_name] = ex
            return ex

    def _track_future(self, tier_name: str, fut: Future[Any]) -> None:
        with self._lock:
            self._inflight[tier_name].add(fut)

        def _cleanup(done_fut: Future[Any]) -> None:
            with self._lock:
                self._inflight[tier_name].discard(done_fut)
                if not any(self._inflight.values()):
                    self._idle_cond.notify_all()

        fut.add_done_callback(_cleanup)

    def submit_doc(
        self,
        fn: Callable[..., R],
        *args: Any,
        category: str = "general",
        **kwargs: Any,
    ) -> Future[R]:
        """Submit a Tier-A document-level task, executing inline if already inside Tier >= 1."""
        if current_pool_tier() >= 1 or self._stopping.is_set():
            return _run_inline(fn, *args, **kwargs)
        ex = self._get_executor("doc")
        if category == "ai":
            def _wrapped_ai() -> R:
                with self._ai_semaphore:
                    return fn(*args, **kwargs)
            fut = ex.submit(_wrapped_ai)
        else:
            fut = ex.submit(fn, *args, **kwargs)
        self._track_future("doc", fut)
        return fut

    def submit_crop(
        self,
        fn: Callable[..., R],
        *args: Any,
        **kwargs: Any,
    ) -> Future[R]:
        """Submit a Tier-B header-crop OCR task (strictly leaf relative to Tier-A)."""
        if current_pool_tier() >= 2 or self._stopping.is_set():
            return _run_inline(fn, *args, **kwargs)
        try:
            ex = self._get_executor("crop")
            fut = ex.submit(fn, *args, **kwargs)
        except RuntimeError:
            return _run_inline(fn, *args, **kwargs)
        self._track_future("crop", fut)
        return fut

    def submit_winrt_fallback(
        self,
        fn: Callable[..., R],
        *args: Any,
        **kwargs: Any,
    ) -> Future[R]:
        """Submit a Tier-C WinRT asyncio fallback task (never reuses Tier-B crop pool)."""
        if current_pool_tier() >= 3 or self._stopping.is_set():
            return _run_inline(fn, *args, **kwargs)
        try:
            ex = self._get_executor("winrt")
            fut = ex.submit(fn, *args, **kwargs)
        except RuntimeError:
            return _run_inline(fn, *args, **kwargs)
        self._track_future("winrt", fut)
        return fut

    def run_bounded(
        self,
        items: Iterable[T],
        fn: Callable[[T], R],
        *,
        max_concurrency: int,
        category: str = "general",
        token: Any | None = None,
        on_done: Callable[[T, Future[R]], None] | None = None,
        poll_s: float = 0.05,
        drain_timeout_s: float = 30.0,
    ) -> None:
        """Execute ``fn`` over ``items`` using a sliding window with structured concurrency.

        Never submits unbounded queues, honors cancellation quickly, and drains in-flight
        futures in ``finally`` before returning so no orphan tasks outlive the caller.
        """
        def _should_stop() -> bool:
            if self._stopping.is_set():
                return True
            if token is None:
                return False
            stop_fn = getattr(token, "should_stop", None)
            if callable(stop_fn) and stop_fn():
                return True
            cancel_fn = getattr(token, "is_cancelled", None)
            return bool(callable(cancel_fn) and cancel_fn())

        eff_concurrency = max(1, int(max_concurrency))
        if category == "ai":
            eff_concurrency = min(eff_concurrency, self._ai_max_concurrency)

        if eff_concurrency == 1 or current_pool_tier() >= 1:
            for item in items:
                if _should_stop():
                    break
                fut = _run_inline(fn, item)
                if on_done is not None:
                    on_done(item, fut)
            return

        source = iter(items)
        inflight: dict[Future[R], T] = {}
        try:
            while True:
                while len(inflight) < eff_concurrency and not _should_stop():
                    try:
                        item = next(source)
                    except StopIteration:
                        break
                    try:
                        fut = self.submit_doc(fn, item, category=category)
                    except RuntimeError:
                        self._stopping.set()
                        break
                    inflight[fut] = item

                if not inflight:
                    break

                done, _ = wait(
                    tuple(inflight.keys()),
                    timeout=poll_s,
                    return_when=FIRST_COMPLETED,
                )
                for fut in done:
                    item = inflight.pop(fut)
                    if on_done is not None:
                        on_done(item, fut)
                if _should_stop() and inflight:
                    for pending_fut in list(inflight.keys()):
                        if pending_fut.cancel():
                            inflight.pop(pending_fut, None)
        finally:
            if inflight:
                for pending_fut in list(inflight.keys()):
                    if pending_fut.cancel():
                        inflight.pop(pending_fut, None)
            if inflight:
                _, stuck = wait(tuple(inflight.keys()), timeout=max(0.0, drain_timeout_s))
                if stuck:
                    logger.warning(
                        "run_bounded: %d tác vụ chưa dừng sau %.1fs",
                        len(stuck),
                        drain_timeout_s,
                    )

    def wait_idle(self, timeout_s: float = 10.0) -> bool:
        """Wait until all tiers have zero in-flight futures (e.g. before DB Restore)."""
        deadline = time.monotonic() + max(0.0, timeout_s)
        with self._lock:
            while any(self._inflight.values()):
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self._idle_cond.wait(timeout=remaining)
            return True

    def shutdown(self, *, timeout_s: float = 8.0) -> bool:
        """Shut down pools in reverse DAG order (Tier-A -> Tier-B -> Tier-C) with deadline."""
        self.request_stop()
        deadline = time.monotonic() + max(0.0, timeout_s)
        all_ok = True

        for tier_name in ("doc", "crop", "winrt"):
            with self._lock:
                ex = self._executors.pop(tier_name, None)
                pending = set(self._inflight[tier_name])
            if ex is None:
                continue
            try:
                ex.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                ex.shutdown(wait=False)
            if pending:
                remaining = max(0.0, deadline - time.monotonic())
                _, not_done = wait(pending, timeout=remaining)
                if not_done:
                    all_ok = False
                    logger.warning(
                        "Pool '%s' còn %d tác vụ chưa hoàn tất khi hết hạn shutdown.",
                        tier_name,
                        len(not_done),
                    )

        # Explicitly close registered WinRT thread-local asyncio loops after workers finish
        with contextlib.suppress(Exception):
            from pdf_doc_manager.infrastructure.ocr.winrt_engine import close_all_winrt_loops

            close_all_winrt_loops()

        return all_ok


_DEFAULT_POOL_LOCK = threading.Lock()
_DEFAULT_POOL_MANAGER: SharedWorkerPoolManager | None = None


def get_default_pool_manager() -> SharedWorkerPoolManager:
    """Return a lazily initialized process-wide SharedWorkerPoolManager for standalone callers."""
    global _DEFAULT_POOL_MANAGER
    with _DEFAULT_POOL_LOCK:
        if _DEFAULT_POOL_MANAGER is None or _DEFAULT_POOL_MANAGER.stopping:
            _DEFAULT_POOL_MANAGER = SharedWorkerPoolManager()
        return _DEFAULT_POOL_MANAGER


def set_default_pool_manager(manager: SharedWorkerPoolManager | None) -> None:
    """Bind or clear the process-wide default SharedWorkerPoolManager (used by AppContext/tests)."""
    global _DEFAULT_POOL_MANAGER
    with _DEFAULT_POOL_LOCK:
        _DEFAULT_POOL_MANAGER = manager


def shutdown_default_pool_manager(*, timeout_s: float = 6.0) -> bool:
    """Shut down and clear the process-wide SharedWorkerPoolManager if initialized."""
    global _DEFAULT_POOL_MANAGER
    with _DEFAULT_POOL_LOCK:
        mgr = _DEFAULT_POOL_MANAGER
        _DEFAULT_POOL_MANAGER = None
    if mgr is None:
        return True
    return mgr.shutdown(timeout_s=timeout_s)
