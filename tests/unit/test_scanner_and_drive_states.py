"""Unit tests for FolderScanner, Google Drive sync states, and fingerprinting."""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from pdf_doc_manager.domain.enums import FileSyncState
from pdf_doc_manager.infrastructure.watcher.file_readiness import (
    DebounceTracker,
    FileReadinessChecker,
)
from pdf_doc_manager.infrastructure.watcher.fingerprint import (
    compute_fast_fingerprint,
    compute_sha256,
    is_file_unchanged,
)
from pdf_doc_manager.infrastructure.watcher.scanner import FolderScanner
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    FILE_ATTRIBUTE_OFFLINE,
    FILE_ATTRIBUTE_PINNED,
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
    detect_google_drive_path,
    is_cloud_online_only,
)


def test_cloud_attribute_detection_without_opening_file(tmp_path: Path) -> None:
    p = tmp_path / "cloud.pdf"
    p.write_bytes(b"%PDF-1.4")

    assert is_cloud_online_only(p, attr_getter=lambda _: FILE_ATTRIBUTE_OFFLINE) is True
    assert (
        is_cloud_online_only(p, attr_getter=lambda _: FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)
        is True
    )
    # Pinned local files are NOT online-only
    assert (
        is_cloud_online_only(
            p, attr_getter=lambda _: FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_PINNED
        )
        is False
    )
    assert detect_google_drive_path(Path("G:/My Drive/DuAnA/CongVan")) is True
    assert detect_google_drive_path(Path("D:/LocalDocs/DuAnA")) is False


def test_readiness_checker_all_states(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ready_file = tmp_path / "ready.pdf"
    ready_file.write_bytes(b"%PDF-1.4 ready")

    online_file = tmp_path / "online.pdf"
    online_file.write_bytes(b"placeholder")

    syncing_tmp = tmp_path / "downloading.pdf.gdownload"
    syncing_tmp.write_bytes(b"partial")

    missing_file = tmp_path / "does_not_exist.pdf"

    def mock_attrs(path: Path) -> int | None:
        if path == online_file:
            return FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
        return 0

    checker = FileReadinessChecker(
        retries=1,
        retry_delay_seconds=0.0,
        stability_probe_delay_seconds=0.0,
        attr_getter=mock_attrs,
        sleep_fn=lambda _: None,
    )

    state_ready, size_r, _, _ = checker.classify(ready_file)
    assert state_ready == FileSyncState.READY
    assert size_r == len(b"%PDF-1.4 ready")

    # ONLINE_ONLY must be classified without opening the file or raising
    state_online, _, _, _ = checker.classify(online_file)
    assert state_online == FileSyncState.ONLINE_ONLY

    state_syncing_tmp, _, _, _ = checker.classify(syncing_tmp)
    assert state_syncing_tmp == FileSyncState.SYNCING

    state_missing, _, _, _ = checker.classify(missing_file)
    assert state_missing == FileSyncState.MISSING

    # Debounce window keeps recently modified file in SYNCING
    now_t = [100.0]
    tracker = DebounceTracker(debounce_seconds=4.0, clock=lambda: now_t[0])
    tracker.record_event(ready_file)
    assert checker.classify(ready_file, debounce_tracker=tracker)[0] == FileSyncState.SYNCING
    now_t[0] = 105.0
    assert checker.classify(ready_file, debounce_tracker=tracker)[0] == FileSyncState.READY

    # Mock LOCKED file (PermissionError / EACCES) and generic OSError -> ERROR
    locked_file = tmp_path / "locked.pdf"
    locked_file.write_bytes(b"%PDF-1.4 locked")
    error_file = tmp_path / "io_err.pdf"
    error_file.write_bytes(b"%PDF-1.4 err")

    real_open = open

    def fake_open(file, mode="r", *args, **kwargs):
        if Path(file) == locked_file and "b" in mode:
            raise PermissionError(errno.EACCES, "Sharing violation")
        if Path(file) == error_file and "b" in mode:
            raise OSError(errno.EIO, "Hardware I/O error")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", fake_open)
    assert checker.classify(locked_file)[0] == FileSyncState.LOCKED
    assert checker.classify(error_file)[0] == FileSyncState.ERROR


def test_fingerprint_and_sha256_blocks_non_ready(tmp_path: Path) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4 content")

    fp = compute_fast_fingerprint(pdf)
    assert is_file_unchanged(fp.file_size, fp.mtime_ns, fp) is True

    digest = compute_sha256(pdf, sync_state=FileSyncState.READY)
    assert len(digest) == 64

    with pytest.raises(RuntimeError):
        compute_sha256(pdf, sync_state=FileSyncState.ONLINE_ONLY)
    with pytest.raises(RuntimeError):
        compute_sha256(pdf, sync_state=FileSyncState.SYNCING)


def test_recursive_scanner_filters_pdfs_and_excludes(tmp_path: Path) -> None:
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 a")
    (tmp_path / "note.txt").write_text("ignore", encoding="utf-8")
    (tmp_path / "~$temp.pdf").write_bytes(b"%PDF-1.4 tmp")

    sub = tmp_path / "SubFolder" / "Nested"
    sub.mkdir(parents=True)
    (sub / "B.PDF").write_bytes(b"%PDF-1.4 b")

    excluded_dir = tmp_path / "Backup"
    excluded_dir.mkdir()
    (excluded_dir / "old.pdf").write_bytes(b"%PDF-1.4 old")

    scanner = FolderScanner(
        readiness_checker=FileReadinessChecker(
            retries=1,
            stability_probe_delay_seconds=0.0,
            attr_getter=lambda _: 0,
            sleep_fn=lambda _: None,
        )
    )
    entries = scanner.scan_folder(tmp_path, exclude_patterns=["Backup"])
    rel_paths = {e.relative_path.replace("\\", "/") for e in entries}

    assert rel_paths == {"a.pdf", "SubFolder/Nested/B.PDF"}
    assert all(e.sync_state == FileSyncState.READY for e in entries)
