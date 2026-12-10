"""Phase 1 scan orchestration service (incremental, dedup, move, and Drive states)."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from pdf_doc_manager.infrastructure.concurrency import get_default_pool_manager

from pdf_doc_manager.application.notification_service import (
    CompletionAlertPayload,
    NotificationService,
)

from pdf_doc_manager.domain.enums import (
    FileSyncState,
    PdfType,
    ReviewStatus,
    ScanItemAction,
    ScanJobStatus,
    TextQualityStatus,
    WarningCode,
)
from pdf_doc_manager.domain.interfaces import IPdfEngine
from pdf_doc_manager.domain.models import (
    DocumentRecord,
    FileDiscoveryEntry,
    FileFingerprint,
    PageContent,
    ScanJobItemRecord,
    ScanJobRecord,
    WatchedFolder,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    AuditRepository,
    DocumentRepository,
    FolderRepository,
    JobRepository,
)
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine
from pdf_doc_manager.infrastructure.pdf.text_quality import TextQualityChecker
from pdf_doc_manager.infrastructure.watcher.fingerprint import (
    compute_sha256,
    is_file_unchanged,
)
from pdf_doc_manager.infrastructure.watcher.scanner import FolderScanner
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    detect_google_drive_path,
    is_network_or_cloud_stream_path,
    normalize_scan_root,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("app.scan_service")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ScanService:
    """Coordinates recursive scanning, incremental hashing, PDF reading, and persistence."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        pdf_engine: IPdfEngine | None = None,
        text_quality_checker: TextQualityChecker | None = None,
        scanner: FolderScanner | None = None,
        notification_service: NotificationService | None = None,
    ) -> None:
        self.db = db
        self.pdf_engine = pdf_engine or create_pdf_engine()
        self.text_quality = text_quality_checker or TextQualityChecker()
        self.scanner = scanner or FolderScanner()
        self.notification_service = notification_service
        self.folder_repo = FolderRepository(db)
        self.doc_repo = DocumentRepository(db)
        self.job_repo = JobRepository(db)
        self.audit_repo = AuditRepository(db)

    @staticmethod
    def _is_strict_subpath(child: Path, parent: Path) -> bool:
        """Return True if `child` lies inside `parent` (strictly or equal), case-insensitive on Windows."""
        c_norm = os.path.normcase(os.path.abspath(str(child))).rstrip("\\/")
        p_norm = os.path.normcase(os.path.abspath(str(parent))).rstrip("\\/")
        if c_norm == p_norm:
            return True
        return c_norm.startswith(p_norm + os.sep)

    def find_owning_watched_folder(self, file_path: Path) -> WatchedFolder | None:
        """Resolve the existing WatchedFolder that owns `file_path` (never creating bogus subfolder entries).

        Preference rules:
        1. Active watched folders containing `file_path` take priority over inactive ones.
        2. When both a parent root and a child subfolder match and belong to the SAME project
           (or the child is redundant under the parent), prefer the parent root so documents
           stay consolidated under the main project folder.
        3. If a deeper child subfolder explicitly belongs to a DIFFERENT project name, honor it.
        """
        resolved_dir = file_path.expanduser().resolve().parent
        all_folders = self.folder_repo.list_all()
        matches: list[WatchedFolder] = []
        for fld in all_folders:
            if not fld.path:
                continue
            try:
                if self._is_strict_subpath(resolved_dir, Path(fld.path)):
                    matches.append(fld)
            except OSError:
                continue
        if not matches:
            return None

        active = [f for f in matches if f.is_active]
        pool = active or matches
        # Sort outermost (shortest path) -> deepest (longest path)
        pool.sort(key=lambda f: len(os.path.normcase(os.path.abspath(f.path)).rstrip("\\/")))
        outermost = pool[0]
        deepest = pool[-1]
        if (
            deepest.id != outermost.id
            and deepest.unified_project_key != outermost.unified_project_key
        ):
            return deepest
        return outermost

    def index_single_file(
        self,
        file_path: Path,
        *,
        folder: WatchedFolder | None = None,
        force_rescan: bool = False,
    ) -> DocumentRecord | None:
        """Index or update ONE PDF file inside its owning WatchedFolder without scanning siblings.

        Prevents FolderWatcherService from auto-registering bogus subfolder entries (e.g. `Giai ngan`)
        when a new file drops into a nested directory of an already-watched parent folder.
        """
        resolved_file = normalize_scan_root(file_path.expanduser().resolve())
        if not resolved_file.is_file() or resolved_file.suffix.lower() != ".pdf":
            return None

        owner = folder or self.find_owning_watched_folder(resolved_file)
        if owner is None:
            parent_dir = normalize_scan_root(resolved_file.parent)
            owner = self.folder_repo.ensure_folder(
                WatchedFolder(
                    path=str(parent_dir),
                    display_name=parent_dir.name or str(parent_dir),
                    is_google_drive=detect_google_drive_path(parent_dir),
                )
            )
        if owner.id is None:
            owner = self.folder_repo.ensure_folder(owner)
        assert owner.id is not None

        root_path = normalize_scan_root(Path(owner.path))
        try:
            rel_path = str(resolved_file.relative_to(root_path))
        except ValueError:
            rel_path = resolved_file.name

        patterns = list(owner.exclude_patterns or [])
        if patterns and self.scanner._matches_exclude(resolved_file.name, rel_path, patterns):
            return None

        is_cloud = is_network_or_cloud_stream_path(root_path)
        sync_state, size, mtime_ns, detail = self.scanner.readiness_checker.classify(
            resolved_file,
            debounce_tracker=self.scanner.debounce_tracker,
            probe_read=not is_cloud,
        )
        entry = FileDiscoveryEntry(
            file_path=resolved_file,
            relative_path=rel_path,
            file_name=resolved_file.name,
            sync_state=sync_state,
            file_size=size,
            mtime_ns=mtime_ns,
            error_message=detail,
        )
        path_str = str(resolved_file)
        existing_map: dict[str, DocumentRecord] = {}
        existing_doc = self.doc_repo.get_by_path(path_str)
        if existing_doc is not None:
            existing_map[path_str] = existing_doc

        self._process_entry(
            job_id=0,
            folder=owner,
            entry=entry,
            discovered_paths={path_str},
            force_rescan=force_rescan,
            existing_by_path=existing_map,
            defer_fts_sync=False,
        )
        indexed = self.doc_repo.get_by_path(path_str)
        if indexed is not None and indexed.id is not None:
            self.doc_repo.sync_fts_document(int(indexed.id))
        return indexed

    def scan_folder_path(
        self,
        folder_path: Path,
        *,
        exclude_patterns: list[str] | None = None,
        trigger_type: str = "MANUAL",
        force_rescan: bool = False,
        resume_job_id: int | None = None,
        defer_fts_sync: bool = False,
        batch_commit_size: int = 25,
        cancellation_token: object | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> ScanJobRecord:
        """Ensure folder is registered and run a complete incremental scan job."""
        resolved = normalize_scan_root(folder_path)
        folder = self.folder_repo.ensure_folder(
            WatchedFolder(
                path=str(resolved),
                display_name=resolved.name or str(resolved),
                is_google_drive=detect_google_drive_path(resolved),
                exclude_patterns=exclude_patterns or [],
            )
        )
        if exclude_patterns is not None and folder.exclude_patterns != exclude_patterns:
            folder.exclude_patterns = list(exclude_patterns)
            self.folder_repo.update_folder(folder)

        return self.scan_folder(
            folder,
            trigger_type=trigger_type,
            force_rescan=force_rescan,
            resume_job_id=resume_job_id,
            defer_fts_sync=defer_fts_sync,
            batch_commit_size=batch_commit_size,
            cancellation_token=cancellation_token,
            progress_callback=progress_callback,
        )

    def scan_folder(
        self,
        folder: WatchedFolder,
        *,
        trigger_type: str = "MANUAL",
        force_rescan: bool = False,
        resume_job_id: int | None = None,
        defer_fts_sync: bool = False,
        batch_commit_size: int = 25,
        cancellation_token: object | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> ScanJobRecord:
        """Scan a configured WatchedFolder and persist documents, duplicates, and job items."""
        if folder.id is None:
            folder = self.folder_repo.ensure_folder(folder)
        assert folder.id is not None

        root_path = Path(folder.path)
        already_processed_paths: set[str] = set()

        if resume_job_id is not None:
            existing_job = self.job_repo.get_job(resume_job_id)
            if existing_job is None:
                raise KeyError(f"Không tìm thấy scan job #{resume_job_id} để tiếp tục.")
            job = existing_job
            job.status = ScanJobStatus.RUNNING
            job.finished_at = None
            already_processed_paths = self.job_repo.get_processed_paths(resume_job_id)
        else:
            job = ScanJobRecord(
                folder_id=folder.id,
                trigger_type=trigger_type,
                status=ScanJobStatus.RUNNING,
            )
            self.job_repo.create_job(job)

        assert job.id is not None
        prior_duration_ms = int(job.duration_ms or 0)
        job_started_perf = time.perf_counter()
        logger.info(
            "Bắt đầu scan job #%d cho thư mục: %s (force_rescan=%s, resume=%s)",
            job.id,
            root_path,
            force_rescan,
            resume_job_id is not None,
        )

        chunk_size = max(1, int(batch_commit_size))
        pending_job_items: list[ScanJobItemRecord] = []
        pending_touch_ids: list[int] = []
        pending_reassigns: list[tuple[int, int, str, str, FileSyncState]] = []
        pending_upserts: list[tuple[DocumentRecord, list[PageContent] | None]] = []
        pending_sha256s: set[str] = set()
        pending_pages_count = 0

        def _emit_progress(payload: dict[str, Any]) -> None:
            if progress_callback is None:
                return
            try:
                progress_callback(payload)
            except Exception:
                pass

        def _flush_upserts() -> None:
            nonlocal pending_pages_count
            if pending_upserts:
                self.doc_repo.upsert_documents_batch(
                    pending_upserts,
                    sync_fts=not defer_fts_sync,
                )
                pending_upserts.clear()
                pending_sha256s.clear()
                pending_pages_count = 0

        def _flush_batch() -> None:
            _flush_upserts()
            if pending_touch_ids:
                self.doc_repo.touch_scanned_many(pending_touch_ids, FileSyncState.READY)
                pending_touch_ids.clear()
            if pending_reassigns:
                self.doc_repo.reassign_folder_many(pending_reassigns)
                pending_reassigns.clear()
            if pending_job_items:
                self.job_repo.add_items_and_update_job(pending_job_items, job)
                pending_job_items.clear()

        try:
            _emit_progress(
                {
                    "stage": "discovering",
                    "discovered": 0,
                    "current_file": str(root_path),
                }
            )
            try:
                entries = self.scanner.scan_folder(
                    root_path,
                    exclude_patterns=folder.exclude_patterns,
                    cancellation_token=cancellation_token,
                    progress_callback=progress_callback,
                )
            except TypeError:
                entries = self.scanner.scan_folder(
                    root_path,
                    exclude_patterns=folder.exclude_patterns,
                )
            is_cancel_after_walk = (
                getattr(cancellation_token, "is_cancelled", None)
                if cancellation_token is not None
                else None
            )
            if callable(is_cancel_after_walk) and is_cancel_after_walk():
                job.duration_ms = prior_duration_ms + int(
                    (time.perf_counter() - job_started_perf) * 1000
                )
                self.job_repo.finish_job(job, status=ScanJobStatus.CANCELLED)
                logger.info("Scan job #%d đã bị hủy trong bước dò tìm thư mục.", job.id)
                return job

            job.total_files = len(entries)
            self.job_repo.update_job(job)
            _emit_progress(
                {
                    "stage": "scanning",
                    "completed": job.processed_files,
                    "total": job.total_files,
                    "succeeded": max(0, job.processed_files - job.error_files),
                    "failed": job.error_files,
                    "current_file": "",
                }
            )

            discovered_paths = {str(entry.file_path) for entry in entries}
            self.doc_repo.repair_self_duplicates(discovered_paths)
            existing_by_path: dict[str, DocumentRecord] = {
                d.file_path: d for d in self.doc_repo.list_by_folder(folder.id)
            }
            cross_folder_paths = [
                p for p in discovered_paths if p not in existing_by_path
            ]
            if cross_folder_paths:
                for doc in self.doc_repo.list_by_paths(cross_folder_paths):
                    existing_by_path[doc.file_path] = doc
            prehashed_sha256: dict[str, str] = {}
            _MAX_PREHASH_BYTES = 80 * 1024 * 1024  # Hash >80 MB files inline so UI progress never stalls
            if len(entries) >= 6 and not is_network_or_cloud_stream_path(root_path):
                hash_targets = [
                    entry.file_path
                    for entry in entries
                    if entry.sync_state == FileSyncState.READY
                    and (entry.file_size or 0) <= _MAX_PREHASH_BYTES
                    and str(entry.file_path) not in already_processed_paths
                    and (
                        force_rescan
                        or existing_by_path.get(str(entry.file_path)) is None
                        or existing_by_path[str(entry.file_path)].content_extracted_at is None
                        or not is_file_unchanged(
                            existing_by_path[str(entry.file_path)].file_size,
                            existing_by_path[str(entry.file_path)].mtime_ns,
                            FileFingerprint(
                                file_path=entry.file_path,
                                file_size=entry.file_size,
                                mtime_ns=entry.mtime_ns,
                            ),
                        )
                    )
                ]
                if len(hash_targets) >= 4:
                    def _safe_hash(p: Path) -> tuple[str, str | None]:
                        try:
                            return str(p), compute_sha256(p, sync_state=FileSyncState.READY)
                        except OSError:
                            return str(p), None

                    pool_mgr = get_default_pool_manager()
                    hash_done_cnt = 0
                    last_hash_emit = 0.0

                    def _on_hash_done(p: Path, fut: Any) -> None:
                        nonlocal hash_done_cnt, last_hash_emit
                        p_str, digest = fut.result()
                        if digest:
                            prehashed_sha256[p_str] = digest
                        hash_done_cnt += 1
                        now_h = time.perf_counter()
                        if (
                            hash_done_cnt == 1
                            or hash_done_cnt == len(hash_targets)
                            or (now_h - last_hash_emit) >= 0.25
                        ):
                            last_hash_emit = now_h
                            _emit_progress(
                                {
                                    "stage": "hashing",
                                    "completed": hash_done_cnt,
                                    "total": len(hash_targets),
                                    "current_file": p.name,
                                }
                            )

                    pool_mgr.run_bounded(
                        hash_targets,
                        _safe_hash,
                        max_concurrency=4,
                        category="general",
                        token=cancellation_token,
                        on_done=_on_hash_done,
                    )

            last_scan_emit = 0.0
            for entry in entries:
                if cancellation_token is not None:
                    is_paused_fn = getattr(cancellation_token, "is_paused", None)
                    wait_pause_fn = getattr(cancellation_token, "wait_if_paused", None)
                    is_cancel_fn = getattr(cancellation_token, "is_cancelled", None)
                    if callable(is_paused_fn) and is_paused_fn():
                        _flush_batch()
                        job.status = ScanJobStatus.PAUSED
                        self.job_repo.update_job(job)
                        if callable(wait_pause_fn):
                            wait_pause_fn()
                        if not (callable(is_cancel_fn) and is_cancel_fn()):
                            job.status = ScanJobStatus.RUNNING
                            self.job_repo.update_job(job)
                    if callable(is_cancel_fn) and is_cancel_fn():
                        _flush_batch()
                        job.duration_ms = prior_duration_ms + int(
                            (time.perf_counter() - job_started_perf) * 1000
                        )
                        self.job_repo.finish_job(job, status=ScanJobStatus.CANCELLED)
                        logger.info("Scan job #%d đã bị hủy giữa chừng.", job.id)
                        return job

                entry_path_str = str(entry.file_path)
                if entry_path_str in already_processed_paths:
                    continue

                now_before = time.perf_counter()
                if (
                    job.processed_files == 0
                    or (entry.file_size or 0) >= 10 * 1024 * 1024
                    or (now_before - last_scan_emit) >= 0.20
                ):
                    last_scan_emit = now_before
                    _emit_progress(
                        {
                            "stage": "scanning",
                            "completed": job.processed_files,
                            "total": job.total_files,
                            "succeeded": max(0, job.processed_files - job.error_files),
                            "failed": job.error_files,
                            "current_file": entry.file_name,
                        }
                    )

                item_start = time.perf_counter()
                prev_upserts_len = len(pending_upserts)
                item = self._process_entry(
                    job_id=job.id,
                    folder=folder,
                    entry=entry,
                    discovered_paths=discovered_paths,
                    force_rescan=force_rescan,
                    existing_by_path=existing_by_path,
                    pending_touch_ids=pending_touch_ids,
                    pending_reassigns=pending_reassigns,
                    pending_upserts=pending_upserts,
                    pending_sha256s=pending_sha256s,
                    flush_upserts_cb=_flush_upserts,
                    defer_fts_sync=defer_fts_sync,
                    prehashed_sha256=prehashed_sha256,
                    cancellation_token=cancellation_token,
                )
                if len(pending_upserts) > prev_upserts_len:
                    _, added_pages = pending_upserts[-1]
                    pending_pages_count += len(added_pages) if added_pages else 0
                item.duration_ms = int((time.perf_counter() - item_start) * 1000)
                pending_job_items.append(item)

                job.processed_files += 1
                job.last_processed_path = entry_path_str
                self._increment_job_counter(job, item.action)
                if len(pending_job_items) >= chunk_size or pending_pages_count >= 120:
                    _flush_batch()

                now_after = time.perf_counter()
                if (
                    item.action != ScanItemAction.SKIPPED
                    or job.processed_files == job.total_files
                    or (now_after - last_scan_emit) >= 0.15
                ):
                    last_scan_emit = now_after
                    _emit_progress(
                        {
                            "stage": "scanning",
                            "completed": job.processed_files,
                            "total": job.total_files,
                            "succeeded": max(0, job.processed_files - job.error_files),
                            "failed": job.error_files,
                            "current_file": entry.file_name,
                        }
                    )

            _flush_batch()
            missing_count = self.doc_repo.mark_missing_not_in_paths(
                folder.id, discovered_paths, scan_root=str(root_path)
            )
            job.missing_files += missing_count
            self.folder_repo.mark_scanned(folder.id, _utc_now_iso())
            job.duration_ms = prior_duration_ms + int(
                (time.perf_counter() - job_started_perf) * 1000
            )
            self.job_repo.finish_job(job, status=ScanJobStatus.COMPLETED)
            if self.notification_service is not None:
                folder_docs = self.doc_repo.list_by_folder(folder.id)
                needs_rev = sum(
                    1
                    for d in folder_docs
                    if d.review_status in (ReviewStatus.NEEDS_REVIEW, ReviewStatus.REVIEW_REQUIRED)
                )
                self.notification_service.notify_completion(
                    CompletionAlertPayload(
                        source="manual_scan",
                        title=f"Hoàn tất quét thư mục: {folder.display_name or root_path.name}",
                        succeeded_count=max(0, job.processed_files - job.error_files),
                        needs_review_count=needs_rev,
                        failed_count=job.error_files,
                        duration_ms=int(job.duration_ms or 0),
                        folder_id=folder.id,
                    )
                )
            logger.info(
                "Hoàn tất scan job #%d (%dms): tổng=%d, mới=%d, cập nhật=%d, bỏ qua=%d, trùng=%d, online_only=%d, syncing=%d, locked=%d, missing=%d, lỗi=%d",
                job.id,
                job.duration_ms or 0,
                job.total_files,
                job.new_files,
                job.updated_files,
                job.skipped_files,
                job.duplicate_files,
                job.online_only_files,
                job.syncing_files,
                job.locked_files,
                job.missing_files,
                job.error_files,
            )
            return job
        except Exception as exc:
            try:
                _flush_batch()
            except Exception:
                pass
            logger.error("Scan job #%d thất bại: %s", job.id, exc)
            job.duration_ms = prior_duration_ms + int(
                (time.perf_counter() - job_started_perf) * 1000
            )
            self.job_repo.finish_job(
                job,
                status=ScanJobStatus.FAILED,
                error_message=str(exc),
            )
            raise

    @staticmethod
    def _increment_job_counter(job: ScanJobRecord, action: ScanItemAction) -> None:
        if action == ScanItemAction.SKIPPED:
            job.skipped_files += 1
        elif action == ScanItemAction.INSERTED:
            job.new_files += 1
        elif action in (ScanItemAction.UPDATED, ScanItemAction.MOVED):
            job.updated_files += 1
        elif action == ScanItemAction.DUPLICATED:
            job.duplicate_files += 1
        elif action == ScanItemAction.ONLINE_ONLY:
            job.online_only_files += 1
        elif action == ScanItemAction.SYNCING:
            job.syncing_files += 1
        elif action == ScanItemAction.LOCKED:
            job.locked_files += 1
        elif action == ScanItemAction.MISSING:
            job.missing_files += 1
        elif action == ScanItemAction.FAILED:
            job.error_files += 1

    def _handle_non_ready_entry(
        self,
        *,
        job_id: int,
        folder: WatchedFolder,
        entry: FileDiscoveryEntry,
        existing: DocumentRecord | None = None,
        existing_by_path: dict[str, DocumentRecord] | None = None,
    ) -> ScanJobItemRecord:
        assert folder.id is not None
        path_str = str(entry.file_path)
        if existing is None and existing_by_path is None:
            existing = self.doc_repo.get_by_path(path_str)

        if existing is not None:
            if existing.id is not None:
                if (
                    existing.folder_id != folder.id
                    or existing.folder_path != folder.path
                    or existing.relative_path != entry.relative_path
                ):
                    self.doc_repo.reassign_folder_many(
                        [
                            (
                                existing.id,
                                folder.id,
                                folder.path,
                                entry.relative_path,
                                entry.sync_state,
                            )
                        ]
                    )
                    existing.folder_id = folder.id
                    existing.folder_path = folder.path
                    existing.relative_path = entry.relative_path
                self.doc_repo.update_sync_state(
                    existing.id,
                    entry.sync_state,
                    note=entry.error_message,
                )
        elif entry.sync_state == FileSyncState.ONLINE_ONLY:
            # Record lightweight cloud placeholder without treating ONLINE_ONLY as error
            placeholder = DocumentRecord(
                folder_id=folder.id,
                file_path=path_str,
                folder_path=folder.path,
                relative_path=entry.relative_path,
                file_name=entry.file_name,
                file_size=entry.file_size,
                mtime_ns=entry.mtime_ns,
                sha256="",
                file_sync_state=FileSyncState.ONLINE_ONLY,
                pdf_type=PdfType.UNKNOWN,
                review_status=ReviewStatus.NEEDS_REVIEW,
                review_reasons=[WarningCode.ONLINE_ONLY_SKIPPED.value],
                last_error_message=entry.error_message,
            )
            self.doc_repo.upsert_document(placeholder)
            if existing_by_path is not None:
                existing_by_path[path_str] = placeholder

        action_map = {
            FileSyncState.ONLINE_ONLY: ScanItemAction.ONLINE_ONLY,
            FileSyncState.SYNCING: ScanItemAction.SYNCING,
            FileSyncState.LOCKED: ScanItemAction.LOCKED,
            FileSyncState.MISSING: ScanItemAction.MISSING,
            FileSyncState.ERROR: ScanItemAction.FAILED,
        }
        action = action_map.get(entry.sync_state, ScanItemAction.FAILED)
        return ScanJobItemRecord(
            job_id=job_id,
            file_path=path_str,
            file_sync_state=entry.sync_state,
            action=action,
            error_code=entry.sync_state.value if action == ScanItemAction.FAILED else None,
            error_message=entry.error_message,
        )

    def _process_entry(
        self,
        *,
        job_id: int,
        folder: WatchedFolder,
        entry: FileDiscoveryEntry,
        discovered_paths: set[str],
        force_rescan: bool,
        existing_by_path: dict[str, DocumentRecord] | None = None,
        pending_touch_ids: list[int] | None = None,
        pending_reassigns: list[tuple[int, int, str, str, FileSyncState]] | None = None,
        pending_upserts: list[tuple[DocumentRecord, list[PageContent] | None]] | None = None,
        pending_sha256s: set[str] | None = None,
        flush_upserts_cb: object | None = None,
        defer_fts_sync: bool = False,
        prehashed_sha256: dict[str, str] | None = None,
        cancellation_token: object | None = None,
    ) -> ScanJobItemRecord:
        assert folder.id is not None
        path_str = str(entry.file_path)
        existing = (
            existing_by_path.get(path_str)
            if existing_by_path is not None
            else self.doc_repo.get_by_path(path_str)
        )
        if entry.sync_state != FileSyncState.READY:
            return self._handle_non_ready_entry(
                job_id=job_id,
                folder=folder,
                entry=entry,
                existing=existing,
                existing_by_path=existing_by_path,
            )

        current_fp = FileFingerprint(
            file_path=entry.file_path,
            file_size=entry.file_size,
            mtime_ns=entry.mtime_ns,
        )

        # 1. Incremental fast-path: skip unchanged READY files without recomputing SHA-256
        if (
            not force_rescan
            and existing is not None
            and existing.content_extracted_at is not None
            and is_file_unchanged(existing.file_size, existing.mtime_ns, current_fp)
            and existing.sha256
        ):
            if existing.id is not None:
                needs_reassign = (
                    existing.folder_id != folder.id
                    or existing.folder_path != folder.path
                    or existing.relative_path != entry.relative_path
                )
                if needs_reassign:
                    reassign_item = (
                        existing.id,
                        folder.id,
                        folder.path,
                        entry.relative_path,
                        FileSyncState.READY,
                    )
                    if pending_reassigns is not None:
                        pending_reassigns.append(reassign_item)
                    else:
                        self.doc_repo.reassign_folder_many([reassign_item])
                    existing.folder_id = folder.id
                    existing.folder_path = folder.path
                    existing.relative_path = entry.relative_path
                elif pending_touch_ids is not None:
                    pending_touch_ids.append(existing.id)
                else:
                    self.doc_repo.touch_scanned(existing.id, FileSyncState.READY)
            return ScanJobItemRecord(
                job_id=job_id,
                file_path=path_str,
                file_sync_state=FileSyncState.READY,
                action=ScanItemAction.SKIPPED,
            )

        # 2. Compute SHA-256 in read-only mode (only when READY and needed)
        try:
            sha256 = (
                prehashed_sha256[path_str]
                if (prehashed_sha256 is not None and path_str in prehashed_sha256)
                else compute_sha256(entry.file_path, sync_state=FileSyncState.READY)
            )
        except OSError as exc:
            logger.error("Không thể đọc SHA-256 cho %s: %s", path_str, exc)
            if existing is not None and existing.id is not None:
                self.doc_repo.update_sync_state(
                    existing.id,
                    FileSyncState.LOCKED if isinstance(exc, PermissionError) else FileSyncState.ERROR,
                    note=str(exc),
                )
            return ScanJobItemRecord(
                job_id=job_id,
                file_path=path_str,
                file_sync_state=FileSyncState.ERROR,
                action=ScanItemAction.FAILED,
                error_code="HASH_READ_ERROR",
                error_message=str(exc),
            )

        # 3. Same path & same SHA-256 (e.g. mtime changed during sync) -> skip extraction
        if (
            not force_rescan
            and existing is not None
            and existing.sha256 == sha256
            and existing.content_extracted_at is not None
        ):
            existing.folder_id = folder.id
            existing.folder_path = folder.path
            existing.relative_path = entry.relative_path
            existing.file_size = entry.file_size
            existing.mtime_ns = entry.mtime_ns
            existing.file_sync_state = FileSyncState.READY
            existing.last_scanned_at = _utc_now_iso()
            if existing.id is not None:
                self.doc_repo.update_fingerprint_and_folder(
                    existing.id,
                    folder_id=folder.id,
                    folder_path=folder.path,
                    relative_path=entry.relative_path,
                    file_size=entry.file_size,
                    mtime_ns=entry.mtime_ns,
                    sync_state=FileSyncState.READY,
                )
            else:
                self.doc_repo.upsert_document(existing, sync_fts=not defer_fts_sync)
            return ScanJobItemRecord(
                job_id=job_id,
                file_path=path_str,
                file_sync_state=FileSyncState.READY,
                action=ScanItemAction.SKIPPED,
            )

        # 4. Check existing documents with identical SHA-256 for move/rename or duplicate content
        if existing is None:
            if pending_sha256s is not None and sha256 in pending_sha256s and callable(flush_upserts_cb):
                flush_upserts_cb()
            sha_matches = self.doc_repo.find_by_sha256(sha256)
            moved_candidate = next(
                (
                    m
                    for m in sha_matches
                    if not m.is_duplicate_content
                    and m.file_path not in discovered_paths
                    and not Path(m.file_path).exists()
                ),
                None,
            )
            if moved_candidate is not None and moved_candidate.id is not None:
                old_path = moved_candidate.file_path
                self.doc_repo.mark_moved(
                    moved_candidate.id,
                    new_folder_id=folder.id,
                    new_file_path=path_str,
                    new_folder_path=folder.path,
                    new_relative_path=entry.relative_path,
                    new_file_name=entry.file_name,
                    file_size=entry.file_size,
                    mtime_ns=entry.mtime_ns,
                )
                if existing_by_path is not None:
                    existing_by_path.pop(old_path, None)
                    moved_candidate.file_path = path_str
                    existing_by_path[path_str] = moved_candidate
                return ScanJobItemRecord(
                    job_id=job_id,
                    file_path=path_str,
                    file_sync_state=FileSyncState.READY,
                    action=ScanItemAction.MOVED,
                )

            active_original = next(
                (
                    m
                    for m in sha_matches
                    if not m.is_duplicate_content
                    and m.file_path != path_str
                    and Path(m.file_path).exists()
                ),
                None,
            )
            if active_original is not None and active_original.id is not None:
                orig_pages = self.doc_repo.get_pages(active_original.id)
                dup_record = DocumentRecord(
                    folder_id=folder.id,
                    file_path=path_str,
                    folder_path=folder.path,
                    relative_path=entry.relative_path,
                    file_name=entry.file_name,
                    file_size=entry.file_size,
                    mtime_ns=entry.mtime_ns,
                    sha256=sha256,
                    is_duplicate_content=True,
                    duplicate_of_doc_id=active_original.id,
                    file_sync_state=FileSyncState.READY,
                    page_count=active_original.page_count,
                    pdf_type=active_original.pdf_type,
                    pdf_engine=active_original.pdf_engine,
                    pdf_metadata=dict(active_original.pdf_metadata),
                    text_quality_status=active_original.text_quality_status,
                    needs_ocr=active_original.needs_ocr,
                    char_count=active_original.char_count,
                    word_count=active_original.word_count,
                    abnormal_char_ratio=active_original.abnormal_char_ratio,
                    review_status=ReviewStatus.NEEDS_REVIEW,
                    review_reasons=[WarningCode.DUPLICATE_CONTENT.value],
                    content_extracted_at=_utc_now_iso(),
                )
                self.doc_repo.upsert_document(dup_record, pages=orig_pages)
                if existing_by_path is not None:
                    existing_by_path[path_str] = dup_record
                return ScanJobItemRecord(
                    job_id=job_id,
                    file_path=path_str,
                    file_sync_state=FileSyncState.READY,
                    action=ScanItemAction.DUPLICATED,
                )

        # 5. Read PDF via IPdfEngine (prefer single-pass scan method when available) and evaluate native text quality
        fast_scan_fn = getattr(self.pdf_engine, "inspect_and_extract_for_scan", None)
        if callable(fast_scan_fn):
            pdf_info, pages = fast_scan_fn(
                entry.file_path,
                cancellation_token=cancellation_token,
            )
        else:
            pdf_info = self.pdf_engine.inspect_document(entry.file_path)
            pages = []
        now = _utc_now_iso()

        if pdf_info.pdf_type == PdfType.ENCRYPTED:
            err_record = DocumentRecord(
                folder_id=folder.id,
                file_path=path_str,
                folder_path=folder.path,
                relative_path=entry.relative_path,
                file_name=entry.file_name,
                file_size=entry.file_size,
                mtime_ns=entry.mtime_ns,
                sha256=sha256,
                file_sync_state=FileSyncState.READY,
                page_count=0,
                pdf_type=PdfType.ENCRYPTED,
                pdf_engine=pdf_info.engine_name,
                pdf_metadata=pdf_info.metadata,
                text_quality_status=TextQualityStatus.UNKNOWN,
                needs_ocr=False,
                last_error_message=pdf_info.error_message,
                review_status=ReviewStatus.ERROR,
                review_reasons=[WarningCode.ENCRYPTED_PDF.value],
                content_extracted_at=now,
            )
            self.doc_repo.upsert_document(err_record, pages=[])
            return ScanJobItemRecord(
                job_id=job_id,
                file_path=path_str,
                file_sync_state=FileSyncState.READY,
                action=ScanItemAction.FAILED,
                error_code=WarningCode.ENCRYPTED_PDF.value,
                error_message=pdf_info.error_message,
            )

        if pdf_info.pdf_type == PdfType.CORRUPTED:
            err_record = DocumentRecord(
                folder_id=folder.id,
                file_path=path_str,
                folder_path=folder.path,
                relative_path=entry.relative_path,
                file_name=entry.file_name,
                file_size=entry.file_size,
                mtime_ns=entry.mtime_ns,
                sha256=sha256,
                file_sync_state=FileSyncState.READY,
                page_count=pdf_info.page_count,
                pdf_type=PdfType.CORRUPTED,
                pdf_engine=pdf_info.engine_name,
                pdf_metadata=pdf_info.metadata,
                text_quality_status=TextQualityStatus.UNKNOWN,
                needs_ocr=False,
                last_error_message=pdf_info.error_message,
                review_status=ReviewStatus.ERROR,
                review_reasons=[WarningCode.CORRUPTED_PDF.value],
                content_extracted_at=now,
            )
            self.doc_repo.upsert_document(err_record, pages=[])
            return ScanJobItemRecord(
                job_id=job_id,
                file_path=path_str,
                file_sync_state=FileSyncState.READY,
                action=ScanItemAction.FAILED,
                error_code=WarningCode.CORRUPTED_PDF.value,
                error_message=pdf_info.error_message,
            )

        if not callable(fast_scan_fn):
            pages = self.pdf_engine.extract_all_pages(entry.file_path)
        quality = self.text_quality.evaluate_pages(pages, page_count=pdf_info.page_count)

        review_reasons: list[str] = []
        if quality.needs_ocr:
            review_reasons.append(WarningCode.LOW_OCR_QUALITY.value)

        # Preserve already-extracted AI/OCR metadata when force-rescanning an unchanged file (same SHA-256)
        same_content_existing = (
            existing is not None
            and bool(existing.sha256)
            and existing.sha256 == sha256
            and (
                existing.overall_confidence > 0.0
                or any(
                    bool(getattr(existing, attr, None))
                    for attr in ("doc_number", "issue_date", "doc_type", "summary", "issuer_name")
                )
            )
        )
        merged_pdf_meta = dict(pdf_info.metadata or {})
        if same_content_existing and existing is not None:
            for k, v in (existing.pdf_metadata or {}).items():
                if str(k).startswith("_") or k not in merged_pdf_meta:
                    merged_pdf_meta[k] = v

        record = DocumentRecord(
            folder_id=folder.id,
            file_path=path_str,
            folder_path=folder.path,
            relative_path=entry.relative_path,
            file_name=entry.file_name,
            file_size=entry.file_size,
            mtime_ns=entry.mtime_ns,
            sha256=sha256,
            file_sync_state=FileSyncState.READY,
            page_count=pdf_info.page_count,
            pdf_type=pdf_info.pdf_type,
            pdf_engine=pdf_info.engine_name,
            pdf_metadata=merged_pdf_meta,
            text_quality_status=quality.status,
            needs_ocr=existing.needs_ocr if (same_content_existing and existing is not None) else quality.needs_ocr,
            char_count=quality.char_count,
            word_count=quality.word_count,
            abnormal_char_ratio=quality.abnormal_char_ratio,
            ocr_engine=existing.ocr_engine if (same_content_existing and existing is not None) else None,
            ocr_pages_count=existing.ocr_pages_count if (same_content_existing and existing is not None) else 0,
            doc_number=existing.doc_number if (same_content_existing and existing is not None) else None,
            doc_number_normalized=existing.doc_number_normalized if (same_content_existing and existing is not None) else None,
            issue_date=existing.issue_date if (same_content_existing and existing is not None) else None,
            issue_date_raw=existing.issue_date_raw if (same_content_existing and existing is not None) else None,
            doc_type=existing.doc_type if (same_content_existing and existing is not None) else None,
            issuer_name=existing.issuer_name if (same_content_existing and existing is not None) else None,
            issuer_id=existing.issuer_id if (same_content_existing and existing is not None) else None,
            signer_name=existing.signer_name if (same_content_existing and existing is not None) else None,
            signer_title=existing.signer_title if (same_content_existing and existing is not None) else None,
            summary=existing.summary if (same_content_existing and existing is not None) else None,
            recipients_to=existing.recipients_to if (same_content_existing and existing is not None) else None,
            project_id=existing.project_id if (same_content_existing and existing is not None) else None,
            project_match_source=existing.project_match_source if (same_content_existing and existing is not None) else None,
            document_group=existing.document_group if (same_content_existing and existing is not None) else None,
            keywords=existing.keywords if (same_content_existing and existing is not None) else None,
            ai_status=existing.ai_status if (same_content_existing and existing is not None) else "COMPLETED",
            overall_confidence=existing.overall_confidence if (same_content_existing and existing is not None) else 0.0,
            field_confidences=dict(existing.field_confidences) if (same_content_existing and existing is not None) else {},
            locked_fields=list(existing.locked_fields) if (same_content_existing and existing is not None) else [],
            review_status=existing.review_status if (same_content_existing and existing is not None) else ReviewStatus.NEEDS_REVIEW,
            review_reasons=list(existing.review_reasons) if (same_content_existing and existing is not None) else review_reasons,
            notes=existing.notes if (same_content_existing and existing is not None) else None,
            content_extracted_at=(
                existing.content_extracted_at
                if (same_content_existing and existing is not None and existing.content_extracted_at)
                else now
            ),
        )
        if pending_upserts is not None:
            pending_upserts.append((record, pages))
            if pending_sha256s is not None:
                pending_sha256s.add(sha256)
            if existing_by_path is not None:
                existing_by_path[path_str] = record
        else:
            self.doc_repo.upsert_document(
                record,
                pages=pages,
                sync_fts=not defer_fts_sync,
            )
            if existing_by_path is not None:
                existing_by_path[path_str] = record

        action = (
            ScanItemAction.UPDATED if existing is not None else ScanItemAction.INSERTED
        )
        return ScanJobItemRecord(
            job_id=job_id,
            file_path=path_str,
            file_sync_state=FileSyncState.READY,
            action=action,
        )
