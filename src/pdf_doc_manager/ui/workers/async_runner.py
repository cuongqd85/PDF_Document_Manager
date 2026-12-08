"""Non-blocking QThreadPool task runner and widget update batching utilities for PySide6 UI."""

from __future__ import annotations

from contextlib import contextmanager
import threading
from typing import Any, Callable, Iterator

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid as is_qobject_valid

MAX_UI_BATCH_ROWS = 100


@contextmanager
def suspend_widget_updates(*widgets: QWidget) -> Iterator[None]:
    """Temporarily disable widget repaints/relayouts during bulk row updates."""
    valid_widgets = [w for w in widgets if w is not None and is_qobject_valid(w)]
    for w in valid_widgets:
        w.setUpdatesEnabled(False)
    try:
        yield
    finally:
        for w in reversed(valid_widgets):
            if is_qobject_valid(w):
                w.setUpdatesEnabled(True)


class _RunnableSignals(QObject):
    """Qt signal carrier emitted from QRunnable worker threads to the main GUI thread."""

    completed = Signal(int, bool, object, str)


class UiQueryRunnable(QRunnable):
    """Lightweight QRunnable executing a read/render callable on QThreadPool."""

    def __init__(
        self,
        seq: int,
        fn: Callable[[], Any],
        is_cancelled: Callable[[int], bool] | None = None,
    ) -> None:
        super().__init__()
        # Python keeps ownership (see _LIVE_RUNNABLES): with autoDelete=True Qt could free the C++
        # runnable (and its signal carrier) while a queued `completed` signal is still pending,
        # which intermittently crashed with an access violation.
        self.setAutoDelete(False)
        self.seq = seq
        self._fn = fn
        self._is_cancelled = is_cancelled
        self.signals = _RunnableSignals()

    def run(self) -> None:
        if self._is_cancelled is not None and self._is_cancelled(self.seq):
            try:
                self.signals.completed.emit(self.seq, False, None, "CANCELLED")
            except RuntimeError:
                pass
            return
        try:
            result = self._fn()
        except Exception as exc:
            try:
                self.signals.completed.emit(self.seq, False, None, str(exc))
            except RuntimeError:
                pass
            return
        try:
            self.signals.completed.emit(self.seq, True, result, "")
        except RuntimeError:
            pass


_SHARED_UI_POOL_LOCK = threading.Lock()
_SHARED_UI_POOL: QThreadPool | None = None

# Strong references to in-flight runnables, released one event-loop turn AFTER their completion
# slot ran. Kept module-level so a view destroyed mid-load cannot free a running runnable.
_LIVE_RUNNABLES_LOCK = threading.Lock()
_LIVE_RUNNABLES: set[UiQueryRunnable] = set()


def _retain_runnable(runnable: UiQueryRunnable) -> None:
    with _LIVE_RUNNABLES_LOCK:
        _LIVE_RUNNABLES.add(runnable)


def _release_runnable_later(runnable: UiQueryRunnable) -> None:
    def _drop() -> None:
        with _LIVE_RUNNABLES_LOCK:
            _LIVE_RUNNABLES.discard(runnable)

    QTimer.singleShot(0, _drop)


def get_ui_thread_pool() -> QThreadPool:
    """Return dedicated QThreadPool for UI data loading and PDF page rendering."""
    global _SHARED_UI_POOL
    with _SHARED_UI_POOL_LOCK:
        if _SHARED_UI_POOL is None or not is_qobject_valid(_SHARED_UI_POOL):
            pool = QThreadPool()
            pool.setMaxThreadCount(4)
            pool.setExpiryTimeout(10_000)
            _SHARED_UI_POOL = pool
        return _SHARED_UI_POOL


def wait_ui_thread_pool_done(timeout_ms: int = 3000) -> bool:
    """Wait for active QThreadPool UI runnables to complete cleanly."""
    with _SHARED_UI_POOL_LOCK:
        pool = _SHARED_UI_POOL
    if pool is not None and is_qobject_valid(pool):
        return bool(pool.waitForDone(timeout_ms))
    return True


class UiTaskSlot(QObject):
    """Serializes latest-wins async loads for a single UI view/channel on QThreadPool."""

    def __init__(
        self,
        owner: QWidget,
        *,
        pool: QThreadPool | None = None,
    ) -> None:
        super().__init__(owner)
        self._owner = owner
        self._pool = pool or get_ui_thread_pool()
        self._lock = threading.Lock()
        self._seq = 0
        self._active_seq: int | None = None
        self._closed = False
        self._active_runnables: dict[int, UiQueryRunnable] = {}

    @property
    def pool(self) -> QThreadPool:
        return self._pool

    def is_loading(self) -> bool:
        with self._lock:
            return self._active_seq is not None and not self._closed

    def cancel_pending(self) -> None:
        with self._lock:
            self._seq += 1
            self._active_seq = None

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            self._seq += 1
            self._active_seq = None

    def _is_stale(self, seq: int) -> bool:
        with self._lock:
            return self._closed or seq != self._seq

    def submit(
        self,
        work_fn: Callable[[], Any],
        on_success: Callable[[Any], None],
        on_error: Callable[[str], None] | None = None,
    ) -> int:
        """Enqueue `work_fn` on QThreadPool; only the most recent submission invokes `on_success`."""
        with self._lock:
            if self._closed:
                return self._seq
            self._seq += 1
            seq = self._seq
            self._active_seq = seq

        runnable = UiQueryRunnable(seq, work_fn, is_cancelled=self._is_stale)
        with self._lock:
            self._active_runnables[seq] = runnable
        _retain_runnable(runnable)

        def _handle_completed(
            done_seq: int,
            ok: bool,
            payload: object,
            err_msg: str,
        ) -> None:
            with self._lock:
                done_runnable = self._active_runnables.pop(done_seq, None)
                stale = self._closed or done_seq != self._seq
                if done_seq == self._active_seq:
                    self._active_seq = None
            _release_runnable_later(done_runnable or runnable)
            if stale or not is_qobject_valid(self._owner):
                return
            if ok:
                on_success(payload)
            elif err_msg != "CANCELLED" and on_error is not None:
                on_error(err_msg)

        runnable.signals.completed.connect(
            _handle_completed, Qt.ConnectionType.QueuedConnection
        )
        self._pool.start(runnable)
        return seq
