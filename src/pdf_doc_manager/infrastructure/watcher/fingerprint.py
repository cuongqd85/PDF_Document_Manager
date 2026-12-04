"""File fingerprinting and SHA-256 hashing utilities (strictly read-only)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from pdf_doc_manager.domain.enums import FileSyncState
from pdf_doc_manager.domain.models import FileFingerprint
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import to_windows_long_path


def compute_fast_fingerprint(file_path: Path) -> FileFingerprint:
    """Capture filesystem size and mtime_ns without reading file contents."""
    stat = os.stat(to_windows_long_path(file_path))
    return FileFingerprint(
        file_path=file_path,
        file_size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
    )


def is_file_unchanged(
    existing_size: int,
    existing_mtime_ns: int,
    current_fingerprint: FileFingerprint,
) -> bool:
    """Return True if size and mtime_ns match previously indexed values."""
    return (
        existing_size == current_fingerprint.file_size
        and existing_mtime_ns == current_fingerprint.mtime_ns
    )


def compute_sha256(
    file_path: Path,
    *,
    sync_state: FileSyncState = FileSyncState.READY,
    chunk_size: int = 1024 * 1024,
) -> str:
    """Compute SHA-256 hash using read-only streaming.

    Refuses to read files whose sync_state is not READY (e.g. ONLINE_ONLY, SYNCING).
    """
    if sync_state != FileSyncState.READY:
        raise RuntimeError(
            f"Không tính SHA-256 cho tệp ở trạng thái {sync_state.value}: {file_path}"
        )

    hasher = hashlib.sha256()
    with open(to_windows_long_path(file_path), "rb") as stream:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()
