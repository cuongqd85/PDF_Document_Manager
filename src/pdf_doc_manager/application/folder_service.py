"""Application service for watched folders, Google Drive state summaries, and scan history."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import os
from pathlib import Path

from pdf_doc_manager.domain.enums import FileSyncState
from pdf_doc_manager.domain.models import ScanJobRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
    JobRepository,
    ProjectRepository,
)
from pdf_doc_manager.infrastructure.watcher.scanner import FolderScanner
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import detect_google_drive_path


@dataclass(slots=True)
class RedundantSubfolderCandidate:
    """A watched subfolder that lies strictly inside an already-active parent WatchedFolder."""

    child: WatchedFolder
    parent: WatchedFolder
    child_doc_count: int = 0
    same_project: bool = True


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


@dataclass(slots=True)
class ConsolidatedProjectSummary:
    """Unified Project summary aggregating multiple distinct watched folders (Local + Google Drive)."""

    project_key: str
    project_name: str
    project_code: str | None = None
    folder_ids: list[int] = field(default_factory=list)
    folder_paths: list[str] = field(default_factory=list)
    folder_count: int = 0
    total_files: int = 0
    ready_files: int = 0
    syncing_files: int = 0
    online_only_files: int = 0
    locked_files: int = 0
    error_files: int = 0
    missing_files: int = 0

    @property
    def effective_project_label(self) -> str:
        code = (self.project_code or "").strip()
        if code and code.lower() not in self.project_name.lower():
            return f"[{code}] {self.project_name}"
        return self.project_name

    @property
    def scope_label(self) -> str:
        base = self.effective_project_label
        if self.folder_count > 1:
            return f"{base} ({self.folder_count} thư mục)"
        return base


def consolidate_folder_summaries(
    summaries: list[FolderSummary],
) -> list[ConsolidatedProjectSummary]:
    """Group multiple distinct `FolderSummary` items sharing the same Unified Project Name or Code."""
    by_key: dict[str, ConsolidatedProjectSummary] = {}
    code_to_key: dict[str, str] = {}
    ordered: list[ConsolidatedProjectSummary] = []

    for sm in summaries:
        fld = sm.folder
        name_key = fld.unified_project_key
        code_norm = (fld.project_code or "").strip().upper()
        key = name_key
        if key not in by_key and code_norm and code_norm in code_to_key:
            key = code_to_key[code_norm]

        bucket = by_key.get(key)
        if bucket is None:
            bucket = ConsolidatedProjectSummary(
                project_key=key,
                project_name=fld.effective_project_name,
                project_code=(fld.project_code or "").strip() or None,
            )
            by_key[key] = bucket
            ordered.append(bucket)
            if code_norm:
                code_to_key[code_norm] = key
        elif not bucket.project_code and code_norm:
            bucket.project_code = (fld.project_code or "").strip() or None
            code_to_key[code_norm] = key

        if fld.id is not None and fld.id not in bucket.folder_ids:
            bucket.folder_ids.append(fld.id)
        if fld.path and fld.path not in bucket.folder_paths:
            bucket.folder_paths.append(fld.path)
        bucket.folder_count = len(bucket.folder_ids) or len(bucket.folder_paths)
        bucket.total_files += sm.total_files
        bucket.ready_files += sm.ready_files
        bucket.syncing_files += sm.syncing_files
        bucket.online_only_files += sm.online_only_files
        bucket.locked_files += sm.locked_files
        bucket.error_files += sm.error_files
        bucket.missing_files += sm.missing_files

    return ordered


class FolderService:
    """Manages watched PDF folders and Google Drive sync state visibility."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.folder_repo = FolderRepository(db)
        self.doc_repo = DocumentRepository(db)
        self.job_repo = JobRepository(db)
        self.project_repo = ProjectRepository(db)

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

    def list_consolidated_projects(
        self,
        summaries: list[FolderSummary] | None = None,
    ) -> list[ConsolidatedProjectSummary]:
        """Consolidate all watched folders by Unified Project Name/Code with aggregated file counts."""
        src = summaries if summaries is not None else self.list_folders_with_stats()
        return consolidate_folder_summaries(src)

    def list_unified_project_choices(self) -> list[tuple[str, str | None]]:
        """Return deduplicated `(project_name, project_code)` options from both watched_folders and projects."""
        choices: list[tuple[str, str | None]] = []
        seen: set[str] = set()
        for fld in self.folder_repo.list_all():
            name = fld.effective_project_name
            key = fld.unified_project_key
            if key not in seen:
                seen.add(key)
                choices.append((name, fld.project_code))
        for proj in self.project_repo.list_projects():
            name = (proj.name or "").strip()
            if not name:
                continue
            key = " ".join(name.split()).casefold()
            if key not in seen:
                seen.add(key)
                choices.append((name, proj.code))
        return choices

    def resolve_unified_folder_ids(self, folder_id: int) -> tuple[list[int], str]:
        """Given one folder_id, return `(all_folder_ids_in_same_project, scope_label)`."""
        for proj in self.list_consolidated_projects():
            if folder_id in proj.folder_ids:
                return list(proj.folder_ids), proj.scope_label
        fld = self.folder_repo.get_by_id(folder_id)
        if fld is not None:
            return [folder_id], fld.effective_project_label
        return [folder_id], f"Thư mục #{folder_id}"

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

    @staticmethod
    def _norm_dir(path_str: str) -> str:
        return os.path.normcase(os.path.abspath(str(path_str))).rstrip("\\/")

    def find_redundant_subfolders(
        self,
        *,
        parent_folder_id: int | None = None,
        include_different_project: bool = True,
    ) -> list[RedundantSubfolderCandidate]:
        """Find watched subfolders that are strictly contained inside an active parent watched folder.

        When the user intentionally watches only separate sibling subfolders (NO parent folder added)
        to skip unwanted folders, this returns an empty list so selective scanning is preserved.
        """
        folders = self.folder_repo.list_all()
        active_parents = [f for f in folders if f.id is not None and f.is_active and f.path]
        if not active_parents:
            return []

        norm_by_id = {int(f.id): self._norm_dir(f.path) for f in folders if f.id is not None and f.path}
        # Sort active parents outermost (shortest path) -> deepest
        sorted_parents = sorted(active_parents, key=lambda f: len(norm_by_id[int(f.id)]))  # type: ignore[arg-type]

        candidates: list[RedundantSubfolderCandidate] = []
        for child in folders:
            if child.id is None or not child.path:
                continue
            c_norm = norm_by_id[int(child.id)]
            owner_parent: WatchedFolder | None = None
            for cand_parent in sorted_parents:
                assert cand_parent.id is not None
                if int(cand_parent.id) == int(child.id):
                    continue
                p_norm = norm_by_id[int(cand_parent.id)]
                if not c_norm.startswith(p_norm + os.sep):
                    continue
                # Respect parent exclude_patterns: if parent explicitly excludes this child dir, keep child independent
                if cand_parent.exclude_patterns:
                    try:
                        rel_dir = str(Path(child.path).relative_to(Path(cand_parent.path)))
                    except ValueError:
                        rel_dir = Path(child.path).name
                    if FolderScanner._matches_exclude(
                        Path(child.path).name, rel_dir, list(cand_parent.exclude_patterns)
                    ):
                        continue
                owner_parent = cand_parent
                break
            if owner_parent is None or owner_parent.id is None:
                continue
            if parent_folder_id is not None and int(owner_parent.id) != int(parent_folder_id):
                continue
            child_docs = self.doc_repo.list_by_folder(int(child.id))
            same_proj = child.unified_project_key == owner_parent.unified_project_key
            if not include_different_project and not same_proj and len(child_docs) > 0:
                continue
            candidates.append(
                RedundantSubfolderCandidate(
                    child=child,
                    parent=owner_parent,
                    child_doc_count=len(child_docs),
                    same_project=same_proj,
                )
            )
        return candidates

    def merge_subfolder_into_parent(self, child_folder_id: int, parent_folder_id: int) -> int:
        """Merge `child_folder_id` into `parent_folder_id` atomically without rescanning or losing metadata.

        Reassigns all documents (updating `folder_id`, `folder_path`, `relative_path`), scan jobs,
        project notifications, and deferred AI queue rows, then removes the redundant child folder row.
        Returns the number of reassigned documents.
        """
        if int(child_folder_id) == int(parent_folder_id):
            return 0
        child = self.folder_repo.get_by_id(int(child_folder_id))
        parent = self.folder_repo.get_by_id(int(parent_folder_id))
        if child is None or parent is None:
            raise KeyError("Không tìm thấy thư mục con hoặc thư mục mẹ để gộp.")

        parent_root = Path(parent.path)
        now = datetime.now(timezone.utc).isoformat()
        moved_docs = 0
        with self.db.transaction() as conn:
            doc_rows = conn.execute(
                "SELECT id, file_path, file_name FROM documents WHERE folder_id = ?",
                (int(child_folder_id),),
            ).fetchall()
            for row in doc_rows:
                fpath = Path(str(row["file_path"]))
                try:
                    rel_path = str(fpath.relative_to(parent_root))
                except ValueError:
                    rel_path = str(row["file_name"])
                conn.execute(
                    """
                    UPDATE documents
                    SET folder_id = ?, folder_path = ?, relative_path = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (int(parent_folder_id), parent.path, rel_path, now, int(row["id"])),
                )
                moved_docs += 1

            # Reassign related history/queue rows cleanly before deleting child folder
            for tbl in ("scan_jobs", "project_notifications", "ai_deferred_queue"):
                try:
                    conn.execute(
                        f"UPDATE {tbl} SET folder_id = ? WHERE folder_id = ?",
                        (int(parent_folder_id), int(child_folder_id)),
                    )
                except Exception:
                    pass
            conn.execute(
                "DELETE FROM watched_folders WHERE id = ?",
                (int(child_folder_id),),
            )
        return moved_docs

    def merge_redundant_subfolders(
        self,
        *,
        parent_folder_id: int | None = None,
        include_different_project: bool = True,
    ) -> tuple[int, int]:
        """Merge all detected redundant subfolders into their owning active parent folders.

        Returns `(merged_folder_count, reassigned_doc_count)`.
        """
        candidates = self.find_redundant_subfolders(
            parent_folder_id=parent_folder_id,
            include_different_project=include_different_project,
        )
        merged_folders = 0
        moved_docs = 0
        for cand in candidates:
            if cand.child.id is None or cand.parent.id is None:
                continue
            moved_docs += self.merge_subfolder_into_parent(int(cand.child.id), int(cand.parent.id))
            merged_folders += 1
        return merged_folders, moved_docs
