"""File readiness, debounce, and Google Drive sync state classification."""

from __future__ import annotations

import errno
import os
import time
from pathlib import Path
from typing import Callable

from pdf_doc_manager.constants import (
    DEFAULT_DEBOUNCE_SECONDS,
    DEFAULT_READINESS_DELAY_SECONDS,
    DEFAULT_READINESS_RETRIES,
)
from pdf_doc_manager.domain.enums import FileSyncState
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    AttributeGetter,
    is_cloud_online_only,
    is_network_or_cloud_stream_path,
    to_windows_long_path,
)

# Windows sharing / lock error codes
_WIN_LOCK_ERRNOS = {errno.EACCES, errno.EPERM, errno.EBUSY}
_WIN_LOCK_WINERRORS = {5, 32, 33}

# Temporary/partial sync filename suffixes used by sync clients
_SYNCING_TEMP_SUFFIXES = (".tmp", ".crdownload", ".part", ".gdownload")


class DebounceTracker:
    """Tracks filesystem event timestamps to enforce a 3-5 second debounce window."""

    def __init__(
        self,
        debounce_seconds: float = DEFAULT_DEBOUNCE_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.debounce_seconds = debounce_seconds
        self._clock = clock or time.monotonic
        self._last_seen: dict[str, float] = {}

    def record_event(self, file_path: Path) -> None:
        self._last_seen[str(file_path)] = self._clock()

    def is_debounced(self, file_path: Path) -> bool:
        key = str(file_path)
        last = self._last_seen.get(key)
        if last is None:
            return True
        return (self._clock() - last) >= self.debounce_seconds

    def clear(self, file_path: Path) -> None:
        self._last_seen.pop(str(file_path), None)


class FileReadinessChecker:
    """Classifies files into READY, SYNCING, ONLINE_ONLY, LOCKED, ERROR, or MISSING."""

    def __init__(
        self,
        *,
        retries: int = DEFAULT_READINESS_RETRIES,
        retry_delay_seconds: float = DEFAULT_READINESS_DELAY_SECONDS,
        stability_probe_delay_seconds: float = 0.05,
        attr_getter: AttributeGetter | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.retries = max(1, retries)
        self.retry_delay_seconds = max(0.0, retry_delay_seconds)
        self.stability_probe_delay_seconds = max(0.0, stability_probe_delay_seconds)
        self.attr_getter = attr_getter
        self._sleep = sleep_fn or time.sleep

    def classify(
        self,
        file_path: Path,
        *,
        debounce_tracker: DebounceTracker | None = None,
        probe_read: bool | None = None,
    ) -> tuple[FileSyncState, int, int, str | None]:
        """Classify file sync state safely without modifying or auto-downloading cloud files.

        Returns (sync_state, file_size, mtime_ns, detail_message).
        """
        os_path = to_windows_long_path(file_path)
        if not os.path.exists(os_path):
            return (
                FileSyncState.MISSING,
                0,
                0,
                "Không tìm thấy tệp trên ổ đĩa.",
            )

        lower_name = file_path.name.lower()
        if lower_name.startswith("~$") or lower_name.endswith(_SYNCING_TEMP_SUFFIXES):
            return (
                FileSyncState.SYNCING,
                0,
                0,
                "Tệp tạm đang trong quá trình đồng bộ.",
            )

        # Check Windows/Google Drive cloud-only attributes BEFORE opening the file
        if is_cloud_online_only(file_path, attr_getter=self.attr_getter):
            try:
                st = os.stat(os_path)
                size, mtime_ns = st.st_size, st.st_mtime_ns
            except OSError:
                size, mtime_ns = 0, 0
            return (
                FileSyncState.ONLINE_ONLY,
                size,
                mtime_ns,
                "Tệp chỉ nằm trên Google Drive cloud (chưa tải về máy).",
            )

        if debounce_tracker is not None and not debounce_tracker.is_debounced(file_path):
            return (
                FileSyncState.SYNCING,
                0,
                0,
                "Đang chờ hết thời gian debounce đồng bộ.",
            )

        should_probe = (
            not is_network_or_cloud_stream_path(file_path)
            if probe_read is None
            else bool(probe_read)
        )
        if not should_probe:
            # Skip synchronous open('rb').read(1) on Google DriveFS Stream / network shares to avoid hydrating GBs into C: cache
            try:
                st_stream = os.stat(os_path)
                return (FileSyncState.READY, st_stream.st_size, st_stream.st_mtime_ns, None)
            except FileNotFoundError:
                return (FileSyncState.MISSING, 0, 0, "Tệp không còn tồn tại.")
            except PermissionError as exc:
                return (FileSyncState.LOCKED, 0, 0, f"Không có quyền truy cập tệp: {exc}")
            except OSError as exc:
                return (FileSyncState.ERROR, 0, 0, f"Lỗi truy cập thông tin tệp: {exc}")

        last_error: OSError | None = None
        for attempt in range(self.retries):
            try:
                stat1 = os.stat(os_path)
            except FileNotFoundError:
                return (FileSyncState.MISSING, 0, 0, "Tệp không còn tồn tại.")
            except PermissionError as exc:
                return (FileSyncState.LOCKED, 0, 0, f"Không có quyền truy cập tệp: {exc}")
            except OSError as exc:
                return (FileSyncState.ERROR, 0, 0, f"Lỗi truy cập thông tin tệp: {exc}")

            if self.stability_probe_delay_seconds > 0:
                self._sleep(self.stability_probe_delay_seconds)

            try:
                stat2 = os.stat(os_path)
            except FileNotFoundError:
                return (FileSyncState.MISSING, 0, 0, "Tệp bị gỡ trong lúc kiểm tra.")
            except OSError as exc:
                return (FileSyncState.ERROR, 0, 0, f"Lỗi kiểm tra độ ổn định tệp: {exc}")

            if stat1.st_size != stat2.st_size or stat1.st_mtime_ns != stat2.st_mtime_ns:
                if attempt < self.retries - 1 and self.retry_delay_seconds > 0:
                    self._sleep(self.retry_delay_seconds)
                    continue
                return (
                    FileSyncState.SYNCING,
                    stat2.st_size,
                    stat2.st_mtime_ns,
                    "Kích thước hoặc thời gian sửa đổi đang thay đổi (đang đồng bộ).",
                )

            # Verify read-only open succeeds without file lock
            try:
                with open(os_path, "rb") as handle:
                    handle.read(1)
                return (FileSyncState.READY, stat2.st_size, stat2.st_mtime_ns, None)
            except FileNotFoundError:
                return (FileSyncState.MISSING, 0, 0, "Tệp không còn tồn tại.")
            except OSError as exc:
                last_error = exc
                winerror = getattr(exc, "winerror", None)
                if exc.errno in _WIN_LOCK_ERRNOS or winerror in _WIN_LOCK_WINERRORS:
                    if attempt < self.retries - 1 and self.retry_delay_seconds > 0:
                        self._sleep(self.retry_delay_seconds)
                        continue
                    return (
                        FileSyncState.LOCKED,
                        stat2.st_size,
                        stat2.st_mtime_ns,
                        f"Tệp đang bị khóa bởi tiến trình khác: {exc}",
                    )
                return (
                    FileSyncState.ERROR,
                    stat2.st_size,
                    stat2.st_mtime_ns,
                    f"Lỗi đọc tệp: {exc}",
                )

        return (
            FileSyncState.LOCKED,
            0,
            0,
            f"Tệp chưa sẵn sàng sau {self.retries} lần thử: {last_error}",
        )
