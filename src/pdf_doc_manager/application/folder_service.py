"""Application service for watched folders, Google Drive state summaries, and scan history."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pdf_doc_manager.domain.enums import FileSyncState
from pdf_doc_manager.domain.models import ScanJobRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
    JobRepository,
)
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import detect_google_drive_path


@dataclass(slots=True)
class FolderSummary:
    """Watched folder configuration paired with per-state file counts."""

    folder: WatchedFolder
    total_files: int = 0
    ready_files: int = 0
    syncing_files: int = 0
    online_only_files: int = 0
    locked_files: int = 0
    error_files: int = 0
    missing_files: int = 0


class FolderService:
    """Manages watched PDF folders and Google Drive sync state visibility."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.folder_repo = FolderRepository(db)
        self.doc_repo = DocumentRepository(db)
        self.job_repo = JobRepository(db)

    def list_folders_with_stats(self) -> list[FolderSummary]:
        folders = self.folder_repo.list_all()
        summaries: list[FolderSummary] = []
        for fld in folders:
            assert fld.id is not None
            docs = self.doc_repo.list_by_folder(fld.id)
            counts = {s: 0 for s in FileSyncState}
            for d in docs:
                counts[d.file_sync_state] = counts.get(d.file_sync_state, 0) + 1
            summaries.append(
                FolderSummary(
                    folder=fld,
                    total_files=len(docs),
                    ready_files=counts[FileSyncState.READY],
                    syncing_files=counts[FileSyncState.SYNCING],
                    online_only_files=counts[FileSyncState.ONLINE_ONLY],
                    locked_files=counts[FileSyncState.LOCKED],
                    error_files=counts[FileSyncState.ERROR],
                    missing_files=counts[FileSyncState.MISSING],
                )
            )
        return summaries

    def add_folder(
        self,
        folder_path: Path,
        *,
        display_name: str | None = None,
        default_project_id: int | None = None,
        project_name: str | None = None,
        project_code: str | None = None,
        notify_new_docs: bool = True,
        notify_urgent: bool = True,
        notify_overdue_sla: bool = True,
        watch_realtime: bool = True,
    ) -> WatchedFolder:
        resolved = folder_path.expanduser().resolve()
        is_gdrive = detect_google_drive_path(resolved)
        base_label = display_name or project_name or resolved.name or str(resolved)
        return self.folder_repo.ensure_folder(
            WatchedFolder(
                path=str(resolved),
                display_name=base_label,
                default_project_id=default_project_id,
                project_name=project_name or base_label,
                project_code=project_code,
                notify_new_docs=notify_new_docs,
                notify_urgent=notify_urgent,
                notify_overdue_sla=notify_overdue_sla,
                is_active=True,
                watch_realtime=watch_realtime,
                is_google_drive=is_gdrive,
                google_drive_mode="STREAM" if is_gdrive else "UNKNOWN",
            )
        )

    def update_folder_project_settings(
        self,
        folder_id: int,
        *,
        project_name: str,
        project_code: str | None = None,
        notify_new_docs: bool = True,
        notify_urgent: bool = True,
        notify_overdue_sla: bool = True,
    ) -> WatchedFolder:
        """Update a watched folder's associated Project Name/Code and per-folder notification toggles."""
        return self.folder_repo.update_project_and_notifications(
            folder_id,
            project_name=project_name,
            project_code=project_code,
            notify_new_docs=notify_new_docs,
            notify_urgent=notify_urgent,
            notify_overdue_sla=notify_overdue_sla,
        )

    def list_folders(self) -> list[WatchedFolder]:
        return self.folder_repo.list_all()

    def set_folder_active(self, folder_id: int, is_active: bool) -> None:
        fld = self.folder_repo.get_by_id(folder_id)
        if fld is None:
            raise KeyError(f"Không tìm thấy thư mục #{folder_id}")
        fld.is_active = is_active
        self.folder_repo.update_folder(fld)

    def set_watch_realtime(self, folder_id: int, watch_realtime: bool) -> None:
        fld = self.folder_repo.get_by_id(folder_id)
        if fld is None:
            raise KeyError(f"Không tìm thấy thư mục #{folder_id}")
        fld.watch_realtime = watch_realtime
        self.folder_repo.update_folder(fld)

    def remove_folder(self, folder_id: int) -> str:
        """Remove an empty folder or deactivate one that already has indexed documents.

        Never touches files on disk and preserves indexed document metadata/audit logs.
        Returns 'DELETED' or 'DEACTIVATED'.
        """
        existing_docs = self.doc_repo.list_by_folder(folder_id)
        if not existing_docs:
            self.folder_repo.remove_folder(folder_id)
            return "DELETED"

        fld = self.folder_repo.get_by_id(folder_id)
        if fld is None:
            raise KeyError(f"Không tìm thấy thư mục #{folder_id}")
        fld.is_active = False
        fld.watch_realtime = False
        self.folder_repo.update_folder(fld)
        return "DEACTIVATED"

    def list_recent_jobs(self, limit: int = 30) -> list[ScanJobRecord]:
        return self.job_repo.list_jobs(limit=limit)
