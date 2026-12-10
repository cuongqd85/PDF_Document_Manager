"""Recursive PDF directory scanner respecting exclude patterns and Google Drive states."""

from __future__ import annotations

import fnmatch
import os
import time
from pathlib import Path
from typing import Any, Callable

from pdf_doc_manager.domain.enums import FileSyncState
from pdf_doc_manager.domain.models import FileDiscoveryEntry
from pdf_doc_manager.infrastructure.watcher.file_readiness import (
    DebounceTracker,
    FileReadinessChecker,
)
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    is_network_or_cloud_stream_path,
    normalize_scan_root,
    strip_windows_long_path_prefix,
    to_windows_long_path,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("watcher.scanner")

DEFAULT_EXCLUDE_PATTERNS: tuple[str, ...] = (
    "~$*",
    "*.tmp",
    ".git",
    "__pycache__",
)


class FolderScanner:
    """Scans configured directories recursively for PDFs in strict read-only mode."""

    def __init__(
        self,
        readiness_checker: FileReadinessChecker | None = None,
        debounce_tracker: DebounceTracker | None = None,
    ) -> None:
        self.readiness_checker = readiness_checker or FileReadinessChecker()
        self.debounce_tracker = debounce_tracker

    @staticmethod
    def _matches_exclude(name: str, rel_path: str, patterns: list[str]) -> bool:
        norm_rel = rel_path.replace("\\", "/")
        for pat in patterns:
            clean = pat.strip()
            if not clean:
                continue
            if fnmatch.fnmatch(name.lower(), clean.lower()) or fnmatch.fnmatch(
                norm_rel.lower(), clean.lower()
            ):
                return True
        return False

    def scan_folder(
        self,
        root_path: Path,
        *,
        exclude_patterns: list[str] | None = None,
        cancellation_token: object | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> list[FileDiscoveryEntry]:
        """Recursively discover .pdf files under root_path without modifying any files."""
        resolved_root = normalize_scan_root(root_path)
        walk_root = to_windows_long_path(resolved_root)
        if not os.path.exists(walk_root) or not os.path.isdir(walk_root):
            raise FileNotFoundError(
                f"Thư mục quét không tồn tại hoặc không hợp lệ: {resolved_root}"
            )

        patterns = list(DEFAULT_EXCLUDE_PATTERNS)
        if exclude_patterns:
            patterns.extend(exclude_patterns)

        should_probe_read = not is_network_or_cloud_stream_path(resolved_root)
        entries: list[FileDiscoveryEntry] = []
        is_cancel_fn = (
            getattr(cancellation_token, "is_cancelled", None)
            if cancellation_token is not None
            else None
        )
        last_progress_emit = 0.0

        for dirpath, dirnames, filenames in os.walk(walk_root, topdown=True):
            if callable(is_cancel_fn) and is_cancel_fn():
                break
            clean_dir = strip_windows_long_path_prefix(dirpath)
            current_dir = Path(clean_dir)
            rel_dir = (
                "."
                if current_dir == resolved_root
                else str(current_dir.relative_to(resolved_root))
            )

            # Prune excluded subdirectories in-place so os.walk skips them
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not self._matches_exclude(
                    d,
                    d if rel_dir == "." else f"{rel_dir}/{d}",
                    patterns,
                )
            )

            for filename in sorted(filenames):
                if callable(is_cancel_fn) and is_cancel_fn():
                    break
                if not filename.lower().endswith(".pdf"):
                    continue
                full_path = current_dir / filename
                rel_path = str(full_path.relative_to(resolved_root))
                if self._matches_exclude(filename, rel_path, patterns):
                    continue

                sync_state, size, mtime_ns, detail = self.readiness_checker.classify(
                    full_path,
                    debounce_tracker=self.debounce_tracker,
                    probe_read=should_probe_read,
                )
                if sync_state != FileSyncState.READY:
                    logger.info(
                        "Phát hiện PDF trạng thái %s (%s): %s",
                        sync_state.value,
                        detail or "",
                        full_path,
                    )

                entries.append(
                    FileDiscoveryEntry(
                        file_path=full_path,
                        relative_path=rel_path,
                        file_name=filename,
                        sync_state=sync_state,
                        file_size=size,
                        mtime_ns=mtime_ns,
                        error_message=detail,
                    )
                )
                if progress_callback is not None:
                    now_perf = time.perf_counter()
                    if len(entries) == 1 or len(entries) % 25 == 0 or (now_perf - last_progress_emit) >= 0.35:
                        last_progress_emit = now_perf
                        try:
                            progress_callback(
                                {
                                    "stage": "discovering",
                                    "discovered": len(entries),
                                    "current_file": filename,
                                }
                            )
                        except Exception:
                            pass

        return entries
